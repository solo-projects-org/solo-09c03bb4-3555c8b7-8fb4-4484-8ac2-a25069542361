#!/usr/bin/env bash
# 端到端 API 调用示例（需要服务已启动：docker compose up 或 uvicorn app.main:app）
# 用法: BASE_URL=http://127.0.0.1:8000 bash scripts/api_examples.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
ST="ST-DEMO"
H1="2026-07-01T08:00:00Z"
H2="2026-07-01T09:00:00Z"

echo "== 0. 健康检查 =="
curl -fsS "$BASE_URL/health"; echo

echo "== 1. 写入 A 套集合预报（同站两个 UTC 整点） =="
curl -fsS -X PUT "$BASE_URL/stations/$ST/forecasts/A" \
  -H 'Content-Type: application/json' \
  -d "{\"hours\":[
    {\"hour_utc\":\"$H1\",\"members\":[1200,1300,1400]},
    {\"hour_utc\":\"$H2\",\"members\":[1500,1600,1700]}
  ]}"; echo

echo "== 2. 写入 B 套集合预报 =="
curl -fsS -X PUT "$BASE_URL/stations/$ST/forecasts/B" \
  -H 'Content-Type: application/json' \
  -d "{\"hours\":[
    {\"hour_utc\":\"$H1\",\"members\":[1100,1300,1500]},
    {\"hour_utc\":\"$H2\",\"members\":[1400,1600,1800]}
  ]}"; echo

echo "== 3. 整批提交实测闭区间（H1 是区间，H2 是点值） =="
curl -fsS -X POST "$BASE_URL/stations/$ST/observations/batches" \
  -H 'Content-Type: application/json' \
  -d "{\"note\":\"7 月月报首批\",\"observations\":[
    {\"hour_utc\":\"$H1\",\"lower\":1250,\"upper\":1350},
    {\"hour_utc\":\"$H2\",\"lower\":1600,\"upper\":1600}
  ]}"; echo

echo "== 4. 反例：倒置区间 + 重复小时，整批退回，原表不变 =="
curl -fsS -X POST "$BASE_URL/stations/$ST/observations/batches" \
  -H 'Content-Type: application/json' \
  -d "{\"observations\":[
    {\"hour_utc\":\"$H1\",\"lower\":1400,\"upper\":1200},
    {\"hour_utc\":\"$H2\",\"lower\":1600,\"upper\":1600},
    {\"hour_utc\":\"$H2\",\"lower\":1610,\"upper\":1620}
  ]}"; echo

echo "== 5. 草稿区间足够宽 -> 核准 =="
curl -fsS -X POST "$BASE_URL/stations/$ST/verifications" \
  -H 'Content-Type: application/json' \
  -d '{"draft_lower":-100,"draft_upper":100}'; echo

echo "== 6. 草稿过窄（只报 0） -> 返回反例逐时流量与分差 =="
curl -fsS -X POST "$BASE_URL/stations/$ST/verifications" \
  -H 'Content-Type: application/json' \
  -d '{"draft_lower":0,"draft_upper":0}'; echo

echo "== 7. 缺测暂缓：换一个没有实测的站核验 =="
curl -fsS -X PUT "$BASE_URL/stations/ST-EMPTY/forecasts/A" \
  -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H1\",\"members\":[1,2]}]}"; echo
curl -fsS -X PUT "$BASE_URL/stations/ST-EMPTY/forecasts/B" \
  -H 'Content-Type: application/json' \
  -d "{\"hours\":[{\"hour_utc\":\"$H1\",\"members\":[2,3]}]}"; echo
curl -fsS -X POST "$BASE_URL/stations/ST-EMPTY/verifications" \
  -H 'Content-Type: application/json' \
  -d '{"draft_lower":-1,"draft_upper":1}'; echo

echo "== 8. 查看当前生效实测与批次历史 =="
curl -fsS "$BASE_URL/stations/$ST/observations"; echo
curl -fsS "$BASE_URL/stations/$ST/observations/batches"; echo
