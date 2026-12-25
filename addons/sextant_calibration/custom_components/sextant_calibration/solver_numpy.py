"""
Pure-numpy replacement for the one scipy call in the trilateration hot path.

`trilaterate()` asks scipy for a bounded, robustly-weighted least-squares fit of
a SINGLE 2-D point:

    least_squares(residual, x0, jac=..., bounds=(lo, hi),
                  method="trf", loss="soft_l1", f_scale=F)

scipy is a ~100MB dependency for that. With only two free parameters the
problem is small enough to solve directly:

* **soft_l1** is Iteratively Reweighted Least Squares. scipy minimises
  ``sum rho(z)`` with ``z = (f / f_scale)**2`` and
  ``rho(z) = 2 * (sqrt(1 + z) - 1)``. Differentiating gives a per-residual
  weight ``rho'(z) = 1 / sqrt(1 + z)``, so each iteration is an ordinary
  weighted least-squares solve with residuals scaled by ``sqrt(rho'(z))``.
* **bounds** on two independent parameters are a clip, not a constrained
  program — there is no coupling for a trust region to reconcile.
* the caller already supplies an **analytic Jacobian**, so no finite
  differencing is needed.

The result is Levenberg-Marquardt with IRLS reweighting and projection onto the
box. Not a general replacement for `least_squares` — it exists only to serve
this call site, and `tools/solver_bench.py` measures it against scipy on the
real floorplan geometry before anything is switched over.
"""

from __future__ import annotations

import math

import numpy as np

# Floor for the distance a Jacobian row divides by: a fit sitting exactly on a
# receiver has no direction, and a NaN there would poison the whole step.
_JAC_MIN_DIST = 1e-9


class SolverResult:
    """The subset of scipy's OptimizeResult that `trilaterate()` reads."""

    __slots__ = ("x", "success", "nfev", "cost")

    def __init__(self, x, success, nfev, cost):
        self.x = x
        self.success = success
        self.nfev = nfev
        self.cost = cost


def _soft_l1_weights(f, f_scale):
    """IRLS weights for scipy's soft_l1 loss: rho'(z) with z = (f/f_scale)^2."""
    z = (f / f_scale) ** 2
    return 1.0 / np.sqrt(1.0 + z)


def _soft_l1_cost(f, f_scale):
    """scipy's reported cost: 0.5 * sum(f_scale^2 * rho(z)); plain least squares at f_scale = inf."""
    if not np.isfinite(f_scale):
        return 0.5 * float(np.sum(f * f))
    z = (f / f_scale) ** 2
    return 0.5 * float(np.sum(f_scale**2 * 2.0 * (np.sqrt(1.0 + z) - 1.0)))


def least_squares_bounded_soft_l1(
    fun,
    x0,
    jac,
    bounds,
    f_scale=1.0,
    max_iter=200,
    xtol=1e-8,
    ftol=1e-8,
    extra_starts=None,
):
    """
    Minimise the soft_l1 loss of ``fun`` over a box, starting at ``x0``.

    Drop-in for the single `least_squares(..., method="trf", loss="soft_l1")`
    call in `trilaterate()`. Returns a `SolverResult` exposing `.x` and
    `.success`.

    ``extra_starts`` supplies additional starting points. With gross outliers
    present the robust objective is multi-modal, and a single descent from the
    centroid can settle in a much worse basin than scipy's trust region finds
    (measured at up to 246x the final cost before this was added). Each start
    is solved independently and the lowest-cost result wins; at two parameters
    the extra solves are cheap.

    Levenberg-Marquardt: solve ``(J'WJ + lambda*diag(J'WJ)) dx = -J'Wf`` each
    iteration, accept the step if the robust cost drops (shrinking lambda) and
    reject it otherwise (growing lambda). The step is clipped to the box before
    evaluation, so iterates stay feasible throughout rather than being repaired
    at the end.
    """
    lo, hi = bounds
    lo = np.asarray(lo, dtype=float)
    hi = np.asarray(hi, dtype=float)

    starts = [np.asarray(x0, dtype=float)]
    if extra_starts is not None:
        starts.extend(np.asarray(s, dtype=float) for s in extra_starts)

    best = None
    for start in starts:
        r = _solve_from(fun, start, jac, lo, hi, f_scale, max_iter, xtol, ftol)
        if best is None or (r.cost < best.cost and np.isfinite(r.cost)):
            best = r
    return best


def _solve_from(fun, x0, jac, lo, hi, f_scale, max_iter, xtol, ftol):
    """One Levenberg-Marquardt descent from a single starting point."""
    x = np.clip(np.asarray(x0, dtype=float), lo, hi)
    f = np.asarray(fun(x), dtype=float)
    nfev = 1
    cost = _soft_l1_cost(f, f_scale)

    lam = 1e-3
    success = False

    for _ in range(max_iter):
        J = np.asarray(jac(x), dtype=float)
        w = _soft_l1_weights(f, f_scale)
        # Fold the robust weight into both sides: minimising ||sqrt(w)*f||^2
        # locally is the IRLS surrogate for the soft_l1 objective.
        sw = np.sqrt(w)
        Jw = J * sw[:, None]
        fw = f * sw

        JTJ = Jw.T @ Jw
        g = Jw.T @ fw

        if not np.all(np.isfinite(JTJ)) or not np.all(np.isfinite(g)):
            break

        # Gradient small enough: converged.
        if np.linalg.norm(g) <= ftol * max(1.0, abs(cost)):
            success = True
            break

        stepped = False
        for _ in range(30):  # lambda search
            A = JTJ + lam * np.diag(np.maximum(np.diag(JTJ), 1e-12))
            try:
                dx = np.linalg.solve(A, -g)
            except np.linalg.LinAlgError:
                lam *= 10.0
                continue

            x_new = np.clip(x + dx, lo, hi)
            f_new = np.asarray(fun(x_new), dtype=float)
            nfev += 1
            cost_new = _soft_l1_cost(f_new, f_scale)

            if np.isfinite(cost_new) and cost_new < cost:
                dx_eff = x_new - x
                x, f, cost = x_new, f_new, cost_new
                lam = max(lam * 0.3, 1e-12)
                stepped = True
                # Converged when the accepted step stops moving the point.
                if np.linalg.norm(dx_eff) <= xtol * (1.0 + np.linalg.norm(x)):
                    success = True
                break

            lam *= 10.0
            if lam > 1e12:
                break

        if not stepped:
            # No downhill step exists within the box: a local minimum, which
            # for this problem is the answer rather than a failure.
            success = True
            break
        if success:
            break
    else:
        # Iteration budget exhausted. The cost decreased monotonically, so x is
        # a valid minimiser even if unpolished - treat it as success when the
        # PROJECTED gradient is small (components pushing into an active bound
        # cannot be reduced and must not count against convergence). Returning
        # failure here merely discards a usable fit: measured at 10% of solves
        # against scipy, all in this branch.
        try:
            J = np.asarray(jac(x), dtype=float)
            w = _soft_l1_weights(f, f_scale)
            sw = np.sqrt(w)
            g = (J * sw[:, None]).T @ (f * sw)
            at_lo = np.isclose(x, lo)
            at_hi = np.isclose(x, hi)
            gp = np.where((at_lo & (g > 0)) | (at_hi & (g < 0)), 0.0, g)
            success = bool(np.linalg.norm(gp) <= 1e-4 * max(1.0, abs(cost)))
        except Exception:  # noqa: BLE001 - diagnostics only, never fatal
            success = False

    return SolverResult(x=x, success=success, nfev=nfev, cost=cost)


def fit_point(px, py, pr, sqrt_w, x0, bounds, f_scale, extra_starts=(), max_iter=200, xtol=1e-8, ftol=1e-8):
    """
    `least_squares_bounded_soft_l1` for the one problem `trilaterate()` poses.

    The residual is fixed, ``sqrt_w[i] * (|X - p[i]| - pr[i])``, so it and its
    Jacobian are written out here in plain floats over plain lists. With a
    dozen receivers and two unknowns every numpy call is almost all overhead:
    this measured 7x faster than the array version on the same fits, to within
    a micrometre. Same algorithm, step for step, as `_solve_from`; the test
    suite holds the two together.
    """
    (lox, loy), (hix, hiy) = bounds
    fs2 = f_scale * f_scale

    pts = list(zip(px, py, pr, sqrt_w))
    hypot, sqrt = math.hypot, math.sqrt

    def evaluate(x, y):
        """The cost, and J'WJ (a, b, d) with J'Wf (g0, g1), at one point. One pass over
        the points: a step that is taken needs both, and they share the distance and its root."""
        c = a = b = d = g0 = g1 = 0.0
        for pxi, pyi, pri, swi in pts:
            dx = x - pxi
            dy = y - pyi
            dist = hypot(dx, dy)
            f = swi * (dist - pri)
            root = sqrt(1.0 + f * f / fs2)
            c += root - 1.0
            w = 1.0 / root
            if dist < _JAC_MIN_DIST:
                dist = _JAC_MIN_DIST
            jx = swi * dx / dist
            jy = swi * dy / dist
            a += w * jx * jx
            b += w * jx * jy
            d += w * jy * jy
            g0 += w * jx * f
            g1 += w * jy * f
        return fs2 * c, (a, b, d, g0, g1)

    best = None
    for sx, sy in (x0, *extra_starts):
        x = min(max(float(sx), lox), hix)
        y = min(max(float(sy), loy), hiy)
        cost, grad = evaluate(x, y)
        nfev = 1
        lam = 1e-3
        success = False

        for _ in range(max_iter):
            a, b, d, g0, g1 = grad
            if not math.isfinite(a + b + d + g0 + g1):
                break
            if math.hypot(g0, g1) <= ftol * max(1.0, abs(cost)):
                success = True
                break

            stepped = False
            for _ in range(30):  # lambda search
                aa = a + lam * max(a, 1e-12)
                dd = d + lam * max(d, 1e-12)
                det = aa * dd - b * b
                if det == 0.0:
                    lam *= 10.0
                    continue
                x_new = min(max(x + (b * g1 - dd * g0) / det, lox), hix)
                y_new = min(max(y + (b * g0 - aa * g1) / det, loy), hiy)
                cost_new, grad_new = evaluate(x_new, y_new)
                nfev += 1
                if math.isfinite(cost_new) and cost_new < cost:
                    moved = math.hypot(x_new - x, y_new - y)
                    x, y, cost, grad = x_new, y_new, cost_new, grad_new
                    lam = max(lam * 0.3, 1e-12)
                    stepped = True
                    if moved <= xtol * (1.0 + math.hypot(x, y)):
                        success = True
                    break
                lam *= 10.0
                if lam > 1e12:
                    break

            if not stepped or success:
                success = True
                break
        else:
            # Budget exhausted: usable when the gradient, ignoring components
            # pushing into an active bound, is small (see `_solve_from`).
            _, _, _, g0, g1 = grad
            near = lambda v, edge: math.isclose(v, edge, rel_tol=1e-5, abs_tol=1e-8)  # noqa: E731
            if (near(x, lox) and g0 > 0) or (near(x, hix) and g0 < 0):
                g0 = 0.0
            if (near(y, loy) and g1 > 0) or (near(y, hiy) and g1 < 0):
                g1 = 0.0
            success = math.hypot(g0, g1) <= 1e-4 * max(1.0, abs(cost))

        if best is None or (cost < best.cost and math.isfinite(cost)):
            best = SolverResult(x=(x, y), success=success, nfev=nfev, cost=cost)
    return best


def numeric_jacobian(fun, x, f=None, eps=1e-6):
    """Forward-difference Jacobian of ``fun`` at ``x`` (rows: residuals, cols: parameters)."""
    x = np.asarray(x, dtype=float)
    f0 = np.asarray(fun(x), dtype=float) if f is None else np.asarray(f, dtype=float)
    J = np.empty((f0.size, x.size))
    for i in range(x.size):
        step = eps * max(1.0, abs(x[i]))
        xi = x.copy()
        xi[i] += step
        J[:, i] = (np.asarray(fun(xi), dtype=float) - f0) / step
    return J


def least_squares_bounded(fun, x0, bounds, jac=None, max_iter=200, xtol=1e-8, ftol=1e-8):
    """
    Plain (linear-loss) bounded least squares: minimise ``0.5 * ||fun(x)||^2`` over a box.

    Drop-in for ``scipy.optimize.least_squares(fun, x0, bounds=(lo, hi))`` as
    the receiver calibration used it. Same Levenberg-Marquardt descent as the
    robust solver above; the soft_l1 scale is sent to infinity, where its
    weights are identically 1 and its cost is the ordinary sum of squares.
    ``jac`` defaults to a forward-difference Jacobian, which is what scipy
    used there too (no analytic Jacobian was ever supplied); with a few
    dozen parameters and a few thousand residuals that is milliseconds.
    """
    lo, hi = bounds
    lo = np.asarray(lo, dtype=float)
    hi = np.asarray(hi, dtype=float)
    x0 = np.asarray(x0, dtype=float)
    if lo.ndim == 0:
        lo = np.full(x0.shape, float(lo))
    if hi.ndim == 0:
        hi = np.full(x0.shape, float(hi))
    if jac is None:
        def jac(x):  # noqa: E306
            return numeric_jacobian(fun, x)
    return _solve_from(fun, x0, jac, lo, hi, float("inf"), max_iter, xtol, ftol)
