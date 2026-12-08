#!/usr/bin/env python3
"""修复演示：24000 倒序成员 / 越界平均分差复算 / 溢出与字段容量。

仅使用 Python 标准库，对一个**已启动**的 CRPS 核验服务发请求并自检。

用法:
    python3 scripts/demo_fix.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000
也可用环境变量 BASE_URL 覆盖。

演示内容（对应月报核验的修复点）:
  1. ST-FIX-ORDER：实测 24000，A/B 是同一组洪峰值，仅 B 倒序上报，
     草稿 [0,0] 必须 **approved**（修复前会因浮点求和顺序产生 ~5e-12
     的假分差而误判 counterexample）。
  2. ST-FIX-HYD：水文组三小时参算数据（含上面的反例小时），草稿 [0,0]
     返回 counterexample；脚本用回包的逐时流量 + 原始成员独立复算 CRPS，
     证明平均分差 -114.81481481481481 越界且可复算。
  3. ST-FIX-WIDE：宽草稿与“可达区间精确端点”都应 approved。
  4. ST-FIX-OVF-OK：中间浮点溢出但回包数值可表示 -> 仍返回正常数字。
  5. ST-FIX-OVF-BAD：回包必须给出的 CRPS=2e308 装不进 float64 字段 ->
     status=value_out_of_range，指出涉及时次并暂缓核准。
"""
from __future__ import annotations

import json
import math
import os
import sys
import urllib.error
import urllib.request

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else os.getenv("BASE_URL", "http://127.0.0.1:8000")

H0 = "2026-07-01T08:00:00Z"
H1 = "2026-07-01T09:00:00Z"
H2 = "2026-07-01T10:00:00Z"

PROMPT_MEMBERS = [4441.75, 3597.62, 29779.9]  # A 上报顺序
PROMPT_REVERSED = list(reversed(PROMPT_MEMBERS))  # B 倒着报

_failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" -- {detail}" if detail else ""))
    if not condition:
        _failures.append(name)


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE_URL + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"_raw": raw}


def put_forecast(station: str, ensemble: str, hours_members: list[tuple[str, list[float]]]) -> object:
    status, body = call(
        "PUT",
        f"/stations/{station}/forecasts/{ensemble}",
        {"hours": [{"hour_utc": h, "members": m} for h, m in hours_members]},
    )
    detail = body.get("detail", "") if isinstance(body, dict) else ""
    check(f"PUT {station} forecasts/{ensemble} -> 200", status == 200, f"HTTP {status} {detail}")
    return body


def put_observations(station: str, items: list[dict], note: str = "修复演示") -> dict:
    status, body = call(
        "POST",
        f"/stations/{station}/observations/batches",
        {"note": note, "observations": items},
    )
    check(f"POST {station} observation batch -> accepted",
          status == 200 and isinstance(body, dict) and body.get("status") == "accepted",
          f"HTTP {status} {body}")
    return body


def verify(station: str, lower: float, upper: float) -> dict:
    status, body = call(
        "POST",
        f"/stations/{station}/verifications",
        {"draft_lower": lower, "draft_upper": upper},
    )
    check(f"POST {station} verification [{lower}, {upper}] -> HTTP 200", status == 200, f"HTTP {status}")
    print(json.dumps(body, ensure_ascii=False, indent=2))
    return body


# ---------- 独立参考实现（与服务同口径，但排序+fsum，可用来复算） ----------

def ref_crps(members: list[float], y: float) -> float:
    xs = sorted(members)
    n = len(xs)
    mae = math.fsum(abs(x - y) for x in xs) / n
    pair_sum = math.fsum(
        abs(xs[i] - xs[j]) for i in range(n) for j in range(i + 1, n)
    )
    return mae - pair_sum / (n * n)


def main() -> int:
    print(f"BASE_URL = {BASE_URL}")
    status, health = call("GET", "/health")
    check("GET /health", status == 200 and health.get("status") == "ok", str(health))

    # ===== 场景 1：24000 反例小时，B 倒序，草稿 [0,0] 必须核准 =====
    print("\n===== 场景 1：同一组洪峰值，B 倒着报，草稿 [0,0] =====")
    st = "ST-FIX-ORDER"
    put_forecast(st, "A", [(H0, PROMPT_MEMBERS)])
    put_forecast(st, "B", [(H0, PROMPT_REVERSED)])
    put_observations(st, [{"hour_utc": H0, "lower": 24000.0, "upper": 24000.0}])
    body = verify(st, 0.0, 0.0)
    check("倒序成员不改变结论：draft [0,0] -> approved",
          body.get("status") == "approved",
          f"status={body.get('status')} reachable={body.get('reachable_interval')}")
    check("可达区间为 [0,0]",
          body.get("reachable_interval") == [0.0, 0.0],
          str(body.get("reachable_interval")))

    # ===== 场景 2：水文组三小时参算数据，复算越界平均分差 =====
    print("\n===== 场景 2：三小时参算数据 -> counterexample 并独立复算 =====")
    st = "ST-FIX-HYD"
    # A 按原顺序；B 在 H0 倒序、H1 也打乱顺序，H2 为另一套集合
    put_forecast(st, "A", [
        (H0, PROMPT_MEMBERS),
        (H1, [12500.0, 13000.0, 14000.0]),
        (H2, [9000.0, 9800.0, 10600.0]),
    ])
    put_forecast(st, "B", [
        (H0, PROMPT_REVERSED),
        (H1, [15000.0, 12800.0, 11000.0]),
        (H2, [10500.0, 9500.0, 10000.0]),
    ])
    put_observations(st, [
        {"hour_utc": H0, "lower": 24000.0, "upper": 24000.0},
        {"hour_utc": H1, "lower": 12000.0, "upper": 13500.0},
        {"hour_utc": H2, "lower": 9800.0, "upper": 9800.0},
    ])
    body = verify(st, 0.0, 0.0)
    check("窄草稿 [0,0] -> counterexample", body.get("status") == "counterexample",
          f"status={body.get('status')}")
    ces = body.get("counterexamples", [])
    check("反例覆盖全部 3 个小时", len(ces) == 3, f"got {len(ces)}")

    # 用回包逐时流量 + 本次参算成员独立复算
    seeded = {
        H0: (PROMPT_MEMBERS, PROMPT_REVERSED),
        H1: ([12500.0, 13000.0, 14000.0], [15000.0, 12800.0, 11000.0]),
        H2: ([9000.0, 9800.0, 10600.0], [10500.0, 9500.0, 10000.0]),
    }
    ref_diffs: list[float] = []
    for ce in ces:
        h = ce["hour_utc"]
        y = ce["observed_value"]
        lo, hi = ce["observation_interval"]
        mA, mB = seeded[h]
        d_ref = ref_crps(mA, y) - ref_crps(mB, y)
        ref_diffs.append(d_ref)
        inside = lo - 1e-9 <= y <= hi + 1e-9
        match_echo = math.isclose(d_ref, ce["diff"], abs_tol=1e-9, rel_tol=1e-12)
        score_self_consistent = math.isclose(
            ce["crps_a"] - ce["crps_b"], ce["diff"], abs_tol=1e-9, rel_tol=1e-12
        )
        print(f"  {h}: y={y} in[{lo},{hi}]={inside} "
              f"echo diff={ce['diff']!r} recomputed={d_ref!r} match={match_echo}")
        check(f"{h} 反例流量落在实测区间内", inside)
        check(f"{h} 用参算数据复算分差与回包一致", match_echo,
              f"echo={ce['diff']} ref={d_ref}")
        check(f"{h} crps_a-crps_b 与 diff 自洽", score_self_consistent)

    avg_recomputed = math.fsum(ref_diffs) / len(ref_diffs)
    avg_reported = body.get("average_diff")
    check("平均差分可由逐时分差复算",
          avg_reported is not None
          and math.isclose(avg_reported, avg_recomputed, abs_tol=1e-10, rel_tol=1e-12),
          f"reported={avg_reported!r} recomputed={avg_recomputed!r}")
    check("复算平均分差确实越出草稿 [0,0]（远超 1e-12 容差）",
          avg_reported is not None and avg_reported < -1e-9,
          f"average_diff={avg_reported}")
    print(f"  >> 越界平均分差: {avg_reported!r}（独立复算 {avg_recomputed!r}，参考值 -114.81481481481481）")

    # ===== 场景 3：宽草稿与精确端点 -> approved =====
    print("\n===== 场景 3：宽草稿 / 精确可达端点 -> approved =====")
    wide = verify(st, -10**9, 10**9)
    check("宽草稿 [-1e9,1e9] -> approved", wide.get("status") == "approved",
          str(wide.get("status")))
    ri = wide.get("reachable_interval") or [None, None]
    exact = verify(st, ri[0], ri[1])
    check("以可达区间精确端点为草稿 -> approved（核准容差内）",
          exact.get("status") == "approved", f"reachable={ri}")

    # ===== 场景 4：中间溢出但回包数值可表示 -> 正常出数 =====
    print("\n===== 场景 4：极端量级，中间浮点溢出但结果可表示 =====")
    st = "ST-FIX-OVF-OK"
    put_forecast(st, "A", [(H0, [1e308, -1e308, 0.0, 0.0])])
    put_forecast(st, "B", [(H0, [0.0, 0.0, 0.0, 0.0])])
    put_observations(st, [{"hour_utc": H0, "lower": -1e308, "upper": -1e308}])
    body = verify(st, 0.0, 0.0)
    check("溢出中间计算后仍返回 counterexample 且字段全为有限数",
          body.get("status") == "counterexample"
          and all(math.isfinite(body[k]) for k in ("average_diff",))
          and all(math.isfinite(v) for c in body.get("counterexamples", [])
                  for v in (c["crps_a"], c["crps_b"], c["diff"])),
          str(body.get("status")))
    if body.get("counterexamples"):
        ce = body["counterexamples"][0]
        check("溢出场景复算值正确（crps_a=6.25e307, diff=-3.75e307）",
              ce["crps_a"] == 6.25e307 and ce["diff"] == -3.75e307,
              f"crps_a={ce['crps_a']} diff={ce['diff']}")

    # ===== 场景 5：原字段装不下必须回包的数值 -> 指出时次，暂缓核准 =====
    print("\n===== 场景 5：回包数值超出 float64 字段 -> value_out_of_range =====")
    st = "ST-FIX-OVF-BAD"
    put_forecast(st, "A", [(H0, [1e308])])
    put_forecast(st, "B", [(H0, [0.0])])
    put_observations(st, [{"hour_utc": H0, "lower": -1e308, "upper": -1e308}])
    body = verify(st, 0.0, 0.0)
    check("返回 value_out_of_range 暂缓核准",
          body.get("status") == "value_out_of_range", str(body.get("status")))
    check("指出涉及时次 H0", H0 in body.get("affected_hours", []),
          str(body.get("affected_hours")))
    check("未返回任何评分/反例数值字段",
          "counterexamples" not in body and "average_diff" not in body)

    print("\n" + ("=" * 60))
    if _failures:
        print(f"演示自检失败 {len(_failures)} 项: {_failures}")
        return 1
    print("全部演示自检通过：修复行为符合预期。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
