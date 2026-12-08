"""Regression tests for the 月报核验 (monthly CRPS verification) fixes.

Covers the defect report:
* the 24000 / [4441.75, 3597.62, 29779.9] reversed-ensemble false escape;
* member-order invariance of the conclusion and of the exact scores;
* tolerance-preserving coverage (real gaps are never swallowed);
* counterexample average that can be recomputed from the returned hourly
  flows together with the seeded reference data;
* intermediate float overflow with representable answers;
* the value_out_of_range deferral that names the involved hours when a
  required reply value cannot fit a JSON float64 field;
* a seeded 700-group randomized cross-check of candidate-point extrema
  against an independent float reference and of permutation invariance.
"""
from __future__ import annotations

import math
import random

import pytest

from app.crps import (
    analyze_hour,
    coverage_verdict,
    crps_exact,
    json_float,
    to_exact,
)

STATION = "ST-FIX-REG"
H0 = "2026-07-01T08:00:00Z"
H1 = "2026-07-01T09:00:00Z"
H2 = "2026-07-01T10:00:00Z"

PROMPT_MEMBERS = [4441.75, 3597.62, 29779.9]
PROMPT_REVERSED = list(reversed(PROMPT_MEMBERS))

HYD_A = {
    H0: PROMPT_MEMBERS,
    H1: [12500.0, 13000.0, 14000.0],
    H2: [9000.0, 9800.0, 10600.0],
}
HYD_B = {
    H0: PROMPT_REVERSED,
    H1: [15000.0, 12800.0, 11000.0],
    H2: [10500.0, 9500.0, 10000.0],
}
HYD_OBS = {
    H0: (24000.0, 24000.0),
    H1: (12000.0, 13500.0),
    H2: (9800.0, 9800.0),
}
EXPECTED_HYD_AVG = -114.81481481481481


# ---------------- helpers ----------------

def _put_forecast(client, station, ensemble, data: dict[str, list[float]]):
    payload = {"hours": [{"hour_utc": h, "members": m} for h, m in data.items()]}
    r = client.put(f"/stations/{station}/forecasts/{ensemble}", json=payload)
    assert r.status_code == 200, r.text


def _put_obs(client, station, obs: dict[str, tuple[float, float]]):
    items = [
        {"hour_utc": h, "lower": lo, "upper": hi}
        for h, (lo, hi) in obs.items()
    ]
    r = client.post(
        f"/stations/{station}/observations/batches",
        json={"note": "regression", "observations": items},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "accepted", r.text


def _verify(client, station, lo, hi):
    r = client.post(
        f"/stations/{station}/verifications",
        json={"draft_lower": lo, "draft_upper": hi},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _ref_crps_float(members: list[float], y: float) -> float:
    """Independent order-aware-but-stable float reference (sorted + fsum)."""
    xs = sorted(members)
    n = len(xs)
    mae = math.fsum(abs(x - y) for x in xs) / n
    pair_sum = math.fsum(
        abs(xs[i] - xs[j]) for i in range(n) for j in range(i + 1, n)
    )
    return mae - pair_sum / (n * n)


# ---------------- the exact report scenario ----------------

def test_prompt_24000_reversed_b_draft_zero_is_approved(client):
    station = f"{STATION}-ORDER"
    _put_forecast(client, station, "A", {H0: PROMPT_MEMBERS})
    _put_forecast(client, station, "B", {H0: PROMPT_REVERSED})
    _put_obs(client, station, {H0: (24000.0, 24000.0)})

    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "approved", body
    assert body["reachable_interval"] == [0.0, 0.0]
    assert body["hour_count"] == 1


def test_crps_is_exactly_order_invariant_for_prompt_numbers():
    y = 24000.0
    assert crps_exact(PROMPT_MEMBERS, y) == crps_exact(PROMPT_REVERSED, y)
    assert crps_exact(PROMPT_MEMBERS, y) - crps_exact(PROMPT_REVERSED, y) == 0
    # Float public helper must also agree bit-for-bit after canonical sorting.
    from app.crps import crps

    assert crps(PROMPT_MEMBERS, y) == crps(PROMPT_REVERSED, y)
    assert crps(PROMPT_MEMBERS, y) == pytest.approx(9428.558888888889, abs=1e-10)


@pytest.mark.parametrize("perm", [
    [0, 1, 2], [2, 1, 0], [1, 0, 2], [2, 0, 1], [1, 2, 0], [0, 2, 1],
])
def test_all_permutations_give_identical_exact_scores(perm):
    base = [4441.75, 3597.62, 29779.9]
    ordered = [base[i] for i in perm]
    ref = crps_exact(base, 24000.0)
    assert crps_exact(ordered, 24000.0) == ref
    analysis = analyze_hour(H0, 20000.0, 30000.0, ordered, list(reversed(base)))
    ref_analysis = analyze_hour(H0, 20000.0, 30000.0, base, list(reversed(base)))
    assert analysis.min_ext.diff == ref_analysis.min_ext.diff
    assert analysis.max_ext.diff == ref_analysis.max_ext.diff


def test_reordering_every_hour_keeps_verdict_and_interval(client):
    hours = [H0, H1, H2]
    obs = HYD_OBS
    station_a = f"{STATION}-PERM1"
    station_b = f"{STATION}-PERM2"

    _put_forecast(client, station_a, "A", HYD_A)
    _put_forecast(client, station_a, "B", HYD_B)
    _put_obs(client, station_a, obs)

    # Second station: every member list is reported in a different order.
    a_shuffled = {h: list(reversed(HYD_A[h])) for h in hours}
    b_shuffled = {h: HYD_B[h][1:] + HYD_B[h][:1] for h in hours}
    _put_forecast(client, station_b, "A", a_shuffled)
    _put_forecast(client, station_b, "B", b_shuffled)
    _put_obs(client, station_b, obs)

    wide_a = _verify(client, station_a, -10**9, 10**9)
    wide_b = _verify(client, station_b, -10**9, 10**9)
    assert wide_a["status"] == wide_b["status"] == "approved"
    assert wide_a["reachable_interval"] == wide_b["reachable_interval"]

    narrow_a = _verify(client, station_a, 0.0, 0.0)
    narrow_b = _verify(client, station_b, 0.0, 0.0)
    assert narrow_a["status"] == narrow_b["status"] == "counterexample"
    assert narrow_a["average_diff"] == narrow_b["average_diff"]
    assert [c["diff"] for c in narrow_a["counterexamples"]] == [
        c["diff"] for c in narrow_b["counterexamples"]
    ]


# ---------------- tolerance ----------------

def test_tolerance_keeps_sub_tolerance_gap_approved_but_not_real_gap():
    tol = to_exact("1e-12")
    # A positive reachable bound 5e-13 above draft 0 is inside abs tolerance.
    covered, low_esc, high_esc = coverage_verdict(
        to_exact("0"), to_exact("5e-13"), to_exact("0"), to_exact("0")
    )
    assert covered is True and not low_esc and not high_esc

    # A 5e-12 gap is 5x the absolute tolerance and must escape.
    covered, low_esc, high_esc = coverage_verdict(
        to_exact("0"), to_exact("5e-12"), to_exact("0"), to_exact("0")
    )
    assert covered is False
    assert low_esc is False and high_esc is True

    # Negative side symmetric.
    covered, low_esc, high_esc = coverage_verdict(
        to_exact("-5e-12"), to_exact("0"), to_exact("0"), to_exact("0")
    )
    assert covered is False and low_esc is True and high_esc is False
    assert tol == to_exact("1e-12")


def test_large_magnitude_cancellation_does_not_swallow_real_diff(client):
    # Flows ~1e15; the true A-B difference is exactly -1/9.  The old float
    # CRPS subtraction chain produced -0.111111111111029 (noise ~8e-14 at
    # this scale is tolerable, but larger bases would corrupt the answer);
    # the exact engine returns the clean value.
    station = f"{STATION}-CANCEL"
    base = 1e15
    _put_forecast(client, station, "A", {H0: [base + 1000.0, base + 2000.0, base + 3000.0]})
    _put_forecast(client, station, "B", {H0: [base + 1000.0, base + 2000.0, base + 3001.0]})
    _put_obs(client, station, {H0: (base + 2500.0, base + 2500.0)})

    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "counterexample", body
    assert math.isclose(body["average_diff"], -1.0 / 9.0, abs_tol=1e-12)
    ce = body["counterexamples"][0]
    assert math.isclose(ce["diff"], -1.0 / 9.0, abs_tol=1e-12)
    assert math.isclose(ce["crps_b"], 389.0, abs_tol=1e-9)


# ---------------- recomputable hydrology counterexample ----------------

def test_hydrology_counterexample_average_is_recomputable(client):
    station = f"{STATION}-HYD"
    _put_forecast(client, station, "A", HYD_A)
    _put_forecast(client, station, "B", HYD_B)
    _put_obs(client, station, HYD_OBS)

    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "counterexample", body
    ces = body["counterexamples"]
    assert [c["hour_utc"] for c in ces] == [H0, H1, H2]

    # The reported out-of-bounds average matches the reference calculation.
    assert math.isclose(body["average_diff"], EXPECTED_HYD_AVG, abs_tol=1e-12)
    assert body["average_diff"] < -1e-9

    # Mean of the echoed hourly diffs reproduces the reported average.
    recomputed_mean = sum(c["diff"] for c in ces) / len(ces)
    assert abs(body["average_diff"] - recomputed_mean) < 1e-12

    seeded = {"A": HYD_A, "B": HYD_B}
    ref_diffs = []
    for ce in ces:
        h = ce["hour_utc"]
        y = ce["observed_value"]
        lo, hi = ce["observation_interval"]
        assert lo <= y <= hi
        # Echoed score triple is self-consistent.
        assert math.isclose(ce["crps_a"] - ce["crps_b"], ce["diff"], abs_tol=1e-9)
        # Independent recomputation from the seeded 参算数据 + returned flow.
        d_ref = (
            _ref_crps_float(seeded["A"][h], y)
            - _ref_crps_float(seeded["B"][h], y)
        )
        ref_diffs.append(d_ref)
        assert math.isclose(d_ref, ce["diff"], abs_tol=1e-9, rel_tol=1e-12), (h, d_ref, ce["diff"])

    assert math.isclose(sum(ref_diffs) / 3, body["average_diff"], abs_tol=1e-9)


def test_exact_reachable_endpoints_are_approved_for_hyd_dataset(client):
    station = f"{STATION}-HYD-EXACT"
    _put_forecast(client, station, "A", HYD_A)
    _put_forecast(client, station, "B", HYD_B)
    _put_obs(client, station, HYD_OBS)
    wide = _verify(client, station, -10**12, 10**12)
    lo, hi = wide["reachable_interval"]
    exact = _verify(client, station, lo, hi)
    assert exact["status"] == "approved", exact


# ---------------- overflow / field capacity ----------------

def test_intermediate_overflow_with_representable_answer_returns_numbers(client):
    station = f"{STATION}-OVF-OK"
    _put_forecast(client, station, "A", {H0: [1e308, -1e308, 0.0, 0.0]})
    _put_forecast(client, station, "B", {H0: [0.0, 0.0, 0.0, 0.0]})
    _put_obs(client, station, {H0: (-1e308, -1e308)})

    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "counterexample", body
    ce = body["counterexamples"][0]
    for key in ("observed_value", "crps_a", "crps_b", "diff"):
        assert isinstance(ce[key], float) and math.isfinite(ce[key]), key
    assert math.isfinite(body["average_diff"])
    # Exact reference values (naive float chain yields NaN here).
    assert ce["crps_a"] == 6.25e307
    assert ce["crps_b"] == 1e308
    assert ce["diff"] == -3.75e307
    assert body["average_diff"] == -3.75e307


def test_unrepresentable_required_value_defers_and_names_hour(client):
    station = f"{STATION}-OVF-BAD"
    # CRPS(A, y=-1e308) = |1e308 - (-1e308)| = 2e308 > float64 max.
    _put_forecast(client, station, "A", {H0: [1e308]})
    _put_forecast(client, station, "B", {H0: [0.0]})
    _put_obs(client, station, {H0: (-1e308, -1e308)})

    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "value_out_of_range", body
    assert H0 in body["affected_hours"]
    assert body["hour_count"] == 1
    assert "counterexamples" not in body and "average_diff" not in body


def test_json_float_gate():
    assert json_float(to_exact("6.25e307")) == 6.25e307
    assert json_float(to_exact("1e308")) == 1e308
    assert json_float(to_exact("2e308")) is None
    assert json_float(to_exact("1e400")) is None


def test_unrepresentable_reachable_aggregate_bound_defers(client):
    # Two opposite extreme members: the hourly d extrema are +/-2e308, which
    # no JSON float64 field can hold (the counterexample reply always carries
    # reachable_interval with both aggregate bounds).
    station = f"{STATION}-OVF-BOUND"
    _put_forecast(client, station, "A", {H0: [1e308]})
    _put_forecast(client, station, "B", {H0: [-1e308]})
    _put_obs(client, station, {H0: (-1e308, 1e308)})

    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "value_out_of_range", body
    assert H0 in body["affected_hours"]
    assert "counterexamples" not in body


# ---------------- missing-data rule still wins ----------------

def test_missing_observations_still_defers(client):
    station = f"{STATION}-MISSING"
    _put_forecast(client, station, "A", {H0: PROMPT_MEMBERS})
    _put_forecast(client, station, "B", {H0: PROMPT_REVERSED})
    body = _verify(client, station, 0.0, 0.0)
    assert body["status"] == "missing_observations"
    assert any(H0 in h and "缺实测" in h for h in body["missing_hours"])


# ---------------- randomized candidate-extrema property ----------------

def _naive_hour_bounds(lower, upper, a, b):
    """Independent straightforward ordered-pair float implementation."""
    def crps(xs, y):
        n = len(xs)
        mae = sum(abs(x - y) for x in xs) / n
        spread = sum(abs(xi - xj) for xi in xs for xj in xs) / (n * n)
        return mae - 0.5 * spread

    points = {lower, upper}
    if upper > lower:
        for x in (*a, *b):
            if lower < x < upper:
                points.add(x)
    diffs = [crps(a, y) - crps(b, y) for y in points]
    return min(diffs), max(diffs)


def test_700_random_groups_candidate_extrema_and_permutation_invariance():
    rng = random.Random(20261208)
    for _ in range(700):
        na = rng.randint(1, 6)
        nb = rng.randint(1, 6)
        a = [round(rng.uniform(-50000, 50000), 2) for _ in range(na)]
        b = [round(rng.uniform(-50000, 50000), 2) for _ in range(nb)]
        lo = round(rng.uniform(-60000, 40000), 2)
        hi = round(lo + rng.uniform(0, 30000), 2)

        analysis = analyze_hour("h", lo, hi, a, b)
        ref_min, ref_max = _naive_hour_bounds(lo, hi, a, b)

        assert math.isclose(float(analysis.min_ext.diff), ref_min, abs_tol=1e-8, rel_tol=1e-12)
        assert math.isclose(float(analysis.max_ext.diff), ref_max, abs_tol=1e-8, rel_tol=1e-12)
        assert lo <= analysis.min_ext.y <= hi
        assert lo <= analysis.max_ext.y <= hi

        # Permuting both member lists must not change the exact extrema.
        ap = a[:]
        bp = b[:]
        rng.shuffle(ap)
        rng.shuffle(bp)
        permuted = analyze_hour("h", lo, hi, ap, bp)
        assert permuted.min_ext.diff == analysis.min_ext.diff
        assert permuted.max_ext.diff == analysis.max_ext.diff
