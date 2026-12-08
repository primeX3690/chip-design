# v14 - Macro-Tiles, zero-dedup irregular benchmark, GlobalNetId

## Why hierarchical Macro-Tiles
A flat tile costs ~2.3 KB per AND in the worker (measured: 100k ANDs -> ~330 MB peak with the ~100 MB interpreter + Liberty base). A flat 200-500k-AND tile therefore cannot fit a worker under 300 MB.
A Macro-Tile is hence a *chain of small members* (<= ~30k ANDs each): workers synthesise and prove members only; the master composes the member ILM shells (series composition, `compose_shells`)
into the macro-tile's ILM and signs a macro certificate (member certificates + intra-tile boundary miter). Identical macro-tiles (canonical hash of Liberty library, member keys in order, wiring CSR)
exist once. Wiring rule everywhere: input p of instance j <- output (p mod no_{j-1}) of instance j-1.

## Master memory
Integer buffers only: `array('I')` / `array('Q')` CSR (instance stream, member lists per macro type, macro-local uint32 port nets, per-placement boundary `GlobalNetId`s).
No per-instance Python dict/object. The flat instance stream is 5 bytes/instance; boundary map 8 bytes/boundary net.

## GlobalNetId
`uint64_t GlobalNetId = (uint64_t(tile_id) << 32) | local_id` (native/global_id.hpp). Used ONLY to name nets between placements (top-level stitching); inside tiles every net/literal remains `uint32_t`.
The top-level `TopDesign` still uses dense int32 nets (STA arrays), computed arithmetically from the GlobalNetId; `mk_seq_top` rejects > 2^31 dense nets instead of wrapping.
Tests: `native/selftest.cpp::test_global_id_and_macro` and `tests/unit/test_v14_macro_tiles.py` (6e9-net id space, 32-bit limits, no overflow).

## Honest limits
* The 1B design is a *hierarchical description* (blocks x repeats of small members) stitched with the chain rule above; totals are measured-member x multiplicity, the 3,000+ tiles are not individually synthesised.
* Composition vs a member-level flat chain is *consistent but not bit-identical*: the flat top passes one worst-case edge-merged arrival/slew per boundary; the composed shell is never more pessimistic (test asserts that and a 0.5 ns bound).
* Cut-point LEC is hierarchical (per-module certificates + boundary miter), not a flat proof of the full netlist.
* The irregular benchmark uses one generator family with a different RNG seed per tile (different random topology and different native structural id); uniqueness is asserted from the native ids.
