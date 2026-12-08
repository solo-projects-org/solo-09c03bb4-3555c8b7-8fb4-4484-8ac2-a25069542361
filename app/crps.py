"""CRPS math and reachable score-difference bounds.

Definition (per the hydrology team's rule):

    CRPS(X, y) = mean_i |x_i - y|
                 - 0.5 * mean_{i,j} |x_i - x_j|

where the second mean runs over *all ordered* member pairs, including
self pairings (i == j contribute 0).  X is an ensemble forecast and y is
the observed flow.

Robustness rules implemented here
---------------------------------
* Member order never affects the result: members are canonicalised
  (sorted) and all scoring is done with :class:`fractions.Fraction`, i.e.
  exact rational arithmetic on the decimal values as submitted/stored.
  A reversed/"倒着报" copy of the same ensemble therefore produces the
  *exactly* identical CRPS (and an exactly-zero A-B difference when the
  two ensembles are the same multiset).
* The ordered-pair term is evaluated as ``sum_{i<j}|xi-xj| / n**2``,
  algebraically identical to ``0.5 * mean_{i,j}`` (the ordered sum
  counts every unordered pair twice; self pairs are zero).  The
  y-independent spread term is computed once per ensemble.
* Exact arithmetic means huge-but-finite flows never turn an intermediate
  float overflow into ``inf - inf = NaN`` and catastrophic cancellation
  cannot swallow a real score difference.  Values are converted to
  ``float`` only when leaving the engine; :func:`json_float` returns
  ``None`` when a required value cannot be represented as a finite JSON
  number (float64), so the API can name the affected hours and defer
  approval instead of emitting an empty/NaN diff field.

When the observation is only known as a closed interval [lower, upper],
each hourly difference

    d(y) = CRPS(A, y) - CRPS(B, y)

is piecewise linear in y with kinks only at ensemble member values, so its
extrema on [lower, upper] are attained at the interval ends or at member
values lying inside the interval.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

from .config import ABS_TOL, REL_TOL

# Approval tolerances as exact rationals, parsed from the same environment
# variables as the float helpers in :mod:`app.config` (str() of the float
# round-trips the configured short literal, e.g. 1e-12).
ABS_TOL_EXACT = Fraction(str(ABS_TOL))
REL_TOL_EXACT = Fraction(str(REL_TOL))


def to_exact(value: float | int | str | Fraction) -> Fraction:
    """Convert a JSON/float/stored value to an exact rational.

    For ``float`` inputs we go through ``str`` (the shortest round-trip
    decimal text), i.e. the decimal literal the caller submitted / the
    value stored in the JSON member array, rather than the full binary
    expansion of the float.
    """
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    return Fraction(str(value))


def json_float(value: Fraction) -> float | None:
    """Return the nearest finite float64 for an exact value.

    Returns ``None`` when the value is outside the finite float64 range
    (or conversion fails); such a value must not be placed in a JSON
    numeric field.
    """
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _unordered_pair_sum(members: list[Fraction]) -> Fraction:
    """Sum of |xi - xj| over i < j (each unordered pair once)."""
    total = Fraction(0, 1)
    n = len(members)
    for i in range(n):
        xi = members[i]
        for j in range(i + 1, n):
            total += abs(xi - members[j])
    return total


@dataclass(frozen=True)
class EnsembleGeometry:
    """Order-canonicalised members plus the y-independent spread term."""

    members: tuple[Fraction, ...]
    n: int
    spread_term: Fraction  # sum_{i<j}|xi-xj| / n**2

    def crps_at(self, y: float | Fraction) -> Fraction:
        yf = to_exact(y)
        mean_abs = sum((abs(x - yf) for x in self.members), Fraction(0, 1)) / self.n
        return mean_abs - self.spread_term


def prepare_ensemble(members: list[float]) -> EnsembleGeometry:
    """Canonicalise member order and precompute the spread contribution."""
    xs = tuple(sorted(to_exact(x) for x in members))
    n = len(xs)
    if n == 0:  # pragma: no cover - schema enforces min_length=1
        raise ValueError("ensemble 成员不能为空")
    # 0.5 * (ordered mean) == unordered pair sum / n^2
    spread_term = _unordered_pair_sum(list(xs)) / (n * n)
    return EnsembleGeometry(members=xs, n=n, spread_term=spread_term)


def crps_exact(members: list[float], y: float) -> Fraction:
    """CRPS of one ensemble at observation ``y`` in exact rational arithmetic."""
    return prepare_ensemble(members).crps_at(y)


def crps(members: list[float], y: float) -> float:
    """Float CRPS (backwards-compatible public helper).

    The result may be ``inf`` when the true CRPS exceeds float64 range;
    the verification API gates such cases via :func:`json_float`.
    """
    return float(crps_exact(members, y))


@dataclass
class HourScore:
    y: float
    crps_a: float
    crps_b: float
    diff: float  # CRPS(A) - CRPS(B)


def evaluate_hour(
    members_a: list[float], members_b: list[float], y: float
) -> HourScore:
    """Evaluate both ensembles and their A-B difference at one flow."""
    crps_a = crps_exact(members_a, y)
    crps_b = crps_exact(members_b, y)
    diff = crps_a - crps_b
    return HourScore(
        y=float(y),
        crps_a=float(crps_a),
        crps_b=float(crps_b),
        diff=float(diff),
    )


def _candidate_points(
    lower: float,
    upper: float,
    members_a: list[float],
    members_b: list[float],
) -> list[float]:
    """Endpoints plus member kinks strictly inside the observation interval."""
    points = {lower, upper}
    if upper > lower:
        for x in (*members_a, *members_b):
            if lower < x < upper:
                points.add(x)
    return sorted(points)


@dataclass
class Extremum:
    """Score triple at one candidate flow that realises an hour extremum."""

    y: float
    crps_a: Fraction
    crps_b: Fraction
    diff: Fraction


@dataclass
class HourAnalysis:
    """Exact-precision reachable extrema for one station hour."""

    hour_utc: str
    lower: float
    upper: float
    min_ext: Extremum
    max_ext: Extremum

    @property
    def is_point(self) -> bool:
        return self.lower == self.upper


def analyze_hour(
    hour_utc: str,
    lower: float,
    upper: float,
    members_a: list[float],
    members_b: list[float],
) -> HourAnalysis:
    """Min/max of d(y)=CRPS(A,y)-CRPS(B,y) over y in [lower, upper]."""
    geom_a = prepare_ensemble(members_a)
    geom_b = prepare_ensemble(members_b)
    best_min: Extremum | None = None
    best_max: Extremum | None = None
    for y in _candidate_points(lower, upper, members_a, members_b):
        crps_a = geom_a.crps_at(y)
        crps_b = geom_b.crps_at(y)
        score = Extremum(y=y, crps_a=crps_a, crps_b=crps_b, diff=crps_a - crps_b)
        if best_min is None or score.diff < best_min.diff:
            best_min = score
        if best_max is None or score.diff > best_max.diff:
            best_max = score
    assert best_min is not None and best_max is not None
    return HourAnalysis(
        hour_utc=hour_utc,
        lower=lower,
        upper=upper,
        min_ext=best_min,
        max_ext=best_max,
    )


@dataclass
class ReachableHour:
    """Float view of :class:`HourAnalysis` for the existing test/API layer."""

    hour_utc: str
    lower: float
    upper: float
    min_diff: float
    max_diff: float
    y_at_min: float
    y_at_max: float
    crps_a_at_min: float
    crps_b_at_min: float
    crps_a_at_max: float
    crps_b_at_max: float

    @property
    def is_point(self) -> bool:
        return self.lower == self.upper


def reachable_hour(
    hour_utc: str,
    lower: float,
    upper: float,
    members_a: list[float],
    members_b: list[float],
) -> ReachableHour:
    analysis = analyze_hour(hour_utc, lower, upper, members_a, members_b)
    lo = analysis.min_ext
    hi = analysis.max_ext
    return ReachableHour(
        hour_utc=hour_utc,
        lower=lower,
        upper=upper,
        min_diff=float(lo.diff),
        max_diff=float(hi.diff),
        y_at_min=lo.y,
        y_at_max=hi.y,
        crps_a_at_min=float(lo.crps_a),
        crps_b_at_min=float(lo.crps_b),
        crps_a_at_max=float(hi.crps_a),
        crps_b_at_max=float(hi.crps_b),
    )


def average_exact(values: list[Fraction]) -> Fraction:
    """Arithmetic mean in exact rational arithmetic (hours are independent)."""
    if not values:  # pragma: no cover - callers always have >=1 hour
        raise ValueError("cannot average an empty hour set")
    return sum(values, Fraction(0, 1)) / len(values)


def within_tolerance(
    actual: Fraction,
    target: Fraction,
    abs_tol: Fraction = ABS_TOL_EXACT,
    rel_tol: Fraction = REL_TOL_EXACT,
) -> bool:
    """Whether ``actual`` and ``target`` agree within the configured tolerance.

    Mirrors ``math.isclose`` semantics: the allowed gap is
    ``max(abs_tol, rel_tol * max(|actual|, |target|))``.  Exact arithmetic
    means the computation itself never inflates or erases a gap.
    """
    allowed = max(abs_tol, rel_tol * max(abs(actual), abs(target)))
    return abs(actual - target) <= allowed


def coverage_verdict(
    d_min: Fraction,
    d_max: Fraction,
    draft_lower: Fraction,
    draft_upper: Fraction,
) -> tuple[bool, bool, bool]:
    """Check whether the draft interval covers the reachable interval.

    Returns ``(covered, lower_escape, upper_escape)`` where an escape is
    a bound that lies beyond the draft side by more than the tolerance.
    The two escape flags use the exact same predicate as the coverage
    test, so a non-covered draft always has at least one real escape.
    """
    lower_ok = d_min >= draft_lower or within_tolerance(d_min, draft_lower)
    upper_ok = d_max <= draft_upper or within_tolerance(d_max, draft_upper)
    return (
        lower_ok and upper_ok,
        not lower_ok,
        not upper_ok,
    )
