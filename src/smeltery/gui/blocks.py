"""The pipeline editor's blocks: the named places of the fixed funnel, what each block takes and gives in plain
words, and whether a block fits the place the user has chosen.

The funnel's order is fixed in code (`smeltery.methods.execution_order`), so a pipeline is not a graph: blocks fill
named places. This module says what those places are called, what a block would do in one, and why it would not fit;
`Pipeline.check()` stays the one judge of a pipeline that already exists, and nothing here re-states its rules.

Three things this module is careful about, because the screen shows them as facts:

* **Words, not type names.** A block's takes and gives are the sentences in `catalog.ARTEFACTS`, or one declared
  here for a stage that passes nothing on. "poses" is a key; "a paired pose ensemble for every candidate" is what
  the reader needs.
* **A verdict is about one place.** `fit()` takes a place and answers about it. There is no "this block is valid",
  because a block is not valid or invalid: it fits a place or it does not, for a reason that names the place.
* **A projection is labelled.** `reuse()` compares the draft with a baseline pipeline and says which blocks are
  unchanged since it. That is a projection from a past run, never a reading of a live one, and `basis` says so in
  the words the screen prints.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from smeltery.methods.catalog import ARTEFACTS, Method, catalog, method

from .pipeline import EXCITED as EXCITED_STATES
from .pipeline import Pipeline, execution_order
from .steps import STEP_LABELS

# ------------------------------------------------------------------------------------------------ identity
#
# Which program does a block's work, and what the block asks it for. Declared, not inferred: each entry was read off
# the code the stage runs, and a stage whose engine is smeltery's own numpy code says so rather than borrowing a
# name. `dist` is the installed distribution whose version answers "which build ran" (`record.package_identity`);
# None is an external program on PATH, whose version the RUN records and this screen does not claim to know.

#: method key -> (engine, distribution or None, what this block asks the engine for)

# ------------------------------------------------------------------------------------------------ in words
#
# What a block takes when it needs no artefact from an earlier stage, and what it gives when it provides none. Both
# are sentences a chemist reads, declared per method because the generic one ("nothing later stages read") would be
# wrong for a stage that changes the geometry everything after it measures.

_TAKES: dict[str, str] = {
    "structure": "a PDB code, an AFDB accession or a .pdb file",
    "paired_poses": "the parent's poses, and every analogue's SMILES",
    "bound_pose": "a bound conformer of the parent, as a file",
    "given_poses": "one conformer per candidate, as a file",
    "excited_states": "every candidate's SMILES",
    "designability": "every candidate's SMILES",
    "rescoring": "the poses it is to re-score",
    "surface_esp": "the poses it is to map",
    "qmmm": "a whole-structure pose and its MM parameters",
}
_GIVES: dict[str, str] = {
    "pocket_relax": "the same poses, each substituent minimised: every stage after it measures these",
    "parity": "nothing later stages read: it refuses an odd electron count",
    "field_clash": "nothing later stages read: it stops the run, or drops the clashing pose everywhere",
    "posebusters": "nothing later stages read: a failing pose stops the run",
    "forcefield": "nothing the cut reads: strain is recorded, and rejects a pose only with max_strain_kcal set",
    "gfn2": "nothing the cut reads: GFN2 energies are recorded, never ranked on",
    "charge_sensitivity": "nothing later stages read: how far the paired ddE moves goes into the record",
    "baseline": "nothing later stages read: the baselines and their comparison go into the record",
    "calibration": "a floor for the cut, measured against the reference dyes' lab bands",
    "designability": "nothing later stages read: the drift from the parent goes into the record",
    "rescoring": "nothing later stages read",
    "surface_esp": "nothing later stages read",
    "qmmm": "nothing later stages read",
}

#: What a knob accepts, by kind. The screen prints this beside the value as its bound.
ACCEPTS: dict[str, str] = {
    "int": "a whole number",
    "float": "a number",
    "bool": "true or false",
    "str": "text",
    "path": "a file in the pipeline's folder",
    "choice": "one of",  # completed with the choices
    "vec3": "three numbers, x y z, in Angstrom",
    "int_list": "whole numbers",
    "str_list": "names",
    "sites": "point-charge sites, placed on the parent's pose 0",
}


@dataclass(frozen=True)
class Identity:
    """What a block is: the program that does its work, which build of it is installed here, and what the block asks
    it for. `version` is None for an engine this machine cannot be asked about (an external program on PATH); the
    run records that one, and `version_basis` says so rather than leaving a blank that reads as "none"."""

    engine: str
    version: str | None
    version_basis: str
    task: str
    engine_note: str = ""


def identity(key: str) -> Identity:
    """Block `key`'s identity, read from the catalog and the engine registry.

    The engines and the task come from the block itself (`Method.engines`, `Method.asks_for`), and the build from
    `smeltery.engines.identity`, which is what the run record reads, so the screen and the record cannot disagree.
    This screen used to carry its own table of engine names, which was a second answer and wrong in two places: it
    named Vina for `docking`, whose engine follows the provider a run was built with, and smeltery for every block
    whose tier states nothing. A block that declares no engine says so, and its `engine_note` says why.
    """
    m = method(key)
    asks = m.asks_for or m.summary or m.label
    names = m.engines
    if not names:
        why = m.engine_note or "this block declares no engine"
        return Identity("none declared", None, "no engine is declared, so there is no build to read", asks, why)
    from smeltery import engines as engine_module

    shown = ", ".join(names)
    if len(names) > 1:
        several = "the run records a build for each of them; this screen names one build only"
        return Identity(shown, None, several, asks, m.engine_note)
    ident = engine_module.identity(names[0])
    version = ident.get("version")
    basis = str(ident.get("provenance") or "UNKNOWN")
    if version is None:
        return Identity(shown, None, basis, asks, m.engine_note)
    return Identity(shown, str(version), basis, asks, m.engine_note)


#: The stance a block declares, in the words a reader needs. The question a reader is really asking is whether a
#: paired core survives this block, so each sentence answers that and not the vocabulary's own name for it.
_GEOMETRY_WORDS: dict[str, str] = {
    "reads": "changes no geometry",
    "rigid": "moves a pose as one body, so a paired core stays paired",
    "holds_core": "relaxes a pose, holding the parent-mapped core fixed",
    "moves_core": "relaxes a pose with nothing held, so the mapped core moves too",
}


def geometry_words(m: Method) -> str:
    """What `m` does to the geometry it is handed, in a reader's words, or "" where nothing in the code says plainly.

    Empty is shown as "not stated", never as "changes nothing": the two are not the same, and the difference is
    whether a paired core is known to survive. Three blocks treat that core three ways, which is why this is
    declared rather than inferred.
    """
    return _GEOMETRY_WORDS.get(m.geometry or "", "")


def unavailable_here(m: Method) -> str:
    """Why no run on THIS machine could use `m`, or "" when one could.

    A block is still listed when its engine is absent, and still addable: a pipeline is a document, and whether it
    can run here is a different question from whether it is worth writing. The screen says which is which rather
    than hiding the block and leaving the reader to wonder where it went.

    A block that declares no engine is never unavailable: either it is smeltery's own arithmetic, or the engine
    follows the provider a run is built with, and this screen cannot know which provider that will be.
    """
    from .. import engines as engine_module

    return engine_module.unavailable(m.engines) or ""


def takes(m: Method) -> list[str]:
    """What this block takes, in words: one sentence per artefact it needs, or its declared one when it needs none."""
    if m.needs:
        return [ARTEFACTS[a] for a in m.needs]
    return [_TAKES[m.key]] if m.key in _TAKES else ["nothing an earlier stage makes"]


def gives(m: Method) -> list[str]:
    """What this block gives, in words: one sentence per artefact it provides, or its declared one when it provides
    none (a gate refuses, a recorded stage records, a relax rewrites the geometry)."""
    if m.provides:
        return [ARTEFACTS[a] for a in m.provides]
    return [_GIVES[m.key]] if m.key in _GIVES else ["nothing later stages read"]


def accepts(kind: str, choices: tuple | list = ()) -> str:
    """What a knob of this kind accepts, in words."""
    if kind == "choice":
        return f"one of {', '.join(str(c) for c in choices)}" if choices else "one of its choices"
    return ACCEPTS.get(kind, kind)


@dataclass(frozen=True)
class Flow:
    """One end of a block's wiring: what moves, in words, and the block at the other end (None when it is the
    pipeline's own inputs, or when nothing later reads it)."""

    text: str
    block: str | None


def needs_in(p: Pipeline, key: str) -> tuple[str, ...]:
    """What block `key` needs IN THIS pipeline. Two placed stages change it, exactly as `Pipeline._dataflow` has
    it: an excited-state run has the cut rank the absorption offset, and a hand-prepared receptor and box stand in
    for the structure docking would otherwise need."""
    m = method(key)
    if key == "cut" and EXCITED_STATES in p.keys():
        return ("target_offset_nm",)
    if key == "docking" and key in p.keys() and {"receptor", "box_center"} <= set(p.stage(key).params):
        return tuple(a for a in m.needs if a != "receptor")
    return m.needs


def reads(p: Pipeline, key: str) -> list[Flow]:
    """What block `key` reads, and which block above it gives each thing. A need no stage above provides is an
    error `Pipeline.check()` reports; here it simply has no block at the other end."""
    m = method(key)
    above = ladder_keys(p)
    above = above[: above.index(key)] if key in above else []
    out: list[Flow] = []
    for artefact in needs_in(p, key):
        givers = [k for k in above if artefact in method(k).provides or (k == "docking" and artefact == "parent_poses")]
        out.append(Flow(ARTEFACTS[artefact], givers[-1] if givers else None))
    return out or [Flow(t, None) for t in takes(m)]


def read_by(p: Pipeline, key: str) -> list[Flow]:
    """Which blocks below `key` read what it gives, one row per reader. A block nothing reads says what it does
    instead, so the row is never blank."""
    m = method(key)
    below = ladder_keys(p)
    below = below[below.index(key) + 1 :] if key in below else []
    out: list[Flow] = []
    for artefact in m.provides:
        for k in below:
            if artefact in needs_in(p, k):
                out.append(Flow(ARTEFACTS[artefact], k))
    return out or [Flow(t, None) for t in gives(m)]


# ------------------------------------------------------------------------------------------------ the places


@dataclass(frozen=True)
class Place:
    """One named place in the ladder: the gap between two neighbouring stages. `after`/`before` are method keys;
    `after` is None at the top (just below the frozen inputs row) and `before` is None at the bottom."""

    id: str
    name: str
    after: str | None
    before: str | None


def _label(key: str) -> str:
    return method(key).label if key in catalog() else key


def places(p: Pipeline) -> list[Place]:
    """Every place in `p`'s ladder, top to bottom. The ladder is the stages `smeltery run` would execute, so an
    implicit stage (electron parity) is one of the neighbours a place is named for: it is there when the run runs."""
    keys = ladder_keys(p)
    out: list[Place] = []
    for i in range(len(keys) + 1):
        after = keys[i - 1] if i > 0 else None
        before = keys[i] if i < len(keys) else None
        if after is None and before is None:
            name = "after the inputs"
        elif after is None:
            name = f"after the inputs, before {_label(before or '')}"
        elif before is None:
            name = f"after {_label(after)}"
        else:
            name = f"after {_label(after)}, before {_label(before)}"
        out.append(Place(id=f"{after or 'inputs'}>{before or 'end'}", name=name, after=after, before=before))
    return out


def place_by_id(p: Pipeline, place_id: str | None) -> Place | None:
    """The place `place_id` names in `p`'s ladder, or the place that took its position, or None.

    A place is named for its two neighbours, so placing a block at one renames it: choose the place before the
    measurement, put a block there, and `pocket>field_interaction` becomes `pocket>forcefield` and
    `forcefield>field_interaction`. The reader's point of reference did not move -- they are still looking just
    before the measurement -- so an id that named a place before the edit resolves to the place with the same
    stage after it, then to the one with the same stage before it. Without that the chosen place vanishes on the
    edit and the palette falls silent at the moment the reader is watching what their edit did.

    An id naming neither neighbour is no place at all: the screen then has nothing chosen and says so, rather than
    answering about a place that is not on this ladder.
    """
    if place_id is None:
        return None
    here = places(p)
    for place in here:
        if place.id == place_id:
            return place
    after, _, before = place_id.partition(">")
    after = "" if after == "inputs" else after
    before = "" if before == "end" else before
    for place in here:  # the same stage below it: "before the measurement" survives an insertion above
        if before and place.before == before:
            return place
    for place in here:
        if after and place.after == after:
            return place
    return None


def ladder_keys(p: Pipeline) -> list[str]:
    """The stages of `p` in the order `smeltery run` executes them, implicit stages included. `Pipeline.view()`
    decides which implicit stages run, so this reads that rather than deciding again."""
    return [row["stage"] for row in p.view()]


# ------------------------------------------------------------------------------------------------ the verdict


@dataclass(frozen=True)
class Verdict:
    """Whether a block fits ONE chosen place. `text` names the place, so the sentence cannot be read as a claim
    about the block on its own."""

    fits: bool
    text: str


def _where(m: Method, place: Place) -> str:
    """Where the funnel runs `m`, in the words a verdict uses: relative to the chosen place's neighbours."""
    order = execution_order()
    rank = order.index(m.key) if m.key in order else len(order)
    after_rank = order.index(place.after) if place.after in order else -1
    if rank <= after_rank:
        return f"before {_label(place.after or '')}"
    return f"after {_label(place.before or '')}"


def _fits_order(m: Method, place: Place) -> bool:
    """The funnel would execute `m` in this gap: after the place's upper neighbour and before its lower one."""
    order = execution_order()
    if m.key not in order:
        return False
    rank = order.index(m.key)
    after_rank = order.index(place.after) if place.after in order else -1
    before_rank = order.index(place.before) if place.before in order else len(order)
    return after_rank < rank < before_rank


def _provided_before(p: Pipeline, place: Place) -> set[str]:
    """The artefacts every stage above `place` provides. `docking` also provides paired parent poses, as
    `Pipeline._dataflow` has it."""
    out: set[str] = set()
    for key in ladder_keys(p):
        out |= set(method(key).provides)
        if key == "docking":
            out.add("parent_poses")
        if key == place.after:
            break
    return out


def why_not_placeable(p: Pipeline, key: str) -> str | None:
    """Why block `key` cannot go anywhere in `p`, or None when it can go somewhere.

    What is true of the block and the pipeline, before any place is chosen: it is already in the run, it is never
    placed, it cannot run in a pipeline yet, or something already placed rules it out. `Pipeline.addable` offers
    exactly the blocks this answers None for, and `fit` asks it before it asks anything about a place, so the
    palette's offer and its verdict cannot disagree about whether a block is placeable at all.

    The sentence has no subject and no place in it, because both callers put it after their own: "Does not fit
    after Pocket field: it is already in this run."
    """
    m = method(key)
    if m.key in p.keys():
        return "it is already in this run"
    if m.implicit:
        return "it always runs, so it is never placed"
    if not m.wired:
        return f"it cannot run in a pipeline yet -- {m.why_unwired}"
    clash = [o for o in m.exclusive if o in p.keys()]
    if clash:
        others = " or ".join(_label(o) for o in clash)
        return f"it cannot share a run with {others}, which is already placed"
    return None


def fit(p: Pipeline, key: str, place: Place) -> Verdict:
    """Whether block `key` fits `place` in `p`, and why not when it does not. Every sentence names the place."""
    m = method(key)
    no = f"Does not fit {place.name}"
    if (why := why_not_placeable(p, key)) is not None:
        return Verdict(False, f"{no}: {why}.")
    if not _fits_order(m, place):
        return Verdict(False, f"{no}: the funnel runs this {_where(m, place)}.")
    missing = [a for a in needs_in(p, key) if a not in _provided_before(p, place)]
    if missing:
        words = " and ".join(ARTEFACTS[a] for a in missing)
        return Verdict(False, f"{no}: it needs {words}, which no stage above this place provides.")
    return Verdict(True, f"Fits {place.name}.")


# ------------------------------------------------------------------------------------------------ the palette


@dataclass(frozen=True)
class PaletteBlock:
    key: str
    label: str
    summary: str
    takes: list[str]
    gives: list[str]
    placed: bool
    verdict: Verdict | None  # None when no place is chosen: a verdict never floats
    geometry: str  # what it does to the geometry it is handed, in words; "" where the code does not say
    unavailable: str  # why no run here could use this block, or "" when one could


@dataclass(frozen=True)
class PaletteGroup:
    key: str
    label: str
    count: int
    blocks: list[PaletteBlock]


def palette(p: Pipeline, place: Place | None) -> list[PaletteGroup]:
    """The blocks the palette offers, grouped by the step they belong to, each with its verdict about `place`.

    Every wired, placeable block of a step is listed, placed or not: a palette that hid what is already in the run
    would answer "where did it go?" with silence. An unwired tier is left out of the palette entirely -- it has no
    place to fit, and `fit` would only repeat `why_unwired` once per place. A step that holds no blocks (Ligands:
    the campaign, parent and candidates are the pipeline's inputs, not methods) is not a group here; the ladder's
    frozen inputs row is where those live.
    """
    groups: list[PaletteGroup] = []
    for step_key, step_label in STEP_LABELS:
        keys = _step_methods(step_key)
        if not keys:
            continue
        blocks = [
            PaletteBlock(
                key=k,
                label=method(k).label,
                summary=method(k).summary,
                takes=takes(method(k)),
                gives=gives(method(k)),
                placed=k in p.keys(),
                verdict=fit(p, k, place) if place is not None else None,
                geometry=geometry_words(method(k)),
                unavailable=unavailable_here(method(k)),
            )
            for k in keys
        ]
        groups.append(PaletteGroup(key=step_key, label=step_label, count=len(blocks), blocks=blocks))
    return groups


def _step_methods(step_key: str) -> list[str]:
    """The wired, placeable methods of one step, in catalog order."""
    from ..methods import registry

    return [k for k, s in registry().items() if s.step == step_key and s.wired and not s.implicit]


# ------------------------------------------------------------------------------------------------ conflicts
#
# Where two placed blocks handle the same constraint differently, the lower one states it. Constraints may not be
# ignored (data may), so the card offers the two outcomes the code actually has rather than a warning to read past.


@dataclass(frozen=True)
class Outcome:
    """One real outcome of a constraint conflict: what it means, and the knob edit that puts it in force."""

    id: str
    text: str
    in_force: bool
    method: str
    params: dict


@dataclass(frozen=True)
class Conflict:
    block: str  # the card that states it
    with_block: str  # the upstream block it conflicts with
    sentence: str
    outcomes: list[Outcome] = field(default_factory=list)

    @property
    def in_force(self) -> Outcome | None:
        return next((o for o in self.outcomes if o.in_force), None)


#: The one sentence the MMFF strain card states when paired poses pinned the core above it.
STRAIN_VS_PINNED_CORE = (
    "MMFF94 measures strain with every atom free to move, while Paired poses pinned the common core, so the strain "
    "of a pinned pose includes the pinning as well as the analogue's own."
)


def conflicts(p: Pipeline) -> list[Conflict]:
    """Every constraint conflict between two placed blocks of `p`. One case today: MMFF strain against the core that
    paired poses pinned. The outcomes are the two the config can be in, and the one in force is read from it."""
    out: list[Conflict] = []
    keys = p.keys()
    if "forcefield" in keys and "paired_poses" in keys:
        relaxed = bool(p.stage("paired_poses").params.get("relax_unmapped", False))
        out.append(
            Conflict(
                block="forcefield",
                with_block="paired_poses",
                sentence=STRAIN_VS_PINNED_CORE,
                outcomes=[
                    Outcome(
                        id="pinned",
                        text=(
                            "Keep every mapped atom exactly where the parent's pose put it. The strain reported "
                            "includes the pinning, and the junction is the geometry PoseBusters also judges."
                        ),
                        in_force=not relaxed,
                        method="paired_poses",
                        params={"relax_unmapped": False},
                    ),
                    Outcome(
                        id="relax_unmapped",
                        text=(
                            "Relax the atoms the core map does not cover, the core still pinned. The strain is then "
                            "the analogue's own, and the substituent junction is relaxed before any check reads it."
                        ),
                        in_force=relaxed,
                        method="paired_poses",
                        params={"relax_unmapped": True},
                    ),
                ],
            )
        )
    return out


# ------------------------------------------------------------------------------------------------ reuse


@dataclass(frozen=True)
class Reuse:
    """What a baseline pipeline projects for one block. `from_baseline` is a projection, never a live reading, and
    `basis` is the sentence the screen prints with it."""

    from_baseline: bool
    basis: str


def reuse(p: Pipeline, baseline: Pipeline | None, label: str = "last run") -> dict[str, Reuse]:
    """Per block of `p`'s ladder, whether a run of `p` would start from the baseline's result for it: the block is in
    both with the same knobs, and nothing above it in the ladder differs. The first block that differs makes every
    block below it new, because each reads what the one above gives.

    With no baseline nothing is projected: `basis` says so rather than reading 0 as "nothing can be reused".
    """
    keys = ladder_keys(p)
    if baseline is None:
        return {k: Reuse(False, f"no {label} to compare with, so no reuse is projected") for k in keys}
    base_keys = set(baseline.keys())
    changed_above = False
    out: dict[str, Reuse] = {}
    for k in keys:
        same = k in base_keys and k in p.keys() and p.stage(k).params == baseline.stage(k).params
        if method(k).implicit:
            same = k in set(ladder_keys(baseline))
        if changed_above:
            out[k] = Reuse(False, f"something above it changed since the {label}")
        elif same:
            out[k] = Reuse(True, f"unchanged since the {label}")
        else:
            out[k] = Reuse(False, f"changed since the {label}" if k in base_keys else f"not in the {label}")
        if not same:
            changed_above = True
    return out
