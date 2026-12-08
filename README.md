# CRPS 预报评分差核验服务

水文组月报核验接口：保存同一站、同一组 UTC 整点的 **A、B 两套集合预报** 与
**可整批改报的实测闭区间**，核验草稿中 **A 减 B 的平均 CRPS 分差闭区间**
是否覆盖全部可达分差；不覆盖时返回一组使分差越界的逐时流量反例。

## 1. 评分口径

单套集合预报 \(X=\{x_1,\dots,x_n\}\) 对实测值 \(y\) 的 CRPS：

\[
\mathrm{CRPS}(X,y)=\frac{1}{n}\sum_{i=1}^{n}|x_i-y|
-\frac{1}{2}\cdot\frac{1}{n^2}\sum_{i=1}^{n}\sum_{j=1}^{n}|x_i-x_j|
\]

- 第二项遍历**全部有序成员对，含自身配对**（\(i=j\) 贡献 0）。
- 每小时 A、B 两套预报**共用同一个实测取值**；各小时可独立取值。
- 实测只报到闭区间 \([L_h,U_h]\) 时，逐时分差
  \(d_h(y)=\mathrm{CRPS}(A_h,y)-\mathrm{CRPS}(B_h,y)\) 是关于 \(y\) 的分段线性
  函数，折点只出现在成员值处，因此区间极值只需在 **区间端点 + 落在区间内的
  成员值** 上评估。
- 平均可达分差区间：

\[
D_{\min}=\frac1H\sum_h \min_{y\in[L_h,U_h]}d_h(y),\qquad
D_{\max}=\frac1H\sum_h \max_{y\in[L_h,U_h]}d_h(y)
\]

各小时独立取值，故 \([D_{\min},D_{\max}]\) 内每个值都可达（逐时线性、平均值
连续）。草稿区间 \([a,b]\) 满足 \(a\le D_{\min}\) 且 \(D_{\max}\le b\)
（含 \(10^{-12}\) 浮点容差）才**核准**；否则返回越界一侧的逐时流量反例及
所得分差。

## 2. 数据模型（SQLite）

| 表 | 说明 |
| --- | --- |
| `forecasts` | 每（站、UTC 整点、A/B）一行，`members` 为 JSON 数组，唯一约束防重 |
| `observation_batches` | 每次整批改报一个不可变批次 |
| `observations` | 批次下每小时一条实测闭区间，`CHECK(lower <= upper)` 防倒置 |

- 一次核验只读取该站**最新一个批次**的生效实测（同一快照）。
- 改报是**整批替换**语义：新批次整体成为生效集，历史批次保留可查。
- 倒置区间或重复小时的批次**整批退回**，不写入任何数据，核验沿用原表。

## 3. 启动

### Docker Compose（推荐）

```bash
docker compose up --build
# 服务监听 http://localhost:8000，数据存于命名卷 crps-data
```

### 本地直接运行

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
# 数据库默认 ./data/crps.db，可用环境变量 CRPS_DB_PATH 覆盖
```

交互文档：<http://localhost:8000/docs>（OpenAPI/Swagger UI）。

## 4. API 一览

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| PUT | `/stations/{station}/forecasts/{A|B}` | 批量写入/覆盖一套预报（同载荷重复小时 422） |
| GET | `/stations/{station}/forecasts` | 查看该站全部预报 |
| POST | `/stations/{station}/observations/batches` | 整批提交实测；`accepted` 或整批 `rejected` |
| GET | `/stations/{station}/observations` | 当前生效实测（最新批次） |
| GET | `/stations/{station}/observations/batches` | 批次历史 |
| POST | `/stations/{station}/verifications` | 提交草稿区间核验 |

时间戳必须是**带时区的 UTC 整点**（如 `2026-07-01T08:00:00Z`，
`+08:00` 偏移会自动归一化到 UTC）；非整点、无时区一律 422。

### 核验响应三种状态

1. `approved`：草稿覆盖可达区间，返回 `reachable_interval`。
2. `counterexample`：未覆盖，返回 `average_diff` 及每个小时的反例流量
   （保证落在该小时实测闭区间内）、对应 A/B 的 CRPS 与分差。
3. `missing_observations`：有小时缺实测（或缺 A/B 预报），列出问题小时，
   **暂缓核准**，不做评分。

## 5. 可调用示例

```bash
# 依赖 curl；脚本内含全部 8 个场景
BASE_URL=http://127.0.0.1:8000 bash scripts/api_examples.sh
```

```bash
# 仅用 Python 标准库，无需第三方包
python3 scripts/api_examples.py
```

典型核验请求：

```bash
curl -sS -X POST http://127.0.0.1:8000/stations/ST-DEMO/verifications \
  -H 'Content-Type: application/json' \
  -d '{"draft_lower": -100, "draft_upper": 100}'
```

反例响应节选：

```json
{
  "status": "counterexample",
  "draft_interval": [0.0, 0.0],
  "reachable_interval": [-22.22222222222223, -22.22222222222223],
  "average_diff": -22.22222222222223,
  "counterexamples": [
    {
      "hour_utc": "2026-07-01T08:00:00Z",
      "observed_value": 1250.0,
      "observation_interval": [1250.0, 1350.0],
      "crps_a": 38.888888888888886,
      "crps_b": 61.111111111111114,
      "diff": -22.22222222222223
    }
  ]
}
```

## 6. 测试

```bash
pip install -r requirements.txt
pytest -q
```

- `tests/test_crps.py`：CRPS 公式手算对照、自身配对、折点/端点极值性质。
- `tests/test_api.py`：24 个端到端用例，覆盖整批退回、缺测暂缓、核准、
  双侧反例、改批替换、时区归一化、422 校验等。
- 另含 700 组随机数据的折点极值精确对照（开发期随机性质校验）。

## 7. 配置项

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CRPS_DB_PATH` | `./data/crps.db`（容器内 `/data/crps.db`） | SQLite 文件路径 |
| `CRPS_ABS_TOL` / `CRPS_REL_TOL` | `1e-12` | 草稿覆盖判定的浮点容差 |
