"""tech.py -- technology / floorplan parameters for the native physical design flow.

Defaults are GENERIC (not any foundry's numbers). Supply a JSON file with the same keys for a real process."""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional


@dataclass
class Tech:
    site_um: float = 0.46            # placement site width (um)
    row_um: float = 2.72             # row height (um)
    area_unit_um2: float = 3.0       # um^2 per library area unit (set 1.0 when the .lib area is already um^2)
    utilization: float = 0.60        # target core utilisation
    aspect: float = 1.0              # core height / width
    r_ohm_per_um: float = 0.125      # wire resistance (generic mid-layer)
    c_pf_per_um: float = 0.00018     # wire capacitance (generic)
    via_ohm: float = 4.5
    tracks_per_gcell: int = 6        # routing capacity per gcell edge per layer
    gcell_sites: int = 4             # global-routing cell edge, in sites (x) ; y uses the same count of rows
    via_cost: float = 3.0
    layers: int = 2

    @staticmethod
    def load(path: Optional[str]) -> "Tech":
        t = Tech()
        if path:
            for k, v in json.loads(Path(path).read_text()).items():
                if not hasattr(t, k):
                    raise ValueError(f"unknown tech key {k}")
                setattr(t, k, v)
        return t

    def dump(self) -> dict:
        return asdict(self)
