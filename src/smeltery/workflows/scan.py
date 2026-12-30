"""From a reactant and a product to a first guess at the transition state between them, by a relaxed scan.

The bonds that are made or broken are driven from their lengths in the reactant to their lengths in the product in
small steps, and at each step everything else relaxes around them. The highest point is the guess. This is what is done
by hand, except for how several bonds are kept in step: each length follows its Pauling bond order, exp((r0 - r) / 0.3
Angstrom) (L. Pauling, J. Am. Chem. Soc. 69, 542 (1947)), and the orders all move together from one end to the other.
Halfway through a proton's transfer both of its bonds are then about 0.2 Angstrom long of a full one, where a straight
line between the two ends would leave the proton far from both.

The guess is not an answer: a saddle search finishes from it with second derivatives, and only that search and the walk
down from it (`reaction`) say what the transition state is and what it connects.

numpy only: the caller supplies `forces(coords) -> (energy, gradient)`. Angstrom, Hartree, Hartree/Angstrom.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

Forces = Callable[[np.ndarray], tuple[float, np.ndarray]]
#: How fast a bond order falls with length (Angstrom).
DECAY = 0.3
#: One step of the scan: the most the orders may change, and the most any driven length may (Angstrom).
ORDER_STEP, LENGTH_STEP = 0.1, 0.2
#: The scan is over the top once it has fallen this far below it (Hartree; 5 kcal/mol). Less can be the ends letting
#: go of each other's surface on the way in.
OVER = 8e-3
#: `relax_held`: the springs on the driven lengths (Hartree/Angstrom^2), the largest force left when it is done
#: (Hartree/Angstrom), and the longest move of any one atom in one step (Angstrom).
HOLD, SETTLED, STEP = 2.0, 0.01, 0.15
#: `stiffness`: a bond's spring, and the floor under every direction (Hartree/Angstrom^2).
BOND, FLOOR = 4.0, 0.25


@dataclass
class Scan:
    #: The geometry at each step, the reactant first, and its energy without the springs that drove it.
    images: list[np.ndarray]
    energies: list[float]

    @property
    def top(self) -> int:
        """The highest point after the reactant."""
        return 1 + int(np.argmax(self.energies[1:]))

    @property
    def guess(self) -> np.ndarray:
        return self.images[self.top]


def lengths_between(start: np.ndarray, end: np.ndarray) -> list[np.ndarray]:
    """The driven lengths at every step after the first, from `start` to `end`: bond orders in step with each other,
    and no step longer than the two limits."""
    bonded = np.minimum(start, end)
    a, b = np.exp((bonded - start) / DECAY), np.exp((bonded - end) / DECAY)

    def at(s: float) -> np.ndarray:
        return bonded - DECAY * np.log(a + s * (b - a))

    out, s, here = [], 0.0, start
    while s < 1.0:
        step = min(ORDER_STEP, 1.0 - s)
        while np.abs(at(s + step) - here).max() > LENGTH_STEP:
            step /= 1.5
        s = 1.0 if 1.0 - (s + step) < 1e-9 else s + step
        here = at(s)
        out.append(here)
    return out


def scan(
    start: np.ndarray, end: np.ndarray, pairs: list[tuple[int, int]], energy: float, forces: Forces, reach, rounds: int
) -> Scan:
    """Drive `pairs` from `start` (whose energy is `energy`) to their lengths in `end`, at most `rounds` forces a
    step, until the energy has clearly fallen from its top."""
    i, j = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    images, energies = [np.array(start)], [energy]
    first, last = (np.linalg.norm(x[i] - x[j], axis=1) for x in (start, end))
    for want in lengths_between(first, last):
        e, x = relax_held(images[-1], pairs, want, forces, reach, rounds)
        images.append(x)
        energies.append(e)
        if e < max(energies) - OVER:
            break
    return Scan(images, energies)


def stiffness(x: np.ndarray, reach: np.ndarray) -> np.ndarray:
    """A guess at the second derivatives (3N x 3N): a spring along every pair, a bond's where the atoms are bonded and
    fading with distance (`reach`: each pair's summed covalent radii), on a floor. Dividing a force by it makes one
    step about right for a bond's stretch and for the slide of a whole molecule alike."""
    n = len(x)
    h = FLOOR * np.eye(3 * n)
    for i in range(n):
        for j in range(i):
            v = x[i] - x[j]
            r = max(float(np.linalg.norm(v)), 1e-6)
            k = BOND * min(1.0, float(np.exp(-3.0 * (r / reach[i, j] - 1.0)))) * np.outer(v, v) / r**2
            a, b = slice(3 * i, 3 * i + 3), slice(3 * j, 3 * j + 3)
            h[a, a] += k
            h[b, b] += k
            h[a, b] -= k
            h[b, a] -= k
    return h


def relax_held(
    x: np.ndarray, pairs: list[tuple[int, int]], want: np.ndarray, forces: Forces, reach: np.ndarray, rounds: int
) -> tuple[float, np.ndarray]:
    """Relax `x` while stiff springs pull the distances of `pairs` to `want`, in at most `rounds` forces: the energy
    without the springs, and the geometry."""
    i, j = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])

    def held(y: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        energy, g = forces(y)
        g = g.copy()
        v = y[i] - y[j]
        d = np.linalg.norm(v, axis=1)
        pull = (HOLD * (d - want) / d)[:, None] * v
        np.add.at(g, i, pull)
        np.add.at(g, j, -pull)
        return energy + 0.5 * HOLD * float(((d - want) ** 2).sum()), g, v / d[:, None]

    at, longest = np.array(x), STEP
    energy, g, along = held(at)
    for _ in range(rounds - 1):
        if np.abs(g).max() < SETTLED:
            break
        h = stiffness(at, reach)
        for a, b, u in zip(i, j, along, strict=True):
            row = np.zeros_like(at)
            row[a], row[b] = u, -u
            h += HOLD * np.outer(row, row)
        step = np.linalg.solve(h, -g.ravel()).reshape(at.shape)
        step *= min(1.0, longest / max(float(np.max(np.linalg.norm(step, axis=1))), 1e-12))
        new = held(at + step)
        if new[0] < energy:
            at, (energy, g, along), longest = at + step, new, min(STEP, 1.5 * longest)
        else:  # too far: the same way again, less of it
            longest = 0.3 * float(np.max(np.linalg.norm(step, axis=1)))
    off = np.linalg.norm(at[i] - at[j], axis=1) - want
    return energy - 0.5 * HOLD * float((off**2).sum()), at
