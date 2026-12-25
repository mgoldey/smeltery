"""One excited-state result record per molecule, shaped for a model to train on, not for a human to read.

A record is one flat-ish JSON object with a FIXED key set: every key is always present, an unknown value is `null`
(never a missing key, never a string like "NaN"), every number is in the unit `units` names, and arrays are aligned
(root k of conformer c is `excitations.energies_eV[c][k]` and `excitations.oscillator_strengths[c][k]`). Records are
stored one per line (JSONL), so a dataset is `cat`-able and appendable, and a loader needs no schema negotiation
beyond `schema`.

```
schema         "smeltery.excited/1"
id             InChIKey of the canonical structure (the join key against lab data)
name, smiles   the candidate's name and RDKit-canonical SMILES
parent_smiles  the congeneric series' parent, or null
net_charge     formal charge read off the SMILES
method_tier    the level of theory (`ExcitedStates.method_tier()`): id, method, functional, basis, auxbasis, n_roots
geometry       how the conformers were made, and how many were computed
excitations    per conformer: energies_eV [[..]], oscillator_strengths [[..]]
labels         per quantity (lambda_max_nm, E_max_eV, f_max, S1_eV, f_S1): {mean, sem, n} over conformers
prediction     the model's prediction made BEFORE the calculation: {quantity, mean, std, model, iteration} or null
measured       the lab value slot: {quantity, value, sem, n, solvent, source}, all null until filled
units          unit of every number above
provenance     ferric and smeltery versions, the absorption-max rule
```

`labels.<q>.sem` is the conformer spread only (null with one conformer): a per-point noise for a model, not an error
bar on the method. `prediction` is filled at proposal time and never overwritten by the calculation, so a dataset of
records is also a record of how well the model predicted what it chose. `measured` is the slot a collaborator's
absorption maximum goes in (`with_measurement`); `validate` compares computed and predicted against it.

`results_block` converts records to the `results` shape smeltery's AL loop and `core_record.arm_metrics` read
(`{quantity: {name: {mean, sem, n}}, "units": {quantity: unit}}`), and `to_scored` to the proposer's history.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from pathlib import Path

from .excited import ABSORPTION_MAX_RULES, QUANTITIES, ExcitedStates, Spectrum, ferric_version
from .model import Candidate

SCHEMA = "smeltery.excited/1"
SOURCES = ("computed", "measured")
EMPTY_MEASURED = {"quantity": None, "value": None, "sem": None, "n": None, "solvent": None, "source": None}


def _num(x) -> float | None:
    """A finite float, or None: the record's one spelling of 'undefined'."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def summarize(values: Sequence[float], weights: Sequence[float] | None = None) -> dict:
    """`{mean, sem, n}` over the finite values; sem is the standard error (ddof=1), null below two samples.

    With `weights` (one per value, e.g. Boltzmann weights of conformers) the mean is the weighted mean over the finite
    values, the weights renormalized over them, and the standard error is that of a weighted mean of independent
    samples: sqrt(s_w^2 * sum(w^2)) with the reliability-weighted variance s_w^2 = sum(w (x - mean)^2) / (1 - sum(w^2)).
    Uniform weights reduce it to the unweighted result exactly. `n` stays the count of finite values; `n_eff`
    (1 / sum(w^2), the Kish effective count) is added, since a few dominant conformers leave far fewer than `n`
    independent samples. A weight that is not a finite non-negative number, or weights that sum to zero over the
    finite values, is an error."""
    if weights is None:
        xs = [float(v) for v in values if _num(v) is not None]
        n = len(xs)
        if n == 0:
            return {"mean": None, "sem": None, "n": 0}
        mean = sum(xs) / n
        if n < 2:
            return {"mean": mean, "sem": None, "n": 1}
        var = sum((x - mean) ** 2 for x in xs) / (n - 1)
        return {"mean": mean, "sem": math.sqrt(var / n), "n": n}
    if len(weights) != len(values):
        raise ValueError(f"{len(weights)} weights for {len(values)} values")
    if any(not (isinstance(w, int | float) and math.isfinite(w) and w >= 0) for w in weights):
        raise ValueError("weights must be finite non-negative numbers")
    pairs = [(float(v), float(w)) for v, w in zip(values, weights, strict=True) if _num(v) is not None]
    if not pairs:
        return {"mean": None, "sem": None, "n": 0, "n_eff": 0.0}
    total = sum(w for _, w in pairs)
    if not total > 0:
        raise ValueError("the weights of the finite values sum to zero")
    w = [wi / total for _, wi in pairs]
    xs = [x for x, _ in pairs]
    mean = sum(wi * x for wi, x in zip(w, xs, strict=True))
    sq = sum(wi * wi for wi in w)
    n_eff = 1.0 / sq
    if len(xs) < 2 or sq >= 1.0:  # one value, or one conformer holds all the weight: no spread to estimate
        return {"mean": mean, "sem": None, "n": len(xs), "n_eff": n_eff}
    var = sum(wi * (x - mean) ** 2 for wi, x in zip(w, xs, strict=True)) / (1.0 - sq)
    return {"mean": mean, "sem": math.sqrt(var * sq), "n": len(xs), "n_eff": n_eff}


def _canonical_and_key(smiles: str) -> tuple[str, str | None]:
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"unparseable SMILES: {smiles!r}")
    try:
        key = Chem.MolToInchiKey(mol) or None
    except Exception:  # noqa: BLE001 - an RDKit built without InChI: the record still has its SMILES
        key = None
    return Chem.MolToSmiles(mol), key


def _smeltery_version() -> str | None:
    try:
        from importlib.metadata import version

        return version("smeltery")
    except Exception:  # noqa: BLE001
        return None


def from_candidate(
    cand: Candidate,
    tier: ExcitedStates,
    spectra: Sequence[Spectrum] | None = None,
    *,
    parent_smiles: str | None = None,
    prediction: dict | None = None,
) -> dict:
    """The record for one candidate the tier has run on. `spectra` defaults to `tier.spectra[cand.name]`."""
    spectra = list(spectra if spectra is not None else tier.spectra.get(cand.name) or [])
    if not spectra:
        raise ValueError(f"{cand.name}: the excited-state tier has not run on it")
    weights = tier.weights.get(cand.name)
    if weights is not None and len(weights) != len(spectra):
        raise ValueError(
            f"{cand.name}: {len(spectra)} spectra but the tier weighted {len(weights)} conformers; "
            "weights never silently fall back to uniform"
        )
    smiles, key = _canonical_and_key(cand.smiles)
    from .excited import _net_charge

    return {
        "schema": SCHEMA,
        "id": key,
        "name": cand.name,
        "smiles": smiles,
        "parent_smiles": _canonical_and_key(parent_smiles)[0] if parent_smiles else None,
        "net_charge": _net_charge(smiles),
        "method_tier": tier.method_tier(),
        "geometry": {
            "source": tier.geometry_recipe(),
            "seed": tier.seed,
            "n_conformers_requested": tier.n_conformers,
            "n_conformers": len(spectra),
            **(
                {}
                if weights is None
                else {
                    "weighting": tier.conformer_weighting,
                    "temperature_K": tier.temperature_K,
                    "conformer_energies_kcal": [_num(e) for e in tier.conformer_energies.get(cand.name, [])],
                    "weights": list(weights),
                }
            ),
        },
        "excitations": {
            "energies_eV": [[_num(e) for e in s.energies_eV] for s in spectra],
            "oscillator_strengths": [[_num(f) for f in s.oscillator_strengths] for s in spectra],
        },
        "labels": {q: summarize(cand.per_pose.get(q) or [], weights) for q in QUANTITIES},
        "prediction": _check_prediction(prediction) if prediction is not None else None,
        "measured": dict(EMPTY_MEASURED),
        "units": {
            **QUANTITIES,
            "excitations.energies_eV": "eV",
            "excitations.oscillator_strengths": "dimensionless",
        },
        "provenance": {
            "ferric_version": ferric_version(),
            "smeltery_version": _smeltery_version(),
            "absorption_max_rule": ABSORPTION_MAX_RULES[tier.band],
            "window_nm": list(tier.window_nm),
            "f_bright": tier.f_bright,
        },
    }


def _check_prediction(p: dict) -> dict:
    out = {
        "quantity": p.get("quantity"),
        "mean": _num(p.get("mean")),
        "std": _num(p.get("std")),
        "model": p.get("model"),
        "iteration": p.get("iteration"),
    }
    if out["quantity"] not in QUANTITIES:
        raise ValueError(f"a prediction must name one of {sorted(QUANTITIES)}, got {out['quantity']!r}")
    return out


def with_prediction(
    rec: dict, quantity: str, mean: float, std: float, model: dict | str | None, iteration: int | None = None
) -> dict:
    """A copy of `rec` with its prediction slot filled. Refuses to overwrite one already there: the prediction is
    what the model said BEFORE the label existed, and a second one would be fit to it."""
    if rec.get("prediction") is not None:
        raise ValueError(f"{rec.get('name')}: the record already holds a prediction")
    pred = {"quantity": quantity, "mean": mean, "std": std, "model": model, "iteration": iteration}
    return {**rec, "prediction": _check_prediction(pred)}


def with_measurement(
    rec: dict,
    value: float,
    *,
    quantity: str = "lambda_max_nm",
    sem: float | None = None,
    n: int | None = None,
    solvent: str | None = None,
    source: str | None = None,
) -> dict:
    """A copy of `rec` with the lab value filled in. `solvent` matters: an azo dye's band moves tens of nm with it."""
    if quantity not in QUANTITIES:
        raise ValueError(f"a measurement must name one of {sorted(QUANTITIES)}, got {quantity!r}")
    if _num(value) is None:
        raise ValueError(f"{rec.get('name')}: a measured value must be a finite number, got {value!r}")
    measured = {
        "quantity": quantity,
        "value": float(value),
        "sem": _num(sem),
        "n": int(n) if n is not None else None,
        "solvent": solvent,
        "source": source,
    }
    return {**rec, "measured": measured}


def label(rec: dict, quantity: str, source: str = "computed") -> tuple[float | None, float | None, int]:
    """`(value, sem, n)` of `quantity` from the computed labels or the measured slot; value None when absent."""
    if source == "computed":
        row = (rec.get("labels") or {}).get(quantity) or {}
        return _num(row.get("mean")), _num(row.get("sem")), int(row.get("n") or 0)
    if source == "measured":
        m = rec.get("measured") or {}
        if m.get("quantity") != quantity:
            return None, None, 0
        return _num(m.get("value")), _num(m.get("sem")), int(m.get("n") or (1 if m.get("value") is not None else 0))
    raise ValueError(f"source must be one of {SOURCES}, got {source!r}")


def results_block(records: Iterable[dict], quantity: str, source: str = "computed") -> dict:
    """`{quantity: {name: {mean, sem, n}}, "units": {quantity: unit}}`: the `results` shape that `al._scores_for` and
    `core_record.arm_metrics(results, quantity=...)` read."""
    rows = {}
    for rec in records:
        v, s, n = label(rec, quantity, source)
        rows[rec["name"]] = {"mean": v, "sem": s, "n": n}
    return {quantity: rows, "units": {quantity: QUANTITIES.get(quantity)}}


def to_scored(records: Iterable[dict], quantity: str, *, iteration: int = 0, source: str = "computed") -> list:
    """The records as the proposer's history (`al.ScoredCandidate`)."""
    from .al import ScoredCandidate

    out = []
    for rec in records:
        v, s, n = label(rec, quantity, source)
        out.append(
            ScoredCandidate(
                smiles=rec["smiles"], name=rec["name"], score=v, uncertainty=s, n_poses=n, iteration=iteration
            )
        )
    return out


def write_jsonl(path: str | Path, records: Iterable[dict], *, append: bool = False) -> Path:
    """One record per line, keys sorted, strict JSON (a NaN is refused, not written)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w") as fh:
        for rec in records:
            if rec.get("schema") != SCHEMA:
                raise ValueError(f"not a {SCHEMA} record: {rec.get('schema')!r}")
            fh.write(json.dumps(rec, sort_keys=True, allow_nan=False) + "\n")
    return path


def read_jsonl(path: str | Path) -> list[dict]:
    out = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("schema") != SCHEMA:
            raise ValueError(f"{path}:{i}: not a {SCHEMA} record ({rec.get('schema')!r})")
        out.append(rec)
    return out


def _spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 3:
        return None

    def ranks(xs):
        order = sorted(range(len(xs)), key=lambda i: xs[i])
        r = [0.0] * len(xs)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2.0
            i = j + 1
        return r

    ra, rb = ranks(a), ranks(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=True))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return None if va == 0 or vb == 0 else cov / (va * vb)


def validate(records: Iterable[dict], quantity: str = "lambda_max_nm") -> dict:
    """Computed labels and model predictions against the measured slot, over the records that have a measurement.

    `computed`: n, mean signed error (computed - measured; the systematic offset a method tier has), MAE, Spearman
    rank correlation (does the tier ORDER the series right, whatever its offset). `predicted`: the same for the
    model's pre-calculation prediction where one is recorded. Per method tier, because pooling tiers would average
    their offsets away."""
    by_tier: dict[str, dict[str, list]] = {}
    for rec in records:
        meas, _, _ = label(rec, quantity, "measured")
        if meas is None:
            continue
        tier = (rec.get("method_tier") or {}).get("id") or "unknown"
        acc = by_tier.setdefault(tier, {"comp": [], "meas_c": [], "pred": [], "meas_p": []})
        comp, _, _ = label(rec, quantity, "computed")
        if comp is not None:
            acc["comp"].append(comp)
            acc["meas_c"].append(meas)
        p = rec.get("prediction") or {}
        if p.get("quantity") == quantity and _num(p.get("mean")) is not None:
            acc["pred"].append(float(p["mean"]))
            acc["meas_p"].append(meas)

    def stats(x: list[float], y: list[float]) -> dict:
        if not x:
            return {"n": 0, "mean_signed_error": None, "mae": None, "spearman": None}
        d = [a - b for a, b in zip(x, y, strict=True)]
        return {
            "n": len(d),
            "mean_signed_error": sum(d) / len(d),
            "mae": sum(abs(v) for v in d) / len(d),
            "spearman": _spearman(x, y),
        }

    return {
        tier: {"computed": stats(a["comp"], a["meas_c"]), "predicted": stats(a["pred"], a["meas_p"])}
        for tier, a in by_tier.items()
    }
