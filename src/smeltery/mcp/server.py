"""`smeltery mcp`: coarse tools over the campaign funnel and the workflows, for an agent.

The screening surface is INTENT-shaped, not config-shaped. A caller says which target, which ligands and which target
class; it never picks a basis set, a functional, a convergence threshold or a pose count. Those come from the
target-class table (`src/smeltery/data/target_classes.toml`), which states a source for every default.

    screen_candidates(target, ligand_set, ...)   plan + submit, returns a handle at once (dry_run=True: plan only)
    run_status(handle)                           where that screen is, with per-stage progress where it is knowable
    explain_drop(candidate, handle)              why one molecule is not in the survivors
    estimate_cost(target, ligand_set, ...)       CPU-hours, candidates and memory, submitting nothing

Three patterns people otherwise script by hand are workflows (`smeltery.workflows`), one tool each, followed by the
same run_status and read by run_result. Here the caller DOES name levels of theory, because which method is good
enough is the question being asked:

    benchmark_method(levels, reference_set, ...)   how far off each level is over a set of known values
    refine_geometry(levels, molecules, ...)        a molecule's low-energy shapes, through a ladder of levels
    find_reaction_path(reactant, product, level, ...)  a reaction's transition state, barrier and catalyst effect
    run_result(handle)                             a finished workflow's answer, numbers and files

There is deliberately no catch-all tool: a question none of these answers should come back as a refusal naming what
IS answerable, not land in a bucket that answers everything badly.

Errors. An expected refusal -- an unknown target class, a ligand set of one, a screen over the configured ceiling
-- is raised as `ToolError` carrying the refusal text, so the caller reads exactly what smeltery decided. Anything
else is a bug: it is logged here with its traceback and the caller gets one generic sentence, because an internal
exception is not something an agent can act on.

Transport is stdio (`smeltery mcp`), the form an MCP client spawns. The server is built by `build_server()`, which
tests drive in process through `list_tools()` / `call_tool()` without any transport at all.
"""

from __future__ import annotations

import argparse
import functools
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ..settings import SettingsError, resolve
from . import screening, targets, workflows
from .screening import Cost, Drop, Plan, Refusal, Screen, Status
from .workflows import Result, Submitted

log = logging.getLogger(__name__)

#: What the caller is told when a tool fails for a reason that is not an expected refusal. Deliberately free of
#: internals: the traceback goes to the server's log, not to the agent.
GENERIC = "smeltery could not complete that request; the server logged the error."

SERVER_NAME = "smeltery"


@dataclass
class ToolContext:
    """What every tool needs and no tool should take as an argument: the deployment settings and the workspace."""

    settings: object
    root: str | None = None
    #: A ready JobBackend, used instead of building one from the settings. Only tests pass it (they point the
    #: local backend's runner at a fake engine); a served session leaves it None.
    backend: object | None = None


def _guard(fn):
    """Expected refusals reach the caller verbatim; anything else is logged and answered generically."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Refusal as e:
            raise ToolError(str(e)) from e
        except ToolError:
            raise
        except Exception as e:  # noqa: BLE001 - the presentation envelope: a bug must not reach the caller as a
            # traceback, and must not be mistaken for a refusal it could act on. Logged in full here.
            log.exception("smeltery mcp: %s failed", fn.__name__)
            raise ToolError(GENERIC) from e

    return wrapper


def _class_list() -> str:
    return "; ".join(f"{c['name']} ({c['summary']})" for c in targets.catalogue())


def build_server(ctx: ToolContext | None = None) -> MCPServer:
    """The server, with its tools registered. `ctx` is for tests: it pins the settings and the workspace."""
    ctx = ctx if ctx is not None else ToolContext(resolve(os.environ))
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)
    classes = _class_list()

    @server.tool(
        name="screen_candidates",
        description=(
            "Rank candidate molecules against one reference molecule in a target's binding pocket, and return a "
            "handle immediately -- the calculations run in the background and this call never waits for them. "
            "`target` is a file: a .pdb or .pqr pocket, or a .toml target definition holding the pocket, the "
            "structure or the docking box. `ligand_set` maps each molecule's name to its SMILES string (the plain "
            "text form of a molecule, e.g. 'CCO' for ethanol); it needs at least two, one of which is the "
            "reference. `target_class` chooses the settings -- how the energies are computed, how many shapes "
            "(poses) of each molecule are tried, how strict the ranking is -- so that nobody has to pick a basis "
            f"set or a functional. The classes are: {classes}. Set dry_run=True to get the plan and its predicted "
            "cost without submitting anything. A screen over the configured ceiling is refused unless "
            "confirm=True. "
            + RELAX_HELP
            + " Submitting the same screen again reuses the stages an identical earlier screen in this "
            "workspace already finished, instead of computing them again; the answer says how many of its stages "
            "that is (reused_stages of reusable_stages). Returns the handle, the plan, and what the ceiling said."
        ),
    )
    @_guard
    def screen_candidates(
        target: str,
        ligand_set: dict[str, str],
        reference_ligand: str | None = None,
        target_class: str | None = None,
        keep: int | None = None,
        campaign: str | None = None,
        out_dir: str | None = None,
        relax_unmapped: bool | None = None,
        dry_run: bool = False,
        confirm: bool = False,
    ) -> Screen:
        return screening.screen(
            target,
            ligand_set,
            settings=ctx.settings,
            reference_ligand=reference_ligand,
            target_class=target_class,
            campaign=campaign,
            keep=keep,
            relax_unmapped=relax_unmapped,
            out_dir=out_dir,
            root=ctx.root,
            backend=ctx.backend,
            dry_run=dry_run,
            confirm=confirm,
        )

    @server.tool(
        name="run_status",
        description=(
            "Where a screen is: submitted, running, complete, failed or cancelled, when that last changed, and why "
            "if it stopped early. `handle` is what screen_candidates returned (the screen's directory). It also "
            "reports progress per stage where the run leaves enough on disk to tell: while the energies are being "
            "computed, how many of the planned calculations have finished; once the screen is complete, how many "
            "molecules went into each stage and how many came out. A stage that leaves no counter is reported as a "
            "state rather than as a made-up percentage. A stage taken from an identical earlier screen instead of "
            "being computed again is reported as reused, naming that screen's run. A cancelled or failed screen "
            "still lists the stages it finished; submitting it again reuses those and redoes the rest."
        ),
    )
    @_guard
    def run_status(handle: str) -> Status:
        return screening.status(handle, settings=ctx.settings, root=ctx.root, backend=ctx.backend)

    @server.tool(
        name="explain_drop",
        description=(
            "Why one molecule is not among the survivors of a finished screen, read from that run's own record -- "
            "no new calculation and no guessing. Says which stage decided (only the final ranking stage removes "
            "molecules; every earlier stage either passes everything or stops the whole run), the number it was "
            "ranked on (its interaction-energy difference from the reference molecule, in kcal/mol, where lower is "
            "better), the standard error of that number, the nearest molecule that was kept, and how far apart the "
            "two had to be before the stage would order them: the statistical threshold and the systematic-error "
            "floor. It also says whether that floor was actually measured for this kind of calculation, or "
            "merely stated in the configuration."
        ),
    )
    @_guard
    def explain_drop(candidate: str, handle: str) -> Drop:
        return screening.explain(candidate, handle, settings=ctx.settings, root=ctx.root, backend=ctx.backend)

    @server.tool(
        name="estimate_cost",
        description=(
            "What a screen would cost, without submitting it: how many candidate molecules, how many shapes "
            "(poses) of each, how many quantum-chemistry calculations that is, the predicted CPU-hours, and the "
            "memory the largest calculation needs against the budget. Takes the same arguments as "
            "screen_candidates. The CPU-hours figure is null whenever smeltery's cost model cannot honestly price "
            "these settings -- a basis set or element it has never measured -- and the accompanying basis says "
            "which; no number is invented in its place. Where a figure does exist it is a prediction from measured "
            "reference runs, and a lower bound for a molecule whose calculations converge more slowly than the "
            "reference did. " + RELAX_HELP
        ),
    )
    @_guard
    def estimate_cost(
        target: str,
        ligand_set: dict[str, str],
        reference_ligand: str | None = None,
        target_class: str | None = None,
        keep: int | None = None,
        relax_unmapped: bool | None = None,
    ) -> Estimate:
        _cfg, built = screening.plan(
            target,
            ligand_set,
            reference_ligand=reference_ligand,
            target_class=target_class,
            keep=keep,
            relax_unmapped=relax_unmapped,
        )
        ceiling = screening.check_ceiling(built.cost, ctx.settings)
        return Estimate(
            plan=built,
            cost=built.cost,
            ceiling_exceeded=ceiling.exceeded,
            ceiling_says=ceiling.over,
            max_cpu_hours=ceiling.max_cpu_hours,
            max_candidates=ceiling.max_candidates,
        )

    def submit(cfg: dict, given: dict[tuple[str, str], str], out_dir, dry_run: bool, confirm: bool) -> Submitted:
        return workflows.submit(
            cfg,
            settings=ctx.settings,
            given=given,
            out_dir=out_dir,
            root=ctx.root,
            dry_run=dry_run,
            confirm=confirm,
            backend=ctx.backend,
        )

    @server.tool(
        name="benchmark_method",
        description=(
            "Measure how accurate one or more calculation methods are, by running each over a set of molecules whose "
            "answers are already known, and return a handle immediately. " + LEVEL_HELP + " `reference_set` is a set "
            f"smeltery ships ({', '.join(sorted(workflows.REFERENCE_SETS))}) or a file in the format docs/workflows.md "
            "gives. Every molecule is calculated at the geometry in the set. Once run_status says complete, "
            "run_result gives each method's average, largest and signed errors, every entry's own error, and, for "
            "two or more methods, whether the set is able to tell which is better. " + SUBMIT_HELP
        ),
    )
    @_guard
    def benchmark_method(
        levels: list[str],
        reference_set: str = "alkane-conformers",
        campaign: str | None = None,
        out_dir: str | None = None,
        dry_run: bool = False,
        confirm: bool = False,
    ) -> Submitted:
        cfg = {"campaign": campaign or "benchmark", "benchmark": {"levels": levels}}
        given = {("benchmark", "set"): workflows.reference_set(reference_set)}
        return submit(cfg, given, out_dir, dry_run, confirm)

    @server.tool(
        name="refine_geometry",
        description=(
            "Find a molecule's low-energy shapes (conformers) by optimizing many starting geometries with a cheap "
            "method, then only the promising ones with each dearer method in turn, and return a handle immediately. "
            "Give either `molecules`, which maps a name to its SMILES string (the plain text form of a molecule, e.g. "
            "'CCO' for ethanol), or `start`: an XYZ file (one line per atom) of geometries of one molecule or "
            "complex, or the text of one, in Angstrom, with its `charge`. `levels` lists the "
            "methods from cheapest to dearest. "
            + LEVEL_HELP
            + " With `molecules` the first one can also be 'mmff94', a force field that is nearly free. `window` is "
            "how many kcal/mol above the lowest a shape may stand and still be passed on: one number, or one for "
            "each level but the last; `keep` caps how many are. Once run_status says complete, run_result gives the "
            "shapes that are left, ranked, each with its height at every level and its geometry, and says when the "
            "window came close to dropping one of them. " + SUBMIT_HELP
        ),
    )
    @_guard
    def refine_geometry(
        levels: list[str],
        molecules: dict[str, str] | None = None,
        start: str | None = None,
        charge: int | None = None,
        conformers: int | None = None,
        window: float | list[float] | None = None,
        keep: int | None = None,
        campaign: str | None = None,
        out_dir: str | None = None,
        dry_run: bool = False,
        confirm: bool = False,
    ) -> Submitted:
        asked = {"levels": levels, "charge": charge, "conformers": conformers, "window": window, "keep": keep}
        cfg: dict = {"campaign": campaign or "refine", "refine": {k: v for k, v in asked.items() if v is not None}}
        if molecules is not None:
            cfg["molecules"] = molecules
        return submit(cfg, {} if start is None else {("refine", "start"): start}, out_dir, dry_run, confirm)

    @server.tool(
        name="find_reaction_path",
        description=(
            "Find the transition state between a reactant and a product, the energy barrier of the reaction, and, when "
            "a catalyst is given, how much it lowers that barrier; returns a handle immediately. `reactant` and "
            "`product` are XYZ files (a count, a title, then one line per atom: element and position in Angstrom), or "
            "the text of one. Both must list the same atoms in the same order, because an atom is followed by its "
            "place in the list; roughly drawn geometries are enough. For a "
            "catalyst, give all three of `catalyst` (the catalyst alone), `reactant_with_catalyst` and "
            "`product_with_catalyst` (each end with the catalyst beside it, again with matching atom order); the "
            "catalyst must come out as it went in. `level` is the method that finds the transition state. "
            + LEVEL_HELP
            + " Here `level` must be Hartree-Fock or a density functional with no dispersion added; `search` is a "
            "cheaper method for the first guess ('hf/sto-3g' unless you say otherwise, or 'gfn2'), and `energies` "
            "lists any better methods to recompute the barrier with at the geometries found. Only one step is "
            "followed: a reaction with an intermediate needs one call per step. Once run_status says complete, "
            "run_result gives the barriers in kcal/mol and the geometries. The run fails, and says what it found "
            "instead, unless the transition state leads down to the given reactant and product. The energies leave "
            "out temperature and entropy. " + SUBMIT_HELP
        ),
    )
    @_guard
    def find_reaction_path(
        reactant: str,
        product: str,
        level: str,
        search: str | None = None,
        energies: list[str] | None = None,
        catalyst: str | None = None,
        reactant_with_catalyst: str | None = None,
        product_with_catalyst: str | None = None,
        catalyst_name: str | None = None,
        charge: int | None = None,
        catalyst_charge: int | None = None,
        campaign: str | None = None,
        out_dir: str | None = None,
        dry_run: bool = False,
        confirm: bool = False,
    ) -> Submitted:
        def table(**given) -> dict:
            return {k: v for k, v in given.items() if v is not None}

        cfg: dict = {
            "campaign": campaign or "reaction",
            "reaction": table(level=level, search=search, energies=energies, charge=charge),
        }
        given = {("reaction", "reactant"): reactant, ("reaction", "product"): product}
        three = {
            "molecule": catalyst,
            "reactant": reactant_with_catalyst,
            "product": product_with_catalyst,
        }
        if any(v is not None for v in (*three.values(), catalyst_name, catalyst_charge)):
            if any(v is None for v in three.values()):
                raise Refusal(
                    "a catalyst needs all three of `catalyst`, `reactant_with_catalyst` and `product_with_catalyst`"
                )
            cfg["catalyst"] = table(name=catalyst_name, charge=catalyst_charge)
            given |= {("catalyst", k): v for k, v in three.items() if v is not None}
        return submit(cfg, given, out_dir, dry_run, confirm)

    @server.tool(
        name="run_result",
        description=(
            "The answer of a finished benchmark_method, refine_geometry or find_reaction_path run, read from "
            "that run's own record: a sentence or two in plain words, the final numbers with their units, the full "
            "detail behind them, the files the run wrote, and how many calculations it did, reused from an earlier "
            "identical one, or lost. "
            "`handle` is what the tool that started the run returned. A run that is still going, or that failed, is "
            "refused with its state; a screen is refused, because explain_drop answers for those."
        ),
    )
    @_guard
    def run_result(handle: str) -> Result:
        return workflows.result(handle, settings=ctx.settings, root=ctx.root, backend=ctx.backend)

    return server


#: How a caller names a level of theory, for a reader with no chemistry.
LEVEL_HELP = (
    "A method is written as its name, a slash and a basis set: 'hf/def2-svp' (Hartree-Fock), 'pbe/def2-tzvp' or "
    "'b3lyp/def2-svp' (density functionals), with '-d3bj' after a functional to add dispersion "
    "('pbe-d3bj/def2-tzvp'), 'rimp2/cc-pvdz' (second-order perturbation theory), or just 'gfn2' (GFN2-xTB, fast and "
    "approximate; needs the xtb program). A method this installation cannot run is refused before anything is "
    "submitted."
)
SUBMIT_HELP = (
    "This call never waits for the calculations: poll run_status(handle). dry_run=True only checks the request and "
    "says how many calculations it is. smeltery has no cost model for these, so under a configured CPU-hour ceiling "
    "they are refused unless confirm=True."
)


#: The one class default a caller may replace, explained for a reader with no chemistry.
RELAX_HELP = (
    "Each analogue's shapes are built by copying the reference molecule's shape for the part they share and "
    "placing the rest; relax_unmapped (default true, from the target class) then gently relaxes only that placed "
    "rest, holding the shared part still. Leave it out to take the class default. Setting it to false keeps the "
    "placed part exactly as built, which risks a strained joint that the pose geometry check rejects as not being "
    "that molecule -- substituted analogues may then be refused and the screen stop. Any override is listed in the "
    "plan's `overrides` and written into the screen's configuration."
)


@dataclass
class Estimate:
    """`estimate_cost`'s answer: the plan, its price, and what the ceiling makes of it."""

    plan: Plan
    cost: Cost
    ceiling_exceeded: bool
    ceiling_says: list[str]
    max_cpu_hours: float | None
    max_candidates: int | None


INSTRUCTIONS = (
    "smeltery ranks candidate molecules in a protein pocket by computing, for each one, the energy of its "
    "interaction with the pocket's electric field, and comparing that against a reference molecule. Start with "
    "estimate_cost or screen_candidates(dry_run=True) to see what a screen would cost, then screen_candidates to "
    "submit it, run_status to poll, and explain_drop to ask why a molecule did not survive. Nothing here waits "
    "for a calculation, and no tool invents a number it could not compute. A second family answers questions about "
    "methods and molecules on their own, with no pocket: benchmark_method, refine_geometry or find_reaction_path, "
    "then run_status, then run_result."
)


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    """`smeltery mcp`: serve the tools over stdio. 2 for a bad setting."""
    env = os.environ if env is None else env
    ap = argparse.ArgumentParser(
        prog="smeltery mcp",
        description="Serve smeltery's screening tools to an MCP client over stdio (docs/mcp.md).",
    )
    ap.add_argument("--backend", default=None, help="local (default) or temporal; env SMELTERY_BACKEND")
    ap.add_argument("--root", default=None, help="workspace holding the job queue and screens; env SMELTERY_ROOT")
    ap.add_argument("--max-cpu-hours", dest="max_cpu_hours", default=None, help="env SMELTERY_MAX_CPU_HOURS")
    ap.add_argument("--max-candidates", dest="max_candidates", default=None, help="env SMELTERY_MAX_CANDIDATES")
    ap.add_argument("--list-tools", action="store_true", help="print the tool names and exit (no server)")
    args = ap.parse_args(argv)
    try:
        settings = resolve(
            env,
            backend=args.backend,
            root=args.root,
            max_cpu_hours=args.max_cpu_hours,
            max_candidates=args.max_candidates,
        )
    except SettingsError as e:
        print(f"smeltery mcp: {e}", file=sys.stderr)
        return 2
    server = build_server(ToolContext(settings, args.root))
    if args.list_tools:
        import asyncio

        print("\n".join(t.name for t in asyncio.run(server.list_tools())))
        return 0
    logging.basicConfig(stream=sys.stderr, level=os.environ.get("SMELTERY_MCP_LOG", "INFO"))
    server.run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
