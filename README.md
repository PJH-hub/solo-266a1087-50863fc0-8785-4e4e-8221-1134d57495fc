# TSN 两跳错窗试配台（Flask）

产线控制指令要依次经过**两台交换机**的两个出口。本项目提供一个 Flask 试配页面：
网管填入两口速率、共同周期、第一口控制窗、第二口窗宽与端到端时限，
求解器在**整微秒**粒度扫描第二口开窗时刻 `t₂`，给出所有能守住端到端时限的
开窗时刻、两跳控制帧发帧时序，以及内置普通帧（各口长短不一）的发送时序与等待时间；
无解时在一次最小违规试配中指出**具体超时的控制帧**（`CTRL@P1` / `CTRL@P2`）与超时量。

页面默认展示**实发时序**：控制帧赶不上本口窗尾就不发；第一口没发时第二口标为
“未收到”，不画第二口控制帧实发条。若两口都在各自窗内发完、只是超过端到端时限，
仍按两跳实发时序显示（黄色“迟到”横幅）并报超时。同一轮试算的发送起止与超限量
收在“展开同一轮试算起止与超限量”折叠区（网管可核对模型数值）。普通帧仍按原规则
排队，只在控制窗外发送。

## 快速启动（Docker Compose，推荐）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

- 镜像内用 gunicorn 运行 `app:app`，容器自带 `/api/health` 健康检查。
- 停止：`docker compose down`。

> 本仓库的交付实测环境没有安装 Docker 守护进程，因此 Compose 未能在该沙箱内
> 实际拉起；`docker-compose.yml` 已通过 YAML 结构校验，应用本身已用 venv +
> gunicorn + 真实 HTTP 全量实测（见 `docs/交付报告.md`）。

## 本地开发启动（无 Docker）

```bash
python3 -m venv .venv                       # 若系统缺 ensurepip，可用 --without-pip + get-pip
.venv/bin/pip install -r requirements.txt

# 方式一：Flask 开发服务器
.venv/bin/flask --app app run --host 0.0.0.0 --port 8000

# 方式二：gunicorn（与容器一致）
.venv/bin/gunicorn --bind 0.0.0.0:8000 app:app
```

打开 <http://localhost:8000>，页面加载后会自动用默认参数执行一次求解。

## 页面输入

| 字段 | 含义 | 默认值 |
| --- | --- | --- |
| 第一口速率 R₁ / 第二口速率 R₂ | Mbps（支持小数） | 100 / 100 |
| 共同周期 T | µs，整数 | 1000 |
| 第一口控制窗起点 w₁ / 窗宽 W₁ | µs（窗须落在周期内） | 180 / 40 |
| 第二口窗宽 W₂ | µs（起点 t₂ 由求解器按整 µs 选择） | 60 |
| 端到端时限 D | µs，自周期起点 t=0 到第二口控制帧发完 | 250 |
| 手动 t₂ | 可选；填了就只演练该整数时刻 | 留空 |
| 高级：控制帧长 / 跳间转发时延 | 内置默认 128 B / 2 µs | 128 / 2 |

默认场景的结论：可行 `t₂ ∈ [143, 239]`（共 97 个整微秒时刻），推荐 `t₂=190`。
边界 `t₂=142` 时第二口控制帧超窗 **0.48 µs**（精确分数 12/25），页面定位 `CTRL@P2`
并说明第二口**未发出**该帧（实发条不绘制，只有试算值）。

## 模型与调度规则（与实现一一对应）

1. 帧串行时长 `d = 帧长(B) × 8 ÷ 速率(Mbps)`（µs）。引擎用 `fractions.Fraction`
   精确计算，整微秒边界判定不会被浮点误差翻转；接口展示值四舍五入到 6 位小数。
2. 周期控制帧 `CTRL` 在 t=0 就绪：
   - 第一口从窗起点 `w₁` 开始发送，`c1_end = w₁ + d₁`；必须 `c1_end ≤ w₁ + W₁`，
     **否则本口不发出该帧**（实发状态 `blocked_window`）。
   - **收全才进下一跳**（存储转发）：第二口就绪时刻
     `arr₂ = c1_end + fwd_delay`（`fwd_delay` 为链路传播+交换机处理的内置固定时延）。
     第一口未发出时第二口标为**未收到**（`not_received`）。
   - 第二口窗 `[t₂, t₂+W₂]`，实际起点 `c2_start = max(t₂, arr₂)`；
     若 `c2_end = c2_start + d₂ > t₂+W₂`，即**赶不上本口窗尾，不发出**；
     只有窗内发完的控制帧再检查 `c2_end ≤ D`（时限）。
     两口窗内发完但 `c2_end > D` 时，仍保留两跳实发时序，报“迟到”。
   - 试算字段（`tx_start_us`/`tx_end_us`、`e2e_completion_us`、
     `trial_t2_us`、`actual_start_us`/`actual_end_us`）沿用原含义：
     模型按到达与窗沿求得的发送起止，即使未发出也保留，便于核对超限量；
     实发字段（`sent`/`received`/`actual_tx_start_us`/`actual_tx_end_us` 等）
     才表示真正发出的区间。
3. `t₂` 扫描范围为整数 `[0, T−W₂]`（控制窗完整位于一个周期内）。
4. 普通帧（`app/traffic.py` 内置帧表，第一口 12 帧、第二口 13 帧，
   帧长 64–1500 B 长短不一）：
   - 只在控制窗**之外**发送；发送中途不可抢占/打断；
   - 启动一帧前检查能否在窗沿前完整发完，否则**提前停发**（不启动该帧），
     最早改到窗结束后发送（即 TSN 保护带行为）；
   - 每口按到达顺序 FIFO 串行调度；演练一个周期 `[0,T]`，周期内排不下的帧
     标记 `deferred`（顺延下一周期）；
   - 每帧输出到达、时长、开始、发完、等待时间（`start − arrival`）与文字说明。
5. 控制窗整段对普通帧封闭，因此普通帧不会推迟控制帧；普通帧的作用是演练
   门控/保护带与排队等待，并在甘特图与明细表中可核对。

## HTTP API

- `GET /api/health` → `{"status":"ok"}`
- `GET /api/defaults` → 默认参数 + 内置流量目录 + 规则
- `POST /api/solve` → 扫描全部 t₂，返回可行区间、推荐值与推荐时刻完整演练
- `POST /api/simulate` → 请求体带 `t2_us`，返回该时刻完整两跳时序与（若失败）诊断

请求体支持 JSON 或 form-urlencoded；字段名同时接受
`rate1_mbps/rate2_mbps/period_us/w1_start_us/w1_width_us/w2_width_us/deadline_us/t2_us`。
参数非法返回 `400 {"ok":false,"error":"…","field":"…"}`。

`/api/simulate` 的单口与链路对象除原有字段外，另给出实发视角：

- `ports[i].control`：`status`（`sent`/`blocked_window`/`not_received`）、
  `received`、`sent`、`actual_tx_start_us`、`actual_tx_end_us`、
  `window_miss_us`、`deadline_exceeded`；
- `chain`：`fail_mode`（`ok`/`hop1_blocked`/`hop2_blocked`/`late`）、
  `hop1_sent`、`hop2_received`、`hop2_sent`、`actual_completion_us`；
- `chain.hop1/hop2`：`sent`、`actual_tx_start_us`、`actual_tx_end_us`；
  另 `segments` 只在控制帧真正发出时包含 `kind="control"` 条。
- `failure`：`send_status`、`sent`、`hop1_sent`、`hop2_received`、`hop2_sent`；
  原有 `trial_t2_us`、`actual_start_us`、`actual_end_us`、`window_overrun_us`、
  `deadline_overrun_us` 等仍为**试算**含义。

```bash
curl -s -X POST http://localhost:8000/api/solve \
  -H 'Content-Type: application/json' \
  -d '{"rate1_mbps":100,"rate2_mbps":100,"period_us":1000,
       "w1_start_us":180,"w1_width_us":40,"w2_width_us":60,"deadline_us":250}' \
  | python3 -m json.tool | head -60
```

## 测试与实测

```bash
.venv/bin/python -m unittest discover -s tests -v     # 33 个引擎/API 测试
.venv/bin/python scripts/verify_demo.py                # 两跳错窗实测 + 断言（输出留存 docs/verify_output.txt）
.venv/bin/gunicorn --bind 127.0.0.1:8000 app:app &    # 先起服务
.venv/bin/python scripts/http_check.py                 # 对运行中服务做真实 HTTP 实测
node scripts/frontend_smoke.js                         # jsdom 执行真实 app.js 的前端冒烟（需 jsdom@24）
```

实测结果与未完成事项见 [`docs/交付报告.md`](docs/交付报告.md)。

## 目录结构

```
app/
  __init__.py      Flask 工厂 + WSGI app（gunicorn 入口 app:app）
  routes.py        页面与 /api/* 路由
  engine.py        精确计时、t2 整数扫描、诊断、普通帧调度与演练装配
  traffic.py       默认参数、内置周期控制帧与各口长短普通帧表
  templates/index.html
  static/css/styles.css
  static/js/app.js  原生 JS 前端（无外部 CDN 依赖，离线可用）
tests/             引擎不变量/边界/诊断/随机一致性 + Flask API 测试
scripts/           verify_demo.py、http_check.py、frontend_smoke.js
Dockerfile         python:3.11-slim + gunicorn + healthcheck
docker-compose.yml
docs/交付报告.md
```
