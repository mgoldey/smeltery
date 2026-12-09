"""A neural surrogate: a directed message-passing network (Chemprop-style D-MPNN) deep ensemble with a heteroscedastic
loss, behind `propose.base.Surrogate`.

It is the swap-in the `Surrogate` protocol was written for: the same `fit(F, D, y, sem, smiles)` /
`predict(F, D, smiles) -> (mean, sd)` as `GaussianProcess`, so `GPProposer(surrogate=NeuralSurrogate())` uses it in the
loop, `evaluate.cross_validate` / `replay` judge it, and `tracking.track_fit` records its training. It needs PyTorch
(an optional dependency; nothing else in `smeltery.propose` imports this module).

What it learns from: the molecular GRAPH (atoms, bonds, E/Z stereo, charges), read from `smiles`, plus the relative
descriptors `D`. The fingerprint `F` is not used: the network builds its own representation.

Uncertainty is the requirement of an acquisition function, not an afterthought:

* each member predicts a mean and a log-variance and is trained on the Gaussian negative log-likelihood, so it learns
  how noisy the labels are around its own fit (aleatoric);
* each point's measured noise enters the loss as a KNOWN variance, `sem^2`, added to the learned one: a point with a
  large SEM pulls the fit less, exactly as in the GP, and the learned variance is only what the SEM does not explain;
* the ensemble's disagreement is the epistemic part. The reported `sd` is `sqrt(mean(learned var) + var(member means))`,
  in the units of `y`. It excludes the labels' own SEM (as the GP's does): `evaluate` adds that back when it scores a
  held-out label.

With tens of labels this will not beat the GP (docs/excited-state-campaign.md); it exists so that the comparison on the
collaborator's data can be made, and so that pretraining and multi-fidelity labels have somewhere to go.

Training is deterministic for a given seed on a given machine and PyTorch build (CPU); the process-wide RNG is left
as it was found. `history_` holds the learning curves (mean over members) that `tracking` stores in the history sidecar.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import torch
from rdkit import Chem
from torch import nn

ELEMENTS = ("C", "N", "O", "S", "F", "Cl", "Br", "I", "P", "B", "Si")
HYBRIDIZATIONS = (
    Chem.HybridizationType.SP,
    Chem.HybridizationType.SP2,
    Chem.HybridizationType.SP3,
)
BOND_TYPES = (
    Chem.BondType.SINGLE,
    Chem.BondType.DOUBLE,
    Chem.BondType.TRIPLE,
    Chem.BondType.AROMATIC,
)
LOGVAR_MIN, LOGVAR_MAX = -6.0, 3.0  # in standardised-target units
CHECKPOINT_VERSION = 1


def _one_hot(value, choices, other: bool = True) -> list[float]:
    vec = [float(value == c) for c in choices]
    if other:
        vec.append(float(value not in choices))
    return vec


def atom_features(atom) -> list[float]:
    return [
        *_one_hot(atom.GetSymbol(), ELEMENTS),
        *_one_hot(atom.GetTotalDegree(), (0, 1, 2, 3, 4, 5)),
        *_one_hot(atom.GetFormalCharge(), (-1, 0, 1)),
        *_one_hot(atom.GetTotalNumHs(), (0, 1, 2, 3)),
        *_one_hot(atom.GetHybridization(), HYBRIDIZATIONS),
        float(atom.GetIsAromatic()),
        float(atom.IsInRing()),
    ]


def bond_features(bond) -> list[float]:
    stereo = bond.GetStereo()
    return [
        *_one_hot(bond.GetBondType(), BOND_TYPES, other=False),
        float(bond.GetIsConjugated()),
        float(bond.IsInRing()),
        float(stereo in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOTRANS)),
        float(stereo in (Chem.BondStereo.STEREOZ, Chem.BondStereo.STEREOCIS)),
    ]


N_ATOM = len(atom_features(Chem.MolFromSmiles("C").GetAtomWithIdx(0)))
N_BOND = len(bond_features(Chem.MolFromSmiles("C=C").GetBondWithIdx(0)))


@dataclass(frozen=True)
class Graph:
    """One molecule: atom features `(n, N_ATOM)`, and the directed edges in pairs (edge `2k` is `a -> b`, `2k + 1` is
    its reverse): `src`, `dst` and bond features `(2 * bonds, N_BOND)`."""

    x: np.ndarray
    src: np.ndarray
    dst: np.ndarray
    e: np.ndarray


def graph_of(smiles: str) -> Graph:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"cannot parse SMILES {smiles!r}")
    x = np.array([atom_features(a) for a in mol.GetAtoms()], dtype=np.float32).reshape(-1, N_ATOM)
    src, dst, e = [], [], []
    for b in mol.GetBonds():
        i, j, f = b.GetBeginAtomIdx(), b.GetEndAtomIdx(), bond_features(b)
        src += [i, j]
        dst += [j, i]
        e += [f, f]
    return Graph(
        x,
        np.array(src, dtype=np.int64),
        np.array(dst, dtype=np.int64),
        np.array(e, dtype=np.float32).reshape(-1, N_BOND),
    )


@dataclass
class Batch:
    x: torch.Tensor
    src: torch.Tensor
    dst: torch.Tensor
    e: torch.Tensor
    rev: torch.Tensor
    atom_mol: torch.Tensor
    n_mol: int
    counts: torch.Tensor


def collate(graphs: Sequence[Graph]) -> Batch:
    xs, src, dst, es, rev, mol_of = [], [], [], [], [], []
    a_off = e_off = 0
    for m, g in enumerate(graphs):
        n_e = len(g.src)
        xs.append(g.x)
        src.append(g.src + a_off)
        dst.append(g.dst + a_off)
        es.append(g.e)
        rev.append((np.arange(n_e) ^ 1) + e_off)
        mol_of.append(np.full(len(g.x), m, dtype=np.int64))
        a_off += len(g.x)
        e_off += n_e
    cat = np.concatenate
    atom_mol = torch.from_numpy(cat(mol_of))
    return Batch(
        torch.from_numpy(cat(xs)),
        torch.from_numpy(cat(src)),
        torch.from_numpy(cat(dst)),
        torch.from_numpy(cat(es)),
        torch.from_numpy(cat(rev)),
        atom_mol,
        len(graphs),
        torch.bincount(atom_mol, minlength=len(graphs)).clamp(min=1).float().unsqueeze(1),
    )


class DMPNN(nn.Module):
    """Directed-edge message passing: a message along `a -> b` is the sum of messages INTO `a` except the one from `b`,
    so information never immediately echoes back. Atom states are summed from incoming edges, then mean-pooled."""

    def __init__(self, n_desc: int, hidden: int, depth: int, ffn_hidden: int, dropout: float):
        super().__init__()
        self.depth = depth
        self.hidden = hidden
        self.w_in = nn.Linear(N_ATOM + N_BOND, hidden, bias=False)
        self.w_msg = nn.Linear(hidden, hidden, bias=False)
        self.w_out = nn.Linear(N_ATOM + hidden, hidden)
        self.drop = nn.Dropout(dropout)
        self.ffn = nn.Sequential(
            nn.Linear(hidden + n_desc, ffn_hidden), nn.ReLU(), nn.Dropout(dropout), nn.Linear(ffn_hidden, 2)
        )

    def forward(self, b: Batch, desc: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        n_atoms = b.x.shape[0]

        def into(h: torch.Tensor) -> torch.Tensor:  # sum of the edge states arriving at each atom
            return torch.zeros(n_atoms, self.hidden).index_add_(0, b.dst, h)

        if len(b.src):
            h0 = torch.relu(self.w_in(torch.cat([b.x[b.src], b.e], dim=1)))
            h = h0
            for _ in range(self.depth - 1):
                h = self.drop(torch.relu(h0 + self.w_msg(into(h)[b.src] - h[b.rev])))
            m = into(h)
        else:  # a molecule with no bonds (an ion, a single atom) has no messages
            m = torch.zeros(n_atoms, self.hidden)
        atoms = self.drop(torch.relu(self.w_out(torch.cat([b.x, m], dim=1))))
        mol = torch.zeros(b.n_mol, atoms.shape[1]).index_add_(0, b.atom_mol, atoms) / b.counts
        out = self.ffn(torch.cat([mol, desc], dim=1))
        return out[:, 0], out[:, 1].clamp(LOGVAR_MIN, LOGVAR_MAX)


def nll(mu: torch.Tensor, logvar: torch.Tensor, y: torch.Tensor, known_var: torch.Tensor) -> torch.Tensor:
    """Per-point Gaussian negative log-likelihood with variance `exp(logvar) + known_var` (the measured SEM^2)."""
    var = torch.exp(logvar) + known_var
    return 0.5 * (torch.log(var) + (y - mu) ** 2 / var)


@dataclass
class NeuralSurrogate:
    """Deep ensemble of D-MPNNs. Public fields are the configuration (`tracking.identity` records them).

    `hidden`, `depth`, `ffn_hidden`, `dropout`: the network. `n_members`: ensemble size (5 is the smallest honest
    uncertainty). `epochs`, `batch_size`, `lr`, `warmup`, `weight_decay`: training (linear warmup then cosine decay).
    `val_frac`: when the set has at least `min_val_points`, that fraction (a different split per member) is held out
    for early stopping with `patience`, and the best epoch is restored; below that the full set trains for `epochs`.
    `noise_floor`: the smallest label SEM, in the units of `y`, used when a point has none or a single-conformer one
    (as `GaussianProcess.noise_floor`). `use_descriptors`: concatenate the relative descriptors `D` to the readout.
    """

    hidden: int = 300
    depth: int = 3
    ffn_hidden: int = 300
    dropout: float = 0.1
    n_members: int = 5
    epochs: int = 150
    batch_size: int = 16
    lr: float = 1e-3
    warmup: int = 10
    weight_decay: float = 1e-5
    val_frac: float = 0.15
    min_val_points: int = 40
    patience: int = 30
    noise_floor: float = 1.0
    use_descriptors: bool = True
    seed: int = 0
    #: Pretraining (`pretrain`): epochs and batch size on the large set; then `fit` fine-tunes from those weights at
    #: `finetune_lr` with `finetune_warmup` epochs of warmup, optionally with the message-passing encoder frozen.
    pretrain_epochs: int = 60
    pretrain_batch_size: int = 64
    finetune_lr: float = 3e-4
    finetune_warmup: int = 3
    freeze_encoder: bool = False
    #: Set by `fit`.
    history_: dict = field(default_factory=dict, repr=False)
    _members: list = field(default_factory=list, repr=False)
    _y_mean: float = 0.0
    _y_scale: float = 1.0
    _d_mean: np.ndarray | None = None
    _d_std: np.ndarray | None = None
    _graphs: dict = field(default_factory=dict, repr=False)
    _pre: dict | None = field(default=None, repr=False)

    # -- internals ---------------------------------------------------------------------------------------------------

    def _graph(self, smi: str) -> Graph:
        g = self._graphs.get(smi)
        if g is None:
            g = self._graphs[smi] = graph_of(smi)
        return g

    def _desc(self, D: np.ndarray, fit: bool) -> torch.Tensor:
        D = np.asarray(D, dtype=np.float64).reshape(len(D), -1)
        if not self.use_descriptors:
            return torch.zeros(len(D), 0)
        if fit:
            self._d_mean = D.mean(axis=0)
            std = D.std(axis=0)
            self._d_std = np.where(std > 0, std, 1.0)
        return torch.from_numpy(((D - self._d_mean) / self._d_std).astype(np.float32))

    def _new_net(self, n_desc: int) -> DMPNN:
        return DMPNN(n_desc, self.hidden, self.depth, self.ffn_hidden, self.dropout)

    @staticmethod
    def _lr_at(epoch: int, lr: float, epochs: int, warmup: int) -> float:
        if epoch < warmup:
            return lr * (epoch + 1) / max(1, warmup)
        t = (epoch - warmup) / max(1, epochs - warmup)
        return lr * (0.5 * (1 + math.cos(math.pi * t)) * 0.99 + 0.01)

    def _train_member(
        self,
        member: int,
        graphs,
        desc,
        yz,
        var,
        history: dict,
        *,
        epochs: int,
        lr: float,
        warmup: int,
        batch_size: int,
        init: dict | None = None,
        freeze: bool = False,
    ) -> DMPNN:
        n = len(graphs)
        rng = np.random.default_rng(self.seed * 1000 + member)
        order = rng.permutation(n)
        n_val = int(round(self.val_frac * n)) if n >= self.min_val_points and self.val_frac > 0 else 0
        val, train = order[:n_val], order[n_val:]
        with torch.random.fork_rng():
            torch.manual_seed(self.seed * 1000 + member)
            net = self._new_net(desc.shape[1])
            if init is not None:
                net.load_state_dict(init)
            if freeze:
                for layer in (net.w_in, net.w_msg, net.w_out):
                    layer.requires_grad_(False)
            params = [q for q in net.parameters() if q.requires_grad]
            opt = torch.optim.Adam(params, lr=lr, weight_decay=self.weight_decay)
            best, best_state, stale = math.inf, None, 0
            tr_curve, va_curve = [], []
            for epoch in range(epochs):
                for g in opt.param_groups:
                    g["lr"] = self._lr_at(epoch, lr, epochs, warmup)
                net.train()
                perm = rng.permutation(train)
                total = 0.0
                for i in range(0, len(perm), batch_size):
                    idx = perm[i : i + batch_size]
                    if len(idx) < 2 and len(perm) > 1:  # a batch of one has no dropout noise worth stepping on
                        continue
                    mu, lv = net(collate([graphs[j] for j in idx]), desc[idx])
                    loss = nll(mu, lv, yz[idx], var[idx]).mean()
                    opt.zero_grad()
                    loss.backward()
                    opt.step()
                    total += loss.item() * len(idx)
                tr_curve.append(total / max(1, len(perm)))
                if n_val:
                    net.eval()
                    with torch.no_grad():
                        mu, lv = net(collate([graphs[j] for j in val]), desc[val])
                        v = float(nll(mu, lv, yz[val], var[val]).mean())
                    va_curve.append(v)
                    if v < best - 1e-9:
                        best, stale = v, 0
                        best_state = {k: t.clone() for k, t in net.state_dict().items()}
                    else:
                        stale += 1
                        if stale >= self.patience:
                            break
            if best_state is not None:
                net.load_state_dict(best_state)
        history.setdefault("train_loss", []).append(tr_curve)
        if va_curve:
            history.setdefault("val_loss", []).append(va_curve)
        return net.eval()

    @staticmethod
    def _mean_curve(curves: list[list[float]]) -> list[float]:
        """Mean over members; a member that stopped early is carried at its last value."""
        length = max(len(c) for c in curves)
        return [float(np.mean([c[min(i, len(c) - 1)] for c in curves])) for i in range(length)]

    # -- Surrogate protocol ------------------------------------------------------------------------------------------

    def fit(
        self,
        F: np.ndarray,
        D: np.ndarray,
        y: np.ndarray,
        sem: np.ndarray | None = None,
        smiles: Sequence[str] | None = None,
    ) -> "NeuralSurrogate":
        if smiles is None:
            raise ValueError("NeuralSurrogate learns from the molecular graph: `smiles` is required")
        y, sem, smiles = self._check_labels(y, sem, smiles)
        pre = self._pre
        self._y_mean, self._y_scale, yz, var = self._standardize_targets(y, sem)
        graphs = [self._graph(m) for m in smiles]
        if pre is not None:  # the encoder was trained against the pretraining set's descriptor scaling: keep it
            self._d_mean, self._d_std = pre["d_mean"], pre["d_std"]
        desc = self._desc(D, fit=pre is None)
        hist: dict = {}
        lr, warmup = (self.finetune_lr, self.finetune_warmup) if pre is not None else (self.lr, self.warmup)
        self._members = [
            self._train_member(
                m,
                graphs,
                desc,
                yz,
                var,
                hist,
                epochs=self.epochs,
                lr=lr,
                warmup=warmup,
                batch_size=self.batch_size,
                init=None if pre is None else pre["members"][m % len(pre["members"])],
                freeze=pre is not None and self.freeze_encoder,
            )
            for m in range(self.n_members)
        ]
        self.history_ = {k: self._mean_curve(v) for k, v in hist.items()}
        return self

    def _check_labels(self, y, sem, smiles) -> tuple[np.ndarray, np.ndarray | None, list[str]]:
        if smiles is None:
            raise ValueError("NeuralSurrogate learns from the molecular graph: `smiles` is required")
        y = np.asarray(y, dtype=np.float64).ravel()
        if len(y) == 0:
            raise ValueError("cannot fit on no points")
        if len(smiles) != len(y):
            raise ValueError(f"{len(smiles)} SMILES for {len(y)} labels")
        return y, sem, list(smiles)

    def _standardize_targets(self, y: np.ndarray, sem) -> tuple[float, float, torch.Tensor, torch.Tensor]:
        """`(mean, scale, standardised y, known variance)`. The SEM is floored at `noise_floor` and rescaled with y."""
        n = len(y)
        mean = float(y.mean())
        spread = float(y.std()) if n > 1 else 0.0
        scale = spread if spread > 0 else 1.0
        yz = torch.from_numpy(((y - mean) / scale).astype(np.float32))
        if sem is None:
            s = np.full(n, self.noise_floor)
        else:
            s = np.asarray(sem, dtype=np.float64).ravel()
            s = np.where(np.isfinite(s) & (s > self.noise_floor), s, self.noise_floor)
        return mean, scale, yz, torch.from_numpy(((s / scale) ** 2).astype(np.float32))

    # -- pretraining ---------------------------------------------------------------------------------------------------

    def pretrain(
        self,
        smiles: Sequence[str],
        y: Sequence[float],
        sem: Sequence[float] | None = None,
        D: np.ndarray | None = None,
        *,
        data_sha256: str | None = None,
    ) -> "NeuralSurrogate":
        """Train the ensemble on a LARGE labelled set first (public absorption data, a cheap method tier), then keep
        the weights: the next `fit` starts every member from them and fine-tunes on the small target set at
        `finetune_lr`. `D` is the descriptor block the target set will use (None only with `use_descriptors=False`).
        Calling it again replaces the pretraining. Hold the target molecules OUT of this set, or an evaluation of the
        fine-tuned model is contaminated: `pretrain_overlap` counts them, `tracking` records the count.

        `y` need not share the target's offset or units (fine-tuning re-standardises and moves the head), but it must be
        the same property, or the encoder learns the wrong thing."""
        y_arr, sem_arr, smi = self._check_labels(y, sem, smiles)
        if self.use_descriptors and D is None:
            raise ValueError("pretrain needs the descriptor block `D` (or use_descriptors=False)")
        if D is None:
            D = np.zeros((len(smi), 0))
        mean, scale, yz, var = self._standardize_targets(y_arr, sem_arr)
        graphs = [self._graph(m) for m in smi]
        desc = self._desc(D, fit=True)
        hist: dict = {}
        nets = [
            self._train_member(
                m,
                graphs,
                desc,
                yz,
                var,
                hist,
                epochs=self.pretrain_epochs,
                lr=self.lr,
                warmup=self.warmup,
                batch_size=self.pretrain_batch_size,
            )
            for m in range(self.n_members)
        ]
        canon = sorted({Chem.MolToSmiles(Chem.MolFromSmiles(m)) for m in smi})
        self._pre = {
            "members": [{k: t.clone() for k, t in n.state_dict().items()} for n in nets],
            "d_mean": self._d_mean,
            "d_std": self._d_std,
            "n_desc": desc.shape[1],
            "info": {
                "n_points": len(smi),
                "epochs": self.pretrain_epochs,
                "data_sha256": data_sha256,
                "y_mean": mean,
                "y_scale": scale,
                "final_train_loss": float(np.mean([c[-1] for c in hist["train_loss"]])),
            },
            "smiles": canon,
        }
        self._members = []  # a pretrained model is not a fitted one
        self.history_ = {k: self._mean_curve(v) for k, v in hist.items()}
        return self

    def lineage(self) -> dict | None:
        """What this model was pretrained on (None when it was not): enough to tie a fine-tuned model to its source."""
        return None if self._pre is None else dict(self._pre["info"])

    def pretrain_overlap(self, smiles: Sequence[str]) -> int:
        """How many of `smiles` (canonicalised) are in the pretraining set: nonzero means an evaluation on them is
        contaminated."""
        if self._pre is None:
            return 0
        seen = set(self._pre["smiles"])
        return sum(1 for m in smiles if Chem.MolToSmiles(Chem.MolFromSmiles(m)) in seen)

    def predict(
        self, F: np.ndarray, D: np.ndarray, smiles: Sequence[str] | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        if smiles is None:
            raise ValueError("NeuralSurrogate learns from the molecular graph: `smiles` is required")
        if not self._members:  # the prior: nothing is known, so say so with a wide sd rather than a number
            return np.zeros(len(smiles)), np.full(len(smiles), 1.0)
        graphs = [self._graph(m) for m in smiles]
        desc = self._desc(D, fit=False)
        mus, vars_ = [], []
        with torch.no_grad():
            for net in self._members:
                mu, lv = net(collate(graphs), desc)
                mus.append(mu.numpy().astype(np.float64))
                vars_.append(np.exp(lv.numpy().astype(np.float64)))
        mus, vars_ = np.array(mus), np.array(vars_)
        mean = self._y_mean + self._y_scale * mus.mean(axis=0)
        var = vars_.mean(axis=0) + (mus.var(axis=0, ddof=1) if len(mus) > 1 else 0.0)
        return mean, np.maximum(self._y_scale * np.sqrt(var), 1e-9)

    # -- checkpoints -------------------------------------------------------------------------------------------------

    def save(self, path: str | Path) -> Path:
        """Write the fitted ensemble (weights, scalers, configuration) to one file; `NeuralSurrogate.load` restores it
        to predict identically."""
        if not self._members and self._pre is None:
            raise ValueError("nothing to save: the surrogate is neither fitted nor pretrained")
        config = {k: getattr(self, k) for k in _CONFIG_FIELDS}
        torch.save(
            {
                "version": CHECKPOINT_VERSION,
                "config": config,
                "y_mean": self._y_mean,
                "y_scale": self._y_scale,
                "d_mean": self._d_mean,
                "d_std": self._d_std,
                "n_desc": 0 if not self.use_descriptors else len(self._d_mean),  # the encoder's descriptor width
                "members": [m.state_dict() for m in self._members],
                "history": self.history_,
                "pre": self._pre,
            },
            path,
        )
        return Path(path)

    @classmethod
    def load(cls, path: str | Path) -> "NeuralSurrogate":
        blob = torch.load(path, weights_only=False)
        if blob.get("version") != CHECKPOINT_VERSION:
            raise ValueError(f"checkpoint version {blob.get('version')!r} is not {CHECKPOINT_VERSION}")
        self = cls(**blob["config"])
        self._y_mean, self._y_scale = blob["y_mean"], blob["y_scale"]
        self._d_mean, self._d_std = blob["d_mean"], blob["d_std"]
        self.history_ = blob["history"]
        self._pre = blob.get("pre")
        for state in blob["members"]:
            net = self._new_net(blob["n_desc"])
            net.load_state_dict(state)
            self._members.append(net.eval())
        return self


_CONFIG_FIELDS = (
    "hidden",
    "depth",
    "ffn_hidden",
    "dropout",
    "n_members",
    "epochs",
    "batch_size",
    "lr",
    "warmup",
    "weight_decay",
    "val_frac",
    "min_val_points",
    "patience",
    "noise_floor",
    "use_descriptors",
    "seed",
    "pretrain_epochs",
    "pretrain_batch_size",
    "finetune_lr",
    "finetune_warmup",
    "freeze_encoder",
)
