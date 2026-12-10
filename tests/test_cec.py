"""Equivalence gate: identical logic passes, broken zero_flag fails, and neither loop can save an unverified result."""
import json
import shutil
from pathlib import Path

import pytest

from verification.blif import read_blif, write_blif
from verification.cec_checker import log_invalid, verify_equivalence

ROOT = Path(__file__).resolve().parent.parent
GOLD = (ROOT / "designs" / "seed" / "alu_basic.v").read_text()
LINE = "zero_flag = (result == 8'b0) ? 1'b1 : 1'b0;"


def broken(repl):
    assert LINE in GOLD
    return GOLD.replace(LINE, repl)


def test_identical_logic_passes():
    assert verify_equivalence(GOLD, GOLD, "alu_basic").status == "PASS"


def test_equivalent_rewrite_passes():
    v = verify_equivalence(GOLD, broken("zero_flag = ~(|result);"), "alu_basic", engines=("native",))
    assert v.status == "PASS", v.detail


@pytest.mark.parametrize("repl", ["zero_flag = 1'b0;", "zero_flag = (result == 8'b0) ? 1'b0 : 1'b1;"])
def test_stuck_at_zero_and_inverted_zero_flag_fail(repl):
    v = verify_equivalence(GOLD, broken(repl), "alu_basic")
    assert v.status == "FAIL" and v.counterexample, v.detail


def test_archived_reward_hacked_design_is_refuted():
    bad = ROOT / "archive" / "invalidated" / "alu_basic_best.v"
    assert verify_equivalence(GOLD, bad.read_text(), "alu_basic").status == "FAIL"


def test_garbage_is_never_a_pass():
    assert verify_equivalence(GOLD, "module alu_basic(; endmodule", "alu_basic").status == "UNKNOWN"


def test_blif_pass_fail_and_round_trip():
    a = ".model t\n.inputs a b\n.outputs y\n.names a b y\n11 1\n.end\n"
    b = ".model t\n.inputs a b\n.outputs y\n.names a b y\n0- 0\n-0 0\n.end\n"
    c = ".model t\n.inputs a b\n.outputs y\n.names a b y\n1- 1\n.end\n"
    assert verify_equivalence(a, b, "t", fmt="blif").status == "PASS"
    assert verify_equivalence(a, c, "t", fmt="blif").status == "FAIL"
    assert verify_equivalence(a, write_blif(read_blif(a), "t"), "t", fmt="blif").status == "PASS"


def test_invalid_log_is_written(tmp_path):
    v = verify_equivalence(GOLD, broken("zero_flag = 1'b0;"), "alu_basic")
    log_invalid(v, "alu_basic", "x", path=tmp_path / "l.log")
    assert json.loads((tmp_path / "l.log").read_text())["status"] == "FAIL"


def test_evolution_loop_penalises_and_never_saves_a_broken_candidate(monkeypatch, tmp_path):
    import verification.cec_checker as cc
    from evohdl.self_improve_loop.evolution_orchestrator import EvolutionOrchestrator as O
    monkeypatch.setattr(cc, "INVALID_LOG", tmp_path / "invalid.log")
    o = O.__new__(O)
    o.seed_source, o.module_name, o.yosys_bin, o.equiv_timeout = GOLD, "alu_basic", "yosys", 60

    class Report:
        fitness, functionally_correct = 9.0, True

        def as_dict(self):
            return {"fitness": self.fitness}

    class Ind:
        def __init__(self, genome):
            self.genome, self.fitness_report = genome, Report()

        fitness = property(lambda s: s.fitness_report.fitness)

    bad = Ind(broken("zero_flag = 1'b0;"))
    o._gate_candidate(bad.genome, bad.fitness_report)
    assert bad.fitness == O.INVALID_PENALTY and (tmp_path / "invalid.log").exists()
    bad.fitness_report.fitness = 99.0                      # even with a high score it must not be saved
    o.pool = type("P", (), {"population": [bad]})()
    genome, _, verdict = o._best_verified()
    assert genome == GOLD and verdict.passed


def test_rl_loop_rejects_unverified_tile(monkeypatch, tmp_path):
    import verification.cec_checker as cc
    from evohdl.eda import native_hier as nh
    from evohdl.rl_ppa_agent import DEFAULTS, PPAEnv, RLAgent
    monkeypatch.setattr(cc, "INVALID_LOG", tmp_path / "invalid.log")
    fake = {"rc": 0, "lec": 0, "min_period_ns": 1.0, "wns_ns": 0.0, "area_um2": 1.0, "dyn_uw": 1.0,
            "leak_uw": 0.0, "cells": 1, "ands_opt": 1, "ilm_cells": 1}
    monkeypatch.setattr(nh, "run_tile", lambda *a, **k: dict(fake))
    env = PPAEnv(None, None, {"period": 10.0}, store_path=str(tmp_path / "s"))
    env.base = {"period_ns": 10.0, "J": 5.0}
    m = env.evaluate(dict(DEFAULTS))
    assert not m["verified"] and m["J"] == 5.0 * env.INVALID_J_FACTOR
    agent = RLAgent()
    agent._record(m, dict(DEFAULTS), "x")
    assert agent.best is None and (tmp_path / "invalid.log").exists()


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_yosys_engine_proves_identical_logic():
    v = verify_equivalence(GOLD, GOLD, "alu_basic", engines=("yosys",))
    assert v.status == "PASS", v.detail


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_yosys_engine_never_proves_broken_logic():
    assert verify_equivalence(GOLD, broken("zero_flag = 1'b0;"), "alu_basic", engines=("yosys",)).status != "PASS"


@pytest.mark.skipif(not (shutil.which("yosys-abc") or shutil.which("abc")), reason="ABC not installed")
def test_abc_engine_accepts_equivalence_and_refutes_changed_logic():
    good = verify_equivalence(GOLD, GOLD, "alu_basic", engines=("abc",))
    bad = verify_equivalence(GOLD, broken("zero_flag = 1'b0;"), "alu_basic", engines=("abc",))
    assert good.status == "PASS", good.detail
    assert bad.status == "FAIL", bad.detail
