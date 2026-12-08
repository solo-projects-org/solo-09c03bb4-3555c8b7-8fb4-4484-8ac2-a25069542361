#!/usr/bin/env bash
# 修复演示：用 curl 复现月报核验的四个关键修复点。
# 用法: BASE_URL=http://127.0.0.1:8000 bash scripts/demo_fix.sh
# 前置: docker compose up --build  或  PYTHONPATH=. uvicorn app.main:app --port 8000
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
H0="2026-07-01T08:00:00Z"
H1="2026-07-01T09:00:00Z"
H2="2026-07-01T10:00:00Z"

j() { python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin), ensure_ascii=False, indent=2))'; }

echo "== 0. 健康检查 =="
curl -fsS "$BASE_URL/health"; echo

echo "== 1. 【修复点：成员重排】24000 实测；A=[4441.75,3597.62,29779.9]，B 倒序 =="
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-ORDER/forecasts/A" -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H0\",\"members\":[4441.75,3597.62,29779.9]}]}" >/dev/null
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-ORDER/forecasts/B" -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H0\",\"members\":[29779.9,3597.62,4441.75]}]}" >/dev/null
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-ORDER/observations/batches" -H 'Content-Type: application/json' \
  -d "{\"observations\":[{\"hour_utc\":\"$H0\",\"lower\":24000,\"upper\":24000}]}" >/dev/null
echo "-- 草稿 [0,0]：修复前误判 counterexample（假分差 ~5.46e-12），修复后必须 approved --"
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-ORDER/verifications" -H 'Content-Type: application/json' \
  -d '{"draft_lower":0,"draft_upper":0}' | j

echo "== 2. 【修复点：可复算的越界平均分差】水文组三小时参算数据 =="
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-HYD/forecasts/A" -H 'Content-Type: application/json' \
  -d "{\"hours\":[
    {\"hour_utc\":\"$H0\",\"members\":[4441.75,3597.62,29779.9]},
    {\"hour_utc\":\"$H1\",\"members\":[12500,13000,14000]},
    {\"hour_utc\":\"$H2\",\"members\":[9000,9800,10600]}
  ]}" >/dev/null
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-HYD/forecasts/B" -H 'Content-Type: application/json' \
  -d "{\"hours\":[
    {\"hour_utc\":\"$H0\",\"members\":[29779.9,3597.62,4441.75]},
    {\"hour_utc\":\"$H1\",\"members\":[15000,12800,11000]},
    {\"hour_utc\":\"$H2\",\"members\":[10500,9500,10000]}
  ]}" >/dev/null
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-HYD/observations/batches" -H 'Content-Type: application/json' \
  -d "{\"note\":\"水文组反例参算\",\"observations\":[
    {\"hour_utc\":\"$H0\",\"lower\":24000,\"upper\":24000},
    {\"hour_utc\":\"$H1\",\"lower\":12000,\"upper\":13500},
    {\"hour_utc\":\"$H2\",\"lower\":9800,\"upper\":9800}
  ]}" >/dev/null
echo "-- 草稿 [0,0]：返回逐时反例流量；average_diff=-114.81481481481481，可用回包流量独立复算 --"
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-HYD/verifications" -H 'Content-Type: application/json' \
  -d '{"draft_lower":0,"draft_upper":0}' | j

echo "== 3. 【修复点：中间溢出仍出数】1e308 量级，最终 CRPS 可表示 =="
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-OVF-OK/forecasts/A" -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H0\",\"members\":[1e308,-1e308,0,0]}]}" >/dev/null
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-OVF-OK/forecasts/B" -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H0\",\"members\":[0,0,0,0]}]}" >/dev/null
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-OVF-OK/observations/batches" -H 'Content-Type: application/json' \
  -d "{\"observations\":[{\"hour_utc\":\"$H0\",\"lower\":-1e308,\"upper\":-1e308}]}" >/dev/null
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-OVF-OK/verifications" -H 'Content-Type: application/json' \
  -d '{"draft_lower":0,"draft_upper":0}' | j

echo "== 4. 【修复点：字段装不下 -> 指出时次，暂缓核准】CRPS=2e308 超出 float64 =="
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-OVF-BAD/forecasts/A" -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H0\",\"members\":[1e308]}]}" >/dev/null
curl -fsS -X PUT "$BASE_URL/stations/ST-FIX-OVF-BAD/forecasts/B" -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H0\",\"members\":[0]}]}" >/dev/null
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-OVF-BAD/observations/batches" -H 'Content-Type: application/json' \
  -d "{\"observations\":[{\"hour_utc\":\"$H0\",\"lower\":-1e308,\"upper\":-1e308}]}" >/dev/null
curl -fsS -X POST "$BASE_URL/stations/ST-FIX-OVF-BAD/verifications" -H 'Content-Type: application/json' \
  -d '{"draft_lower":0,"draft_upper":0}' | j

echo "== 5. 独立复算校验（标准库 Python，无需第三方包） =="
python3 "$(dirname "$0")/demo_fix.py" "$BASE_URL"

echo "演示完成。"
