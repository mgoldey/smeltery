"""The active-learning proposer package behind smeltery's `al.Proposer` boundary.

A `GPProposer` (`module:obj` = `smeltery.propose:GPProposer` via `al.load_proposer`, or injected into `al.run_loop`)
enumerates a congeneric candidate pool, fits a Gaussian process on Morgan fingerprints + relative descriptors with
per-point noise from each label's SEM, and selects a batch by expected improvement with fingerprint-distance
diversity. The surrogate is swappable (`base.Surrogate`): an equivariant GNN can replace the GP and be compared
against it with `compare_surrogates`, judged with `evaluate` (calibration, cross-validation, simulated
active-learning replay), recorded with `runrecord` (content-addressed evaluation records) and tracked with `tracking`
(attestation core records mirrored to MLflow).
"""

from __future__ import annotations

from .acquisition import expected_improvement, select_batch
from .base import Surrogate
from .congeneric import CongenericReport, congeneric_pool, mcs_core_fraction
from .evaluate import CVResult, ReplayResult, compare_replays, cross_validate, predictive_metrics, replay
from .features import Features, featurize, morgan_fingerprint, tanimoto, tanimoto_distance
from .gp import GaussianProcess, TanimotoRBFKernel
from .gp_proposer import GPProposer, compare_surrogates

__all__ = [
    "CVResult",
    "ReplayResult",
    "compare_replays",
    "cross_validate",
    "predictive_metrics",
    "replay",
    "GPProposer",
    "GaussianProcess",
    "TanimotoRBFKernel",
    "Surrogate",
    "compare_surrogates",
    "congeneric_pool",
    "CongenericReport",
    "mcs_core_fraction",
    "expected_improvement",
    "select_batch",
    "Features",
    "featurize",
    "morgan_fingerprint",
    "tanimoto",
    "tanimoto_distance",
]
