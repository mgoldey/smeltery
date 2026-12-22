"""The `[calibration]` step of an excited-state pipeline: lab bands for reference dyes, a delta shift, and the checks
that say whether a shift is the right correction.

    [calibration]
    reference = "reference.csv"     # name,smiles,lambda_max_nm[,class][,measured_in][,source]; '#' lines are comments
    max_loo_spread_nm = 5.0         # check 2: how far leaving one dye out may move the shift
    min_references = 5              # check 4: fewer than this and the shift is not trusted

The reference dyes are computed with the pipeline's own `[excited_states]` tier (and stored in the stage store like
the candidates), so changing the method recalibrates for that method: copying a pipeline and setting
`excited_states.preset` to a better functional gives that functional's own shift. The run then:

1. fits `shift = mean(lab - computed)` over the reference dyes and adds it to every candidate's band;
2. replaces the tier's floor by the leave-one-out mean absolute error of the shifted bands (an out-of-sample error,
   measured on this method and this kind of dye);
3. runs the methodology checks, each pass/fail, all written into the run record:
   - `constant_shift`: a straight line lab = a + b * computed has a slope whose 95 % interval includes 1, so a
     constant is the right shape of correction (otherwise the error grows with the band and a shift under-corrects
     one end);
   - `loo_stability`: no single dye moves the shift by more than `max_loo_spread_nm`;
   - `per_class`: for each class with two or more dyes, the mean residual after the shift is within two standard
     errors of 0 (the standard deviation pooled within classes, so a class that sits apart is judged against the
     scatter inside classes, not against a spread it widened itself). A class that fails is a class the shift does
     not fit; its |mean residual| is added to the uncertainty of every candidate whose nearest reference dye (Morgan
     fingerprint Tanimoto) is in it;
   - `coverage`: at least `min_references` dyes.

A failed check does not stop the run: it is recorded, printed, and shown with the result, and the extra class
uncertainty is how it reaches the cut.
"""

from __future__ import annotations

import csv
import io
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .config import ConfigError

SECTION = "calibration"
KEYS = {"reference", "max_loo_spread_nm", "min_references"}
DEFAULTS = {"max_loo_spread_nm": 5.0, "min_references": 5}
COLUMNS = ("name", "smiles", "lambda_max_nm")


@dataclass(frozen=True)
class Reference:
    name: str
    smiles: str
    lambda_max_nm: float
    cls: str | None = None
    source: str | None = None
    measured_in: str | None = None


@dataclass
class Check:
    name: str
    passed: bool
    value: float | None
    limit: float | None
    says: str


@dataclass
class Calibration:
    shift_nm: float
    n: int
    mae_before_nm: float
    mae_after_nm: float
    loo_mae_nm: float
    slope: float | None
    slope_ci: tuple[float, float] | None
    checks: list[Check]
    classes: dict[str, dict]
    residuals: dict[str, dict]
    flagged: dict[str, float] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["passed"] = self.passed
        return d


def read_reference(text: str, where: str = "reference") -> list[Reference]:
    """The reference table: CSV with `name,smiles,lambda_max_nm` and optional `class`, `measured_in`, `source`;
    '#' lines skipped."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    rows = list(csv.DictReader(io.StringIO("\n".join(lines))))
    if not rows:
        raise ConfigError(f"[{SECTION}] {where} has no rows")
    missing = [c for c in COLUMNS if c not in rows[0]]
    if missing:
        raise ConfigError(f"[{SECTION}] {where} needs columns {list(COLUMNS)}; missing {missing}")
    out, seen = [], set()
    for i, r in enumerate(rows, 2):
        name = (r["name"] or "").strip()
        if not name or name in seen:
            raise ConfigError(f"[{SECTION}] {where} row {i}: name {name!r} is empty or repeated")
        seen.add(name)
        try:
            nm = float(r["lambda_max_nm"])
        except (TypeError, ValueError):
            raise ConfigError(
                f"[{SECTION}] {where} row {i}: lambda_max_nm {r['lambda_max_nm']!r} is not a number"
            ) from None
        if not 0 < nm < 5000:
            raise ConfigError(f"[{SECTION}] {where} row {i}: lambda_max_nm {nm} is not a wavelength in nm")
        from rdkit import Chem

        if Chem.MolFromSmiles(r["smiles"] or "") is None:
            raise ConfigError(f"[{SECTION}] {where} row {i}: {r['smiles']!r} is not a SMILES")
        cls = (r.get("class") or "").strip() or None
        src = (r.get("source") or "").strip() or None
        out.append(Reference(name, r["smiles"].strip(), nm, cls, src, (r.get("measured_in") or "").strip() or None))
    return out


def settings(cfg: dict) -> dict:
    sec = cfg[SECTION]
    return {k: sec.get(k, DEFAULTS.get(k)) for k in sorted(KEYS - {"reference"})}


def check(cfg: dict) -> None:
    """The `[calibration]` table's own rules, without reading the reference file (a config is validated before it
    knows its folder)."""
    sec = cfg.get(SECTION)
    if not isinstance(sec, dict):
        raise ConfigError(f"[{SECTION}] must be a table")
    unknown = sorted(set(sec) - KEYS)
    if unknown:
        raise ConfigError(f"[{SECTION}] has unknown keys {unknown}; known: {sorted(KEYS)}")
    ref = sec.get("reference")
    if not isinstance(ref, str) or not ref:
        raise ConfigError(f"[{SECTION}] reference must name a CSV of lab bands (name,smiles,lambda_max_nm)")
    s = settings(cfg)
    if not isinstance(s["max_loo_spread_nm"], (int, float)) or s["max_loo_spread_nm"] <= 0:
        raise ConfigError(f"[{SECTION}] max_loo_spread_nm must be a positive number of nm")
    if not isinstance(s["min_references"], int) or s["min_references"] < 2:
        raise ConfigError(f"[{SECTION}] min_references must be an integer of at least 2")


def load(cfg: dict) -> list[Reference]:
    """`check`, then read the reference table (relative to the config's folder) and refuse a dye that is also a
    candidate."""
    check(cfg)
    ref = cfg[SECTION]["reference"]
    path = Path(cfg.get("_dir", ".")) / ref
    if not path.is_file():
        raise ConfigError(f"[{SECTION}] reference file {ref!r} not found next to the config")
    refs = read_reference(path.read_text(encoding="utf-8"), ref)
    from rdkit import Chem

    cands = {Chem.MolToSmiles(Chem.MolFromSmiles(s)) for s in cfg.get("candidates", {}).values() if s}
    both = [r.name for r in refs if Chem.MolToSmiles(Chem.MolFromSmiles(r.smiles)) in cands]
    if both:
        raise ConfigError(
            f"[{SECTION}] reference dyes {both} are also candidates: calibrating on a dye and then ranking it is "
            "circular; take them out of one list"
        )
    return refs


#: Student's t, two-sided 95 %, by degrees of freedom (no scipy in the base install); 1.96 past 30.
_T975 = (
    12.706,
    4.303,
    3.182,
    2.776,
    2.571,
    2.447,
    2.365,
    2.306,
    2.262,
    2.228,
    2.201,
    2.179,
    2.160,
    2.145,
    2.131,
    2.120,
    2.110,
    2.101,
    2.093,
    2.086,
    2.080,
    2.074,
    2.069,
    2.064,
    2.060,
    2.056,
    2.052,
    2.048,
    2.045,
    2.042,
)


def _t975(df: int) -> float:
    return _T975[df - 1] if 1 <= df <= len(_T975) else 1.96


def _slope(x: np.ndarray, y: np.ndarray) -> tuple[float, tuple[float, float]] | tuple[None, None]:
    n = len(x)
    if n < 3 or float(np.var(x)) == 0.0:
        return None, None
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b * x)
    s2 = float(resid @ resid) / (n - 2)
    se = math.sqrt(s2 / float(((x - x.mean()) ** 2).sum()))
    q = _t975(n - 2)
    return float(b), (float(b - q * se), float(b + q * se))


def fit(refs: list[Reference], computed: dict[str, float], s: dict) -> Calibration:
    """The shift, the leave-one-out floor and the four checks, from the computed band of every reference dye."""
    names = [r.name for r in refs]
    lab = np.array([r.lambda_max_nm for r in refs])
    calc = np.array([computed[n] for n in names])
    err = lab - calc
    n = len(refs)
    shift = float(err.mean())
    loo_shifts = np.array([(err.sum() - e) / (n - 1) for e in err]) if n > 1 else np.array([shift])
    loo_resid = err - loo_shifts
    after = err - shift
    slope, ci = _slope(calc, lab)
    checks = [
        Check(
            "constant_shift",
            ci is not None and ci[0] <= 1.0 <= ci[1],
            slope,
            1.0,
            "slope of lab vs computed; a constant shift fits only if its 95 % interval includes 1"
            + ("" if ci is None else f" ({ci[0]:.2f} to {ci[1]:.2f})"),
        ),
        Check(
            "loo_stability",
            float(np.max(np.abs(loo_shifts - shift))) <= s["max_loo_spread_nm"],
            float(np.max(np.abs(loo_shifts - shift))),
            float(s["max_loo_spread_nm"]),
            "the most one dye moves the shift when it is left out (nm)",
        ),
    ]
    # the spread a class mean is judged against: the residuals about their own class means (pooled), so a class that
    # sits apart does not widen the yardstick it is measured with; the overall spread when no class has two dyes
    groups = [[i for i, r in enumerate(refs) if r.cls == c] for c in {r.cls for r in refs if r.cls}]
    groups = [g for g in groups if len(g) >= 2]
    dof = sum(len(g) - 1 for g in groups)
    if dof:
        sd = math.sqrt(sum(float(((after[g] - after[g].mean()) ** 2).sum()) for g in groups) / dof)
    else:
        sd = float(after.std(ddof=1)) if n > 1 else 0.0
    classes, flagged = {}, {}
    for cls in sorted({r.cls for r in refs if r.cls}):
        idx = [i for i, r in enumerate(refs) if r.cls == cls]
        m = float(after[idx].mean())
        se = sd / math.sqrt(len(idx))
        ok = len(idx) < 2 or abs(m) <= 2 * se
        classes[cls] = {"n": len(idx), "mean_residual_nm": m, "two_se_nm": 2 * se, "checked": len(idx) >= 2}
        if not ok:
            flagged[cls] = abs(m)
    checks.append(
        Check(
            "per_class",
            not flagged,
            float(len(flagged)),
            0.0,
            "classes whose mean residual after the shift is beyond two standard errors"
            + (f": {', '.join(sorted(flagged))}" if flagged else ""),
        )
    )
    checks.append(Check("coverage", n >= s["min_references"], float(n), float(s["min_references"]), "reference dyes"))
    return Calibration(
        shift_nm=shift,
        n=n,
        mae_before_nm=float(np.abs(err).mean()),
        mae_after_nm=float(np.abs(after).mean()),
        loo_mae_nm=float(np.abs(loo_resid).mean()),
        slope=slope,
        slope_ci=ci,
        checks=checks,
        classes=classes,
        residuals={
            r.name: {"class": r.cls, "lab_nm": r.lambda_max_nm, "computed_nm": float(c), "after_shift_nm": float(a)}
            for r, c, a in zip(refs, calc, after, strict=True)
        },
        flagged=flagged,
    )


def nearest(smiles: str, refs: list[Reference]) -> tuple[Reference, float]:
    """The reference dye most like `smiles` (Morgan radius-2 Tanimoto) and the similarity."""
    from rdkit import Chem, DataStructs
    from rdkit.Chem import rdFingerprintGenerator

    gen = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=2048)
    fp = gen.GetFingerprint(Chem.MolFromSmiles(smiles))
    sims = [DataStructs.TanimotoSimilarity(fp, gen.GetFingerprint(Chem.MolFromSmiles(r.smiles))) for r in refs]
    i = int(np.argmax(sims))
    return refs[i], float(sims[i])


def describe(cal: dict) -> str:
    """The calibration block of a run record (`Calibration.to_dict()`) as text."""
    lines = [
        f"calibration: shift {cal['shift_nm']:+.1f} nm over {cal['n']} reference dyes; MAE {cal['mae_before_nm']:.1f}"
        f" -> {cal['mae_after_nm']:.1f} nm, leave-one-out {cal['loo_mae_nm']:.1f} nm (the floor)"
    ]
    for c in cal["checks"]:
        v = "" if c["value"] is None else f" {c['value']:.2f}"
        lines.append(f"  {'PASS' if c['passed'] else 'FAIL'} {c['name']}:{v} ({c['says']})")
    for name, why in (cal.get("skipped") or {}).items():
        lines.append(f"  left out {name}: {why}")
    for cls, d in cal["classes"].items():
        mark = "  flagged: added to the uncertainty of its nearest candidates" if cls in cal["flagged"] else ""
        lines.append(f"    class {cls:16s} n={d['n']:2d} mean residual {d['mean_residual_nm']:+7.1f} nm{mark}")
    return "\n".join(lines)
