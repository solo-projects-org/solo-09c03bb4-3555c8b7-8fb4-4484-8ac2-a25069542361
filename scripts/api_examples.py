#!/usr/bin/env python3
"""端到端 API 调用示例（仅用标准库，无需安装第三方包）。

用法:
    python3 scripts/api_examples.py [base_url]
默认 base_url=http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
STATION = "ST-DEMO"
H1 = "2026-07-01T08:00:00Z"
H2 = "2026-07-01T09:00:00Z"


def call(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE_URL + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        payload = {"http_error": exc.code, "detail": json.loads(exc.read().decode())}
    print(f"\n>>> {method} {path}")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


def main() -> None:
    call("GET", "/health")

    # 1/2. A、B 两套集合预报，同一站同一组 UTC 整点。
    call("PUT", f"/stations/{STATION}/forecasts/A", {
        "hours": [
            {"hour_utc": H1, "members": [1200, 1300, 1400]},
            {"hour_utc": H2, "members": [1500, 1600, 1700]},
        ]
    })
    call("PUT", f"/stations/{STATION}/forecasts/B", {
        "hours": [
            {"hour_utc": H1, "members": [1100, 1300, 1500]},
            {"hour_utc": H2, "members": [1400, 1600, 1800]},
        ]
    })

    # 3. 整批实测：H1 为闭区间（洪峰只能报区间），H2 为确定点值。
    call("POST", f"/stations/{STATION}/observations/batches", {
        "note": "7 月月报首批",
        "observations": [
            {"hour_utc": H1, "lower": 1250, "upper": 1350},
            {"hour_utc": H2, "lower": 1600, "upper": 1600},
        ],
    })

    # 4. 问题批次：倒置区间 + 重复小时 -> 整批退回，核验仍沿用原表。
    call("POST", f"/stations/{STATION}/observations/batches", {
        "observations": [
            {"hour_utc": H1, "lower": 1400, "upper": 1200},
            {"hour_utc": H2, "lower": 1600, "upper": 1600},
            {"hour_utc": H2, "lower": 1610, "upper": 1620},
        ],
    })

    # 5. 宽草稿覆盖全部可达分差 -> approved。
    approved = call("POST", f"/stations/{STATION}/verifications",
                    {"draft_lower": -100, "draft_upper": 100})
    assert approved["status"] == "approved"

    # 6. 过窄草稿 -> counterexample，逐时流量与所得分差一并返回。
    rejected = call("POST", f"/stations/{STATION}/verifications",
                    {"draft_lower": 0, "draft_upper": 0})
    assert rejected["status"] == "counterexample"
    for c in rejected["counterexamples"]:
        lo, hi = c["observation_interval"]
        assert lo <= c["observed_value"] <= hi
        assert abs((c["crps_a"] - c["crps_b"]) - c["diff"]) < 1e-12

    # 7. 缺实测 -> missing_observations，暂缓核准。
    call("PUT", "/stations/ST-EMPTY/forecasts/A",
         {"hours": [{"hour_utc": H1, "members": [1, 2]}]})
    call("PUT", "/stations/ST-EMPTY/forecasts/B",
         {"hours": [{"hour_utc": H1, "members": [2, 3]}]})
    deferred = call("POST", "/stations/ST-EMPTY/verifications",
                    {"draft_lower": -1, "draft_upper": 1})
    assert deferred["status"] == "missing_observations"

    # 8. 当前生效实测与批次历史。
    call("GET", f"/stations/{STATION}/observations")
    call("GET", f"/stations/{STATION}/observations/batches")
    print("\n全部示例调用完成。")


if __name__ == "__main__":
    main()
