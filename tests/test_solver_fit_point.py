"""fit_point is the plain-float twin of the array solver; they must agree."""

import hashlib
import math
import random

import numpy as np

from sextant import solver_numpy


def test_fit_point_matches_the_array_solver():
    rng = np.random.default_rng(1)
    for case in range(200):
        n = int(rng.integers(3, 14))
        px, py = rng.uniform(0, 15, n), rng.uniform(0, 15, n)
        tx, ty = rng.uniform(1, 14, 2)
        pr = np.hypot(px - tx, py - ty) * rng.lognormal(0, 0.3, n)
        pr[rng.random(n) < 0.15] *= 3
        sw = 1 / (1 + pr)
        # Every other case is unbounded, as trilaterate() is without a floor outline.
        bounds = ([0.0, 0.0], [15.0, 15.0]) if case % 2 else ([-np.inf] * 2, [np.inf] * 2)
        starts = [(px.mean(), py.mean()), (px[0], py[0]), (0.0, 0.0)]

        def fun(X):
            return sw * (np.hypot(px - X[0], py - X[1]) - pr)

        def jac(X):
            dx, dy = X[0] - px, X[1] - py
            d = np.maximum(np.hypot(dx, dy), 1e-9)
            return np.column_stack((sw * dx / d, sw * dy / d))

        want = solver_numpy.least_squares_bounded_soft_l1(
            fun, starts[0], jac, bounds, f_scale=0.3, extra_starts=starts[1:]
        )
        got = solver_numpy.fit_point(
            px.tolist(), py.tolist(), pr.tolist(), sw.tolist(), starts[0], bounds, 0.3, extra_starts=starts[1:]
        )
        assert got.success == want.success
        assert abs(got.cost - want.cost) < 1e-9
        np.testing.assert_allclose(got.x, want.x, atol=1e-5)


def test_fit_point_survives_nan_and_overflow():
    bad = solver_numpy.fit_point([0.0, 1.0, float("nan")], [0.0, 1.0, 2.0], [1.0] * 3, [1.0] * 3, (0.5, 0.5), ([0, 0], [5, 5]), 0.3)
    assert not bad.success
    solver_numpy.fit_point([0.0, 1e200, 3.0], [0.0, 1.0, 1e200], [1.0] * 3, [1e150] * 3, (0.5, 0.5), ([-1e300] * 2, [1e300] * 2), 0.3)


def test_fit_point_results_are_pinned_to_the_bit():
    """A faster fit_point must be the same arithmetic in the same order: 300
    seeded fits, every position, cost and evaluation count, down to the last bit.
    If a change is meant to move the answers, measure it in a replay and re-pin."""
    rng = random.Random(3)
    out = []
    for case in range(300):
        n = rng.randint(3, 20)
        px = [rng.uniform(0, 1200) for _ in range(n)]
        py = [rng.uniform(0, 800) for _ in range(n)]
        tx, ty = rng.uniform(0, 1200), rng.uniform(0, 800)
        pr = [math.hypot(x - tx, y - ty) * rng.lognormvariate(0, 0.3) * (3 if rng.random() < 0.15 else 1) for x, y in zip(px, py)]
        if case % 7 == 0:
            pr[0] = 0.0                                    # a thing at the proxy
        sw = [math.sqrt(rng.choice([0.3, 1.0]) / max(r, 30.0) ** 2) for r in pr]
        bounds = ([0.0, 0.0], [1200.0, 800.0]) if case % 2 else ([-math.inf] * 2, [math.inf] * 2)
        starts = [(sum(px) / n, sum(py) / n), (px[0], py[0]), (tx + 40.0, ty - 40.0)][: 1 + case % 3]
        xtol = 1e-5 if case % 4 else 1e-8
        budget = (200, 200, 200, 0, 1, 2, 5)[case % 7]        # a few run out of iterations
        r = solver_numpy.fit_point(
            px, py, pr, sw, starts[0], bounds, 60.0, extra_starts=starts[1:], max_iter=budget, xtol=xtol
        )
        out.append(f"{r.x[0].hex()} {r.x[1].hex()} {float(r.cost).hex()} {r.success} {r.nfev}")
    assert hashlib.sha1("\n".join(out).encode()).hexdigest() == PINNED_FITS


PINNED_FITS = "81b9dd76dc6886c979ae87ee4417c0e6e39ae9fc"
