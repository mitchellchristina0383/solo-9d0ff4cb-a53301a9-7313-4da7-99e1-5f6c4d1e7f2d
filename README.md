# 冷库门 Wi-Fi 换接入点 · 扫码逾期演练台

盘点枪经过冷库门时可能从一个 Wi-Fi 接入点（AP）切换到另一个。本项目用一个
Flask 演练页把「按秒接入 / 发单 / 逾期」过程离散化，自动求出**按时送达笔数最多**
的换点安排，列出逐秒时间线与逾期记录；并支持在时间线上**点选一次关联模拟失败**，
系统从失败时刻断开重排，保留已送达记录与送达时刻。

- 后端：Flask + 纯 Python 调度引擎（记忆化动态规划，无外部服务依赖）
- 前端：原生 HTML/CSS/JS（无构建步骤、无 CDN 依赖，离线可用）
- 部署：Docker Compose 一键启动
- 另有独立的 **现场复盘页 `/review`**：录入逾期扫码编号/扫码秒/期限，分批录入两个 AP
  对同一把盘点枪的连通/断连时段，按秒自动判定「全程断连 / 继续查发单 / 待补查」，
  支持单笔查询、整批浏览与撤掉误录批次后按剩余批次重算（见下文「现场复盘页」）。

## 快速开始（Docker Compose，推荐）

```bash
docker compose up --build
```

启动后浏览器打开 <http://localhost:5000> （调度演练台）；现场复盘页在
<http://localhost:5000/review> ，两页顶栏互相有入口。容器内由 gunicorn 提供服务，
`docker compose logs -f` 可看日志，`docker compose down` 停止（复盘数据保存在
命名卷 `review-data`，`docker compose down -v` 才会一并删除）。

> 端口映射为 `5000:5000`，如被占用可修改 `docker-compose.yml` 的 `ports`。

## 本地直接运行（不用 Docker）

需要 Python 3.10+：

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py                      # 监听 0.0.0.0:5000
# 或用与容器相同的入口：
gunicorn --bind 0.0.0.0:5000 --workers 2 app:app
```

打开 <http://127.0.0.1:5000> 。页面加载后会用内置示例自动生成初排。

## 页面怎么用

1. **填参数**（左侧表单）
   - 扫描目标耗时、关联耗时（整数秒，各 1–30s，合计 ≤ 60s）；
   - 两个 AP 的名称与可用时段（闭区间整数秒 `开始–结束`，0–60）；
   - 单选「初始接入点」（演练开始时盘点枪已挂在该 AP）；
   - 每笔扫码记录的**扫码时刻**与**送达期限**（0–60 整数秒），可增删行；
   - 「恢复示例」会载入内置的冷库门场景并立即重新计算。
2. **生成最优初排**：点击「生成最优初排」（页面打开时已自动执行一次）。
   右侧给出：按时/逾期/总数/接入次数/占用秒数统计、60 秒甘特总览、
   0–60s 逐秒时间线、逾期记录表、送达明细表。
3. **模拟关联失败**：在初排时间线中点击任意橙色「关联」行（或甘特图中的
   橙色关联块）。该关联在其**开始秒**被注入失败，扫码枪断开；页面显示失败横幅、
   红色失败标记，并给出从该秒重排后的完整时间线、统计与逾期清单；
   失败前已送达的记录及其送达时刻原样保留。
4. 点击「↺ 重新生成初排」可回到未注入失败的最优初排，再次演练。

### 内置示例的预期结果

| 阶段 | 结果 |
| --- | --- |
| 最优初排 | 10 笔中 **9 笔按时**，`R8`（13s 扫码、期限 16s）逾期；J1 在 12s 开始扫描、14–16s 关联 AP-B、17s 接通，`R9` 于 17s 压线送达（期限 18s） |
| 点击 J1 关联（第 14s 失败）后续排 | 保留 `R1–R7` 共 7 笔及原送达时刻；新序列 RS1 于 14s 开始、19s 接通；最终 **8 笔按时**，逾期 `R8、R9`（R9 因失败重启接入而错过 18s 期限） |

这组数据专门用来展示「换点/关联失败会让哪些扫码记录逾期」。把期限调松或把
AP 时段调重叠，初排可能全部按时；调紧则会出现更多逾期——优化器始终给出当前
输入下的最大按时笔数安排。

## 调度语义（实现口径）

- 演练时长固定 60 秒，时间为整数秒时刻 `t∈[0,60]`；时间线逐秒成行（61 行）。
- AP 可用时段为闭区间 `[start,end]`，支持每个 AP 多个区间（API/引擎支持，
  页面表单目前每 AP 一个时段）。
- 接入序列从 `s` 开始：扫描 `scan_sec` 秒 → 紧接着关联 `assoc_sec` 秒，
  完成时刻 `c=s+scan_sec+assoc_sec`；**仅当目标 AP 在 `c` 可用才接通**，
  最早 `c` 秒可发单；整个接入期间暂停发单。
- 已连接 AP 在 `t` 可用时，每秒至多发一笔；只发队列中按
  `(扫码时刻, 输入序号)` 最早、且 `deadline ≥ t` 的记录；逾期记录不补发。
- 优化目标向量按字典序最大化：
  `(按时送达数, −接入序列数, −接入总秒数, −送达时刻之和)`，
  即先最大化按时笔数，并列时少换点、少占用、早送达。
- 求解器是带记忆化的时间步 DP，状态为 `(当前秒 t, 连接 AP 或 None, 待发队列元组)`；
  测试中用独立的无记忆暴力 DFS 对 250 组随机小规模配置对拍，结果一致。

## HTTP API

所有请求/响应均为 JSON，错误返回 HTTP 400/500 与 `{"ok":false,"error":"..."}`。

### `GET /api/health`
健康检查。

### `GET /api/defaults`
返回内置示例配置 `{"ok":true,"config":{...}}`。

### `POST /api/plan`
请求体就是配置对象：

```json
{
  "scan_sec": 2,
  "assoc_sec": 3,
  "initial_ap": "ap1",
  "aps": [
    {"id": "ap1", "name": "冷库门内侧 AP-A", "start": 0, "end": 12},
    {"id": "ap2", "name": "冷库门外侧 AP-B", "start": 14, "end": 60}
  ],
  "records": [
    {"id": "R1", "scan_time": 0, "deadline": 4}
  ]
}
```

响应包含：`joins`（最优接入序列）、`rows`（61 行逐秒时间线）、
`delivered`、`overdue`、`associations`（可点选关联清单）、`stats`、`search`
（DP 状态数与最优目标值）以及归一化后的 `config`。

### `POST /api/reschedule`

```json
{
  "config": { "...": "与 /api/plan 相同的配置" },
  "joins": [ { "id": "J1", "start": 12, "target": "ap2" } ],
  "assoc_id": "J1"
}
```

服务端先对 `joins` 做确定性仿真，定位 `assoc_id` 对应关联块的开始秒 `f`
（失败时刻），保留所有 `delivered_at < f` 的记录，再从 `f`、断线状态用 DP
重排余下记录，返回合并后的 `rows/delivered/overdue/joins/stats` 与
`failure`、`preserved`。该接口无状态，可对任意当前 `joins` 调用。

## 现场复盘页（`/review`）

演练台顶栏右侧「🛠 现场复盘页」进入；复盘页顶栏可返回调度演练台。该页用于
**逾期扫码的事后归因**：值班员录入一笔已逾期扫码的编号、扫码秒与期限，再分
多个批次录入 AP-A（`ap1`）/ AP-B（`ap2`）对同一把盘点枪的连通（`connected`）
或断连（`disconnected`）时段。

### 判定口径（实现于 `reviewengine.py`，纯函数 `judge()`）

- 时间一律是**已对齐的班次整数秒**（允许 0–86400）；所有时段与判定窗口
  `[扫码秒, 期限]` 都是**闭区间，含两端**（`[15,15]` 只覆盖第 15 秒）。
- 对窗口内每一秒、每个 AP，汇总**当前剩余全部批次**的记录（差分事件扫描，
  跨批次重叠按秒合并）：
  - 覆盖记录状态一致 → 确认 `connected` / `disconnected`；
  - 无记录覆盖 → `unknown / missing`（**缺记录**）；
  - 多条覆盖记录状态不一致 → `unknown / conflict`（**相互矛盾**）；
    矛盾秒按未知处理，其中夹着的「连通」记录**不算确认连通**。
- 结论优先级：
  1. 窗口内每秒、两个 AP 都确认断连 → `full_disconnect`（**全程断连**）；
  2. 否则任一 AP 有任意一秒确认连通 → `check_dispatch`（**继续查发单**）；
  3. 其余 → `pending`（**待补查**），并把每个 AP 的未知秒合并为时段列出，
     区分「缺记录」与「记录矛盾」。
- **撤掉一批误录日志**：`DELETE .../batches/<bid>` 后该批次从存储删除，判定
  按剩余批次重算；被撤批次与其他批次重叠的秒，仍由其他批次的记录按同一规则
  判断（判定函数只依赖传入批次，天然满足）。
- 页面左侧是整批复盘单列表（结论徽章、窗口、批次数）与按编号/枪号的搜索框
  （回车定位单笔，也支持 `/review?code=编号` 直达）；右侧是单笔详情：结论横幅、
  三结论规则卡、两 AP 秒级状态条（分段按秒比例）、待补查时段表、确认连通证据
  表、≤120 秒窗口的逐秒核对表、批次清单（每批可「撤掉此批」）与补录表单
  （可先「预览判定」再提交）。另有「载入示例复盘」按钮幂等写入三套示例，
  分别演示三种结论。

### 复盘 HTTP API

所有请求/响应均为 JSON；校验错误 400、不存在 404，响应同样是
`{"ok":false,"error":"..."}`。字段名对常见别名（`scan_code/state/start_sec`、
中文枚举「连通/断连」、`AP-A/AP-B`、数字字符串等）做了宽容归一化，规范输出
使用上述小写字段。

- `GET /review`：复盘页。
- `GET /api/review/cases`：整批列表，返回 `{ok, cases:[摘要...], summary:{...}}`，
  摘要含 `verdict/verdict_label/batch_count/entry_count/pending_count`。
- `POST /api/review/cases`：新建复盘单，体如
  `{"code":"YS-01","scan_sec":10,"deadline":20,"gun":"盘点枪 G-07",
    "batches":[ {"label":"第1批","entries":[...]} ]}`（`batches` 可省略或随单
  带入首批）；编号唯一，重复返回 400。返回 `{ok, case:{...含 batches 与 judgment}}`。
- `GET /api/review/cases/<cid>`：单笔详情（含全部批次与完整 `judgment`）。
- `DELETE /api/review/cases/<cid>`：删除整单及其全部批次。
- `POST /api/review/cases/<cid>/batches`：补录一个批次，体为
  `{"label":"...","entries":[{"ap":"ap1","status":"disconnected","start":10,"end":20}]}`；
  返回更新后的完整 `case`（含重算判定）。
- `DELETE /api/review/cases/<cid>/batches/<bid>`：撤掉一批，返回剩余批次重算后的
  完整 `case`；批次不存在返回 404。
- `POST /api/review/judge`：**无状态判定预览**，体为
  `{"case":{"code":...,"scan_sec":...,"deadline":...},"batches":[...]}`
  （也接受扁平字段），返回 `{ok, judgment}`，不落库。
- `POST /api/review/seed`：幂等载入三套示例复盘（固定编号 `SCAN-DEMO-01..03`）。

### 复盘数据存储

复盘数据保存在服务端 JSON 文件（默认 `/workspace/data/review_store.json`，
可用环境变量 `REVIEW_DATA_FILE` 覆盖；Docker Compose 中为
`/app/data/review_store.json` 并挂载命名卷 `review-data`）。`ReviewStore`
用进程内 `RLock` + `fcntl.flock` 跨进程排他锁 + 临时文件原子替换，因此
gunicorn 多 worker 下并发读写一致（已用 24 并发建单压测验证）。

## 测试与自测

```bash
# 单元/API 测试（52 项：演练引擎 24 + 复盘引擎/API 28；含 250 组 DP↔暴力对拍）
pip install pytest
python -m pytest tests/ -q

# 演练台网页全链路自测（进程内 test client，34 项断言）
python scripts/selftest_web.py --inproc

# 复盘页全链路自测（进程内，56 项断言：补录/冲突/撤批前后判定、错误契约、种子幂等）
python scripts/selftest_review.py --inproc

# 对正在运行的服务做 HTTP 黑盒自测（演练台 34 项 / 复盘页 56 项）
python app.py &
python scripts/selftest_web.py --base http://127.0.0.1:5000
python scripts/selftest_review.py --base http://127.0.0.1:5000

# 真实 DOM 点击自测（需要 jsdom；演练台 24 项、复盘页 31 项）
npm install jsdom            # 或把 jsdom 装到 /tmp/jsdomtest（脚本有回退路径）
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000
node scripts/review_click_selftest.mjs --base http://127.0.0.1:5000
```

复盘自测的核心叙事固定为：建单 `10–20s` 无记录（待补查）→ B1（AP-A 断连
10–14、AP-B 断连 10–20）→ B2（AP-A 断连 15–20）补录后**全程断连** →
录入冲突批 B3（AP-A 连通 12–18，与 B1/B2 重叠）后**待补查（矛盾 12–18）** →
**撤掉 B3 后恢复全程断连**，且 `12–18` 重叠秒仍由 B1/B2 判定；另有一单验证
「AP-B 第 15s 确认连通 → 继续查发单」。

## 目录结构

```
.
├── app.py                     # Flask 路由与应用工厂（演练 + 复盘 API）
├── simengine.py               # 演练配置校验、DP 优化、逐秒仿真、失败续排
├── reviewengine.py            # 复盘归一化、秒级聚合判定、JSON 文件存储（多 worker 安全）
├── templates/index.html       # 演练页（Jinja + 注入示例配置）
├── templates/review.html      # 现场复盘页（建单/整批列表/单笔详情/批次录入）
├── static/css/styles.css      # 样式（响应式，含复盘页状态条/徽章/表格）
├── static/js/app.js           # 演练页表单、渲染、点击失败续排交互
├── static/js/review.js        # 复盘页列表/查询/判定渲染/补录预览/撤批交互
├── tests/                     # pytest：演练引擎/API（24）+ 复盘引擎/API（28）
├── scripts/selftest_web.py   # 演练页 HTTP/进程内网页自测（34 项）
├── scripts/selftest_review.py # 复盘页 HTTP/进程内自测（56 项，含撤冲突批前后对照）
├── scripts/web_click_selftest.mjs       # 演练页 jsdom 真实点击自测（24 项）
├── scripts/review_click_selftest.mjs    # 复盘页 jsdom 真实点击自测（31 项）
├── requirements.txt
├── Dockerfile
├── docker-compose.yml         # 含 review-data 命名卷与 REVIEW_DATA_FILE
└── .dockerignore
```
