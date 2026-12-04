# 交付说明：冷库门 Wi-Fi 换点扫码逾期演练台

> 任务：Flask 演练页，录入两个 AP 可用时段、初始 AP、扫描/关联耗时、每笔扫码时刻与
> 送达期限；60 秒内按秒安排；接入先扫描后关联、两步结束时目标可用才接通、期间暂停
> 发单；已连 AP 可用时每秒最多发一笔、只发尚未逾期的最早待发记录；求按时笔数最多的
> 安排，列出时间线与逾期记录；在时间线上点选一次关联模拟失败，从该时刻重排并保留已
> 送达记录与时刻；Docker Compose 启动；交付前核对改动并在网页自测初排与失败续排。

## 一、实现内容

### 1. 调度引擎 `simengine.py`（纯 Python，无第三方依赖）

- **配置归一化与校验** `normalize_config()`：整数秒范围校验（时刻 0–60、耗时 1–60
  且扫描+关联 ≤ 60）、两个 AP、时段 `[start,end]` 闭区间（引擎/API 支持每 AP 多区间）、
  初始 AP 必须在两 AP 之中、记录编号唯一、最多 100 笔；非法输入抛 `ConfigError`。
- **时间语义**：整数秒 `t∈[0,60]`，时间线 61 行；AP 时段闭区间；记录在 `scan_time`
  到达队列；`deadline≥t` 才可发；送达时刻即发送秒；逾期记录剔除不补发。
- **接入序列建模**：`s` 开始 → 扫描 `scan_sec` 秒（行 `s..s+a-1`）→ 紧接着关联
  `assoc_sec` 秒（行 `s+a..s+a+b-1`）→ 完成时刻 `c=s+a+b`；在 `c` 判定目标 AP
  是否可用，可用才接通，最早 `c` 秒发单；接入块内不发单（但仍推进扫码到达/逾期）。
- **最优安排 DP** `optimize()`：状态 `(t, 连接 AP 或 None, 待发队列元组)`，记忆化
  递归；每状态枚举「本秒按规则服务/等待」与「开始接入到 AP1/AP2（任意合法开始秒）」；
  价值向量字典序最大化 `(按时数, −接入次数, −接入秒数, −送达时刻和)`，保证先最大化
  按时笔数，并列时少换点、少占用、早送达；随后按相同选项顺序重构出具体 `joins`。
- **逐秒仿真** `simulate()`：由给定 joins 生成 61 行时间线（scan/assoc/send/idle、
  完成事件、连接态、原因）、`delivered`、`overdue`、统计与可点选关联清单；校验接入
  序列不重叠。
- **失败续排** `reschedule_at()`：对当前计划中被点选的关联，以其**关联段第一秒**
  `f=assoc_start` 为失败时刻（扫描已完成、关联刚开始即失败、枪断开）；保留所有
  `delivered_at<f` 的记录与原送达时刻；以 `conn=None`、`t0=f` 和剩余队列调用 DP
  求后缀最优；合并「初排前缀行 + 续排后缀行」，在 `t=f` 行挂失败标记，返回合并
  时间线、最终送达/逾期、新有效 joins（旧已完成序列保留原 id，续排序列 `RS*`）。

### 2. Flask 服务 `app.py`

- `GET /` 渲染演练页（把 `DEFAULT_CONFIG` 以 JSON 注入页面，作为“恢复示例”单一数据源）。
- `GET /api/health`、`GET /api/defaults`。
- `POST /api/plan`：配置 → 最优初排完整结果；`POST /api/reschedule`：
  `{config, joins, assoc_id}` → 失败续排合并结果。
- 配置错误返回 400 与中文 `error`；未预期异常返回 500 并记日志；`app.json.ensure_ascii=False`。
- 应用工厂 `create_app()` 便于测试；`python app.py` 可直接起开发服务器。

### 3. 前端 `templates/index.html` + `static/css/styles.css` + `static/js/app.js`

- 左侧表单：扫描/关联耗时、两张 AP 卡片（名称、可用起止、初始 AP 单选）、
  动态扫码记录行（增删、自动编号 R1…）、生成/恢复示例按钮、内联错误框、规则说明。
- 右侧结果：6 个统计卡（按时/逾期/总数/失败前保留/接入次数/占用秒）、失败横幅、
  60 秒甘特总览（AP 时段带、扫描蓝块、关联橙块、发单绿点、失败红标、5 秒刻度、图例）、
  0–60s 逐秒时间线（关联行为原生 `<button>`，可键盘操作；显示动作/元信息/记录与
  接通/失败芯片）、逾期表与送达明细表。
- 交互：页面加载即用示例自动初排；事件委托处理时间线与甘特中关联块的点击 →
  `POST /api/reschedule` → 整体重渲染并滚动到横幅；续排后关联不可再次点击
  （需求为“点选一次”），提供「重新生成初排」；表单前后端双重校验；所有用户文本
  经 `escapeHtml`；无任何外部 CDN/字体/图片依赖，离线可用；含响应式布局。

### 4. 容器化

- `Dockerfile`（`python:3.12-slim`，先拷 requirements 利用层缓存，拷贝应用，
  gunicorn 2 worker 启动 `app:app`，内置 healthcheck）。
- `docker-compose.yml`（服务 `coldstore-wifi-drill`，端口 `5000:5000`，
  `restart: unless-stopped`，healthcheck，`TZ=Asia/Shanghai`）。
- `requirements.txt`（Flask、gunicorn）、`.dockerignore`、`.gitignore`。

### 5. 测试与自测脚本

- `tests/test_engine.py`：默认示例叙事断言、闭区间/边界/每秒一笔/FIFO 逾期跳过、
  接入暂停与结束时可用性、重叠拒绝、6 类非法配置、**250 组随机小规模配置上 DP 与
  独立无记忆暴力 DFS 对拍**、续排后缀最优性。
- `tests/test_api.py`：页面/静态资源/默认配置/初排/校验 400/续排完整流程/错误契约。
- `scripts/selftest_web.py`：按浏览器顺序的 34 项断言，支持 `--inproc` 与对真实
  运行服务的 HTTP 黑盒模式。
- `scripts/web_click_selftest.mjs`：jsdom 加载真实页面与 `app.js`，真实点击
  时间线 J1 关联按钮，校验 DOM 变化与请求载荷，再测重置与表单校验（24 项）。

## 二、默认示例的推演结论（页面开箱即见）

配置：扫描 2s + 关联 3s；初始 AP-A 可用 `[0,12]`；AP-B 可用 `[14,60]`；
10 笔记录（R1–R10，时刻/期限见 `simengine.DEFAULT_CONFIG`）。

- **最优初排**（DP，200 个缓存状态）：J1 在 `t=12` 开始切到 AP-B
  （扫描行 12–13；关联行 14–16；`t=17` 判定 AP-B 可用并接通）。
  送达：R1@0、R2@1、R3@2、R4@4、R5@6、R6@9、R7@11、R9@17（期限 18，余量 1s）、
  R10@18 —— **9/10 按时**；**R8**（13s 扫码、期限 16）在 `t=17` 被判定逾期。
- **点选 J1 关联（失败时刻 f=14）续排**：保留 R1–R7 共 7 笔及原送达时刻；
  断线后 RS1 从 14s 重新完整接入（扫描 14–15、关联 16–18、19s 接通）；
  R8 于 17s 逾期、R9 于 19s 错过 18s 期限逾期，R10@19 送达。
  合并结果 **8/10 按时，逾期 R8、R9**——直观展示“一次关联失败新增了 R9 逾期”。

## 三、实测结果（本环境实际执行）

环境：Linux 容器（uid 1001，无 root/sudo），系统 Python 3.11.2（无 pip/ensurepip，
经 get-pip 在 `/tmp/venv` 建虚拟环境安装 Flask 3.1.3、pytest 9.2.0；另按
`requirements.txt` 范围安装 gunicorn 23.0.0 做容器入口验证）；Node v22.23.4 +
jsdom 24（装在 `/tmp/jsdomtest`）；Playwright 1.65.2 + Chromium 159（自行下载
deb 补齐 libnss3/libatk 等 17 个系统库后可启动，仅用于截图走查）。

| 验证 | 命令 | 结果 |
| --- | --- | --- |
| 单元 + API 测试 | `/tmp/venv/bin/python -m pytest tests/ -q` | **24 passed**（含 250 组 DP↔暴力对拍，全部一致） |
| 网页自测（进程内） | `python scripts/selftest_web.py --inproc` | **34/34 PASS** |
| 真实 Flask 服务 HTTP 黑盒 | 后台 `python app.py`（:5000）后 `python scripts/selftest_web.py --base http://127.0.0.1:5000` | **34/34 PASS**，脚本退出码 0 |
| 真实 DOM 点击 | `node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000` | **24/24 PASS**，退出码 0；覆盖自动初排、点击 J1、续排渲染/横幅/逾期表/甘特标记/请求体、重置、表单校验，无未捕获脚本异常 |
| 容器同款 WSGI 入口（Flask dev 栈） | `gunicorn --bind 127.0.0.1:5001 app:app`（gunicorn 27） | `/api/health` 200；`POST /api/plan` 返回 `ok=true on_time=9 overdue=1 rows=61` |
| 容器依赖范围终检 | 按 `requirements.txt` 装 **gunicorn 23.0.0** 起在 :5002，对其跑 `selftest_web.py --base ...:5002` | **34/34 PASS**（即 Docker CMD 的 `gunicorn app:app` 路径） |
| 真实浏览器视觉走查 | Playwright/Chromium 打开 :5001，初排与点击 J1 续排各截全页/区域图 | 页面无 console/page 错误；统计卡、甘特、61 行时间线、失败红标/横幅、两张表布局与配色正确（无头容器缺中文字体，截图里中文呈方块，真实浏览器/评测环境字体正常；中文文本已由 jsdom/HTTP 断言覆盖） |
| 静态契约 | 上述 HTTP 自测包含 `GET /`、`/static/js/app.js`、`/static/css/styles.css` | 均 200，首页含全部关键控件与接口标记；全部 Python 文件 `py_compile` 通过；`docker-compose.yml` YAML 解析通过 |

核对改动：交付前运行 `git status`/文件清单核对，新增文件为
`app.py simengine.py requirements.txt Dockerfile docker-compose.yml .dockerignore
.gitignore README.md DELIVERY.md templates/index.html static/css/styles.css
static/js/app.js tests/（2 个测试 + conftest） scripts/（2 个自测脚本）`；
Python 文件全部通过字节码编译；测试与自测在最终代码上复跑通过。

## 四、Docker Compose 情况（如实说明）

- `Dockerfile` 与 `docker-compose.yml` 已按生产习惯写好（gunicorn、健康检查、
  端口、重启策略、构建上下文忽略规则），在装有 Docker 的机器上执行
  `docker compose up --build` 即可在 <http://localhost:5000> 使用。
- **本沙箱没有 Docker**：`docker`/`docker compose` 命令不存在，无
  `/var/run/docker.sock` 与 dockerd，且访问 `registry-1.docker.io` 超时
  （PyPI 与 npm  registry 可达），因此**未能在本环境实际执行 `docker compose up`
  和镜像构建**。作为等价验证：Dockerfile 的启动命令 `gunicorn -b 0.0.0.0:5000
  app:app` 已用 `requirements.txt` 版本范围内的 gunicorn 23.0.0 实际启动，并对该
  进程跑完全部 34 项 HTTP 网页自测；应用仅依赖 Flask（本地实测 3.1.3），镜像内
  `pip install` 走 PyPI。唯一未做的是 `python:3.12-slim` 镜像内构建本身（本地
  验证用系统 Python 3.11）。此为当前唯一未能端到端执行的交付环节。

## 五、未完成项 / 已知边界

1. **未实际跑 Docker Compose**（环境无 Docker 守护进程且 Docker Hub 不可达）；
    compose/Dockerfile 未经真实构建验证，建议在目标机器首次 `docker compose up --build`
   时观察一次构建日志。
2. 页面上每个 AP 只提供**一个可用时段**表单；引擎与 API 已支持每 AP 多个区间，
   如需多时段 UI 可再加动态区间行。
3. 失败演练按需求实现为**单次点选**：续排后的时间线关联不再触发第二次失败
   （页面提供“重新生成初排”）；后端 `/api/reschedule` 本身无状态，可对任意当前
   joins 连续调用（jsdom 脚本覆盖了重置后再次初排）。
4. 模型是教学/演练口径的离散秒级抽象：未建模 Wi-Fi 重传/ DHCP / 信号强度渐变、
   扫码枪硬件扫码耗时与发单网络耗时（“扫描耗时”指接入流程中扫描目标 AP 的耗时，
   与每笔库存扫码时刻相互独立）、以及跨秒边界的亚秒行为；所有时刻为整数秒、
   时段为闭区间，已在页面规则与 README 写明。
5. 已用 Playwright/Chromium 做真实浏览器截图走查（初排/续排全页 + 时间线/甘特
   特写），无 JS 错误、布局与交互状态正确；该无头容器缺中文字体，截图内中文呈方块，
   不影响真实浏览器渲染（中文文本已由 jsdom 与 HTTP 断言逐项核对）。
6. 按协作约定**未执行 git commit**，全部成果保留在工作区未提交状态，等待确认后再提交。

## 六、复现命令（在 /workspace 下）

```bash
# 测试
python -m pytest tests/ -q
# 网页自测（二选一或都跑）
python scripts/selftest_web.py --inproc
python app.py &                 # 另开终端
python scripts/selftest_web.py --base http://127.0.0.1:5000
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5000
# 容器交付
docker compose up --build       # 浏览器打开 http://localhost:5000
```

---

# 七、现场复盘页增量（2026-12-04 交付）

> 任务：在演练台新增「现场复盘页」。值班员录入已逾期扫码编号、扫码秒、期限，
> 再分批录入两个 AP 对同一把盘点枪的连通/断连时段；时间用已对齐班次秒、区间含
> 两端；同一 AP 缺记录或记录矛盾的秒视为未知；扫码到期限每秒都能确认两个 AP
> 断连 → 全程断连；任一 AP 有一秒确认连通 → 提示继续查发单；其余列出待补查的
> AP 与时段；网页可查单笔或看整批，可撤掉一批误录日志，撤后按剩余批次更新判定，
> 重叠时段仍按其他批次记录判断；Docker Compose 启动；交付前核对改动并自测补录
> 与撤掉冲突批次前后的判定，写明实现、实测与未完成项。

## 7.1 实现内容

### 新增 `reviewengine.py`（纯 Python，仅标准库）

- **归一化/校验**：`normalize_case()`（编号非空且唯一、扫码秒/期限为 0..86400
  整数秒、扫码 ≤ 期限、枪号/备注长度）、`normalize_batch()`/`normalize_entry()`
  （每批 1–100 条；AP 规范为 `ap1/ap2`，兼容 `AP-A/AP-B、ap-1、接入点一、A/B`
  等别名；状态规范为 `connected/disconnected`，兼容 `state/连通/断连/断开/online/
  offline/布尔 connected` 与数字字符串秒；开始 ≤ 结束，闭区间）。非法输入抛
  `ReviewError`（HTTP 400），不存在抛 `ReviewNotFound`（404）。
- **秒级聚合判定** `aggregate_ap()`/`judge()`：对每个 AP 用闭区间差分事件扫描
  （`[a,b]` 在 `a` 加计数、`b+1` 减计数），把窗口 `[scan,deadline]` 切成 maximal
  同态分段；每段按覆盖计数分类为确认连通 / 确认断连 / 缺记录未知 / 矛盾未知，
  相邻同因分段合并。结论严格按需求优先级：两 AP 全窗每秒均确认断连 →
  `full_disconnect（全程断连）`；否则任一 AP 存在确认连通段 →
  `check_dispatch（继续查发单）`；否则 `pending（待补查）`，并输出每个 AP 的
  未知时段（区分 `missing/conflict`，合并相邻秒）与确认连通证据段、中文摘要、
  ≤120 秒窗口的逐秒网格 `grid` 与 joint 计数。矛盾秒即使含连通记录也不算连通。
- **存储** `ReviewStore`：单 JSON 文件（默认 `data/review_store.json`，
  `REVIEW_DATA_FILE` 可覆盖），进程内 `RLock` + `fcntl.flock` 跨进程锁 +
  临时文件 `os.replace` 原子写；提供列表（按 seq 倒序）、详情、按编号查、
  建单（可带首批）、补批、撤批、删单、幂等 `seed_demo()`（三套固定编号示例，
  分别覆盖三种结论）。

### `app.py` 接线（应用工厂可注入存储，测试用临时文件）

- 新页面路由 `GET /review`；复盘 API：`GET /api/review/cases`（整批列表+汇总
  计数）、`POST /api/review/cases`（建单，可随带 batches）、
  `GET /api/review/cases/<cid>`（单笔详情含 judgment）、
  `DELETE /api/review/cases/<cid>`、`POST /api/review/cases/<cid>/batches`
  （补录并重算）、`DELETE /api/review/cases/<cid>/batches/<bid>`（撤批并重算）、
  `POST /api/review/judge`（无状态预览）、`POST /api/review/seed`。
- 复盘错误统一结构化返回 400/404/500 中文 `error`；原有演练路由与行为零改动。

### 前端 `templates/review.html` + `static/js/review.js` + `styles.css` 追加样式

- 左栏：建单表单（编号/扫码秒/期限/枪号，前后端双校验）、按编号/枪号搜索框
  （输入过滤、回车唯一定位、清除按钮）、整批复盘单列表（结论徽章、窗口、批/条
  计数、待补查段数、当前选中高亮）、「载入示例复盘」、判定口径折叠说明。
- 右栏单笔详情：编号与元信息芯片、结论徽章 + 彩色结论横幅（使用后端中文 summary）、
  三结论规则卡（当前结论高亮）、两 AP 按秒比例的状态条（确认断连红/确认连通绿/
  缺记录灰/矛盾紫斜纹，悬停看秒与依据，带刻度轴与图例）、待补查 AP+时段表、
  确认连通证据表、≤120 秒逐秒核对表（折叠）、批次清单（每批条目表 +
  「🗑 撤掉此批」，`confirm` 二次确认，事件委托）、补录批次动态行（AP/状态下拉、
  起止秒、增删行，默认两行分别为 AP-A/AP-B 断连）、「先预览判定」（调
  `/api/review/judge` 展示补录后结论）与「提交本批并重算」、轻提示 toast、
  内联错误框；支持 `/review?code=编号` 直达。所有用户文本经 `escapeHtml`；
  无 CDN/外部依赖；响应式（≤1180 单列、≤720 状态条/表格堆叠）。
- 演练台 `templates/index.html` 顶栏新增「🛠 现场复盘页」入口；复盘页顶栏有
  「← 返回调度演练台」。
- 并发健壮性：`review.js` 增加选择代次 `selectSeq`，丢弃过期的详情异步响应，
  建单/删单主动作作废旧请求，批次提交/撤批按 cid 一致性守卫并刷新左侧摘要——
  这是在 DOM 自测中发现「种子载入自动选单与快速建单竞态会抢选 currentId」后
  加的防护（详见 7.3 实测中的排查）。

### 容器与测试/自测

- `Dockerfile`：`COPY simengine.py reviewengine.py app.py ./` 并 `mkdir /app/data`。
- `docker-compose.yml`：新增 `REVIEW_DATA_FILE=/app/data/review_store.json`
  与命名卷 `review-data:/app/data`（重建容器不丢复盘数据；`down -v` 才清卷）；
  端口/healthcheck/gunicorn 2 worker 不变。`.gitignore` 忽略 `data/`、锁文件。
- 新增 `tests/test_review.py`（28 项）：引擎语义（空单待补查、全程断连、闭区间
  端点、缺记录合并、单秒连通转查发单、矛盾≠连通、跨批共识合并、撤冲突批恢复且
  重叠由余批判断、存储端到端重读一致、种子三结论且幂等、别名兼容、6 类校验、
  重复编号/404）与 API 全流程（页面/静态契约、建单→B1→B2→B3 冲突→撤 B3 的
  完整 HTTP 链路、judge 预览与中文枚举、400/404、seed 幂等）。
- 新增 `scripts/selftest_review.py`（56 项断言，支持 `--inproc` 与 `--base`
  HTTP 黑盒，自带隔离临时库/共享库清理），完整编码任务要求的「补录与撤掉冲突
  批次前后判定」叙事。
- 新增 `scripts/review_click_selftest.mjs`（jsdom 真实 DOM，31 项）：加载真实
  `/review` 与 `review.js`，点种子、建单、填批、预览、提交冲突、撤批、搜索、
  表单校验、删单，校验渲染与请求载荷、无未捕获异常。

## 7.2 自测叙事（与需求逐条对应）

固定窗口扫码 10s–期限 20s（闭区间 11 秒）：

1. 建单无批次 → `pending`，待补查列出 AP1/AP2 均 `missing 10–20`。
2. 补 B1：AP-A 断连 `[10,14]`、AP-B 断连 `[10,20]` → `pending`，仅剩
   AP-A `missing 15–20`。
3. 补 B2：AP-A 断连 `[15,20]` → `full_disconnect`；AP-A 两段跨批合并为
   `[10,20]` 11 秒一致断连；joint `both_disconnected=11`。
4. 另一单：AP-A 全断；AP-B 断 `[10,14]`、**连通 `[15,15]`（端点单秒）**、
   断 `[16,20]` → `check_dispatch`，证据精确为 AP-B `15–15`。
5. 给主单录冲突/误录批 B3：AP-A 连通 `[12,18]`，与 B1 的 `[12,14]`、B2 的
   `[15,18]` 断连重叠 → `pending`，待补查恰为 AP-A `conflict 12–18`（7 秒），
   连通证据为空；逐秒网格 t=12 为 unknown/conflict、t=10 仍 confirmed
   disconnected。
6. 撤掉 B3 → `full_disconnect`，批次只剩 B1/B2；`[12,18]` 重叠秒仍由
   B1/B2 判定，AP-A 分段恢复为 `[10,20]` 整段断连。
7. 错误契约：扫码晚于期限 400、未知 AP 400、开始晚于结束 400、重复撤批 404、
   查无此单 404；`/api/review/judge` 接受中文枚举与字符串秒。

## 7.3 实测结果（本环境实际执行，2026-12-03/04）

环境：Linux 容器 uid 1001，无 root；系统 Python 3.11.2（无 pip/venv 模块），
经 get-pip 在 `/tmp/venv` 装 Flask 3.1.3、pytest 9.2.0、gunicorn 23.0.0
（与 requirements 范围一致）；Node v22.23.4，jsdom 24.1.3 装在
`/tmp/jsdomtest`（npm 缓存改到 `/tmp/npmcache` 绕过家目录不可写）；
**无 docker 二进制/守护进程**；PyPI、npm registry 可达。

| 验证 | 命令 | 结果 |
| --- | --- | --- |
| 全量 pytest | `/tmp/venv/bin/python -m pytest tests/ -q` | **52 passed**（原 24 + 新增 28） |
| 复盘自测·进程内 | `python scripts/selftest_review.py --inproc` | **56/56 PASS**，退出码 0 |
| 复盘自测·Flask dev HTTP | `REVIEW_DATA_FILE=/tmp/review-http.json python app.py`（:5000）后 `selftest_review.py --base :5000` | **56/56 PASS** |
| 演练台回归·HTTP | 同上服务 `selftest_web.py --base :5000` | **34/34 PASS** |
| 容器同款 WSGI（gunicorn 2 worker） | `REVIEW_DATA_FILE=/tmp/review-gunicorn.json gunicorn -b 127.0.0.1:5001 -w 2 app:app`，对其连跑两次复盘 HTTP 自测 | 两次均 **56/56 PASS**（建单→补批→撤批跨请求落到不同 worker 仍一致，证明文件锁存储有效） |
| 演练台回归·gunicorn | `selftest_web.py --base :5001` | **34/34 PASS** |
| 并发写入压测 | 8 线程并发 POST 24 笔带批次复盘单到 :5001 | 24/24 返回 200、id 唯一；列表 24 笔全在且均 `full_disconnect`；JSON 文件合法（3 示例+24）；清理后 0 残留 |
| 复盘页真实 DOM | `node scripts/review_click_selftest.mjs --base :5001` | **31/31 PASS**，无未捕获脚本异常 |
| 演练页 DOM 回归 | `node scripts/web_click_selftest.mjs --base :5001` | **24/24 PASS**（含点击 J1 续排全链路） |
| 静态/语法/配置 | `py_compile app.py reviewengine.py scripts/selftest_review.py`；`node --check` 两个 mjs 与 review.js；PyYAML 解析 compose | 全部 OK；compose 含 `5000:5000`、`REVIEW_DATA_FILE`、`review-data:/app/data` 与顶层卷；Dockerfile 三个 COPY 的文件均存在 |

排查中发现并修复的两个真实前端问题（均由自测驱动）：

1. **默认时段行 AP 重复**：补录表单初始化/提交后重置为两行 `{}`，而
   `entryRowHTML` 对空行默认 `ap1`，导致两行都是 AP-A（DOM 自测第一跑
   10/11，现象是两 AP 全断连提交后仍判待补查）。已改为默认 `[{ap:'ap1'},
   {ap:'ap2'}]`，并在 DOM 自测加默认 AP 断言；修复后该流程通过。
2. **种子载入与快速建单的异步抢选**：DOM 自测先点「载入示例复盘」再立刻建单，
   种子流程末尾 `loadList(selectId=SCAN-DEMO-01)` 的详情请求晚于建单完成，
   把 `currentId` 抢成示例单，后续冲突批被误 POST 到 `SCAN-DEMO-01`（其窗口
   20–40 与冲突段 12–18 不相交被裁剪，页面仍显示全程断连，诊断时看到该示例
   单累积 5 批）。页面侧已加 `selectSeq` 代次守卫与 cid 一致性守卫；自测侧
   改为等 `#detailCode` 变为 `SCAN-DEMO-01`（种子流程落定）后再建单；并已用
   引擎重建干净示例库。修复后 DOM 31/31，且连续多跑示例库批次计数保持
   2/1/2 不被污染。

核对改动：新增 `reviewengine.py`、`templates/review.html`、
`static/js/review.js`、`tests/test_review.py`、`scripts/selftest_review.py`、
`scripts/review_click_selftest.mjs`；修改 `app.py`（+复盘路由/工厂注入）、
`templates/index.html`（顶栏入口）、`static/css/styles.css`（复盘样式）、
`Dockerfile`（拷贝新引擎）、`docker-compose.yml`（数据卷/环境变量）、
`.gitignore`（忽略 data/锁）、`README.md`（复盘章节/API/命令/目录）、
`DELIVERY.md`（本节）。`/workspace/data` 未被本地测试创建（所有 HTTP 验证均用
`/tmp` 数据文件，pytest 用 `tmp_path`，进程内自测用临时目录）。

## 7.4 Docker Compose 情况（如实说明）

- `Dockerfile`/`docker-compose.yml` 已按需求更新（新引擎入镜像、`review-data`
  命名卷、`REVIEW_DATA_FILE`、healthcheck 仍打 `/api/health`）；在有 Docker
  的机器执行 `docker compose up --build` 后，<http://localhost:5000/> 为演练台、
  <http://localhost:5000/review> 为复盘页，数据持久化在卷中。
- **本沙箱仍无 Docker**（无 docker 二进制、无 dockerd/socket），未能实际执行
  `docker compose up --build` 与镜像构建。等价验证：以 `requirements.txt`
  范围内的 gunicorn 23.0.0 按 Docker CMD 同款命令（`--bind 0.0.0.0:5000
  --workers 2 app:app`，本地绑 127.0.0.1:5001）实际启动，用文件存储环境变量
  模拟容器内 `/app/data/review_store.json` 的多 worker 读写路径，跑完复盘 56 项
  与演练 34 项 HTTP 自测、31+24 项 jsdom DOM 自测及 24 并发压测；compose YAML
  与 Dockerfile 引用已静态核对。唯一未做的是 `python:3.12-slim` 镜像内构建本身
  （本地验证用系统 Python 3.11 + venv）。

## 7.5 未完成项 / 已知边界

1. **未实际跑 Docker Compose**（环境无 Docker 且此前 Docker Hub 不可达）；
   建议目标机器首次 `docker compose up --build` 时观察构建与 healthcheck。
2. 本次未安装 Playwright/Chromium 做真实浏览器截图走查；前端交互由 jsdom
   真实加载页面与 `review.js` 的 31 项点击/渲染断言覆盖，CSS 沿用既有设计
   变量与组件类并经选择器/类名契约断言，视觉细节建议在目标浏览器快速过一眼。
3. 复盘存储为单 JSON 文件 + 文件锁，面向单机/单容器的值班演练规模（单批
   ≤100 条、单单 ≤100 批、秒上限 86400）；若未来要多副本水平扩展或多人
   高并发，应把 `ReviewStore` 换成 SQLite/共享数据库（判定引擎与 API 不受影响）。
4. AP 模型固定为需求中的两个 AP（`ap1/ap2`，默认名 AP-A/AP-B，引擎/存储支持
   每单 `ap_names` 改名）；页面未提供增删第三个 AP 的 UI（需求明确为两个 AP）。
5. 时间口径是离散整数班次秒、闭区间；未建模亚秒与时钟漂移（依赖值班员录入的
   「已对齐班次秒」），与演练台 60 秒模型相互独立。
6. 按协作约定**未执行 git commit**；当前工作区保留全部改动（仓库基线的索引
   删除/未跟踪形态为初始归档状态，本次新增/修改文件均在工作区），等待确认后提交。

## 7.6 本增量复现命令（/workspace 下）

```bash
/tmp/venv/bin/python -m pytest tests/ -q                      # 52 passed
/tmp/venv/bin/python scripts/selftest_review.py --inproc      # 56/56
# 容器同款入口等价验证：
REVIEW_DATA_FILE=/tmp/review-gunicorn.json \
  /tmp/venv/bin/gunicorn --bind 127.0.0.1:5001 --workers 2 app:app &
/tmp/venv/bin/python scripts/selftest_review.py --base http://127.0.0.1:5001
/tmp/venv/bin/python scripts/selftest_web.py --base http://127.0.0.1:5001
node scripts/review_click_selftest.mjs --base http://127.0.0.1:5001
node scripts/web_click_selftest.mjs --base http://127.0.0.1:5001
# 目标机器交付：
docker compose up --build      # / 演练台，/review 现场复盘页
```
