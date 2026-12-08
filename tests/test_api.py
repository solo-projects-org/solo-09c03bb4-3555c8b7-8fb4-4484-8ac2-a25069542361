"""End-to-end API tests for the verification workflow."""
from __future__ import annotations

BASE = "/stations/ST001"
H1 = "2026-07-01T08:00:00Z"
H2 = "2026-07-01T09:00:00Z"


def _put_forecast(client, ensemble, hours_members):
    payload = {"hours": [{"hour_utc": h, "members": m} for h, m in hours_members]}
    return client.put(f"{BASE}/forecasts/{ensemble}", json=payload)


def _put_obs(client, items, note=None):
    return client.post(
        f"{BASE}/observations/batches",
        json={"note": note, "observations": items},
    )


def _seed_two_hours(client):
    assert _put_forecast(
        client, "A", [(H1, [0.0, 2.0]), (H2, [3.0, 3.0])]
    ).status_code == 200
    assert _put_forecast(
        client, "B", [(H1, [1.0, 3.0]), (H2, [7.0, 7.0])]
    ).status_code == 200


# ---------- forecast ingestion ----------

def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_forecast_upsert_and_overwrite(client):
    r = _put_forecast(client, "A", [(H1, [1.0, 2.0, 3.0])])
    assert r.status_code == 200
    assert r.json()[0]["members"] == [1.0, 2.0, 3.0]

    # Overwrite same hour with new members.
    r = _put_forecast(client, "A", [(H1, [4.0, 5.0])])
    assert r.status_code == 200
    listed = client.get(f"{BASE}/forecasts").json()
    assert len(listed) == 1
    assert listed[0]["members"] == [4.0, 5.0]


def test_forecast_rejects_non_exact_hour(client):
    r = _put_forecast(client, "A", [("2026-07-01T08:30:00Z", [1.0])])
    assert r.status_code == 422


def test_forecast_rejects_duplicate_hours_in_payload(client):
    r = _put_forecast(client, "A", [(H1, [1.0]), (H1, [2.0])])
    assert r.status_code == 422


def test_forecast_rejects_bad_ensemble(client):
    r = _put_forecast(client, "C", [(H1, [1.0])])
    assert r.status_code == 422


# ---------- observation batches ----------

def test_batch_accepted_and_effective_snapshot(client):
    r = _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.0, "upper": 2.0},
            {"hour_utc": H2, "lower": 5.0, "upper": 5.0},
        ],
        note="first",
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "accepted"
    batch_id = body["batch_id"]

    eff = client.get(f"{BASE}/observations").json()
    assert {o["hour_utc"]: (o["lower"], o["upper"]) for o in eff} == {
        H1: (0.0, 2.0),
        H2: (5.0, 5.0),
    }
    batches = client.get(f"{BASE}/observations/batches").json()
    assert batches[-1]["id"] == batch_id


def test_batch_inverted_interval_whole_batch_rejected(client):
    ok = _put_obs(client, [{"hour_utc": H1, "lower": 1.0, "upper": 1.0}])
    assert ok.json()["status"] == "accepted"

    bad = _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 2.0, "upper": 1.0},
            {"hour_utc": H2, "lower": 0.0, "upper": 1.0},
        ],
    )
    body = bad.json()
    assert body["status"] == "rejected"
    assert any("倒置" in d for d in body["details"])

    # Original effective table untouched.
    eff = client.get(f"{BASE}/observations").json()
    assert len(eff) == 1 and eff[0]["hour_utc"] == H1


def test_batch_duplicate_hours_whole_batch_rejected(client):
    bad = _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.0, "upper": 1.0},
            {"hour_utc": H1, "lower": 2.0, "upper": 3.0},
        ],
    )
    body = bad.json()
    assert body["status"] == "rejected"
    assert any("重复" in d for d in body["details"])
    assert client.get(f"{BASE}/observations").json() == []


def test_latest_batch_replaces_effective_set(client):
    _seed_two_hours(client)
    _put_obs(client, [{"hour_utc": H1, "lower": 0.0, "upper": 2.0}])
    r2 = _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.5, "upper": 1.5},
            {"hour_utc": H2, "lower": 5.0, "upper": 5.0},
        ],
        note="correction",
    )
    new_id = r2.json()["batch_id"]
    eff = client.get(f"{BASE}/observations").json()
    assert len(eff) == 2
    assert eff[0]["lower"] == 0.5  # latest batch wins, old snapshot retained
    assert client.get(f"{BASE}/observations/batches").json()[-1]["id"] == new_id


# ---------- verification ----------

def test_verify_missing_observation_defers(client):
    _seed_two_hours(client)
    _put_obs(client, [{"hour_utc": H1, "lower": 0.0, "upper": 2.0}])
    r = client.post(f"{BASE}/verifications", json={"draft_lower": -10, "draft_upper": 10})
    body = r.json()
    assert body["status"] == "missing_observations"
    assert H2 in body["missing_hours"][0]
    assert "缺实测" in body["missing_hours"][0]


def test_verify_missing_ensemble_defers(client):
    _put_forecast(client, "A", [(H1, [0.0, 2.0])])
    _put_obs(client, [{"hour_utc": H1, "lower": 0.0, "upper": 2.0}])
    body = client.post(
        f"{BASE}/verifications", json={"draft_lower": -10, "draft_upper": 10}
    ).json()
    assert body["status"] == "missing_observations"
    assert "缺 B 套预报" in body["missing_hours"][0]


def test_verify_approved_when_draft_covers_reachable(client):
    _seed_two_hours(client)
    _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.0, "upper": 2.0},
            {"hour_utc": H2, "lower": 5.0, "upper": 5.0},
        ],
    )
    r = client.post(
        f"{BASE}/verifications", json={"draft_lower": -10.0, "draft_upper": 10.0}
    )
    body = r.json()
    assert body["status"] == "approved"
    lo, hi = body["reachable_interval"]
    assert lo <= hi


def test_verify_counterexample_when_draft_too_narrow(client):
    _seed_two_hours(client)
    _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.0, "upper": 2.0},
            {"hour_utc": H2, "lower": 5.0, "upper": 5.0},
        ],
    )
    # Draft claiming A-B is exactly 0; actual reachable range is non-degenerate.
    r = client.post(
        f"{BASE}/verifications", json={"draft_lower": 0.0, "draft_upper": 0.0}
    )
    body = r.json()
    assert body["status"] == "counterexample"
    assert len(body["counterexamples"]) == 2
    # Reported average must actually escape the draft.
    avg = body["average_diff"]
    assert avg < 0.0 or avg > 0.0
    recomputed = sum(c["diff"] for c in body["counterexamples"]) / 2
    assert abs(avg - recomputed) < 1e-12
    # Every hourly flow is inside its observed closed interval.
    for c in body["counterexamples"]:
        lo, hi = c["observation_interval"]
        assert lo <= c["observed_value"] <= hi
        assert abs((c["crps_a"] - c["crps_b"]) - c["diff"]) < 1e-12


def test_verify_exact_reachable_bounds_are_approved(client):
    _seed_two_hours(client)
    _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.0, "upper": 2.0},
            {"hour_utc": H2, "lower": 5.0, "upper": 5.0},
        ],
    )
    reachable = client.post(
        f"{BASE}/verifications", json={"draft_lower": -99, "draft_upper": 99}
    ).json()["reachable_interval"]
    exact = client.post(
        f"{BASE}/verifications",
        json={"draft_lower": reachable[0], "draft_upper": reachable[1]},
    ).json()
    assert exact["status"] == "approved"


def test_verify_draft_inverted_interval_rejected(client):
    _seed_two_hours(client)
    r = client.post(
        f"{BASE}/verifications", json={"draft_lower": 1.0, "draft_upper": -1.0}
    )
    assert r.status_code == 422


def test_verify_explicit_hours_subset(client):
    _seed_two_hours(client)
    _put_obs(
        client,
        [
            {"hour_utc": H1, "lower": 0.0, "upper": 2.0},
            {"hour_utc": H2, "lower": 5.0, "upper": 5.0},
        ],
    )
    body = client.post(
        f"{BASE}/verifications",
        json={"draft_lower": -99, "draft_upper": 99, "hours": [H1]},
    ).json()
    assert body["status"] == "approved"
    assert body["hour_count"] == 1


def test_verify_no_forecasts_422(client):
    r = client.post(f"{BASE}/verifications", json={"draft_lower": 0, "draft_upper": 1})
    assert r.status_code == 422
