"""The workflow tools of `smeltery mcp`, driven through the server, on the real engine and the real local job backend.

A tool call here submits a job, the job runs `smeltery run` in its own process, and the answer is read back over the
same protocol: what an agent does, end to end.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp.server.mcpserver", reason="the MCP surface needs the `mcp` extra")
pytest.importorskip("attestation_schema", reason="campaign jobs need attestation-schema (the `attestation` extra)")

from test_workflows import h2_set  # noqa: E402

from smeltery import jobs  # noqa: E402
from smeltery.mcp.server import ToolContext, build_server  # noqa: E402
from smeltery.settings import resolve  # noqa: E402

pytestmark = pytest.mark.needs_ferric


class Agent:
    """A client of the server: calls tools by name and reads structured content."""

    def __init__(self, root: Path, env: dict | None = None) -> None:
        self.backend = jobs.LocalJobBackend(root / "ws")
        self.server = build_server(ToolContext(resolve(env or {}), root=str(root / "ws"), backend=self.backend))

    def call(self, name: str, **arguments) -> dict:
        return asyncio.run(self.server.call_tool(name, arguments)).structured_content

    def wait(self, handle: str, timeout: float = 240) -> dict:
        deadline = time.monotonic() + timeout
        while not (status := self.call("run_status", handle=handle))["finished"]:
            assert time.monotonic() < deadline, status
            time.sleep(0.3)
        return status


@pytest.fixture
def agent(tmp_path):
    a = Agent(tmp_path)
    try:
        yield a
    finally:
        a.backend.queue.stop_live("test teardown")


@pytest.fixture
def h2(tmp_path) -> str:
    p = tmp_path / "h2.toml"
    p.write_text(h2_set())
    return str(p)


def test_an_agent_benchmarks_a_method_and_reads_the_answer(agent, h2):
    out = agent.call("benchmark_method", levels=["hf/sto-3g", "hf/6-31g"], reference_set=h2)
    assert out["submitted"] and out["workflow"] == "benchmark" and out["calculations"] == 10
    assert out["levels"] == ["HF/sto-3g", "HF/6-31g"]
    status = agent.wait(out["handle"])
    assert status["state"] == "complete", status["message"]
    assert [t["stage"] for t in status["tiers"]] == ["energy-hf.sto-3g", "energy-hf.6-31g"]
    got = agent.call("run_result", handle=out["handle"])
    assert "is off by" in got["answer"] and got["calculations"] == 10 and got["failed"] == 0
    mae = {n["labels"]["level"]: n["value"] for n in got["numbers"] if n["name"] == "benchmark.mae"}
    assert set(mae) == {"HF/sto-3g", "HF/6-31g"} and all(v > 0 for v in mae.values())
    record = json.loads(Path(got["record"]).read_text())
    assert got["details"] == record["results"]["benchmark"]

    # asked again, the workspace's store answers and nothing is computed
    again = agent.call("benchmark_method", levels=["hf/sto-3g"], reference_set=h2)
    agent.wait(again["handle"])
    assert agent.call("run_result", handle=again["handle"])["reused"] == 5


def test_a_dry_run_counts_the_calculations_and_submits_nothing(agent, tmp_path):
    out = agent.call("benchmark_method", levels=["pbe/def2-tzvp", "pbe-d3bj/def2-tzvp"], dry_run=True)
    assert out["handle"] is None and out["calculations"] == 18  # the shipped set; the two levels share their SCFs
    assert "aconf" in out["does"]
    assert not (tmp_path / "ws" / ".smeltery" / "screens").exists()


@pytest.mark.parametrize(
    ("arguments", "why"),
    [
        ({"levels": ["nonsense/sto-3g"]}, "nonsense"),
        ({"levels": []}, "levels"),
        ({"levels": ["hf/sto-3g"], "reference_set": "/no/such/file"}, "alkane-conformers"),
    ],
)
def test_a_benchmark_that_cannot_run_is_refused_before_a_job(agent, arguments, why):
    with pytest.raises(Exception, match=why):
        agent.call("benchmark_method", **arguments)


def test_a_cpu_ceiling_refuses_what_cannot_be_priced_until_confirmed(tmp_path, h2):
    a = Agent(tmp_path, {"SMELTERY_MAX_CPU_HOURS": "5"})
    try:
        with pytest.raises(Exception, match="no cost model.*confirm=True"):
            a.call("benchmark_method", levels=["hf/sto-3g"], reference_set=h2)
        out = a.call("benchmark_method", levels=["hf/sto-3g"], reference_set=h2, confirm=True)
        assert out["submitted"] and "overridden" in out["note"]
        assert a.wait(out["handle"])["state"] == "complete"
    finally:
        a.backend.queue.stop_live("test teardown")


def test_a_result_is_refused_until_there_is_one(agent, tmp_path):
    slow = agent.call("benchmark_method", levels=["pbe/def2-tzvp"])
    with pytest.raises(Exception, match="has no result: it is (submitted|running)"):
        agent.call("run_result", handle=slow["handle"])
    deadline = time.monotonic() + 120
    while True:  # a live run says how many of its calculations are done
        tiers = {t["stage"]: t for t in agent.call("run_status", handle=slow["handle"])["tiers"]}
        if tiers.get("benchmark", {}).get("done"):
            assert tiers["benchmark"]["total"] == 18 and tiers["benchmark"]["done"] < 18
            break
        assert time.monotonic() < deadline, tiers
        time.sleep(0.2)
    agent.backend.cancel(jobs.handle_in(slow["handle"]))
    with pytest.raises(Exception, match="cancelled"):
        agent.call("run_result", handle=slow["handle"])


def test_an_agent_refines_a_molecule_and_a_geometry_it_writes_itself(agent):
    out = agent.call("refine_geometry", levels=["mmff94", "hf/sto-3g"], molecules={"water": "O"}, conformers=2)
    assert out["workflow"] == "refine" and out["calculations"] is None  # how many depends on what each level keeps
    # its own geometry, as text, with no file anywhere
    text = "3\nmine\nO 0 0 0\nH 0 0 1.0\nH 0.95 0 -0.2\n"
    mine = agent.call("refine_geometry", levels=["hf/sto-3g"], start=text, charge=0)
    assert agent.wait(out["handle"])["state"] == agent.wait(mine["handle"])["state"] == "complete"
    a = agent.call("run_result", handle=out["handle"])
    b = agent.call("run_result", handle=mine["handle"])
    lowest = [r["details"]["molecules"][m]["conformers"][0]["energy_hartree"] for r, m in ((a, "water"), (b, "start"))]
    assert lowest[0] == pytest.approx(lowest[1], abs=2e-6)
    [xyz] = b["files"]
    assert Path(xyz).name == "start.xyz" and "HF/sto-3g" in Path(xyz).read_text()


@pytest.mark.parametrize(
    ("arguments", "why"),
    [
        ({"levels": ["mmff94"]}, "give one"),
        ({"levels": ["mmff94"], "molecules": {"x": "nope"}}, "unparseable"),
        ({"levels": ["hf/sto-3g"], "start": "/no/such.xyz"}, "not a file"),
        ({"levels": ["hf/sto-3g"], "start": "2\n\nH 0 0 0\n"}, "not an XYZ"),
    ],
)
def test_a_refinement_that_cannot_run_is_refused_before_a_job(agent, arguments, why):
    with pytest.raises(Exception, match=why):
        agent.call("refine_geometry", **arguments)


def test_an_agent_finds_a_reaction_path_from_two_geometries_it_writes(agent):
    ends = {
        "reactant": "3\nHCN\nC 0 0 0\nN 0 0 1.15\nH 0 0 -1.07\n",
        "product": "3\nHNC\nC 0 0 0\nN 0 0 1.17\nH 0 0.1 2.16\n",
    }
    plan = agent.call("find_reaction_path", **ends, level="hf/sto-3g", dry_run=True)
    assert plan["submitted"] is False and "transition state" in plan["does"]
    out = agent.call("find_reaction_path", **ends, level="hf/sto-3g")
    assert agent.wait(out["handle"])["state"] == "complete"
    got = agent.call("run_result", handle=out["handle"])
    assert got["workflow"] == "reaction" and "The barrier is" in got["answer"]
    numbers = {n["name"]: n for n in got["numbers"]}
    assert numbers["reaction.forward"]["value"] > 30 and numbers["reaction.forward"]["unit"] == "kcal/mol"
    assert {Path(f).name for f in got["files"]} >= {"uncatalysed-transition-state.xyz", "uncatalysed-path.xyz"}
    assert all(Path(f).is_file() for f in got["files"])
    with pytest.raises(Exception, match="all three"):
        agent.call("find_reaction_path", **ends, level="hf/sto-3g", catalyst="3\n\nO 0 0 0\nH 0 0 1\nH 1 0 0\n")
    with pytest.raises(Exception, match="same atoms"):
        agent.call("find_reaction_path", reactant=ends["reactant"], product="1\n\nHe 0 0 0\n", level="hf/sto-3g")


def test_an_agent_asks_what_a_catalyst_does(agent):
    """The shipped example's geometries, by path, with Hartree-Fock in a minimal basis: submitted, followed and
    answered over the protocol."""
    from smeltery import workflows

    d = Path(workflows.__file__).parent / "examples" / "proton-relay"
    out = agent.call(
        "find_reaction_path",
        reactant=str(d / "reactant.xyz"),
        product=str(d / "product.xyz"),
        level="hf/sto-3g",
        catalyst=str(d / "water.xyz"),
        reactant_with_catalyst=str(d / "reactant-water.xyz"),
        product_with_catalyst=str(d / "product-water.xyz"),
        catalyst_name="water",
    )
    assert "with and without water" in out["does"]
    assert agent.wait(out["handle"])["state"] == "complete"
    got = agent.call("run_result", handle=out["handle"])
    assert got["answer"].startswith("Water lowers the barrier")
    c = got["details"]["catalyst"]["barriers"]["HF/sto-3g"]
    assert c["from_complex"] < c["uncatalysed"] - 20
    assert c["from_apart"] == pytest.approx(c["from_complex"] + c["binding"])
    names = {(n["name"], n["labels"]["path"]) for n in got["numbers"]}
    assert ("reaction.forward", "catalysed") in names and ("reaction.forward_from_apart", "catalysed") in names
