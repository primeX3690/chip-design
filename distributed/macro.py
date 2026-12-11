"""Hierarchical Macro-Tile grouper (v14).

Input   a hierarchical SoC description: a library of small *members* (generator descriptions, <= ~40k ANDs each, so a worker never holds more than one) and a list
        of *blocks* (a pattern of members repeated `repeat` times).  Flattened, that is the instance stream of the SoC.
Output  Macro-Tiles of 200k-500k ANDs: runs of adjacent instances cut only at repeat-unit boundaries, so a block that repeats yields the SAME macro-tile over and over.
        Every macro-tile has a canonical hash = sha256(Liberty library hash || tag || canonical member keys in order || wiring CSR); tiles with equal hashes are one
        unique tile: its members are synthesised once, its ILM is composed once, its certificate is produced once.

Master RAM is integer buffers only (no per-instance Python dict / object):
  inst_mod / unit_start       array('I') / array('B')   flat instance stream (4 B + 1 B per instance)
  unit_ptr, unit_ands         array('I'), array('Q')    repeat units (cut candidates)
  type_ptr / type_member      array('I')                CSR: members of each unique macro-tile type
  type_port_ptr / type_port_net array('I')              CSR: boundary + internal port nets of every member of a macro-tile type, MACRO-LOCAL uint32 net ids
  pl_type                     array('I')                macro-tile type of each placement
  pl_bnd_ptr / pl_bnd_gid     array('I') / array('Q')   CSR: GlobalNetId of every boundary input and output port of every placement (top-level stitching)
Wiring rule (same as native/macro.hpp):  input p of instance j  <-  output (p mod no_{j-1}) of instance j-1; instance 0 reads the primary inputs.
"""
from __future__ import annotations

import hashlib
import json
from array import array
from typing import Dict, List, Optional, Tuple

MACRO_TAG = b"evohdl-macro-spec-v1|in[p]=out[p%no_prev]"
GID_PI_TILE = 0xFFFFFFFF


def gid_make(tile: int, local: int) -> int:
    """GlobalNetId = (uint64(tile_id) << 32) | local_id  (pure-Python mirror of native/global_id.hpp, used for array('Q') buffers)."""
    if not (0 <= tile <= 0xFFFFFFFF and 0 <= local <= 0xFFFFFFFF):
        raise OverflowError("tile_id / local_id must fit in 32 bits")
    return (tile << 32) | local


def gid_split(g: int) -> Tuple[int, int]:
    return g >> 32, g & 0xFFFFFFFF


def member_key(gen: dict, lib_hash: bytes) -> bytes:
    """Canonical pre-synthesis key of a member: sha256(library hash || canonical JSON of its generator description)."""
    return hashlib.sha256(lib_hash + json.dumps(gen, sort_keys=True, separators=(",", ":")).encode()).digest()


def member_ports(gen: dict) -> Tuple[int, int]:
    if gen["kind"] == "mac":
        w = int(gen["w"]); return 4 * w, 2 * w
    return int(gen.get("ni", 128)), int(gen.get("nout", 64))


def wiring_csr(ni: List[int], no: List[int]) -> Tuple[array, array]:
    """CSR of the macro-local net id of every port of every member: entries [inputs..., outputs...] per member."""
    ptr = array("I", [0]); net = array("I")
    nxt = ni[0]                                         # nets 0..ni0-1 = macro inputs
    prev_base = 0; prev_no = 0
    for j in range(len(ni)):
        for p in range(ni[j]):
            net.append(p if j == 0 else prev_base + (p % prev_no))
        base = nxt
        for o in range(no[j]):
            net.append(base + o)
        nxt += no[j]; prev_base, prev_no = base, no[j]
        ptr.append(len(net))
    if nxt >= 1 << 32:
        raise OverflowError("macro-local net ids are uint32")
    return ptr, net


class SocStream:
    """Flat instance stream + module table of a hierarchical SoC description."""

    def __init__(self, soc: dict, sizes: Dict[str, int], lib_hash: bytes):
        self.soc, self.lib_hash = soc, lib_hash
        self.names = list(soc["members"]); self.idx = {n: i for i, n in enumerate(self.names)}
        self.gens = [soc["members"][n] for n in self.names]
        self.ni = array("I"); self.no = array("I"); self.ands = array("Q"); self.key: List[bytes] = []
        for n, g in zip(self.names, self.gens):
            a, b = member_ports(g); self.ni.append(a); self.no.append(b); self.ands.append(int(sizes[n])); self.key.append(member_key(g, lib_hash))
        self.inst_mod = array("I"); self.unit_start = array("B")
        for blk in soc["blocks"]:
            units = [[self.idx[m] for m in pat] for pat in (blk["units"] if "units" in blk else [blk["pattern"]])]
            for _ in range(int(blk["repeat"])):
                for pat in units:
                    self.inst_mod.extend(pat)
                    if pat:
                        self.unit_start.append(1)
                        self.unit_start.extend(bytes(len(pat) - 1))

    @property
    def instances(self) -> int:
        return len(self.inst_mod)

    def total_ands(self) -> int:
        return sum(self.ands[m] for m in self.inst_mod)


class Grouping:
    """Result of the grouper: unique macro-tile types + placements, everything in integer buffers."""

    def __init__(self):
        self.type_ptr = array("I", [0]); self.type_member = array("I")             # CSR: members (module-table indices) per type
        self.type_port_ptr: List[array] = []; self.type_port_net: List[array] = []     # per type: wiring CSR (macro-local uint32 net ids)
        self.type_key: List[bytes] = []; self.type_ands = array("Q"); self.type_ni = array("I"); self.type_no = array("I")
        self.type_count = array("I")                                                   # placements per type
        self.pl_type = array("I"); self.pl_bnd_ptr = array("I", [0]); self.pl_bnd_gid = array("Q")
        self.undersized = 0; self.oversized = 0; self.instances = 0

    def members_of(self, t: int):
        return self.type_member[self.type_ptr[t]:self.type_ptr[t + 1]]

    @property
    def placements(self) -> int:
        return len(self.pl_type)

    @property
    def unique_types(self) -> int:
        return len(self.type_key)

    def buffer_bytes(self) -> int:
        tot = sum(a.itemsize * len(a) for a in (self.type_ptr, self.type_member, self.type_ands, self.type_ni, self.type_no, self.type_count, self.pl_type, self.pl_bnd_ptr, self.pl_bnd_gid))
        return tot + sum(a.itemsize * len(a) for a in self.type_port_ptr + self.type_port_net)


def group_macros(st: SocStream, lo: int = 200_000, target: int = 300_000, hi: int = 500_000, *, disk_catalog: bool = False) -> Grouping:
    """Cluster adjacent instances into macro-tiles of `lo..hi` ANDs (tail macro-tiles may be smaller, a single oversized repeat unit may be larger; both are counted).
    Cuts happen only at repeat-unit boundaries, so repeated units give repeated (identical) macro-tiles.  target <= 0 disables clustering: every instance is its own tile."""
    g = Grouping(); g.instances = st.instances
    n = st.instances
    # ---- repeat units
    ustart = array("Q"); uands = array("Q"); acc = 0
    if target <= 0:
        for i in range(n):
            ustart.append(i); uands.append(st.ands[st.inst_mod[i]])
    else:
        for i in range(n):
            if st.unit_start[i] and i:
                uands.append(acc); acc = 0
            if st.unit_start[i]:
                ustart.append(i)
            acc += st.ands[st.inst_mod[i]]
        if n:
            uands.append(acc)
    nu = len(ustart); ustart.append(n)
    # ---- greedy clustering over units
    cuts = []; u = 0
    while u < nu:
        s = u; size = 0
        while u < nu:
            if target <= 0:
                size += uands[u]; u += 1; break
            if size and size + uands[u] > hi and size >= lo:
                break
            size += uands[u]; u += 1
            if size >= target:
                break
        cuts.append((s, u, size))
    # ---- unique types by canonical hash, placements
    type_of: Dict[bytes, int] = {}
    ni_pl: List[int] = []; no_pl: List[int] = []
    for (s, e, size) in cuts:
        a, b = int(ustart[s]), int(ustart[e])
        mem = list(st.inst_mod[a:b])
        ni = [st.ni[m] for m in mem]; no = [st.no[m] for m in mem]
        ptr, net = wiring_csr(ni, no)
        h = hashlib.sha256(); h.update(st.lib_hash); h.update(MACRO_TAG)
        for m in mem:
            h.update(st.key[m])
        h.update(ptr.tobytes()); h.update(net.tobytes())
        key = h.digest(); t = type_of.get(key)
        if t is None:
            t = len(type_of); type_of[key] = t; g.type_key.append(key)
            g.type_member.extend(mem); g.type_ptr.append(len(g.type_member))
            if not disk_catalog:
                g.type_port_ptr.append(ptr); g.type_port_net.append(net)
            g.type_ands.append(size); g.type_ni.append(ni[0]); g.type_no.append(no[-1]); g.type_count.append(0)
            if target > 0:
                if size < lo:
                    g.undersized += 1
                if size > hi:
                    g.oversized += 1
        g.type_count[t] += 1; g.pl_type.append(t)
        if not disk_catalog:
            ni_pl.append(ni[0]); no_pl.append(no[-1])
    # ---- boundary CSR with GlobalNetIds: inputs of placement i  <-  outputs (p mod no) of placement i-1; primary inputs for placement 0
    for i in range(len(ni_pl)):
        for p in range(ni_pl[i]):
            g.pl_bnd_gid.append(gid_make(GID_PI_TILE, p) if i == 0 else gid_make(i - 1, p % no_pl[i - 1]))
        for o in range(no_pl[i]):
            g.pl_bnd_gid.append(gid_make(i, o))
        g.pl_bnd_ptr.append(len(g.pl_bnd_gid))
    return g


def write_boundary_catalog(path, ni, no, width):
    """Write one mapped CSR record per region. Rows use design-wide 64-bit net IDs."""
    from evohdl.eda import native_hier as nh

    with nh.TileStoreW(path) as store:
        for shard, first in enumerate(range(0, len(ni), width)):
            ptr, gids = array("Q", [0]), array("Q")
            for tile in range(first, min(first + width, len(ni))):
                source = tile - 1 if tile else GID_PI_TILE
                for port in range(int(ni[tile])):
                    gids.append(gid_make(source, port % int(no[tile - 1]) if tile else port))
                for port in range(int(no[tile])):
                    gids.append(gid_make(tile, port))
                ptr.append(len(gids))
            ptr.extend(gids)
            store.put(nh.TK_BLOB, shard, ptr)


# ---------------------------------------------------------------------------------------------------------------- stock SoC descriptions
def default_soc(gates: float, sizes_hint: Optional[Dict[str, int]] = None) -> dict:
    """A hierarchical SoC of ~`gates` ANDs: four repeating blocks (cpu / dsp / ctrl / io) built from small members + a few one-off glue modules.
    Repeat counts are chosen from the members' real AND counts (`sizes_hint`, measured by the caller; ~rough defaults otherwise)."""
    members = {
        "alu_a": {"kind": "irregular", "ands": 24000, "seed": 11, "ni": 64, "nout": 64},
        "alu_b": {"kind": "irregular", "ands": 16000, "seed": 12, "ni": 64, "nout": 64},
        "alu_c": {"kind": "irregular", "ands": 30000, "seed": 13, "ni": 64, "nout": 64},
        "ctl_d": {"kind": "irregular", "ands": 12000, "seed": 14, "ni": 64, "nout": 64},
        "ctl_e": {"kind": "irregular", "ands": 18000, "seed": 15, "ni": 64, "nout": 64},
        "io_f": {"kind": "irregular", "ands": 9000, "seed": 16, "ni": 64, "nout": 64},
        "mac16": {"kind": "mac", "w": 16, "rows_per_stage": 4},
        "mac24": {"kind": "mac", "w": 24, "rows_per_stage": 4},
    }
    for k in range(3):
        members[f"glue{k}"] = {"kind": "irregular", "ands": 5000 + 1500 * k, "seed": 100 + k, "ni": 64, "nout": 64}
    hint = {"alu_a": 24000, "alu_b": 16000, "alu_c": 30000, "ctl_d": 12000, "ctl_e": 18000, "io_f": 9000, "mac16": 2700, "mac24": 6300, "glue0": 5000, "glue1": 6500, "glue2": 8000}
    hint.update(sizes_hint or {})
    shape = [("cpu", ["alu_a", "mac16", "mac16", "alu_b"], 0.45), ("dsp", ["mac24", "mac24", "mac24", "mac24", "alu_c"], 0.30),
             ("ctrl", ["ctl_d", "ctl_e"], 0.15), ("io", ["mac16", "mac16", "mac16", "io_f"], 0.10 - 0.001)]
    blocks = []
    glue = sum(hint[f"glue{k}"] for k in range(3))
    for name, pat, share in shape:
        pa = sum(hint[m] for m in pat)
        blocks.append({"name": name, "pattern": pat, "repeat": max(1, int(round((gates - glue) * share / pa)))})
    blocks.append({"name": "glue", "pattern": ["glue0", "glue1", "glue2"], "repeat": 1})
    return {"name": f"soc_{int(gates):d}", "members": members, "blocks": blocks}


def irregular_soc(gates: float, tile_ands: int, ni: int = 128, nout: int = 64, seed: int = 1) -> dict:
    """Zero-dedup design: T = ceil(gates / tile_ands) tiles, each its own RNG seed (-> its own random topology), no repeats, no clustering."""
    t = max(1, -(-int(gates) // int(tile_ands)))
    members = {f"t{i:05d}": {"kind": "irregular", "ands": int(tile_ands), "seed": (seed * 1000003 + i * 7919 + 17) & 0x7FFFFFFF, "ni": ni, "nout": nout} for i in range(t)}
    return {"name": f"irregular_{int(gates)}", "members": members, "blocks": [{"name": "irregular", "pattern": list(members), "repeat": 1}]}
