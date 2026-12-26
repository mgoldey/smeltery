"""From two geometries to a first guess at the transition state between them.

`interpolate` lays images between two geometries so that their interatomic distances change evenly (the image dependent
pair potential: S. Smidstrup, A. Pedersen, K. Stokbro, H. Jonsson, J. Chem. Phys. 140, 214106 (2014)), which keeps
atoms from passing through each other as a straight line lets them. `settle` lets the images slide down onto the
reaction path under a method's forces (a nudged elastic band with the improved tangent: G. Henkelman, H. Jonsson,
J. Chem. Phys. 113, 9978 (2000)) until the highest one stops falling. `climb` then crosses the top once more in small
steps, relaxing everything but the bonds being made and broken, and its highest point is the guess.

The band is a guess, not an answer. It stops long before its forces vanish, because a saddle search finishes from
there in a few steps with second derivatives, and only that search and the walk down from it (`reaction`) say what the
transition state is and what it connects.

numpy only: the caller supplies `forces(coords) -> (energy, gradient)`. Angstrom, Hartree, Hartree/Angstrom.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

Forces = Callable[[np.ndarray], tuple[float, np.ndarray]]
#: Spring between neighbouring images (Hartree/Angstrom^2): it only spaces them out along the path.
SPRING = 0.1
#: The longest move of any one atom in one round (Angstrom).
STEP = 0.15
#: The highest image has stopped falling when `PATIENCE` rounds in a row took less than this off it (Hartree;
#: 1 kcal/mol).
FALL, PATIENCE = 1.6e-3, 3
#: `climb`: the steps from the image before the top of the band to the one after it.
SCAN = 8
#: `relax_held`: the springs on the held distances (Hartree/Angstrom^2), and the largest force left when it is done
#: (Hartree/Angstrom).
HOLD, SETTLED = 2.0, 0.01
#: `stiffness`: a bond's spring, the floor under every direction, and the extra along the path (Hartree/Angstrom^2).
BOND, FLOOR, ALONG = 4.0, 0.25, 0.5


def superpose(moving: np.ndarray, onto: np.ndarray) -> np.ndarray:
    """`moving` turned and shifted onto `onto` (least squares, no reflection). Atoms are matched by index."""
    a, b = moving - moving.mean(0), onto - onto.mean(0)
    u, _, vt = np.linalg.svd(a.T @ b)
    u[:, -1] *= np.sign(np.linalg.det(u @ vt))
    return a @ (u @ vt) + onto.mean(0)


def interpolate(start: np.ndarray, end: np.ndarray, n: int) -> list[np.ndarray]:
    """`n` geometries from `start` to `end`, both included; `end` comes back superposed on `start`."""
    end = superpose(end, start)
    i, j = np.triu_indices(len(start), 1)
    d0 = np.linalg.norm(start[i] - start[j], axis=1)
    d1 = np.linalg.norm(end[i] - end[j], axis=1)
    images = [start + (end - start) * t for t in np.linspace(0.0, 1.0, n)]
    for k in range(1, n - 1):
        images[k] = _match_distances(images[k], d0 + (d1 - d0) * k / (n - 1), i, j)
    return images


def _match_distances(x: np.ndarray, want: np.ndarray, i: np.ndarray, j: np.ndarray) -> np.ndarray:
    """The geometry near `x` whose distances are closest to `want`, short ones first (weights 1/d^4): damped least
    squares (Levenberg-Marquardt)."""
    root, rows = 1.0 / want**2, np.arange(len(i))

    def off(y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        v = y[i] - y[j]
        d = np.maximum(np.linalg.norm(v, axis=1), 1e-6)
        return root * (d - want), v, d

    y, damp = x.copy(), 1e-2
    r, v, d = off(y)
    for _ in range(200):
        jac = np.zeros((len(i), *y.shape))
        pull = (root / d)[:, None] * v
        jac[rows, i], jac[rows, j] = pull, -pull
        flat = jac.reshape(len(i), -1)
        step = np.linalg.solve(flat.T @ flat + damp * np.eye(y.size), -flat.T @ r).reshape(y.shape)
        new = off(y + step)
        if (new[0] ** 2).sum() < (r**2).sum():
            y, (r, v, d), damp = y + step, new, max(damp / 3, 1e-9)
            if np.abs(step).max() < 1e-5:
                break
        else:
            damp *= 4
            if damp > 1e6:
                break
    return superpose(y, x)


@dataclass
class Band:
    images: list[np.ndarray]
    energies: list[float]
    rounds: int

    @property
    def top(self) -> int:
        """The highest image between the two ends."""
        return 1 + int(np.argmax(self.energies[1:-1]))

    @property
    def guess(self) -> np.ndarray:
        """The geometry at the top of the parabola through the highest image and its two neighbours."""
        k = self.top
        lo, mid, hi = self.energies[k - 1 : k + 2]
        bend = lo - 2 * mid + hi
        t = 0.0 if bend >= 0 else float(np.clip(0.5 * (lo - hi) / bend, -0.5, 0.5))
        other = self.images[k + 1] if t > 0 else self.images[k - 1]
        return self.images[k] + abs(t) * (superpose(other, self.images[k]) - self.images[k])


def tangent(images: list[np.ndarray], e: list[float], k: int) -> np.ndarray:
    """The path's direction at image `k`: towards the higher neighbour, and a blend of both at a top or bottom."""
    ahead, behind = images[k + 1] - images[k], images[k] - images[k - 1]
    up, down = e[k + 1], e[k - 1]
    if up > e[k] > down:
        t = ahead
    elif up < e[k] < down:
        t = behind
    else:
        big, small = sorted((abs(up - e[k]), abs(down - e[k])), reverse=True)
        t = ahead * big + behind * small if up > down else ahead * small + behind * big
    return t / np.linalg.norm(t)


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


def settle(images: list[np.ndarray], forces: Forces, ends: tuple[float, float], rounds: int, reach: np.ndarray) -> Band:
    """Slide a band down onto the path: at most `rounds` rounds, each one force on every image between the ends (whose
    energies are `ends`), stopping when the highest image has stopped falling. Returns the band as it stood when its
    highest image was lowest."""
    images = [np.array(x) for x in images]
    inner = range(1, len(images) - 1)
    energies = [ends[0], *[0.0] * len(inner), ends[1]]
    best, mark, waited = Band(images, energies, 0), float("inf"), 0
    for done in range(1, rounds + 1):
        grads = {}
        for k in inner:
            energies[k], grads[k] = forces(images[k])
        now = Band([x.copy() for x in images], list(energies), done)
        height = energies[now.top]
        if best.rounds == 0 or height < best.energies[best.top]:
            best = now
        if height < mark - FALL:
            mark, waited = height, 0
        else:
            waited += 1
            if waited >= PATIENCE:
                break
        moved = {}
        for k in inner:
            t = tangent(images, energies, k)
            gap = np.linalg.norm(images[k + 1] - images[k]) - np.linalg.norm(images[k] - images[k - 1])
            f = -(grads[k] - float((grads[k] * t).sum()) * t) + SPRING * gap * t
            h = stiffness(images[k], reach) + ALONG * np.outer(t, t)
            step = np.linalg.solve(h, f.ravel()).reshape(f.shape)
            longest = float(np.max(np.linalg.norm(step, axis=1)))
            moved[k] = images[k] + step * min(1.0, STEP / max(longest, 1e-12))
        for k, x in moved.items():
            images[k] = x
    return best


def climb(band: Band, pairs: list[tuple[int, int]], forces: Forces, reach: np.ndarray, rounds: int) -> np.ndarray:
    """The geometry to search from: the highest point of a relaxed scan over the top of the band.

    A band with few images can step over a narrow barrier. Its highest image then has the right distance between the
    parts that meet but the wrong bonds inside them (150 kcal/mol too high for a Diels-Alder reaction), and a saddle
    search from there wanders. So the top is crossed again the way it is done by hand: from the image before it to the
    image after it, the bonds being made and broken (`pairs`) are moved in small steps and everything else relaxes
    around them (at most `rounds` forces a step), each step starting from the last one's geometry. It stops once the
    energy has fallen twice in a row."""
    i, j = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])

    def lengths(x: np.ndarray) -> np.ndarray:
        return np.linalg.norm(x[i] - x[j], axis=1)

    before, top, after = (lengths(band.images[band.top + k]) for k in (-1, 0, 1))
    half = SCAN // 2
    wants = [before + (top - before) * k / half for k in range(half)]
    wants += [top + (after - top) * k / half for k in range(half + 1)]
    x, best, falls = band.images[band.top - 1], (-np.inf, band.guess), 0
    last = -np.inf
    for want in wants:
        energy, x = relax_held(x, pairs, want, forces, reach, rounds)
        if energy > best[0]:
            best = (energy, x)
        falls = falls + 1 if energy < last else 0
        if falls == 2:
            break
        last = energy
    return best[1]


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
