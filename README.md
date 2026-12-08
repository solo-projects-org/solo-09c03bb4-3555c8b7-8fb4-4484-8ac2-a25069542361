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

### 1.1 数值可靠性（月报核验修复要点）

- **成员重排不改变结论**：CRPS 只依赖成员多重集。引擎先对成员排序归一化，
  再用 `fractions.Fraction` 按提交的十进制字面量做**精确有理运算**，
  因此同一套预报无论以何种顺序上报（例如把 B 套洪峰倒着报），
  A−B 分差与核准结论都逐位一致；两套相同多重集的预报草稿 `[0,0]`
  一定核准，不会再因浮点求和顺序产生 ~\(5\times10^{-12}\) 的假分差。
- **不吞越界分差**：可达区间、平均值与覆盖判定全部在精确有理数上完成，
  容差判定与 `math.isclose` 同口径（`max(abs_tol, rel_tol*max(|x|,|y|))`），
  评分相减/逐时汇总的浮点抵消与舍入不可能把超过容差的真实分差抹掉。
- **溢出与字段容量**：精确运算不会因中间 `abs(x-y)` 溢出成 `inf` 而得到
  `NaN`/空分差。回包所需数值若仍是有限 float64（JSON 数字字段），
  即使中间浮点会溢出也正常出数；若某个回包必须提供的数值超出 float64
  可表示范围（如 CRPS \(=2\times10^{308}\)），接口返回
  `value_out_of_range`，列出涉及时次并**暂缓核准**，绝不输出 NaN/空字段。
- 分差在回包时按 float64 序列化（等价于允许的回包舍入）；
  `members`、实测区间、`crps_a/crps_b` 等既有 JSON 数字字段格式不变。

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

### 核验响应四种状态

1. `approved`：草稿覆盖可达区间，返回 `reachable_interval`。
2. `counterexample`：未覆盖，返回 `average_diff` 及每个小时的反例流量
   （保证落在该小时实测闭区间内）、对应 A/B 的 CRPS 与分差。
3. `missing_observations`：有小时缺实测（或缺 A/B 预报），列出问题小时，
   **暂缓核准**，不做评分。
4. `value_out_of_range`：回包必须提供的数值超出 JSON 数字字段
   （float64）可表示范围；`affected_hours` 列出涉及时次，
   **暂缓核准**，不返回评分/反例数值。

## 5. 可调用示例

```bash
# 依赖 curl；脚本内含全部 8 个场景
BASE_URL=http://127.0.0.1:8000 bash scripts/api_examples.sh
```

```bash
# 仅用 Python 标准库，无需第三方包
python3 scripts/api_examples.py
```

### 5.1 本次月报核验修复的专项演示

```bash
# 纯 curl 请求序列（含 24000 倒序反例、三小时越界平均分差复算、
# 溢出出数、字段装不下暂缓四个修复点）
BASE_URL=http://127.0.0.1:8000 bash scripts/demo_fix.sh

# 带断言的自检客户端（标准库）：会用回包逐时流量 + 种子参算数据
# 独立复算 CRPS 与平均分差，全部通过时退出码为 0
python3 scripts/demo_fix.py http://127.0.0.1:8000
```

专项演示的关键数据（即水文组反例口径）：同一小时实测 `24000`，
A、B 两套洪峰预报同为多重集 `[4441.75, 3597.62, 29779.9]`，
仅 B 按 `[29779.9, 3597.62, 4441.75]` 倒序上报——修复后
`POST /stations/ST-FIX-ORDER/verifications` 草稿 `[0,0]` 返回
`approved`、`reachable_interval=[0.0, 0.0]`。

三小时参算站 `ST-FIX-HYD`（H0 即上例，H1 实测区间 `[12000,13500]`、
H2 点值 `9800`）对草稿 `[0,0]` 返回 `counterexample`，越界平均分差
`average_diff = -114.81481481481481`；`scripts/demo_fix.py` 用回包的
逐时流量与原始成员独立复算，逐时与平均结果均一致。

典型核验请求：

```bash
curl -sS -X POST http://127.0.0.1:8000/stations/ST-DEMO/verifications \
  -H 'Content-Type: application/json' \
  -d '{"draft_lower": -100, "draft_upper": 100}'
```

反例响应节选（固定随机种子无关的确定性结果）：

```json
{
  "status": "counterexample",
  "draft_interval": [0.0, 0.0],
  "reachable_interval": [-22.22222222222222, -22.22222222222222],
  "average_diff": -22.22222222222222,
  "counterexamples": [
    {
      "hour_utc": "2026-07-01T08:00:00Z",
      "observed_value": 1250.0,
      "observation_interval": [1250.0, 1350.0],
      "crps_a": 38.888888888888886,
      "crps_b": 61.111111111111114,
      "diff": -22.22222222222222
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
- `tests/test_api.py`：17 个端到端用例，覆盖整批退回、缺测暂缓、核准、
  双侧反例、改批替换、时区归一化、422 校验等。
- `tests/test_fixes.py`：本次修复的 19 个回归用例（含 6 种成员排列参数化），
  覆盖 24000 倒序误判、重排逐位不变、容差边界、越界平均分差可复算、
  1e308 中间溢出正常出数、`value_out_of_range` 指出涉时时次暂缓、
  以及 **700 组随机数据**的折点极值独立对照与排列不变性。
- 全套合计 43 个用例（`test_crps.py` 7 + `test_api.py` 17 + `test_fixes.py` 19）。
- 仓库根目录 `pytest.ini` 设置 `pythonpath = .`，直接 `pytest` 即可导入 `app`。

## 7. 配置项

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `CRPS_DB_PATH` | `./data/crps.db`（容器内 `/data/crps.db`） | SQLite 文件路径 |
| `CRPS_ABS_TOL` / `CRPS_REL_TOL` | `1e-12` | 草稿覆盖判定的浮点容差 |
