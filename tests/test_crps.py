"""Hand-checked CRPS formula tests."""
from __future__ import annotations

import math

from app.crps import crps, evaluate_hour, reachable_hour


def test_crps_against_manual_calculation():
    # X = [0, 2], y = 1
    # MAE = (1 + 1) / 2 = 1
    # ordered pairs (i,j): |0-0| |0-2| |2-0| |2-2| = 0+2+2+0 = 4 -> mean 1
    # CRPS = 1 - 0.5 * 1 = 0.5
    assert math.isclose(crps([0.0, 2.0], 1.0), 0.5, abs_tol=1e-12)


def test_crps_includes_self_pairings_and_order():
    # Single member x=3, y=8: ordered pairs only (1,1)=0, so CRPS = |3-8| = 5.
    assert math.isclose(crps([3.0], 8.0), 5.0, abs_tol=1e-12)


def test_crps_zero_when_all_members_equal_observation():
    assert math.isclose(crps([4.0, 4.0, 4.0], 4.0), 0.0, abs_tol=1e-12)


def test_crps_negative_possible_for_better_spread_forecast():
    # Concentrated forecast at the observation beats a spread-out one.
    concentrated = crps([5.0, 5.0], 5.0)
    spread_out = crps([0.0, 10.0], 5.0)
    assert concentrated == 0.0
    # spread: ordered mean = (0+10+10+0)/4 = 5 -> CRPS = 5 - 2.5 = 2.5
    assert math.isclose(spread_out, 2.5, abs_tol=1e-12)


def test_hourly_diff_exterior_kink_case():
    # A=[0,2], B=[1,3], observed closed interval [0, 2].
    # d(y) kinks at members 1,2,3; evaluate endpoints + inner members 1,2.
    r = reachable_hour("h", 0.0, 2.0, [0.0, 2.0], [1.0, 3.0])
    # Manual sweep:
    manual = {}
    for y in (0.0, 1.0, 2.0):
        manual[y] = evaluate_hour([0.0, 2.0], [1.0, 3.0], y).diff
    assert math.isclose(r.min_diff, min(manual.values()), abs_tol=1e-12)
    assert math.isclose(r.max_diff, max(manual.values()), abs_tol=1e-12)
    assert r.y_at_min in manual
    assert r.y_at_max in manual


def test_point_observation_uses_single_value():
    r = reachable_hour("h", 1.0, 1.0, [0.0, 2.0], [1.0, 3.0])
    expected = evaluate_hour([0.0, 2.0], [1.0, 3.0], 1.0)
    assert math.isclose(r.min_diff, expected.diff, abs_tol=1e-12)
    assert math.isclose(r.max_diff, expected.diff, abs_tol=1e-12)
    assert r.y_at_min == r.y_at_max == 1.0


def test_kink_inside_interval_captured():
    # Interval [0, 10], kinks at members 3 and 7 must be evaluated.
    # Both ensembles have zero spread, so d(y) = |y-3| - |y-7|.
    r = reachable_hour("h", 0.0, 10.0, [3.0, 3.0], [7.0, 7.0])
    # d(0)=-4, d(3)=-4 -> global min -4; d(7)=4, d(10)=4 -> global max 4.
    assert math.isclose(r.min_diff, -4.0, abs_tol=1e-12)
    assert math.isclose(r.max_diff, 4.0, abs_tol=1e-12)
    assert r.y_at_min in (0.0, 3.0)
    assert r.y_at_max in (7.0, 10.0)
    # Explicitly confirm the interior kink values match the global extrema.
    at_3 = evaluate_hour([3.0, 3.0], [7.0, 7.0], 3.0).diff
    at_7 = evaluate_hour([3.0, 3.0], [7.0, 7.0], 7.0).diff
    assert math.isclose(at_3, r.min_diff, abs_tol=1e-12)
    assert math.isclose(at_7, r.max_diff, abs_tol=1e-12)
