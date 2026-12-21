"""
ai_tuner.py -- lightweight, dependency-free (numpy only) PPA auto-tuner, DSO.ai-style but small: Bayesian optimisation + bandits.

What it tunes (one knob vector per synthesis pass of a tile, see native/tile_flow.hpp):
    target_delay   sizing + mapping target period (ns)              cut_w_delay   cut-priority weight on leaf arrival
    w_power        mapper exchange rate (um^2 per uW)               sz_w_power    sizer power weight
    lr_W / lr_eta  Lagrangian-relaxation penalty weight / step size delay_slack  mapper required-time relaxation
    max_cuts / pareto_k  (discrete, handled as ordinal knobs)
What it minimises: PDP = P*T, EDP = P*T^2 or PDAP = P*T*A (T = achieved period, P = dynamic + leakage), times a smooth penalty when the timing
target is missed.  The model is learned ACROSS tiles/passes: every observation carries a context vector (log size, flop ratio, mean toggle rate,
depth), so a new tile starts from what similar tiles taught the model.

Algorithm
    * warm start by a preset bandit (Gaussian Thompson sampling over a few named presets per tile class)
    * then a Gaussian process (Matern-5/2, length-scale picked by marginal likelihood on a small grid) over [knobs | context] in the unit cube
    * acquisition: expected improvement; every `ts_every`-th trial a Thompson-sampling draw instead (exploration)
    * pure numpy, no scipy / torch / GPU; the GP is O(n^3) with n <= a few hundred observations.
The tuner never touches correctness: all knobs only change optimisation effort / trade-offs; the tile LEC still decides equivalence.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

# name -> (low, high, "lin"|"log", "float"|"int")
DEFAULT_SPACE: Dict[str, Tuple[float, float, str, str]] = {
    "target_delay": (1.0, 20.0, "log", "float"),
    "cut_w_delay": (0.0, 4.0, "lin", "float"),
    "w_power": (0.0, 20.0, "lin", "float"),
    "sz_w_power": (0.0, 4.0, "lin", "float"),
    "lr_W": (10.0, 1000.0, "log", "float"),
    "lr_eta": (1.0, 20.0, "log", "float"),
    "delay_slack": (0.0, 0.3, "lin", "float"),
    "max_cuts": (4, 8, "lin", "int"),
    "pareto_k": (0, 3, "lin", "int"),
}
CONTEXT_DIMS = 4
PRESETS: Dict[str, Dict[str, float]] = {
    "balanced": {"w_power": 3.0, "sz_w_power": 1.0, "delay_slack": 0.05, "lr_W": 100.0, "lr_eta": 6.0, "cut_w_delay": 0.0, "max_cuts": 6, "pareto_k": 2},
    "low_power": {"w_power": 12.0, "sz_w_power": 3.0, "delay_slack": 0.15, "lr_W": 60.0, "lr_eta": 6.0, "cut_w_delay": 0.0, "max_cuts": 6, "pareto_k": 2},
    "fast": {"w_power": 0.5, "sz_w_power": 0.2, "delay_slack": 0.0, "lr_W": 400.0, "lr_eta": 10.0, "cut_w_delay": 1.0, "max_cuts": 8, "pareto_k": 3},
    "lean_area": {"w_power": 1.0, "sz_w_power": 0.5, "delay_slack": 0.25, "lr_W": 40.0, "lr_eta": 4.0, "cut_w_delay": 0.0, "max_cuts": 4, "pareto_k": 0},
}


def _erf(x: np.ndarray) -> np.ndarray:                    # Abramowitz-Stegun 7.1.26, |error| < 1.5e-7
    s = np.sign(x); x = np.abs(x); t = 1.0 / (1.0 + 0.3275911 * x)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-x * x)
    return s * y


def cost_of(res: dict, objective: str = "edp", target: Optional[float] = None, penalty: float = 4.0) -> float:
    """Scalar to minimise from a tile result (JSON of evo_tile_run).  Lower is better."""
    p_mw = (res["dyn_uw"] + res["leak_uw"]) * 1e-3
    t = max(res["min_period_ns"], 1e-3)
    if objective == "area_power":
        from evohdl.rl_ppa_agent import objective_value
        slack = target - res["min_period_ns"] if target is not None else res["wns_ns"]
        return objective_value({"area_um2": res["area_um2"], "power_mw": p_mw,
                                "switching_mw": res["dyn_uw"] * 1e-3, "period_ns": t,
                                "wns_ns": slack, "target_ns": target or t}, objective)
    obj = {"pdp": p_mw * t, "edp": p_mw * t * t, "pdap": p_mw * t * res["area_um2"] * 1e-3}[objective]
    if target is not None and res["min_period_ns"] > target:           # missed the timing target: smooth penalty
        obj *= 1.0 + penalty * (res["min_period_ns"] - target) / target
    return float(obj)


def tile_context(res: dict, alpha_mean: float = 0.2) -> List[float]:
    """Small tile descriptor in [0, 1]^4 (log size, flop ratio, toggle, logic depth proxy)."""
    ands = max(res.get("ands_opt", 1), 1)
    ffr = res.get("ffs", 0) / max(res.get("cells", 0) + res.get("ffs", 0), 1)
    return [min(1.0, math.log10(ands) / 7.0), min(1.0, ffr * 2.0), min(1.0, alpha_mean * 2.0), min(1.0, res.get("min_period_ns", 1.0) / 20.0)]


@dataclass
class Obs:
    x: np.ndarray           # unit-cube knob vector
    ctx: np.ndarray
    y: float                # log cost
    knobs: Dict[str, float]
    cost: float


class Tuner:
    def __init__(self, space: Optional[dict] = None, objective: str = "edp", seed: int = 0, n_init: int = 5, ts_every: int = 4, fixed: Optional[dict] = None):
        self.space = dict(space or DEFAULT_SPACE)
        if fixed:
            for k in fixed:
                self.space.pop(k, None)
        self.fixed = dict(fixed or {})
        self.names = list(self.space)
        self.objective, self.n_init, self.ts_every = objective, n_init, ts_every
        self.rng = np.random.default_rng(seed)
        self.obs: List[Obs] = []
        self.bandit: Dict[str, Dict[str, List[float]]] = {}       # tile class -> preset -> log costs

    # ------------------------------------------------------------------ encoding
    def _decode(self, u: np.ndarray) -> Dict[str, float]:
        out = dict(self.fixed)
        for i, k in enumerate(self.names):
            lo, hi, sc, ty = self.space[k]
            v = lo * (hi / lo) ** u[i] if sc == "log" and lo > 0 else lo + (hi - lo) * u[i]
            out[k] = int(round(v)) if ty == "int" else float(v)
        return out

    def _encode(self, knobs: Dict[str, float]) -> np.ndarray:
        u = np.zeros(len(self.names))
        for i, k in enumerate(self.names):
            lo, hi, sc, ty = self.space[k]
            v = min(max(float(knobs.get(k, lo)), lo), hi)
            u[i] = math.log(v / lo) / math.log(hi / lo) if sc == "log" and lo > 0 else (v - lo) / (hi - lo)
        return np.clip(u, 0.0, 1.0)

    # ------------------------------------------------------------------ GP
    @staticmethod
    def _k(a: np.ndarray, b: np.ndarray, ls: float) -> np.ndarray:
        d = np.sqrt(np.maximum(((a[:, None, :] - b[None, :, :]) ** 2).sum(-1), 0.0)) / ls
        r = math.sqrt(5.0) * d
        return (1.0 + r + r * r / 3.0) * np.exp(-r)

    def _fit(self):
        X = np.array([np.concatenate([o.x, o.ctx]) for o in self.obs]); y = np.array([o.y for o in self.obs])
        mu, sd = float(y.mean()), float(y.std() + 1e-9); ys = (y - mu) / sd
        best = None
        for ls in (0.15, 0.3, 0.6, 1.2):                       # marginal-likelihood grid over the length-scale
            K = self._k(X, X, ls) + 1e-4 * np.eye(len(X))
            try:
                L = np.linalg.cholesky(K)
            except np.linalg.LinAlgError:
                continue
            a = np.linalg.solve(L.T, np.linalg.solve(L, ys))
            nll = 0.5 * ys @ a + np.log(np.diag(L)).sum()
            if best is None or nll < best[0]:
                best = (nll, ls, L, a)
        _, ls, L, a = best
        return X, ys, ls, L, a, mu, sd

    def _predict(self, fit, Xs: np.ndarray):
        X, ys, ls, L, a, mu, sd = fit
        Ks = self._k(Xs, X, ls); m = Ks @ a
        v = np.linalg.solve(L, Ks.T); var = np.maximum(1.0 - (v * v).sum(0), 1e-12)
        return m, np.sqrt(var)

    # ------------------------------------------------------------------ bandit over presets (warm start per tile class)
    @staticmethod
    def _cls(ctx: Sequence[float]) -> str:
        return f"{int(ctx[0] * 4)}:{int(ctx[1] * 3)}"

    def _preset_pick(self, ctx) -> str:
        arms = self.bandit.setdefault(self._cls(ctx), {n: [] for n in PRESETS})
        draw = {}
        for n, h in arms.items():
            if not h:
                draw[n] = -1e9 + self.rng.random()              # untried arms first
            else:
                m, s = float(np.mean(h)), 1.0 / math.sqrt(len(h))
                draw[n] = -(m + s * self.rng.standard_normal() * (np.std(h) + 0.1))   # Thompson draw on -log cost
        return max(draw, key=draw.get)

    # ------------------------------------------------------------------ public API
    def suggest(self, ctx: Optional[Sequence[float]] = None) -> Dict[str, float]:
        ctx = np.asarray(ctx if ctx is not None else [0.5] * CONTEXT_DIMS, dtype=float)
        n = len(self.obs)
        self._last_preset = None
        if n < self.n_init:                                         # bandit-chosen presets, jittered
            pn = self._preset_pick(ctx); self._last_preset = (self._cls(ctx), pn)
            k = {**{kk: self.space[kk][0] for kk in self.names}, **PRESETS[pn]}
            k.setdefault("target_delay", float(np.sqrt(self.space["target_delay"][0] * self.space["target_delay"][1]))) if "target_delay" in self.space else None
            u = self._encode(k) + 0.08 * self.rng.standard_normal(len(self.names))
            return self._decode(np.clip(u, 0.0, 1.0))
        fit = self._fit()
        cand = self.rng.random((2048, len(self.names)))
        top = sorted(self.obs, key=lambda o: o.y)[:3]
        loc = np.vstack([np.clip(o.x + 0.06 * self.rng.standard_normal((256, len(self.names))), 0, 1) for o in top])
        cand = np.vstack([cand, loc])
        Xs = np.hstack([cand, np.tile(ctx, (len(cand), 1))])
        m, s = self._predict(fit, Xs)
        if self.ts_every and n % self.ts_every == 0:               # Thompson sampling: argmin of a posterior draw (diagonal approximation)
            pick = int(np.argmin(m + s * self.rng.standard_normal(len(m))))
        else:
            ybest = float(min((o.y - fit[5]) / fit[6] for o in self.obs))
            z = (ybest - m) / s
            ei = (ybest - m) * 0.5 * (1.0 + _erf(z / math.sqrt(2.0))) + s * np.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)
            pick = int(np.argmax(ei))
        return self._decode(cand[pick])

    def observe(self, knobs: Dict[str, float], ctx: Optional[Sequence[float]], cost: float) -> float:
        ctx = np.asarray(ctx if ctx is not None else [0.5] * CONTEXT_DIMS, dtype=float)
        y = math.log(max(cost, 1e-30))
        self.obs.append(Obs(self._encode(knobs), ctx, y, dict(knobs), cost))
        if getattr(self, "_last_preset", None):
            c, pn = self._last_preset
            self.bandit.setdefault(c, {n: [] for n in PRESETS})[pn].append(y)
            self._last_preset = None
        return y

    def best(self) -> Tuple[Dict[str, float], float]:
        o = min(self.obs, key=lambda o: o.cost)
        return dict(o.knobs), o.cost

    def to_json(self) -> str:
        return json.dumps({"objective": self.objective, "obs": [{"knobs": o.knobs, "ctx": o.ctx.tolist(), "cost": o.cost} for o in self.obs], "bandit": self.bandit})

    def load_json(self, s: str) -> None:
        d = json.loads(s)
        self.obs = []
        for o in d["obs"]:
            self.obs.append(Obs(self._encode(o["knobs"]), np.asarray(o["ctx"]), math.log(max(o["cost"], 1e-30)), o["knobs"], o["cost"]))
        self.bandit = d.get("bandit", {})


# ---------------------------------------------------------------------------------------------------------------- glue to the native flow
NATIVE_KEYS = {"target_delay": ("size_target", "map_target", "period"), "cut_w_delay": ("cut_w_delay",), "w_power": ("w_power",), "sz_w_power": ("sz_w_power",),
               "lr_W": ("lr_W",), "lr_eta": ("lr_eta",), "delay_slack": ("delay_slack",), "max_cuts": ("max_cuts",), "pareto_k": ("pareto_k",)}


def knobs_to_params(knobs: Dict[str, float], base: Optional[dict] = None) -> dict:
    p = dict(base or {})
    for k, v in knobs.items():
        for nk in NATIVE_KEYS.get(k, (k,)):
            p[nk] = v
    return p


def tune_tile(hl, nat, base_params: dict, trials: int = 12, objective: str = "edp", tuner: Optional[Tuner] = None, store_path: str = "/tmp/evohdl_tune.evt",
              seed: int = 0, target: Optional[float] = None, verbose: bool = False) -> Tuple[dict, List[dict], Tuner]:
    """Tune the knobs for one tile (LEC off inside the loop for speed; the final flow re-proves equivalence).  Returns (best native params, history, tuner)."""
    from evohdl.eda import native_hier as nh
    tuner = tuner or Tuner(objective=objective, seed=seed)
    hist: List[dict] = []
    ctx = None
    for i in range(trials):
        kn = tuner.suggest(ctx)
        params = knobs_to_params(kn, {**base_params, "lec": 0, "global_size": 0})
        res = nh.run_tile(hl, nat, params, store_path)
        if res.get("rc"):
            tuner.observe(kn, ctx, 1e9); continue
        ctx = ctx or tile_context(res)
        c = cost_of(res, objective, target or kn.get("target_delay"))
        tuner.observe(kn, ctx, c)
        hist.append({"trial": i, "knobs": kn, "cost": c, "min_period_ns": res["min_period_ns"], "power_mw": (res["dyn_uw"] + res["leak_uw"]) * 1e-3, "area_um2": res["area_um2"]})
        if verbose:
            print(f"  tune {i + 1:>2}/{trials}: cost {c:.4g}  T={res['min_period_ns']:.3f}ns  P={hist[-1]['power_mw']:.4f}mW  A={res['area_um2']:.0f}", flush=True)
    kn, _ = tuner.best()
    return knobs_to_params(kn, base_params), hist, tuner
