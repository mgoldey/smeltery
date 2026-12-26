"""Response and request shapes. These are the API's contract: `npm run gen:api` turns them into TypeScript."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Verdict(BaseModel):
    state: Literal["RESOLVED", "UNRANKED", "INCOMPLETE"]
    winner: str | None
    floor: float | None
    missing: list[str]


class RunSummary(BaseModel):
    id: str = Field(description="the run's stable id; what every /api/runs/{run_id} route takes")
    path: str
    campaign: str | None = None
    parent: str | None = None
    digest: str | None = None
    n_candidates: int | None = None
    verdict: Verdict | None = None
    error: str | None = None


class DecisionsIn(BaseModel):
    """The decisions file a run was given, as `results.decisions_in` recorded it (docs/gui-contract.md section 1).

    Present only when the config had a `[decisions]` section, so `None` on a `RunDetail` means this round carried
    nothing in -- not that the carry failed. `excluded` is empty when a decisions file was read and rejected
    nobody, which is a different fact from having no file at all.
    """

    file: str = Field(description="the decisions file, relative to OUT when inside it, else absolute")
    sha256: str = Field(description="the file's digest, the one hashed into input_digest")
    excluded: list[str] = Field(description="candidates rejected before the run; empty when the file rejected none")


class CalibrationCheck(BaseModel):
    name: str
    passed: bool
    value: float | None
    limit: float | None
    says: str


class CalibrationClass(BaseModel):
    name: str
    n: int
    mean_residual_nm: float
    checked: bool
    flagged: bool


class Calibration(BaseModel):
    """A `[calibration]` step's result (smeltery.excited_calibration): the shift every band was moved by, the floor it
    measured, and the methodology checks."""

    shift_nm: float
    n: int
    mae_before_nm: float
    mae_after_nm: float
    loo_mae_nm: float
    passed: bool
    checks: list[CalibrationCheck]
    classes: list[CalibrationClass]
    skipped: dict[str, str] = Field(
        default_factory=dict, description="reference dyes left out of the fit, and why (no band in the window)"
    )
    outside: list[str] = Field(
        default_factory=list, description="candidates whose nearest reference dye is under 0.3 Tanimoto: unrepresented"
    )


class RunDetail(BaseModel):
    id: str
    path: str
    out_dir: str
    campaign: str
    digest: str
    parent: str
    candidates: dict[str, str]
    analogues: list[str]
    groups: list[list[str]]
    survivors: list[str] | None
    floor: float
    floor_source: str
    floor_statement: str = Field(description="the floor, its source and the claim it forbids, as one passage")
    z: float
    keep: int
    unranked: bool
    has_pose_output: bool
    # False for a run whose method has no poses at all (an [excited_states] screen ranks molecules by their absorption
    # band: no pocket, poses or receptor), so an empty pose view is what the run is, not an old record to re-run.
    makes_poses: bool = True
    has_spectra: bool = Field(
        default=False, description="the run has an [excited_states] step, so `spectra` and `spectrum` have an answer"
    )
    calibration: Calibration | None = None
    n_poses: dict[str, int]
    unit: str
    quantity: str = "dE_int"  # what the cut ranks on: dE_int, or another per-pose quantity (target_offset_nm)
    verdict: Verdict
    decisions_in: DecisionsIn | None = Field(
        default=None, description="the decisions this round carried in; None when the config had no [decisions]"
    )


class DdeRow(BaseModel):
    candidate: str
    smiles: str
    mean: float
    sem: float
    n: int
    per_pose: list[float] = Field(description="the per-pose values behind the mean, in pose order")
    lo: float
    hi: float
    unpaired_sem: float | None
    group: int
    survivor: bool | None


class DdeTable(BaseModel):
    rows: list[DdeRow]
    floor: float
    floor_source: str
    z: float
    keep: int
    unit: str
    quantity: str = "dE_int"  # what the cut ranks on: dE_int, or another per-pose quantity (target_offset_nm)
    verdict: Verdict


class Resolved(BaseModel):
    names: list[str]
    matrix: list[list[bool]]


class PerPoseRow(BaseModel):
    candidate: str
    #: the ORIGINAL pose index, the pairing key (`results.pose_index` after a pairwise drop, else the position)
    pose: int
    #: the pose's place in this candidate's per-pose values and SDF (what `/scene` and `/calcs` take)
    position: int
    #: the paired parent pose's place in the parent's per-pose values and SDF
    parent_position: int
    value: float
    parent_value: float
    paired: float


class PoseAtoms(BaseModel):
    candidate: str
    symbols: list[str]
    source: str = Field(description="where the symbols were read from: the candidate's pose SDF")


class TaskProgress(BaseModel):
    done: int = Field(description="SCFs finished so far, reused ones included (the line count of the checkpoint)")
    total: int = Field(description="SCFs the run plans; raised to `done` if a remedy ladder adds more")
    reused: int = Field(description="of `done`, the SCFs a resumed run took from an earlier attempt")


class Task(BaseModel):
    id: str
    name: str
    command: list[str]
    cwd: str
    status: str
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    returncode: int | None = None
    log_path: str = ""
    note: str = ""
    run_id: str | None = None
    attempt: int | None = None
    max_attempts: int | None = None
    heartbeat_at: str | None = Field(default=None, description="when the task last showed it was alive")
    heartbeat_age_s: float | None = Field(default=None, description="seconds since heartbeat_at")
    stalled: bool = Field(
        default=False, description="a running task silent past the threshold; silence is not death, so status stands"
    )
    peak_rss_gb: float | None = Field(default=None, description="largest resident set observed, GB")
    oom: bool = Field(default=False, description="killed for exceeding memory_limit_gb")
    memory_limit_gb: float | None = Field(default=None, description="the cap it was submitted with, GB")
    progress: TaskProgress | None = Field(
        default=None,
        description="SCFs done of planned, for a run in flight that checkpoints; null otherwise (never 0 of N)",
    )


class TaskLog(BaseModel):
    log: str


class Problem(BaseModel):
    """The one error body: every 4xx/5xx the API returns. `errors` is FastAPI's structured list, on a 422 only."""

    reason: str = Field(description="a human-readable sentence")
    errors: list[dict[str, Any]] | None = Field(default=None, description="per-field detail of a 422")


class Issue(BaseModel):
    level: Literal["error", "warning", "note"]
    stage: str | None
    message: str


class PipelineDoc(BaseModel):
    """A workspace pipeline: its config text as saved, the hash a save must quote, and what `check()` finds.

    `pipeline_id` is stable across a rename and new after a clone, so a run launched from this pipeline can name it
    without naming a folder. `parent_run` is the finished run it was built from, and None for one that was not.
    """

    name: str
    toml: str
    sha256: str
    folder: str
    ok: bool
    issues: list[Issue]
    notes: list[str] = []
    pipeline_id: str | None = None
    parent_run: dict[str, Any] | None = None


class PipelinePut(BaseModel):
    toml: str
    base_sha256: str | None = None


class BlankPipeline(BaseModel):
    campaign: str
    parent: str
    candidates: dict[str, str]


class NextRoundIn(BaseModel):
    """The next round of a run: its config, with the decisions and accepted proposals made on it carried in."""

    run: str = Field(description="the run whose decisions and proposals seed the next round")
    carry_decisions: bool = Field(True, description='write [decisions] file = "<the copied file>" into the new config')
    add_proposals: list[str] = Field(default_factory=list, description="proposal ids to add under [candidates]")
    drop: list[str] = Field(
        default_factory=list,
        description="candidate names to delete outright; a reject stays and `smeltery run` drops it, a drop does not",
    )
    rebuild_from_record: bool | None = Field(
        None,
        description=(
            "when the run's config was not kept beside it, rebuild the pipeline from the run's record instead of "
            "refusing; the rebuild recovers the candidates, the parent, the gates and the cut, but not the comments "
            "or the atom sites behind the pocket charges, and it is recorded as a rebuild"
        ),
    )


class PipelineCreate(BaseModel):
    name: str
    from_run: str | None = None
    from_prebuilt: str | None = None
    blank: BlankPipeline | None = None
    next_round: NextRoundIn | None = None
    rebuild_from_record: bool | None = Field(
        None,
        description=(
            "when the run's config was not kept beside it, rebuild the pipeline from the run's record instead of "
            "refusing; the rebuild recovers the candidates, the parent, the gates and the cut, but not the comments "
            "or the atom sites behind the pocket charges, and it is recorded as a rebuild"
        ),
    )


class Provisional(BaseModel):
    smiles: str
    symbols: list[str]
    molblock: str
    note: str = "provisional geometry: for choosing atoms, never scored or recorded"


class StructureRequest(BaseModel):
    source: str
    allow_network: bool = False
    # A relative path is read from this pipeline's folder, as `smeltery run` reads the config's `[structure] spec`.
    pipeline: str | None = None


class StructureText(BaseModel):
    name: str
    text: str


class StructureInfo(BaseModel):
    source: str
    sha256: str
    origin: str
    license: str | None = None
    attribution: str | None = None
    mean_plddt: float | None = None
    dropped: list[str]
    n_atoms: int
    file_url: str
    chains: dict[str, int] = {}
    n_hetatm: int = 0
    missing_residues: int | None = None
    possible_gaps: list[str] = []
    warnings: list[str] = []


class Vocabulary(BaseModel):
    statuses: list[str]
    reasons: list[str]
    note_required: list[str]


class DecisionIn(BaseModel):
    candidate: str
    status: str
    reason: str
    note: str = ""


class BulkDecisionIn(BaseModel):
    candidates: list[str]
    status: str
    reason: str
    note: str = ""


class DecisionOut(BaseModel):
    candidate: str
    smiles: str
    status: str
    reason: str
    note: str
    user: str
    time: str


class CommentIn(BaseModel):
    anchor: str = "run"
    body: str


class CommentOut(BaseModel):
    """One comment on a run, and whether this reader has read it.

    `read` compares the comment's `created_at` with how far this reader has read the run (`POST .../comments/read`).
    A run nobody has marked reads as unread rather than read, because the honest default for a comment someone left
    you is that you have not seen it.
    """

    id: str
    anchor: str
    author: str
    body: str
    created_at: str
    read: bool = False


class CommentsReadIn(BaseModel):
    """Which comment the reader has read through. Omitted, or null, means the newest on the run."""

    through: str | None = None


class CommentsRead(BaseModel):
    """How far the reader has read one run's comments, after marking.

    `read_through` is the id of the last comment they have seen, and `unread` counts what comes after it in the
    run's own order. A mark behind the stored one is dropped rather than applied, so `read_through` may name a
    later comment than the one just marked; `moved` says whether this call changed anything.
    """

    read_through: str | None = None
    unread: int = 0
    moved: bool = False


class ProposalIn(BaseModel):
    smiles: str
    reason: str
    note: str = ""
    candidate: str = ""


class ProposalOut(BaseModel):
    id: str
    run: str
    smiles: str
    reason: str
    note: str
    candidate: str
    author: str
    created_at: str
    status: str


class ProposalVocabulary(BaseModel):
    reasons: list[str]


class Snapshot(BaseModel):
    path: str
    sha256: str
    external: list[str] = Field(description="the only external URLs in the file: pinned, integrity-hashed libraries")


class RunConfig(BaseModel):
    """The config file a run was executed from, as text.

    `text` is None when the file is not beside the run; `reason` then says why, rather than the page inventing a
    config that never ran. `changed` marks a file edited since the run read it, so provenance is never implied.
    """

    file: str | None
    sha256: str | None
    text: str | None
    reason: str | None = None
    changed: bool = False
    rebuilt_from_record: str = Field(
        default="",
        description=(
            "a sentence when this run's config was rebuilt from another run's record rather than copied from it, "
            'saying what the rebuild could not carry; "" for an ordinary config'
        ),
    )


class TaskCalc(BaseModel):
    """One finished SCF of a live run, as its checkpoint line holds it.

    The fields a progress panel needs and no more: which candidate and pose, which leg (vacuum or field), the rung,
    how long it took, whether it converged, and whether the line was served from the store rather than computed
    here. The line carries the measurement itself too; this route is about progress, so the energy stays in the
    record.

    `served` reads the line's own `reused_from`, which only a served leg carries, so it is a fact about the line
    rather than a guess: a served leg has no `seconds` of its own, because nothing ran for it in this run.
    `converged` is absent on a served line for the same reason, and on any line written before it was recorded.
    """

    candidate: str | None = None
    pose: int | None = None
    leg: str | None = None
    rung: int | None = None
    seconds: float | None = None
    converged: bool | None = None
    served: bool = False


class TaskCalcs(BaseModel):
    """What a live run has finished so far, line by line, from its own checkpoint.

    `present` is False with a `reason` when there is no checkpoint to read: the task is not a run, it has not
    written its first line, or it finished and deleted the file. A finished run's lines are in its record, not
    here, so an empty list and a missing file are different facts and this says which.

    `calcs` is the tail, oldest first, bounded by `lines`. `torn` counts lines that would not parse: a write cut
    short by a kill is skipped rather than reported as a crash, and saying how many were skipped is better than
    quietly showing fewer.
    """

    present: bool
    calcs: list[TaskCalc] = []
    torn: int = 0
    reason: str | None = None


class RunRecheck(BaseModel):
    """A stage recheck that was submitted: the task running it, and where it will land.

    `out` is the new run directory, relative to ROOT. It is a new directory on purpose: the record being checked is
    what the recheck is compared against, so a run that wrote over it would have verified nothing. `stage` is the
    stage that will run rather than be served, and `compare` names the field to compare the two records on --
    `output_digest_timeless`, because a calc log carries each SCF's `seconds` and two identical measurements of one
    geometry never share a plain `output_digest`.
    """

    task: Task
    out: str
    stage: str
    compare: str = "output_digest_timeless"


class RunReuse(BaseModel):
    """What a run reused and stored, as its record holds it.

    `reuse` is the record's `results.reuse` block unchanged, `stages` and `scf` included. It is None when the run
    was made without a stage store; `present` then says so and `reason` says why, because a run that reused nothing
    and a run that was never offered a store are different facts.
    """

    present: bool
    reuse: dict[str, Any] | None
    reason: str | None = None


class CampaignIn(BaseModel):
    name: str
    description: str = ""


class CampaignOut(BaseModel):
    id: str
    name: str
    description: str = ""
    created_at: str = ""
    n_entries: int = 0
    n_runs: int = Field(0, description="distinct runs attached to the campaign's entries")
    updated_at: str = Field("", description="time of the latest entry, or created_at when there are none")


class FileRef(BaseModel):
    digest: str = Field(description="sha256 of the file's bytes, in the artifact store")
    filename: str
    media_type: str
    kind: Literal["file"] = "file"


class EntryIn(BaseModel):
    title: str
    body: str = ""
    runs: list[str] = Field(default=[], description="run ids to attach")
    files: list[FileRef] = Field(default=[], description="files already uploaded to /notebook/artifacts")
    supersedes: str | None = None


class EntryOut(BaseModel):
    id: str
    campaign_id: str
    title: str
    body: str
    author: str
    created_at: str
    artefacts: list[str] = Field(description="digests of the attached runs' records (kind run)")
    files: list[FileRef] = []
    supersedes: str | None
    superseded_by: str | None = None


class StudyCell(BaseModel):
    condition: dict[str, str]
    label: str
    step: str
    state: Literal["cached", "to_run"]
    key: str


class CompareRow(BaseModel):
    """One comparison key. An arm that produced nothing for it has a null median and n == 0 (shown as "not run")."""

    key: str
    n_a: int
    n_b: int
    a: float | None
    b: float | None
    #: a - b of the arms' medians; null when unpaired
    diff: float | None
    #: SEM of the difference; null when either arm has n < 2
    sem: float | None
    #: beyond both the noise and the floor; null when unpaired or no floor is known
    resolved: bool | None
    unpaired: bool


class CandidateRow(BaseModel):
    """One analogue in either run; a null arm did not run it."""

    candidate: str
    smiles: str
    ddE_a: float | None
    sem_a: float | None
    ddE_b: float | None
    sem_b: float | None
    diff: float | None
    diff_sem: float | None
    resolved: bool | None


class Comparison(BaseModel):
    figure: dict[str, Any]
    caption: str
    summary: dict[str, Any]
    rows: list[CompareRow]
    unit: str
    #: null when the runs' parents differ (`candidates_note` says why)
    candidates: list[CandidateRow] | None
    candidates_note: str | None


class ConfigDiffLine(BaseModel):
    """One line of the text diff: `tag` is "+", "-" or " ", and an unchanged line is kept so a reader sees it in
    context."""

    tag: str
    text: str


class ConfigChange(BaseModel):
    """One setting that differs, as a dotted key with the value each run used. A side that does not set the key at
    all reads `"<unset>"`, which is a different fact from setting it to null."""

    key: str
    a: Any = None
    b: Any = None


class ConfigDiff(BaseModel):
    """What differs between two runs' configs.

    `same` is True only when both texts were read and are identical, so a run whose config was not kept beside it
    is never reported as matching anything. `changed` is None when either config will not parse, because "nothing
    differs" is a claim about two configs that were both read; `lines` is None when either text is missing.
    """

    a: RunConfig
    b: RunConfig
    same: bool
    changed: list[ConfigChange] | None
    lines: list[ConfigDiffLine] | None
    reason: str | None = None
    rebuilt: str = Field(
        default="",
        description=(
            "a sentence when a side's config was rebuilt from a record rather than copied, because then the "
            'differences are real and still not edits somebody made; "" otherwise'
        ),
    )


class ParamOut(BaseModel):
    name: str
    kind: str
    default: Any = None
    required: bool = False
    help: str = ""
    choices: list[Any] = []
    optional: bool = False


class MethodOut(BaseModel):
    key: str
    label: str
    rung: str
    role: str
    needs: list[str]
    provides: list[str]
    section: str | None
    gate_key: str | None
    tier: str | None
    required: bool
    implicit: bool
    wired: bool
    why_unwired: str
    extras: list[str]
    exclusive: list[str]
    summary: str
    rung_index: int
    produces: dict[str, str]
    floors: dict[str, float | None]
    is_delta_g: bool | None = Field(description="None for stages that are not measurement tiers")
    floor_status: str
    params: list[ParamOut]
    quantity: str | None = Field(description="the quantity this method measures; rigour compares only within one")
    phase: str
    rigour: str | None


class RungOut(BaseModel):
    name: str
    description: str
    methods: list[str]


class SiteField(BaseModel):
    name: str
    kind: str


class CatalogOut(BaseModel):
    rungs: list[RungOut]
    roles: list[str]
    artefacts: dict[str, str]
    kinds: list[str]
    site_fields: list[SiteField]
    methods: dict[str, MethodOut]


class LineagePose(BaseModel):
    pose: int
    value: float | None = Field(description="None only when unpaired: the parent has more conformers")
    parent_value: float | None = Field(description="None only when unpaired: the candidate has more conformers")
    difference: float | None = Field(description="None when the run's values are not paired")


class LineageStep(BaseModel):
    stage: str
    kind: str
    seconds: float | None
    settings: dict[str, Any] | None = Field(description="None: the stage should have a tier but the record has none")


class LineageField(BaseModel):
    n_charges: int
    provenance: dict[str, Any] | None


class LineageConfig(BaseModel):
    file: str
    sha256: str
    inputs: Any


class LineageCalcs(BaseModel):
    file: str
    n: int | None = None


class Lineage(BaseModel):
    """What made one candidate's paired ΔΔE: its poses, the steps that ran, and what the run recorded about itself."""

    candidate: str
    quantity: str = Field(description="what the cut ranked on: dE_int, or an excited-state run's target_offset_nm")
    unit: str
    parent: str
    mean: float
    sem: float
    n: int
    paired: bool = Field(
        description="False for an excited-state run: each molecule's conformers are its own, so `mean` is a "
        "difference of means and a row's two values have nothing to do with each other"
    )
    poses: list[LineagePose]
    steps: list[LineageStep]
    field: LineageField | None = Field(description="None for a run whose method has no pocket field")
    engine: dict[str, Any]
    smeltery: dict[str, Any] | None
    digest: str
    started_utc: str | None
    config: LineageConfig | None
    calcs: LineageCalcs | None
    missing: list[str] = Field(description="items above this run did not record (an older run, or no --out)")


class MethodParam(BaseModel):
    """One setting of a method: what the code defaults it to, what it does, and the workspace's own default."""

    name: str
    kind: str
    default: Any = None
    required: bool
    optional: bool
    choices: list[Any]
    help: str = Field(description="one plain sentence, from the tier's own docs, saying what changing it does")
    workspace_default: Any = Field(description="copied into a step when the method is added; null when unset")


class MethodInfo(BaseModel):
    key: str
    label: str
    summary: str
    quantity: str | None
    params: list[MethodParam]
    cost_model: str = Field(description="how wall time is estimated, or 'cannot say: ...'")
    memory_model: str = Field(description="how memory is estimated, or 'cannot say: ...'")
    floor: float | None = Field(description="the tier's measured systematic floor; null while it is unmeasured")
    floor_status: str = Field(
        description="'measured', 'UNMEASURED', 'unknown' or 'n/a', as docs/tiers/index.md derives it"
    )
    tier_doc: str | None = Field(description="repo-relative path of the tier's docs page; null when there is none")
    used_by: list[str] = Field(description="workspace pipelines that place this method")


class MethodDefaultsPut(BaseModel):
    """The workspace defaults of one method, replacing what was there; `{}` clears them."""

    defaults: dict[str, Any]


class MeasuredLimit(BaseModel):
    id: str
    limit: str
    magnitude: str
    measured_on: str
    source: str
    forbids: str


class UnmeasuredLimit(BaseModel):
    id: str
    limit: str
    status: str
    tracked_in: str
    forbids: str


class Limits(BaseModel):
    measured: list[MeasuredLimit]
    unmeasured: list[UnmeasuredLimit]
