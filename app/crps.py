"""CRPS math and reachable score-difference bounds.

Definition (per the hydrology team's rule):

    CRPS(X, y) = mean_i |x_i - y|
                 - 0.5 * mean_{i,j} |x_i - x_j|

where the second mean runs over *all ordered* member pairs, including
self pairings (i == j contribute 0).  X is an ensemble forecast and y is
the observed flow.

When the observation is only known as a closed interval [lower, upper],
each hourly difference

    d(y) = CRPS(A, y) - CRPS(B, y)

is piecewise linear in y with kinks only at ensemble member values, so its
extrema on [lower, upper] are attained at the interval ends or at member
values lying inside the interval.
"""
from __future__ import annotations

from dataclasses import dataclass


def _mean_absolute_error(members: list[float], y: float) -> float:
    return sum(abs(x - y) for x in members) / len(members)


def _ordered_pair_spread(members: list[float]) -> float:
    """Mean absolute difference over all ordered pairs (i, j), self included."""
    n = len(members)
    total = 0.0
    for i in range(n):
        xi = members[i]
        for j in range(n):
            total += abs(xi - members[j])
    return total / (n * n)


@dataclass
class HourScore:
    y: float
    crps_a: float
    crps_b: float
    diff: float  # CRPS(A) - CRPS(B)


def crps(members: list[float], y: float) -> float:
    return _mean_absolute_error(members, y) - 0.5 * _ordered_pair_spread(members)


def evaluate_hour(
    members_a: list[float], members_b: list[float], y: float
) -> HourScore:
    spread_a = _ordered_pair_spread(members_a)
    spread_b = _ordered_pair_spread(members_b)
    crps_a = _mean_absolute_error(members_a, y) - 0.5 * spread_a
    crps_b = _mean_absolute_error(members_b, y) - 0.5 * spread_b
    return HourScore(y=y, crps_a=crps_a, crps_b=crps_b, diff=crps_a - crps_b)


def _candidate_points(
    lower: float,
    upper: float,
    members_a: list[float],
    members_b: list[float],
) -> list[float]:
    points = {lower, upper}
    if upper > lower:
        for x in (*members_a, *members_b):
            if lower < x < upper:
                points.add(x)
    return sorted(points)


@dataclass
class ReachableHour:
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
    """Min/max of d(y) = CRPS(A,y)-CRPS(B,y) over y in [lower, upper]."""
    best_min: HourScore | None = None
    best_max: HourScore | None = None
    for y in _candidate_points(lower, upper, members_a, members_b):
        score = evaluate_hour(members_a, members_b, y)
        if best_min is None or score.diff < best_min.diff:
            best_min = score
        if best_max is None or score.diff > best_max.diff:
            best_max = score
    assert best_min is not None and best_max is not None
    return ReachableHour(
        hour_utc=hour_utc,
        lower=lower,
        upper=upper,
        min_diff=best_min.diff,
        max_diff=best_max.diff,
        y_at_min=best_min.y,
        y_at_max=best_max.y,
        crps_a_at_min=best_min.crps_a,
        crps_b_at_min=best_min.crps_b,
        crps_a_at_max=best_max.crps_a,
        crps_b_at_max=best_max.crps_b,
    )
