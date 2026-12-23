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
- **成绩单粘贴与学分归集分析**：支持从教务系统网页直接复制粘贴（HTML `<table>` 优先 + 纯文本锚点状态机 + 多页分批追加去重 + 残缺行拦截），以及上传 `.xlsx` / `.csv` 文件（明确拒收 PDF/Word 成绩单）；支持歧义/未匹配课程行内人工确认、模块学分差值与缺口课程查询、分项守恒对账。
- **管理后台与在线表格编辑器**：支持文档上传与异步解析进度轮询、原 PDF/纯文本双栏对照、网格化表格编辑（增删行、`is_subtotal` 开关、保存后单块重切并按 `chunk_hash` 增量重嵌入）、学分基线 CRUD 与 YAML/JSON 批量导入、索引状态与重建、评测发起与报告查看。

---

## 二、系统架构与技术栈

| 层级 | 技术选型 |
|---|---|
| 后端框架 | Python 3.11+（实测 3.13.1）、FastAPI 0.115、Uvicorn、Pydantic v2、pydantic-settings、sse-starlette |
| 数据库与存储 | SQLAlchemy 2.0 + SQLite WAL 模式（14 张表，向量存 BLOB，BM25 索引缓存为 `.pkl`） |
| 文档解析与检索 | `pdfplumber`、`pymupdf`、`python-docx`、`openpyxl`、`numpy`、`rank-bm25`、`jieba`、`rapidfuzz`、`PyYAML` |
| 前端框架 | Vue 3.5、Vite 6、TypeScript 5.6、Element Plus 2.9、Pinia 2.3、Vue Router 4.5 |
| 生成模型（LLM） | DeepSeek（OpenAI 兼容协议，默认 `deepseek-v4-pro`，用于改写/生成/校验） |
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

1. **Python 3.11 及以上**（建议项目根目录使用 `.venv` 虚拟环境）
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
> - **严禁**把真实 API Key 或生产 `ADMIN_TOKEN` 写进 `.env.example`、源代码或提交到 GitHub！
> - **修改 `.env` 后必须重启后端进程**才会生效。
> - `backend/app/core/config.py` **不会**读取 `.env.example`，请务必复制为 `.env` 再填写。

### 2. 完整配置项说明

参考模板 [`.env.example`](.env.example)，逐项说明如下（表中仅含占位符示例）：

| 变量名 | 是否必填 | 默认值 / 示例 | 说明 |
|---|---|---|---|
| `DEEPSEEK_API_KEY` | **必填** | `sk-your-deepseek-key` | DeepSeek 开放平台密钥，用于意图/改写、SSE 生成与校验 |
| `DEEPSEEK_BASE_URL` | 可选 | `https://api.deepseek.com/v1` | OpenAI 兼容 LLM 网关地址，可按需替换为其他兼容服务 |
| `GEN_MODEL` | 可选 | `deepseek-v4-pro` | 生成模型名；若账号暂不支持可改为实际可用模型（如 `deepseek-chat`） |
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
| `ADMIN_TOKEN` | 管理端必填 | `change-me-to-long-random-hex` | `/api/admin/*` 与 `/api/eval/*` 的 Bearer 鉴权令牌；协作与部署前请改为强随机串。**若留空，管理端接口将返回 `401 ADMIN_TOKEN_UNSET`** |
| `ENABLE_ADMIN_WRITE` | 可选 | `true` | 是否允许管理端写操作（上传、编辑表格、重建索引、改基线、发起评测）；设为 `false` 可全局切为只读 |
| `DB_PATH` | 可选 | `data/curriculum.db` | SQLite 文件路径；相对路径**相对于 `backend/` 解析**（默认落在 `backend/data/curriculum.db`） |
| `DATA_DIR` | 可选 | `data` | 缓存与运行数据目录（BM25 `.pkl` 等）；相对 `backend/` 解析 |
| `DEFAULT_MAJOR` | 可选 | `软件工程` | 未显式传 `major` 参数时的默认专业 |
| `DEBUG` | 可选 | `false` | 调试开关 |
| `TZ` | 可选 | `Asia/Shanghai` | 时区设置 |

---

## 五、首次拉取后的初始化流程（必做）

由于 `backend/data/`（SQLite 数据库、切片向量、BM25 缓存）和 `frontend/dist/`（前端编译产物）均在 `.gitignore` 中，**每位新协作者克隆仓库后都需完成以下 3 步**（前提：已按第四章配好 `.env`）：

### Step 1：安装后端 Python 依赖

在项目根目录执行：

```bash
python -m venv .venv
```

激活虚拟环境并安装依赖：

- **Windows PowerShell**：
  ```powershell
  .\.venv\Scripts\Activate.ps1
  pip install -r backend/requirements.txt
  ```
- **macOS / Linux**：
  ```bash
  source .venv/bin/activate
  pip install -r backend/requirements.txt
  ```

### Step 2：入库培养方案 PDF、向量化并导入官方基线

在 `backend/` 目录下运行：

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
  ```bash
  cd backend
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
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
   - **Windows 快捷方式**：直接双击根目录 [`start_server.bat`](start_server.bat)
   - **跨平台命令行**：
     ```bash
     cd backend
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
| `/` | 智能问答 | 无 | 选择专业与入学年月、多轮 SSE 流式问答、`refuse` 整条替换、`[n]` 引用联动原文/PDF 定位抽屉、2020/2024 并列对比与 Debug 校验视图 |
| `/credit` | 学分归集分析 | 无 | 粘贴教务成绩单网页内容（可参考 [`docs/测试成绩单.txt`](docs/测试成绩单.txt)）或上传 `.xlsx`/`.csv`，支持一键示例、人工修正歧义/未匹配课程、模块差值与缺口查看、分项守恒对账与免责声明 |
| `/admin/documents` | 文档管理 | `ADMIN_TOKEN` | 文档列表、上传新方案 PDF/DOCX、触发异步解析并轮询进度、未解决解析异常汇总 |
| `/admin/documents/:id` | 解析预览与表格编辑 | `ADMIN_TOKEN` | 原 PDF 页与纯文本双栏对照、问题行高亮、在线编辑课程表格（含 `is_subtotal` 开关）、保存后展示增量重切/重嵌入统计 |
| `/admin/baselines` | 要求学分基线管理 | `ADMIN_TOKEN` | 按专业/年级维护模块要求学分、`draft/confirmed` 状态切换、`evidence_text` 溯源与 YAML/JSON 批量导入 |
| `/admin/index` | 索引状态与重建 | `ADMIN_TOKEN` | 查看各分区向量/BM25/模型状态，手动触发全量或分区重建 |
| `/admin/eval` | 评测发起与报告 | `ADMIN_TOKEN` | 发起评测任务并查看历史运行与指标报告 |

> 首次进入任意 `/admin/*` 页面时，前端会弹出鉴权框，输入 `.env` 中配置的 `ADMIN_TOKEN` 即可（仅保存在当前标签页的 `sessionStorage`）。

---

## 八、后端 CLI 命令速查

以下命令均在 `backend/` 目录下执行：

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

管理端与评测端接口需在请求头携带 `Authorization: Bearer <ADMIN_TOKEN>`；写操作还受 `ENABLE_ADMIN_WRITE=true` 控制。

| 分组 | 方法与路径 | 鉴权 | 说明 |
|---|---|---|---|
| 健康检查 | `GET /api/health` | 无 | 本地服务与数据库状态 |
| 健康检查 | `GET /api/health/deps` | 无 | 外部 LLM / Embedding / Rerank 连通性探针 |
| 对话问答 | `POST /api/chat/sessions` | 无 | 创建会话（返回可用专业与版本映射规则） |
| 对话问答 | `GET /api/chat/sessions/{key}` | 无 | 读取会话历史与消息记录 |
| 对话问答 | `POST /api/chat/query` | 无 | SSE 两段式流式问答（`meta/delta/verify/citations/refusal/done`） |
| 公开文档 | `GET /api/documents` | 无 | 已入库培养方案列表 |
| 公开文档 | `GET /api/documents/{doc_code}/file` | 无 | 原始 PDF 内联预览（支持 `#page=N`） |
| 公开文档 | `GET /api/chunks/{chunk_id}/context` | 无 | 切片上下文与父表邻近行/高亮位置 |
| 学分归集 | `POST /api/credit/parse-paste` | 无 | 解析网页粘贴的 HTML 表格或纯文本成绩单 |
| 学分归集 | `POST /api/credit/analyze` | 无 | 成绩归集计算（JSON 或 `.xlsx`/`.csv` 上传）与守恒对账 |
| 学分归集 | `GET /api/credit/gap` | 无 | 查询指定模块尚未修读的候选缺口课程 |
| 管理后台 | `GET /api/admin/documents` | Bearer | 管理端文档列表 |
| 管理后台 | `POST /api/admin/documents` | Bearer + 写 | 上传新培养方案 |
| 管理后台 | `POST /api/admin/documents/{doc_id}/parse` | Bearer + 写 | 触发异步解析任务 |
| 管理后台 | `GET /api/admin/tasks/{task_id}` | Bearer | 查询异步任务进度 |
| 管理后台 | `GET /api/admin/documents/{doc_id}` | Bearer | 文档详情与解析块/异常列表 |
| 管理后台 | `PUT /api/admin/blocks/{block_id}/table` | Bearer + 写 | 在线编辑表格块并增量重切/重嵌入 |
| 管理后台 | `GET /api/admin/parse-failures` | Bearer | 未解决解析异常列表 |
| 管理后台 | `GET /api/admin/index/status` | Bearer | 分区向量与 BM25 索引状态 |
| 管理后台 | `POST /api/admin/index/rebuild` | Bearer + 写 | 重建检索索引 |
| 管理后台 | `GET /api/admin/baselines` | Bearer | 基线列表 |
| 管理后台 | `PUT /api/admin/baselines` | Bearer + 写 | 新增或更新单条基线 |
| 管理后台 | `DELETE /api/admin/baselines/{baseline_id}` | Bearer + 写 | 删除基线 |
| 管理后台 | `POST /api/admin/baselines/import` | Bearer + 写 | 批量导入基线（YAML/JSON） |
| 评测接口 | `GET /api/eval/runs` | Bearer | 获取评测运行列表 |
| 评测接口 | `POST /api/eval/run` | Bearer + 写 | 发起评测任务 |
| 评测接口 | `GET /api/eval/report/{run_id}` | Bearer | 获取评测报告详情 |

---

## 十、项目目录结构

```text
CurriculumRag/
├── .env.example                    # 环境变量模板（严禁填入真实密钥）
├── .gitignore
├── README.md
├── start_server.bat                # Windows 一键启动脚本（单服务托管模式）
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
│   │   ├── api/                    # deps / routes_health / routes_chat / routes_credit / routes_admin / routes_eval
│   │   ├── core/                   # config / auth / errors / logging / prompts / pipeline
│   │   ├── db/                     # models.py（14 表）与 session.py（SQLite WAL）
│   │   ├── modules/                # parser / chunker / normalizer / version / retriever / reranker /
│   │   │                           # query / session / generator / verifier / gatekeeper / credit / admin / eval
│   │   ├── providers/              # base / llm / embed / rerank / health
│   │   └── schemas/                # chat / credit / admin / eval / common
│   └── tests/                      # 6 个测试文件（21 个离线用例）
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json
    └── src/
        ├── api/                    # http.ts（Bearer + 401 弹窗）/ sse.ts（fetch 流式解析）
        ├── components/             # AppHeader / AdminAuthDialog / EvidenceDrawer
        ├── router/                 # 7 个路由配置
        ├── stores/                 # student.ts / admin.ts
        ├── styles/                 # main.css
        ├── types/                  # api.ts
        └── views/                  # ChatView / CreditView / Admin*View
```

---

## 十一、测试与质量检查

提交 PR 前请确认后端单测与前端构建均通过：

```bash
# 后端离线单元测试（不调用外部付费 API，共 21 条用例）
cd backend
python -m pytest -v

# 前端 TypeScript 类型检查与生产构建
cd frontend
npm run build
```

---

## 十二、多人协作规范与常见问题

### 1. Git 分支与协作流程

- `main`：主干分支（当前已合入 v2 完整前后端与 M1.5 多学院 12 份方案）；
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
| 打开 `http://127.0.0.1:8000` 显示 404 或无页面 | 未构建 `frontend/dist/` | 在 `frontend/` 下运行 `npm run build`（开发态建议直接访问 `http://127.0.0.1:5173`） |
| 问答返回无可用方案或检索结果为空 | 新克隆环境未初始化 SQLite 与向量库 | 按[第五章](#五首次拉取后的初始化流程必做)执行 `ingest-plans`、`import-baselines`、`stats` |
| `/admin/*` 接口报 `401 ADMIN_TOKEN_UNSET` | `.env` 未设置 `ADMIN_TOKEN` 或前端输入不匹配 | 在根目录 `.env` 配置非空 `ADMIN_TOKEN`，重启后端并在管理页重新输入 |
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
| **M3** | 120 题测试集构建、评测脚本与对照/消融实验（§8） | 待开发 |
| **M4** | Docker 多阶段打包与 2C2G 云端部署、备份与回滚演练 | 待部署 |
| **M5** | 文档收口、`reproduce.md`、`openapi.json`、论文定稿与答辩演示 | 待完成 |

详细设计与任务拆解请查阅：
- 详细设计文档：[`docs/详细设计与实施方案_课程培养方案RAG问答系统.md`](docs/详细设计与实施方案_课程培养方案RAG问答系统.md)
- 任务清单与进度追踪：[`docs/项目开发任务清单与进度追踪.md`](docs/项目开发任务清单与进度追踪.md)
