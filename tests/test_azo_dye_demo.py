"""examples/azo_dye_demo.py replays the azo calibration; the excited tier docs quote its numbers, so pin them."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _demo():
    spec = importlib.util.spec_from_file_location("azo_dye_demo", REPO / "examples" / "azo_dye_demo.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_the_demo_reproduces_the_numbers_the_tier_docs_quote(tmp_path, capsys):
    out = tmp_path / "demo.json"
    assert _demo().main(["--json", str(out)]) == 0
    res = json.loads(out.read_text())
    best = next(r for r in res["calibration"] if r["geometry"] == "PBE-optimised" and r["band"].startswith("first"))
    assert (best["dyes"], round(best["mae_nm"], 1), round(best["bias_nm"], 1)) == (13, 31.0, 6.7)
    assert best["spearman"] == pytest.approx(0.60, abs=0.005)
    assert res["floor_nm"] == pytest.approx(31.0)
    no_floor, floored = res["rankings"]
    assert (no_floor["resolved"], no_floor["resolved_right"]) == (78, 55)
    assert (floored["resolved"], floored["resolved_right"]) == (46, 38)
    assert (floored["unresolved"], floored["unresolved_right"]) == (32, 17)
    assert floored["unranked_at_boundary"] and floored["survivors"] is None
    assert "refused" in capsys.readouterr().out  # the uncalibrated tier cannot cut
