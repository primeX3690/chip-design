"""evohdl.pd -- native physical design: placement, routing, parasitic extraction, checks, DEF/SVG output.

Written from scratch (numpy only). Geometry unit is one placement *site*; technology numbers are explicit parameters
(see tech.py) and are generic defaults unless a real tech file is supplied. See docs/PD_KERNEL.md for scope."""
