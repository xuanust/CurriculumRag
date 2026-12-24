# 课程培养方案 RAG 问答系统（CurriculumRAG v2）

基于《详细设计与实施方案》（[`docs/详细设计与实施方案_课程培养方案RAG问答系统.md`](docs/详细设计与实施方案_课程培养方案RAG问答系统.md)，v1.2）实现的本科课程培养方案智能问答与学分归集分析系统。

本项目面向多学院、多版本本科培养方案，已内置 **软件学院（软件工程、网络空间安全）** 与 **新闻与传播学院（新闻学、广播电视学、广告学、播音与主持艺术）** 共 **6 个专业 × 2020/2024 两版 = 12 份培养方案**（2547 个切片、78 条官方确认的模块要求学分基线），支持网页流式问答、引用原文定位、成绩单粘贴/上传学分归集与管理端在线表格纠错。

---

## 目录

- [一、核心特性](#一核心特性)
- [二、系统架构与技术栈](#二系统架构与技术栈)
- [三、环境准备](#三环境准备)
- [四、环境变量与 API Key 配置（必读）](#四环境变量与-api-key-配置必读)
- [五、首次拉取后的初始化流程（必做）](#五首次拉取后的初始化流程必做)
- [六、项目启动方式](#六项目启动方式)
- [七、前端页面路由导览](#七前端页面路由导览)
- [八、后端 CLI 命令速查](#八后端-cli-命令速查)
- [九、核心 API 接口速览](#九核心-api-接口速览)
- [十、项目目录结构](#十项目目录结构)
- [十一、测试与质量检查](#十一测试与质量检查)
- [十二、多人协作规范与常见问题](#十二多人协作规范与常见问题)
- [十三、项目进度与参考文档](#十三项目进度与参考文档)

---

## 一、核心特性

- **多学院多版本语料治理**：支持合订本 PDF 自动拆分（`college_splitter.py`）、自动生成规则 YAML、方正书版（`FzBookMaker`）子字体 CFF CharString 指纹 CMap 修复、跨页续表合并与 `is_subtotal` 小计行标注。12 份内置培养方案解析状态全部为 `online`、`open_issues = 0`。
- **版本隔离与动态映射**：学生选择专业与入学年月（`enrollment_ym`），系统根据数据库中 `documents.effective_from_ym` 自动匹配适用版本：
  - `≤ 2020-08`：无对应方案，触发 `R_VERSION_MISSING` 拒答；
  - `2020-09 ～ 2024-08`：匹配 **2020 版**培养方案；
  - `≥ 2024-09`：匹配 **2024 版**培养方案；
  - 支持问题中显式指定年份，或开启 **2020 / 2024 跨版本并列对比**。
- **混合检索与防幻觉校验**：
  - 检索链路：按 `(major, grade, include_unanswerable)` 分区的 `numpy` 向量（阿里云百炼 `text-embedding-v3`，1024 维）+ `BM25Okapi` 原始分 → RRF 融合 → 阿里云百炼 `gte-rerank-v2` 重排（支持切换 `openai_compat`）。
  - 生成与校验：DeepSeek SSE 两段式流式生成 + 断言级支撑校验（数字/实体/条件三类回查、防跨段拼数、`subtotal_misuse` 小计行拦截）+ 双闸门拒答 + `[n]` 引用角标与右侧原文/PDF 页码定位抽屉。
- **富文本 Markdown 回答渲染**：支持 `> 核心结论` 引用框、多级标题、GFM 表格（横向滚动与对齐）、黑体加粗、暖黄重点高亮（`==...==`）及可点击 `[n]` 溯源角标，渲染器内置全量 HTML 转义防 XSS。
- **成绩单粘贴与个性化深度学业分析**：支持从教务系统网页直接复制粘贴（HTML `<table>` 优先 + 纯文本锚点状态机 + 多页分批追加去重 + 残缺行拦截），以及上传 `.xlsx` / `.csv` 文件（明确拒收 PDF/Word 成绩单）；导入后支持在问答页直接分析本人**已修课程清单、加权平均绩点（GPA，自动剔除 `P` 通过制课程）、挂科与拉低绩点课程、2020/2024 学部通识类别缺口（含 2020《原则意见》附件 1 学部必选 3 模块 + 任选 4 学分规则）以及未修必修课与选修池可选课程**，并保留分项守恒对账与免责声明。
- **管理后台与在线表格编辑器**：支持文档上传与异步解析进度轮询、原 PDF/纯文本双栏对照、网格化表格编辑（增删行、`is_subtotal` 开关、保存后单块重切并按 `chunk_hash` 增量重嵌入）、学分基线 CRUD 与 YAML/JSON 批量导入、索引状态与重建、评测发起与报告查看。

---

## 二、系统架构与技术栈

| 层级 | 技术选型 |
|---|---|
| 后端框架 | Python 3.12（`.python-version` 锁定，Windows 下自动隔离至 `.python/`；兼容 3.11+）、FastAPI（`>=0.115,<1.0`）、Uvicorn、Pydantic v2、pydantic-settings |
| 数据库与存储 | SQLAlchemy 2.0 + SQLite WAL 模式（16 张表，向量存 BLOB，BM25 索引缓存为 `.pkl`） |
| 文档解析与检索 | `pdfplumber`、`pymupdf`、`python-docx`、`openpyxl`、`numpy`、`rank-bm25`、`jieba`、`rapidfuzz`、`PyYAML` |
| 前端框架 | Vue 3.5、Vite 6、TypeScript 5.6、Element Plus 2.9、Pinia 2.3、Vue Router 4.5 |
| 生成模型（LLM） | DeepSeek（OpenAI 兼容协议，默认 `deepseek-flash`，用于改写/生成/校验） |
| 向量与重排模型 | 阿里云百炼 DashScope：`text-embedding-v3`（1024 维）+ `gte-rerank-v2`（可选 `openai_compat`） |

```mermaid
flowchart LR
    U["用户浏览器 (Vue 3 + Element Plus)"] --> F["FastAPI 服务 (:8000)"]
    F --> V["版本解析 (major + enrollment_ym)"]
    V --> R["分区混合检索 (SQLite 向量 BLOB + BM25 + RRF)"]
    R --> RR["重排 (DashScope gte-rerank-v2)"]
    RR --> G["流式生成 (DeepSeek SSE)"]
    G --> VF["断言级校验 + 双闸门拒答"]
    VF --> U
    F --> C["学分归集引擎 (粘贴/Excel + 官方基线对账)"]
    C --> U
```

---

## 三、环境准备

开发前请确认本机已安装：

1. **Python 环境**：
   - **Windows**：**无需**提前在宿主机安装全局 Python！直接运行根目录 [`start_server.bat`](start_server.bat) 会自动在项目目录内下载便携版 `uv`（`.tools/`）和独立 **Python 3.12**（`.python/`），并创建隔离的 `.venv/`，全程不修改系统 `PATH`、不污染宿主机环境；
   - **macOS / Linux**：需已安装 **Python 3.12**（或 3.11+），建议使用项目根目录 `.venv` 虚拟环境。
2. **Node.js 20 及以上 & npm**（用于前端开发与构建）
3. **两个外部 API Key**（本地开发与完整问答/向量化必需）：
   - **DeepSeek API Key**：前往 DeepSeek 开放平台控制台创建；
   - **阿里云百炼（DashScope）API Key**：前往阿里云百炼控制台创建（同一 Key 默认同时用于 Embedding 向量化与 Rerank 重排）。

> [!TIP]
> 运行后端离线单元测试（`pytest`）**不需要**真实 API Key，也不会发起外部付费请求；但执行语料向量入库（`embed`）、在线问答（`/`）与重排时必须配置有效的 API Key。

---

## 四、环境变量与 API Key 配置（必读）

### 1. `.env` 文件放在哪里？

**推荐放在项目根目录**（即 `CurriculumRag/.env`，与 `.env.example` 同级）：

- **Windows PowerShell**：
  ```powershell
  Copy-Item .env.example .env
  ```
- **macOS / Linux / Git Bash**：
  ```bash
  cp .env.example .env
  ```

后端配置加载逻辑（见 [`backend/app/core/config.py`](backend/app/core/config.py)）按以下顺序读取：

1. **操作系统环境变量**（优先级最高）；
2. `backend/.env`；
3. 项目根目录 `.env`（**推荐团队统一放这里**）。

> [!WARNING]
> **安全红线**：`.env` 已被 `.gitignore` 忽略，仅供本机或服务器保存密钥。
> - **严禁**把真实 API Key、生产 `JWT_SECRET_KEY`、`SUPER_ADMIN_PASSWORD` 或 `MASTER_ADMIN_REGISTER_KEY` 写进 `.env.example`、源代码或提交到 GitHub！
> - **修改 `.env` 后必须重启后端进程**才会生效。
> - `backend/app/core/config.py` **不会**读取 `.env.example`，请务必复制为 `.env` 再填写。

### 2. 完整配置项说明

参考模板 [`.env.example`](.env.example)，逐项说明如下（表中仅含占位符示例）：

| 变量名 | 是否必填 | 默认值 / 示例 | 说明 |
|---|---|---|---|
| `DEEPSEEK_API_KEY` | **必填** | `sk-your-deepseek-key` | DeepSeek 开放平台密钥，用于意图/改写、SSE 生成与校验 |
| `DEEPSEEK_BASE_URL` | 可选 | `https://api.deepseek.com/v1` | OpenAI 兼容 LLM 网关地址，可按需替换为其他兼容服务 |
| `GEN_MODEL` | 可选 | `deepseek-flash` | 生成模型名；默认低成本高速档，可按需切换为 `deepseek-v4-pro` |
| `DASHSCOPE_API_KEY` | **必填** | `sk-your-dashscope-key` | 阿里云百炼密钥；默认同时作为 Embedding 与 Rerank 的密钥 |
| `EMBED_API_KEY` | 可选 | 留空 | 向量接口独立密钥；留空时自动复用 `DASHSCOPE_API_KEY` |
| `EMBED_BASE_URL` | 可选 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | OpenAI 兼容 Embedding 接口地址 |
| `EMBED_MODEL` | 可选 | `text-embedding-v3` | 向量模型名（修改模型或维度后需执行 `embed --force` 全量重嵌） |
| `EMBED_DIM` | 可选 | `1024` | 向量维度，需与 `EMBED_MODEL` 输出维度一致 |
| `EMBED_BATCH_SIZE` | 可选 | `10` | 批量嵌入大小（百炼 `text-embedding-v3` 单批上限为 `10`） |
| `RERANK_PROVIDER` | 可选 | `dashscope` | 重排适配器类型：`dashscope` 或 `openai_compat` |
| `RERANK_API_KEY` | 可选 | 留空 | 重排接口独立密钥；留空时自动复用 `DASHSCOPE_API_KEY` |
| `RERANK_BASE_URL` | 可选 | `https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank` | 重排服务请求地址 |
| `RERANK_MODEL` | 可选 | `gte-rerank-v2` | 重排模型名 |
| `JWT_SECRET_KEY` | 生产必填 | 留空自动生成并存 `data/.jwt_secret` | `HS256` JWT 签名与 `AES-256-GCM` 静态密钥加密根密钥；生产环境请设置为不少于 32 字节的强随机串 |
| `JWT_EXPIRE_HOURS` | 可选 | `24` | 默认登录态 JWT 有效期（小时） |
| `JWT_REMEMBER_DAYS` | 可选 | `7` | 勾选「7 天内记住登录」时的 JWT 有效期（天） |
| `SUPER_ADMIN_USERNAME` | 可选 | `superadmin` | 首次启动自动引导的主管理员用户名（若库中尚无 `super_admin`） |
| `SUPER_ADMIN_PASSWORD` | 可选 | `Admin@2024` | 首次启动主管理员初始密码（入库后经 `scrypt` 加盐慢哈希存储；登录后建议修改） |
| `MASTER_ADMIN_REGISTER_KEY` | 可选 | `CRAG-MASTER-2024` | 首次启动初始管理员注册密钥（入库后经 `AES-256-GCM` 加密存储，主管理员可在 `/admin/users` 轮换） |
| `LOGIN_MAX_ATTEMPTS` | 可选 | `5` | 连续登录失败触发锁定的最大次数 |
| `LOGIN_LOCK_MINUTES` | 可选 | `15` | 账号防爆破锁定时长（分钟） |
| `ENABLE_ADMIN_WRITE` | 可选 | `true` | 是否允许管理端写操作（上传、编辑表格、重建索引、改基线、发起评测）；设为 `false` 可全局切为只读 |
| `DB_PATH` | 可选 | `data/curriculum.db` | SQLite 文件路径；相对路径**相对于 `backend/` 解析**（默认落在 `backend/data/curriculum.db`） |
| `DATA_DIR` | 可选 | `data` | 缓存与运行数据目录（BM25 `.pkl` 等）；相对 `backend/` 解析 |
| `DEFAULT_MAJOR` | 可选 | `软件工程` | 未显式传 `major` 参数时的默认专业 |
| `DEBUG` | 可选 | `false` | 调试开关 |
| `TZ` | 可选 | `Asia/Shanghai` | 时区设置 |

---

## 五、首次拉取后的初始化流程（必做）

由于 `backend/data/`（SQLite 数据库、切片向量、BM25 缓存）和 `frontend/dist/`（前端编译产物）均在 `.gitignore` 中，**每位新协作者克隆仓库后都需完成以下 3 步**（前提：已按第四章配好 `.env`）：

### Step 1：初始化项目隔离的 Python 3.12 与后端依赖

- **Windows（推荐，零宿主污染）**：
  在项目根目录执行（或直接双击 [`start_server.bat`](start_server.bat) 一步完成初始化并启动服务）：
  ```powershell
  .\start_server.bat --setup-only
  ```
  脚本会自动完成以下工作（所有文件均限定在项目目录内，均已写入 `.gitignore`）：
  1. 若缺失 `.tools\uv.exe`，从清华/阿里云/官方 PyPI 镜像下载便携版 `uv` 单文件；
  2. 若缺失或 `.venv` 未绑定到项目内 `.python\`（如旧版指向宿主 Python），通过 `npmmirror` / `ghfast.top` / 官方源下载独立 **CPython 3.12** 到 `.python\`，并重建 `.venv\`（含 `pip` 与项目专属 `.venv\pip.ini` 国内镜像配置）；
  3. 依据 `backend/requirements.txt` 的 SHA-256 与 `.python-version` 自动检测变更并安装/同步依赖（默认清华镜像，失败依次回退阿里云与官方 PyPI）；无变更且环境健康时直接秒级跳过。

- **macOS / Linux**：
  ```bash
  python3.12 -m venv .venv
  source .venv/bin/activate
  pip install -r backend/requirements.txt
  ```

> [!WARNING]
> **防止把依赖误装到宿主 Python**：未激活 `.venv` 时，请**不要**直接执行裸 `pip install` 或 `python`。
> Windows 下后续手动装包或运行脚本，请始终显式指定项目内解释器：
> ```powershell
> .\.venv\Scripts\python.exe -m pip install <包名>
> # 或使用项目内便携版 uv：
> .\.tools\uv.exe pip install --python .\.venv\Scripts\python.exe <包名>
> ```

### Step 2：入库培养方案 PDF、向量化并导入官方基线

在 `backend/` 目录下运行（Windows 未激活 `.venv` 时将下方 `python` 替换为 `..\.venv\Scripts\python.exe`）：

```bash
cd backend

# 1. 自动识别 docs/ 下学院 PDF 并拆分为 12 份专业方案，解析并调用百炼完成向量化
python -m app.cli ingest-plans
# （如需先离线解析再单独联网向量化，也可拆分执行：）
# python -m app.cli ingest-plans --no-embed
# python -m app.cli embed

# 2. 导入 78 条官方确认的模块要求学分基线
python -m app.cli import-baselines ../baselines/official_baselines.yaml

# 3. 核验入库结果（预期：documents=12，全部 status=online，open_issues=0，baselines=78）
python -m app.cli stats
```

> [!TIP]
> 向量化过程中若个别批次因网络抖动失败，直接重新运行 `python -m app.cli embed` 即可断点续跑（已成功切片会自动跳过）。

### Step 3：安装前端依赖

在项目根目录切换至 `frontend/`：

```bash
cd frontend
npm install
```

> **Windows PowerShell 提示**：若执行 `npm` 报 `PSSecurityException`（`npm.ps1` 被执行策略阻止），请改用 `npm.cmd install`、`npm.cmd run dev`、`npm.cmd run build`。

---

## 六、项目启动方式

### 方式一：前后端分离开发模式（推荐日常开发，支持热更新）

打开**两个终端**（确保终端 1 已激活 `.venv`）：

- **终端 1（后端 FastAPI，支持代码热重载）**：
  ```powershell
  cd backend
  # Windows 显式指定项目内解释器（无需激活 .venv，避免误用宿主 Python）
  ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
  # macOS / Linux（已激活 .venv）可使用：python -m uvicorn ...
  ```
- **终端 2（前端 Vite Dev Server）**：
  ```bash
  cd frontend
  npm run dev
  ```

浏览器访问 **`http://127.0.0.1:5173`**（[`frontend/vite.config.ts`](frontend/vite.config.ts) 已配置将 `/api` 请求自动代理到 `http://127.0.0.1:8000`）。

### 方式二：单服务一体化启动（后端静态托管，适合验收/演示）

1. 先编译前端产物（生成 `frontend/dist/`）：
   ```bash
   cd frontend
   npm run build
   ```
2. 启动后端服务（二选一）：
   - **Windows 快捷方式（推荐）**：直接双击根目录 [`start_server.bat`](start_server.bat)（首次运行自动在项目内完成 `uv` + Python 3.12 + `.venv` + 依赖初始化；后续启动检测 `requirements.txt` 变更，无变更时直接用 `".venv\Scripts\python.exe"` 秒启，不会触发 Microsoft Store `python` 占位报错）
   - **跨平台命令行**：
     ```powershell
     cd backend
     # Windows
     ..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
     # macOS / Linux（已激活 .venv）
     python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
     ```

浏览器访问 **`http://127.0.0.1:8000`**。后端 [`app/main.py`](backend/app/main.py) 会自动托管 `frontend/dist/` 静态资源并处理 Vue Router History 模式回退（未知 `/api/*` 路径仍返回标准 JSON `404`）。

### 启动探活与接口文档

| 检查项 | 地址 | 说明 |
|---|---|---|
| 本地健康检查 | `http://127.0.0.1:8000/api/health` | 零外部请求，仅检查服务与 SQLite |
| 外部依赖探测 | `http://127.0.0.1:8000/api/health/deps` | 检测 DeepSeek / DashScope 连通性（60s 缓存） |
| Swagger 接口文档 | `http://127.0.0.1:8000/docs` | FastAPI 自动生成的交互式 API 文档 |

---

## 七、前端页面路由导览

| 路由 | 页面名称 | 鉴权要求 | 功能说明 |
|---|---|---|---|
| `/login` | 登录页 | 公开 | 普通用户 / 管理员登录入口、RSA-OAEP-SHA256 传输加密、7 天内记住登录 |
| `/register` | 注册页 | 公开 | 支持普通用户（可选填默认专业/入学年月）与管理员（必填主管理员密钥，RSA 加密提交）注册 |
| `/` | 智能问答 | 已登录 | 选择专业与入学年月、多轮 SSE 流式问答与富文本 Markdown 排版（标题/表格/黑体/高亮）、关联成绩后的个人学业分析快捷提问、个人会话历史同步与删除、`refuse` 整条替换、`[n]` 引用联动原文/PDF 定位抽屉、2020/2024 并列对比（Debug 视图仅管理员可见） |
| `/credit` | 学分归集分析 | 已登录 | 粘贴教务成绩单网页内容（可参考 [`docs/测试成绩单.txt`](docs/测试成绩单.txt)）或上传 `.xlsx`/`.csv`，按当前登录账号严格隔离并跨刷新恢复，展示加权 GPA / 均分、通识已通过类别与未通过/待重修课程，支持人工修正、一键跳转智能问答分析、分项守恒对账与免责声明 |
| `/admin/documents` | 文档管理 | 管理员 JWT | 文档列表、上传新方案 PDF/DOCX、触发异步解析并轮询进度、未解决解析异常汇总 |
| `/admin/documents/:id` | 解析预览与表格编辑 | 管理员 JWT | 原 PDF 页与纯文本双栏对照、问题行高亮、在线编辑课程表格（含 `is_subtotal` 开关）、保存后展示增量重切/重嵌入统计 |
| `/admin/baselines` | 要求学分基线管理 | 管理员 JWT | 按专业/年级维护模块要求学分、`draft/confirmed` 状态切换、`evidence_text` 溯源与 YAML/JSON 批量导入 |
| `/admin/index` | 索引状态与重建 | 管理员 JWT | 查看各分区向量/BM25/模型状态，手动触发全量或分区重建 |
| `/admin/eval` | 评测发起与报告 | 管理员 JWT | 发起评测任务并查看历史运行与指标报告 |
| `/admin/users` | 用户与密钥管理 | **主管理员 JWT** | 查看/复制/一键随机重置/自定义管理员注册密钥，筛选全量账号并执行启用/禁用（即时踢下线）与删除操作 |

> 全站已切换为强制登录与 `HS256` JWT 角色鉴权（已移除旧 `ADMIN_TOKEN` 弹窗）。普通用户仅可见纯净学生端界面；管理员与主管理员登录后默认进入 `/admin/documents`，可在顶栏切换回前台体验学生端。所有密码与注册密钥提交前均通过浏览器 Web Crypto `RSA-OAEP-SHA256` 加密传输。

---

## 八、后端 CLI 命令速查

以下命令均在 `backend/` 目录下执行（Windows 未激活 `.venv` 时，请将 `python` 替换为 `..\.venv\Scripts\python.exe`）：

```bash
# 批量发现 docs/ 下学院 PDF，自动拆分、解析并向量化（加 --no-embed 可仅解析不联网）
python -m app.cli ingest-plans [--no-embed]

# 导入单个 PDF/DOCX 文件
python -m app.cli ingest <file_path> [--major 软件工程] [--grade 2024] [--doc-code SE-2024-PLAN-v1] [--effective-ym 2024-09] [--no-embed]

# 对待处理切片执行向量嵌入（--force 强制全量重嵌）
python -m app.cli embed [--force]

# 查看语料库 corpus_hash、12 份文档切片/嵌入/异常统计及基线总数
python -m app.cli stats

# 从 YAML/JSON 导入学分要求基线
python -m app.cli import-baselines ../baselines/official_baselines.yaml

# 导出某文档的结构化表格块 JSON（用于排查解析结果）
python -m app.cli export-table SE-2024-PLAN-v1 [--block-id <ID>]

# 在命令行直接通过完整 ChatPipeline 提问（开启 debug 事件输出）
python -m app.cli ask "软件工程2024级毕业设计多少学分？" --major 软件工程 --enrollment-ym 2024-09
```

---

## 九、核心 API 接口速览

除公开健康探针与登录/注册接口外，其余业务接口均需携带 `Authorization: Bearer <JWT>`；管理端与评测端接口要求 `admin` 或 `super_admin` 角色（写操作还受 `ENABLE_ADMIN_WRITE=true` 控制）；用户与密钥管理接口仅允许 `super_admin`。

| 分组 | 方法与路径 | 鉴权 | 说明 |
|---|---|---|---|
| 健康检查 | `GET /api/health` | 无 | 本地服务与数据库状态（供探活） |
| 健康检查 | `GET /api/health/deps` | 管理员 JWT | 外部 LLM / Embedding / Rerank 连通性探针 |
| 认证与资料 | `GET /api/auth/public-key` | 无 | 获取 RSA-2048 传输加密公钥与 `key_id` |
| 认证与资料 | `POST /api/auth/register` | 无 | 注册 `user` / `admin`（密码与管理员密钥均为 RSA 密文） |
| 认证与资料 | `POST /api/auth/login` | 无 | 统一登录（支持 7 天记住登录与防爆破锁定） |
| 认证与资料 | `GET /api/auth/me` | 登录 JWT | 获取当前用户信息与可用专业列表 |
| 认证与资料 | `PUT /api/auth/profile` | 登录 JWT | 修改昵称、默认专业、默认入学年月 |
| 认证与资料 | `POST /api/auth/change-password` | 登录 JWT | 加密修改密码并吊销旧 JWT |
| 认证与资料 | `POST /api/auth/logout` | 登录 JWT | 主动登出并使当前 JWT 即时失效 |
| 主管理员 | `GET /api/admin/auth/register-key` | 主管理员 JWT | 解密查看当前管理员注册密钥 |
| 主管理员 | `PUT /api/admin/auth/register-key` | 主管理员 JWT | 一键随机轮换或自定义新管理员注册密钥 |
| 主管理员 | `GET /api/admin/auth/users` | 主管理员 JWT | 按角色/关键词查询全量账号 |
| 主管理员 | `PATCH /api/admin/auth/users/{user_id}/status` | 主管理员 JWT | 启用/禁用账号（禁用即刻吊销 JWT） |
| 主管理员 | `DELETE /api/admin/auth/users/{user_id}` | 主管理员 JWT | 删除普通用户或普通管理员 |
| 对话问答 | `GET /api/chat/sessions` | 登录 JWT | 当前用户的历史会话列表 |
| 对话问答 | `POST /api/chat/sessions` | 登录 JWT | 创建会话（绑定 `user_id` 并返回版本映射规则） |
| 对话问答 | `GET /api/chat/sessions/{key}` | 登录 JWT | 读取本人会话历史与消息记录 |
| 对话问答 | `DELETE /api/chat/sessions/{key}` | 登录 JWT | 删除本人会话 |
| 对话问答 | `POST /api/chat/query` | 登录 JWT | SSE 两段式流式问答（`meta/delta/verify/citations/refusal/done`） |
| 公开文档 | `GET /api/documents` | 登录 JWT | 已入库培养方案列表 |
| 公开文档 | `GET /api/documents/{doc_code}/file` | JWT / `?token=` | 原始 PDF 内联预览（支持 `#page=N`） |
| 公开文档 | `GET /api/chunks/{chunk_id}/context` | 登录 JWT | 切片上下文与父表邻近行/高亮位置 |
| 学分归集 | `POST /api/credit/parse-paste` | 登录 JWT | 解析网页粘贴的 HTML 表格或纯文本成绩单 |
| 学分归集 | `POST /api/credit/analyze` | 登录 JWT | 成绩归集计算（按 `user_id` 隔离，JSON 或 `.xlsx`/`.csv`） |
| 学分归集 | `GET /api/credit/gap` | 登录 JWT | 查询本人指定模块候选缺口课程 |
| 学分归集 | `GET /api/credit/latest` | 登录 JWT | 读取本人最新已落库成绩单与汇总 |
| 学分归集 | `DELETE /api/credit/transcript` | 登录 JWT | 清空本人服务端成绩单记录 |
| 管理后台 | `GET /api/admin/documents` | 管理员 JWT | 管理端文档列表 |
| 管理后台 | `POST /api/admin/documents` | 管理员 JWT + 写 | 上传新培养方案 |
| 管理后台 | `POST /api/admin/documents/{doc_id}/parse` | 管理员 JWT + 写 | 触发异步解析任务 |
| 管理后台 | `GET /api/admin/tasks/{task_id}` | 管理员 JWT | 查询异步任务进度 |
| 管理后台 | `GET /api/admin/documents/{doc_id}` | 管理员 JWT | 文档详情与解析块/异常列表 |
| 管理后台 | `PUT /api/admin/blocks/{block_id}/table` | 管理员 JWT + 写 | 在线编辑表格块并增量重切/重嵌入 |
| 管理后台 | `GET /api/admin/parse-failures` | 管理员 JWT | 未解决解析异常列表 |
| 管理后台 | `GET /api/admin/index/status` | 管理员 JWT | 分区向量与 BM25 索引状态 |
| 管理后台 | `POST /api/admin/index/rebuild` | 管理员 JWT + 写 | 重建检索索引 |
| 管理后台 | `GET /api/admin/baselines` | 管理员 JWT | 基线列表 |
| 管理后台 | `PUT /api/admin/baselines` | 管理员 JWT + 写 | 新增或更新单条基线 |
| 管理后台 | `DELETE /api/admin/baselines/{baseline_id}` | 管理员 JWT + 写 | 删除基线 |
| 管理后台 | `POST /api/admin/baselines/import` | 管理员 JWT + 写 | 批量导入基线（YAML/JSON） |
| 评测接口 | `GET /api/eval/runs` | 管理员 JWT | 获取评测运行列表 |
| 评测接口 | `POST /api/eval/run` | 管理员 JWT + 写 | 发起评测任务 |
| 评测接口 | `GET /api/eval/report/{run_id}` | 管理员 JWT | 获取评测报告详情 |

---

## 十、项目目录结构

```text
CurriculumRag/
├── .env.example                    # 环境变量模板（严禁填入真实密钥）
├── .gitignore
├── .python-version                 # 锁定项目 Python 版本（3.12）
├── README.md
├── start_server.bat                # Windows 一键初始化与启动脚本（自动隔离 Python 3.12 + 单服务托管）
├── baselines/
│   ├── official_baselines.yaml     # 6 专业 × 2 版本 = 78 条官方确认学分基线
│   └── sample_se_2024.yaml         # 样例草稿基线
├── docs/
│   ├── 详细设计与实施方案_课程培养方案RAG问答系统.md
│   ├── 项目开发任务清单与进度追踪.md
│   ├── 选题报告_课程培养方案RAG问答系统.md
│   ├── 软件学院2020培养方案.pdf / 软件学院2024培养方案.pdf
│   ├── 新闻与传播学院2020版本科专业培养方案.pdf / 新闻与传播学院2024版本科专业培养方案.pdf
│   ├── 测试成绩单.txt               # 脱敏真实 16 列 65 行教务成绩单（供回归测试与体验）
│   └── 成绩单样式.png
├── backend/
│   ├── requirements.txt
│   ├── parse_rules/                # base.yaml + 12 份专业×版本解析规则 YAML
│   ├── app/
│   │   ├── main.py                 # FastAPI 应用装配与 frontend/dist 托管
│   │   ├── cli.py                  # ingest-plans / ingest / embed / stats / ask 等命令行工具
│   │   ├── api/                    # deps / routes_health / routes_auth / routes_chat / routes_credit / routes_admin / routes_eval
│   │   ├── core/                   # config / auth / crypto / errors / logging / prompts / pipeline
│   │   ├── db/                     # models.py（16 表）与 session.py（SQLite WAL + 无损原地迁移）
│   │   ├── modules/                # auth / parser / chunker / normalizer / version / retriever / reranker /
│   │   │                           # query / session / generator / verifier / gatekeeper / credit / admin / eval
│   │   ├── providers/              # base / llm / embed / rerank / health
│   │   └── schemas/                # auth / chat / credit / admin / eval / common
│   └── tests/                      # 8 个测试文件（42 个离线用例）
├── eval/
│   ├── scripts/                    # build_testset.py / validate_testset.py / metrics.py / run_eval.py
│   ├── testset/                    # testset_v1.jsonl (120题) + credit_fixtures.json + E4/E6 子集
│   └── reports/                    # summary_main_3x2 / summary_ablations / acceptance_report_v1
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json
    └── src/
        ├── api/                    # http.ts（JWT + 401/403 处理）/ sse.ts（fetch 流式解析）
        ├── components/             # AppHeader / UserProfileDialog / EvidenceDrawer
        ├── utils/                  # crypto.ts（RSA-OAEP）/ markdown.ts（零依赖安全 Markdown 渲染）
        ├── router/                 # 10 个路由配置
        ├── stores/                 # student.ts / admin.ts
        ├── styles/                 # main.css
        ├── types/                  # api.ts
        └── views/                  # ChatView / CreditView / Admin*View
```

---

## 十一、测试与质量检查

提交 PR 前请确认后端单测与前端构建均通过：

```powershell
# 后端离线单元测试（不调用外部付费 API，共 42 条用例）
cd backend
..\.venv\Scripts\python.exe -m pytest -v

# 前端 TypeScript 类型检查与生产构建
cd frontend
npm run build

# M3 评测流水线（回到项目根目录执行，需配置有效 API Key；支持 --resume 断点续跑）
cd ..
.\.venv\Scripts\python.exe eval/scripts/validate_testset.py --import-db
.\.venv\Scripts\python.exe eval/scripts/run_eval.py --mode smoke --judge --concurrency 4 --save-db
.\.venv\Scripts\python.exe eval/scripts/run_eval.py --mode all --judge --concurrency 4 --save-db --resume
```

### M3 实测主实验摘要（`corpus_hash = 9638c271cc2b4713`，120 题）

> 注：下表该批 120 题实测数据基于 `GEN_MODEL=deepseek-v4-pro` 运行；当前默认配置已切换为低成本高速档 `deepseek-flash`。

| 配置 | 检索 × 切片 | 忠实度 | 相关性 | 精确率 | 召回率 | 拒答准确率 | 误拒率 | 引用命中 | 无引用断言率 |
|---|---|---|---|---|---|---|---|---|---|
| **A1** | 纯稠密 × 行级结构化 | 83.7% | 85.0% | 76.3% | 80.5% | 100.0% | 2.0% | 89.8% | 2.1% |
| **A2** | 纯稠密 × 定长512 | 65.2% | 60.5% | 34.8% | 27.5% | 100.0% | 50.0% | 70.0% | 2.6% |
| **B1** | 混合(RRF) × 行级结构化 | 87.7% | 86.9% | 77.8% | 78.0% | 100.0% | 3.0% | 89.7% | 2.6% |
| **B2** | 混合(RRF) × 定长512 | 79.3% | 83.0% | 65.7% | 64.0% | 100.0% | 53.0% | 78.7% | 2.3% |
| **C1** | 混合+重排 × 行级结构化（生产） | **91.9%** | **91.8%** | **84.0%** | **88.5%** | **100.0%** | **2.0%** | **96.9%** | **2.9%** |
| **C2** | 混合+重排 × 定长512 | 91.0% | 88.3% | 71.5% | 75.5% | 100.0% | 51.0% | 93.9% | 2.1% |

完整对照、消融（E3–E6）及 §8.5 14 项验收记录见 [`eval/reports/summary_main_3x2.md`](eval/reports/summary_main_3x2.md)、[`eval/reports/summary_ablations.md`](eval/reports/summary_ablations.md) 与 [`eval/reports/acceptance_report_v1.md`](eval/reports/acceptance_report_v1.md)。

---

## 十二、多人协作规范与常见问题

### 1. Git 分支与协作流程

- `main`：主干分支（当前已合入 M1–M3 完整前后端、登录认证与评测基线）；
- `feat/v2-rewrite`：v2 重构开发分支；
- `feature/mvp-rag-qa`：早期 MVP 原型归档分支（仅供参考，勿向其提交新需求）。

建议协作流程：从最新 `main` 切出 `feat/<topic>` 或 `fix/<topic>` 分支开发 → 本地通过 `pytest -v` 与 `npm run build` → 提交前检查 `git status` 确保无敏感文件与运行产物 → 发起 Pull Request 评审合入。

### 2. 开发红线

1. **合规红线**：`/credit` 页面严禁渲染"已达标 / 未达标 / 合格 / 可毕业"等布尔判定结论，必须保留免责声明与分项守恒对账。
2. **安全红线**：严禁提交 `.env`、任何 API Key、`*.db`、`*.pkl`、`frontend/node_modules/`、`frontend/dist/`。
3. **错误可见性**：外部模型（DeepSeek / DashScope）未配置或调用失败时，必须显式抛出错误并写入日志，禁止静默返回模拟/echo 文本。
4. **语料变更同步**：新增培养方案或修改解析规则/表格后，请同步运行 `python -m app.cli stats` 并更新对应规则文件或 `baselines/` YAML。

### 3. 常见问题（FAQ）

| 现象 | 原因 | 解决方法 |
|---|---|---|
| 启动报 `Python was not found; run without arguments to install from the Microsoft Store` | 宿主机未安装全局 Python 或旧脚本直接调用了系统 `python` | 使用最新版 [`start_server.bat`](start_server.bat) 启动，脚本会自动在项目内准备 `.python/`（Python 3.12）并显式调用 `.venv\Scripts\python.exe` |
| `pip install` 把包装到了宿主 Python，项目 `.venv` 仍报缺包 | 终端未激活 `.venv`，直接执行了系统 `PATH` 中的 `pip` | 改用 `.\.venv\Scripts\python.exe -m pip install <包名>` 或 `.\.tools\uv.exe pip install --python .\.venv\Scripts\python.exe <包名>`；若修改了 `backend/requirements.txt`，直接重启 `start_server.bat` 会自动检测并同步 |
| 打开 `http://127.0.0.1:8000` 显示 404 或无页面 | 未构建 `frontend/dist/` | 在 `frontend/` 下运行 `npm run build`（开发态建议直接访问 `http://127.0.0.1:5173`） |
| 问答返回无可用方案或检索结果为空 | 新克隆环境未初始化 SQLite 与向量库 | 按[第五章](#五首次拉取后的初始化流程必做)执行 `ingest-plans`、`import-baselines`、`stats` |
| `/admin/*` 接口报 `401` 或 `403 FORBIDDEN` | 未登录、JWT 过期/已吊销，或使用普通用户账号访问管理接口 | 重新访问 `/login` 登录 `admin` / `super_admin` 账号；如需注册新管理员，使用主管理员密钥或由主管理员在 `/admin/users` 查看/重置密钥 |
| Windows PowerShell 执行 `npm` 报错（禁止运行脚本） | ExecutionPolicy 限制 `npm.ps1` | 改用 `npm.cmd install` / `npm.cmd run dev` / `npm.cmd run build` |
| DeepSeek 调用报模型不存在、401 或超时 | `GEN_MODEL` 与账号权限不匹配或 Key 无效 | 检查 `.env` 中 `DEEPSEEK_API_KEY` 与 `GEN_MODEL`（可先试 `deepseek-chat`），并访问 `/api/health/deps` 验证 |
| 向量化 `embed` 中断或部分失败 | 网络波动或百炼 Key 配额不足 | 检查 `DASHSCOPE_API_KEY` 后重新执行 `python -m app.cli embed` 断点续跑 |

---

## 十三、项目进度与参考文档

| 里程碑 | 内容 | 当前状态 |
|---|---|---|
| **M1** | 后端全量重构、PDF 解析修复、向量/BM25 混合检索与实网联调 | 已完成 |
| **M1.5** | 6 专业 × 2 版本共 12 份培养方案入库、78 条官方基线、真实成绩单回归 | 已完成 |
| **M2** | Vue 3 前端 7 个页面开发与 FastAPI 单服务静态托管联调 | 已完成 |
| **M2.5** | 登录注册、双重加密（RSA-OAEP + scrypt + AES-GCM）与三层角色权限隔离 | 已完成 |
| **M3** | 120 题测试集构建、评测脚本与对照/消融实验（§8） | 已完成（#3 溯源覆盖 2.9%/96.9% 如实记未达标） |
| **M4** | Docker 多阶段打包与 2C2G 云端部署、备份与回滚演练 | 待部署 |
| **M5** | 文档收口、`reproduce.md`、`openapi.json`、论文定稿与答辩演示 | 待完成 |

详细设计与任务拆解请查阅：
- 详细设计文档：[`docs/详细设计与实施方案_课程培养方案RAG问答系统.md`](docs/详细设计与实施方案_课程培养方案RAG问答系统.md)
- 任务清单与进度追踪：[`docs/项目开发任务清单与进度追踪.md`](docs/项目开发任务清单与进度追踪.md)
