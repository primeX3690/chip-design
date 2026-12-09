"""
partition.py -- multi-way hypergraph partitioning of an AIG (Fiduccia-Mattheyses, C++ kernel).

Used to cut very large netlists into blocks with a minimal number of crossing wires: the blocks can be optimised / mapped /
verified independently and in parallel (the standard route to 1M+ gate designs), and the cut size is the first-order proxy for
inter-block routing. Vertices are AND nodes; there is one hyperedge per node with AND fanout ({driver} + fanouts).

    from evohdl.eda.partition import partition_aig
    res = partition_aig(aig, k=8)          # res.part[var] -> block id (None for non-AND vars), res.cut, res.initial_cut
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np

from evohdl.eda import native
from evohdl.eda.aig import Aig


@dataclass
class PartitionResult:
    k: int
    part: Dict[int, int]            # AND var -> block id
    cut: int                        # hyperedges (nets) spanning more than one block after FM refinement
    initial_cut: int                # same metric for the topological-order split FM starts from
    nets: int
    vertices: int
    sizes: List[int]

    @property
    def imbalance(self) -> float:
        ideal = self.vertices / self.k
        return max(self.sizes) / ideal - 1.0 if ideal else 0.0


def partition_aig(aig: Aig, k: int = 2, balance: float = 0.05, passes: int = 8) -> PartitionResult:
    if not native.available():
        raise RuntimeError("partition_aig needs the C++ kernel: " + native.last_error())
    nat = native.to_native(aig)
    info = nat.info()
    n = max(1, info["ands"])
    out = np.zeros(n, dtype=np.int32)
    stats = np.zeros(3, dtype=np.int64)
    cut = native._lib.evo_partition(nat.h, int(k), float(balance), int(passes), native._ptr(out), native._ptr(stats))
    _, kind, *_ = native.export_arrays(nat)
    ands = [v for v, kd in enumerate(kind.tolist()) if kd == native.K_A]
    part = {v: int(out[i]) for i, v in enumerate(ands)}
    sizes = [0] * k
    for b in part.values():
        sizes[b] += 1
    return PartitionResult(k, part, int(cut), int(stats[0]), int(stats[1]), int(stats[2]), sizes)


def partition_aig_ml(aig: Aig, k: int = 2, balance: float = 0.05, passes: int = 6) -> PartitionResult:
    """Multilevel ACYCLIC partition (coarsen -> topological initial split -> project + directed refinement). Block ids never decrease along
    a wire, so the quotient graph is a DAG: blocks can be optimised/mapped independently and stitched without combinational loops.
    `initial_cut` is the cut of the plain contiguous split, for comparison."""
    if not native.available():
        raise RuntimeError("partition_aig_ml needs the C++ kernel: " + native.last_error())
    nat = native.to_native(aig)
    info = nat.info()
    n = max(1, info["ands"])
    out = np.zeros(n, dtype=np.int32)
    stats = np.zeros(4, dtype=np.int64)
    cut = native._lib.evo_partition_ml(nat.h, int(k), float(balance), int(passes), native._ptr(out), native._ptr(stats))
    _, kind, *_ = native.export_arrays(nat)
    ands = [v for v, kd in enumerate(kind.tolist()) if kd == native.K_A]
    part = {v: int(out[i]) for i, v in enumerate(ands)}
    sizes = [0] * k
    for b in part.values():
        sizes[b] += 1
    r = PartitionResult(k, part, int(cut), int(stats[0]), int(stats[1]), int(stats[2]), sizes)
    r.levels = int(stats[3])
    return r
