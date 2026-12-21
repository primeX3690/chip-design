"""
rl_ppa_agent.py -- zero-GPU reinforcement-learning PPA agent around the C++ synthesis / sizing / ILM timing loop (DSO.ai / Cerebrus style, small).

Environment (PPAEnv)   one episode = up to `horizon` synthesis passes of ONE tile (map -> LR sizing -> STA -> power; LEC is skipped inside the loop and
                       re-run by the final flow).  Pass 0 of every episode is the default single-pass run; its metrics define the baseline.
State                  discretised vector of
                         slack      WNS / target period                 (4 buckets: missed >5% / missed / met / met with >5% margin)
                         area       um^2 relative to the baseline pass  (3 buckets)
                         power      dynamic + leakage mW relative to baseline (3 buckets)
                         cut_dens   mapped cells per AND of the optimised AIG (3 buckets) -- a proxy: there is no placement here, so no real routing congestion
Actions                +/- one step on each of five knobs (or no-op):
                         margin       target delay = baseline period * (1 + margin)     (timing target / budget the sizer works against)
                         cut_w_delay  cut-priority weight of delay vs area in the cut ranking
                         w_power      mapper area<->power exchange rate (um^2 per uW)   (area / delay / power cut-priority trade)
                         lr_eta       LR sub-gradient step size                        lr_W  penalty weight
                         rat          boundary RAT budget: extra required-time margin (ns) held back on every endpoint (clock uncertainty)
Reward                 improvement of the log of the objective, r = -(log J_t - log J_{t-1}) * 10. The area_power objective prioritizes
                       timing closure and then ranks by squared cell area times switching power. Learning: tabular epsilon-greedy Q-learning (TD(0)), warm-started by a
                       cross-entropy-method policy search over the knob vector (the "policy search" half).  Q-table and best knobs persist as JSON, so what is learned on
                       one tile transfers to the next one (the state is relative, not absolute).
The agent returns the best knobs it has ever measured -- pass 0 (the default run) is always a candidate, so the result is never worse than the default.
Pure numpy / stdlib.  No claims beyond what the C++ flow measures: LEC is re-run on the final configuration by the caller.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

KNOBS: Dict[str, Tuple[float, float, float]] = {      # name -> (low, high, step)
    "margin": (-0.10, 0.60, 0.08),
    "cut_w_delay": (0.0, 3.0, 0.5),
    "w_power": (0.0, 30.0, 4.0),
    "lr_eta": (2.0, 16.0, 2.5),
    "rat": (0.0, 0.25, 0.04),
}
DEFAULTS = {"margin": 0.0, "cut_w_delay": 0.0, "w_power": 12.0, "lr_eta": 6.0, "rat": 0.0}
ACTIONS = [None] + [(k, s) for k in KNOBS for s in (+1, -1)]
OBJECTIVES = ("pdp", "edp", "edap", "area_power")


def objective_value(m: dict, objective: str = "edap") -> float:
    p_mw = max(m["power_mw"], 1e-12); t = max(m["period_ns"], 1e-9); a = max(m["area_um2"], 1e-9)
    if objective == "area_power":
        # Double the weight of a relative area change and use switching power when available.
        switching = max(m.get("switching_mw", p_mw), 1e-12)
        cost = (a / 1000) ** 2 * (switching + 0.1 * p_mw)
        slack = m["wns_ns"]
        if slack < 0:
            return 1.0 + (-slack / max(m.get("target_ns", t), 1e-9))
        return cost / (1.0 + cost)
    return {"pdp": p_mw * t, "edp": p_mw * t * t, "edap": p_mw * t * t * a * 1e-3}[objective]


@dataclass
class PPAEnv:
    hl: object
    nat: object
    base_params: dict
    store_path: str = "/tmp/evohdl_rl.evt"
    objective: str = "edap"
    horizon: int = 8
    penalty: float = 4.0
    INVALID_J_FACTOR = 1e3
    base: dict = field(default_factory=dict)
    knobs: Dict[str, float] = field(default_factory=lambda: dict(DEFAULTS))
    passes: int = 0
    seconds: float = 0.0

    # -- one synthesis pass with the given knob vector
    def evaluate(self, knobs: Dict[str, float]) -> dict:
        from evohdl.eda import native_hier as nh
        T0 = self.base.get("period_ns", self.base_params.get("period", 10.0))
        p = dict(self.base_params)
        tgt = T0 * (1.0 + knobs["margin"])
        if self.objective == "area_power":
            # Keep the design clock fixed. The margin adjusts only the search budget.
            tgt = self.base_params.get("period", 10.0)
        p.update({"size_target": tgt, "map_target": tgt, "period": tgt, "cut_w_delay": knobs["cut_w_delay"], "w_power": knobs["w_power"], "lr_eta": knobs["lr_eta"],
                  "unc": knobs["rat"], "lec": 1, "global_size": 0})
        if self.objective == "area_power":
            p.update(size_target=tgt * (1.0 + knobs["margin"]), map_target=tgt * (1.0 + knobs["margin"]))
        t = time.time()
        r = nh.run_tile(self.hl, self.nat, p, self.store_path)
        self.seconds += time.time() - t; self.passes += 1
        if r.get("rc"):
            raise RuntimeError("tile synthesis failed in the RL loop")
        m = {"period_ns": r["min_period_ns"] + knobs["rat"], "wns_ns": r["wns_ns"], "target_ns": tgt, "area_um2": r["area_um2"], "power_mw": (r["dyn_uw"] + r["leak_uw"]) * 1e-3,
             "switching_mw": r["dyn_uw"] * 1e-3,
             "cells": r["cells"], "ands_opt": r["ands_opt"], "ilm_cells": r["ilm_cells"]}
        m["met"] = r["wns_ns"] >= 0 if self.objective == "area_power" else r["min_period_ns"] <= tgt + 1e-9
        j = objective_value(m, self.objective)
        if not m["met"] and self.objective != "area_power":
            j *= 1.0 + self.penalty * (r["min_period_ns"] - tgt) / tgt
        m["verified"] = r.get("lec") == 1                      # 1 = proven equivalent; 0 = different; 2 = unknown
        if not m["verified"]:
            from verification.cec_checker import FAIL, UNKNOWN, Verdict, log_invalid
            v = Verdict(FAIL if r.get("lec") == 0 else UNKNOWN, "native-tile-lec", f"tile LEC code {r.get('lec')}")
            log_invalid(v, "rl_tile", json.dumps(knobs, sort_keys=True), context="rl")
            reference = self.base.get("J") or j
            if self.objective == "area_power":
                reference = max(1.0, reference)
            j = reference * self.INVALID_J_FACTOR
        m["J"] = j
        return m

    def reset(self) -> Tuple[int, ...]:
        if not self.base:
            self.base = {"period_ns": self.base_params.get("period", 10.0)}
            m0 = self.evaluate(dict(DEFAULTS))
            if not m0.get("verified", True):
                self.base = {}
                raise RuntimeError("the default synthesis pass is not proven equivalent; refusing to train on it")
            self.base = {"period_ns": m0["period_ns"], "area_um2": m0["area_um2"], "power_mw": m0["power_mw"], "J": m0["J"], "cut_dens": m0["cells"] / max(m0["ands_opt"], 1), "m0": m0}
        self.knobs = dict(DEFAULTS); self.t = 0; self.last = self.base["m0"]
        return self.state(self.last)

    def state(self, m: dict) -> Tuple[int, ...]:
        slack = m["wns_ns"] if self.objective == "area_power" else m["target_ns"] - m["period_ns"]
        s = slack / max(m["target_ns"], 1e-9)
        sb = 0 if s < -0.05 else 1 if s < 0 else 2 if s < 0.05 else 3
        ab = 0 if m["area_um2"] < 0.95 * self.base["area_um2"] else 1 if m["area_um2"] < 1.05 * self.base["area_um2"] else 2
        pb = 0 if m["power_mw"] < 0.95 * self.base["power_mw"] else 1 if m["power_mw"] < 1.05 * self.base["power_mw"] else 2
        cd = m["cells"] / max(m["ands_opt"], 1) / max(self.base["cut_dens"], 1e-9)
        cb = 0 if cd < 0.97 else 1 if cd < 1.03 else 2
        return (sb, ab, pb, cb)

    def step(self, a: int):
        act = ACTIONS[a]
        if act is not None:
            k, sgn = act; lo, hi, st = KNOBS[k]; self.knobs[k] = float(min(hi, max(lo, self.knobs[k] + sgn * st)))
        m = self.evaluate(self.knobs)
        reward = -(math.log(m["J"]) - math.log(self.last["J"])) * 10.0
        self.last = m; self.t += 1
        return self.state(m), reward, self.t >= self.horizon, m


class RLAgent:
    def __init__(self, seed: int = 0, alpha: float = 0.35, gamma: float = 0.9, eps0: float = 0.5, eps_min: float = 0.08):
        self.rng = np.random.default_rng(seed)
        self.Q: Dict[Tuple[int, ...], np.ndarray] = {}
        self.alpha, self.gamma, self.eps0, self.eps_min = alpha, gamma, eps0, eps_min
        self.best: Optional[dict] = None; self.history: List[dict] = []

    def _q(self, s):
        return self.Q.setdefault(s, np.zeros(len(ACTIONS)))

    def act(self, s, eps) -> int:
        q = self._q(s)
        if self.rng.random() < eps:
            return int(self.rng.integers(len(ACTIONS)))
        best = np.flatnonzero(q == q.max())
        return int(self.rng.choice(best))

    def _record(self, m: dict, knobs: dict, tag: str):
        if not m.get("verified", True):
            return                                   # an unverified result can never become "best"
        if self.best is None or m["J"] < self.best["J"]:
            self.best = {"J": m["J"], "knobs": dict(knobs), "metrics": {k: v for k, v in m.items() if k != "m0"}, "tag": tag}

    # --- policy search: cross-entropy method over the knob vector (warm start)
    def cem_warm_start(self, env: PPAEnv, iters: int = 2, pop: int = 6, elite: int = 2) -> Dict[str, float]:
        names = list(KNOBS); lo = np.array([KNOBS[k][0] for k in names]); hi = np.array([KNOBS[k][1] for k in names])
        mu = np.array([DEFAULTS[k] for k in names]); sd = (hi - lo) * 0.25
        for _ in range(iters):
            xs = np.clip(mu + sd * self.rng.standard_normal((pop, len(names))), lo, hi)
            sc = []
            for x in xs:
                kn = dict(zip(names, x.tolist())); m = env.evaluate(kn); sc.append(m["J"]); self._record(m, kn, "cem")
            idx = np.argsort(sc)[:elite]; mu = xs[idx].mean(0); sd = np.maximum(xs[idx].std(0), (hi - lo) * 0.05)
        return dict(zip(names, np.clip(mu, lo, hi).tolist()))

    def train(self, env: PPAEnv, episodes: int = 4, horizon: Optional[int] = None, warm_start: bool = True, verbose: bool = False) -> dict:
        if horizon:
            env.horizon = horizon
        s = env.reset()
        self._record(env.base["m0"], DEFAULTS, "default")
        t0 = env.base["J"]
        if warm_start:
            self.cem_warm_start(env)
        for ep in range(episodes):
            s = env.reset()
            if warm_start and self.best and self.best["tag"] == "cem" and ep % 2 == 1:      # every other episode starts from the CEM policy mean
                env.knobs = dict(self.best["knobs"]); env.last = env.evaluate(env.knobs); s = env.state(env.last)
            eps = max(self.eps_min, self.eps0 * (1.0 - ep / max(episodes, 1)))
            total = 0.0
            for _ in range(env.horizon):
                a = self.act(s, eps)
                s2, r, done, m = env.step(a)
                q = self._q(s)
                q[a] += self.alpha * (r + (0.0 if done else self.gamma * self._q(s2).max()) - q[a])
                self._record(m, env.knobs, f"rl-ep{ep}")
                s = s2; total += r
                if done:
                    break
            self.history.append({"episode": ep, "return": total, "best_J": self.best["J"], "passes": env.passes})
            if verbose:
                print(f"  RL episode {ep + 1}/{episodes}: return {total:+.2f}  best J {self.best['J']:.4g} ({100 * (1 - self.best['J'] / t0):+.1f}% vs default)  passes {env.passes}", flush=True)
        return self.result(env)

    def result(self, env: PPAEnv) -> dict:
        d = env.base
        return {"default": {"J": d["J"], "period_ns": d["period_ns"], "area_um2": d["area_um2"], "power_mw": d["power_mw"]}, "best": self.best, "improvement_pct": 100.0 * (1.0 - self.best["J"] / d["J"]),
                "passes": env.passes, "seconds": env.seconds, "episodes": len(self.history), "states_visited": len(self.Q)}

    def params_for(self, base_params: dict, baseline_period: float, knobs: Optional[dict] = None) -> dict:
        """Native-flow parameters for a (best) knob vector -- apply it to the full-size tiles."""
        k = knobs or self.best["knobs"]; tgt = baseline_period * (1.0 + k["margin"]); p = dict(base_params)
        p.update({"size_target": tgt, "map_target": tgt, "period": tgt, "cut_w_delay": k["cut_w_delay"], "w_power": k["w_power"], "lr_eta": k["lr_eta"], "unc": k["rat"]})
        return p

    def to_json(self) -> str:
        return json.dumps({"Q": {",".join(map(str, s)): q.tolist() for s, q in self.Q.items()}, "best": self.best, "history": self.history})

    def load_json(self, text: str) -> None:
        d = json.loads(text); self.Q = {tuple(int(x) for x in k.split(",")): np.array(v) for k, v in d["Q"].items()}; self.best = d.get("best"); self.history = d.get("history", [])
