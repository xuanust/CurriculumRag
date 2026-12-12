# 课程培养方案 RAG 问答系统 · 详细设计与实施方案

| 项 | 内容 |
|---|---|
| 文档编号 | CRAG-DD-v1.0 |
| 版本 | v1.1 |
| 编制日期 | 2026-12-12 |
| 依据文件 | 《选题报告·课程培养方案 RAG 问答系统》（下称"开题报告"） |
| 文档性质 | 详细设计与实施方案（工程手册级） |
| 适用范围 | 系统开发、联调、测试、验收、答辩 |

**修订记录**

| 版本 | 日期 | 修订内容 |
|---|---|---|
| v1.0 | 2026-12-12 | 初稿。基于开题报告与五轮需求澄清结论编制 |
| v1.1 | 2026-12-12 | 新增第 11 章云端部署方案（2 核 2G）；重写 §10.2 Docker 部署为"本地构建＋镜像分发"；同步 §2.3 部署拓扑、§9.3 资源清单、§8.5 验收项 14 |

---

## 1 概述

### 1.1 文档目的与读者

本文档把开题报告中的研究方案翻译为可直接施工的工程设计：确定模块划分与职责边界、数据模型与存储结构、接口契约与字段语义、关键算法的实现路径与参数取值、异常与降级策略、测试与验收口径、进度与交付形态。

三类读者与各自的阅读路径：

| 读者 | 关注章节 | 用途 |
|---|---|---|
| 开发者（本人＋AI） | 第 3—6 章 | 照此编码，无需二次设计 |
| 评审／指导教师 | 第 1、2、8、9 章 | 判断方案是否可落地、指标是否可达 |
| 答辩／验收 | 第 1.4、8.5、10 章 | 核对范围边界与验收证据 |

本文档不重复开题报告中的文献综述与研究意义；需要追溯论证依据时，对照开题报告相应章节（文献编号沿用开题原文 [1]—[27]）。

### 1.2 术语与缩略语

| 术语 | 含义 |
|---|---|
| 培养方案 | 规定专业培养目标、毕业要求、课程模块、学分构成与先修关系的纲领性文件 |
| 基线（baseline） | 某专业某年级某模块的**要求学分**，只能人工建档，不能由文档表格自动推导 |
| 选课池（pool） | 培养方案表格中某模块**列出的全部课程学分之和**，不等于要求学分 |
| 父块／子块 | 父子块索引的两级单元；子块用于检索，父块用于生成时回填上下文 |
| 行级结构化切片 | 以"表头＋字段标签＋行值"拼装单行表格记录为文本单元的切片方式 |
| RRF | Reciprocal Rank Fusion，倒数排名融合，`score = Σ 1/(k + rank_i)` |
| 断言（assertion） | 答案中可被独立核验的最小事实陈述，分数字型、实体型、条件型三类 |
| 闸门（gate） | 拒答判定点。闸门 1 在检索侧，闸门 2 在生成侧 |
| 归集 | 按课程编号把学生成绩记录映射到培养方案模块的过程（不含判定） |
| 差值 | 模块已修学分与基线要求学分之差；基线未建档时**不计算** |
| W1—W14 | 相对周次，以项目启动周为 W1，不绑定具体日历日期 |

### 1.3 与开题报告的关系

本方案在五个需求澄清轮次后对开题报告作了 8 处实质修订。修订不改写开题原文，全部登记在**附录 E**，此处仅列提要：

| # | 修订点 | 原因 |
|---|---|---|
| 1 | 「学分自动核算」改称「学分归集与差值计算」 | 教务系统无"要求学分"字段，基线不可自动生成 |
| 2 | 范围外新增「基线自动生成」「毕业资格与学位认定」 | 承接上条；核算 ≠ 认定 |
| 3 | 「核算型意图」定义收窄为"已修汇总＋差额＋缺口清单" | 与 1、2 保持一致 |
| 4 | 模型由"本地 4B—7B"改为"云端生成 API＋嵌入/重排 API" | 算力条件变化 |
| 5 | 语料获取明确为"官网/教务系统手动下载＋后台上传" | 不设系统内采集模块 |
| 6 | 测试集标注由"两人独立标注"改为"模型初标＋人工校对" | 标注人力约束 |
| 7 | 交付形态补充 Docker 一键部署、前端定为 Vue3 | 答辩与复现需要 |
| 8 | 进度改为 W1—W14 相对周次 | 日历节点未定 |

### 1.4 范围声明

范围按"能自动、不能自动"划分，而非按"难、易"划分。判定原则一句话：**文档里有据的可自动，需要人为裁量的不可自动。**

#### 1.4.1 范围内（6 项能力）

| 编号 | 能力 | 输入 | 输出 | 验收依据 |
|---|---|---|---|---|
| S1 | 条款问答 | 自然语言问题＋年级 | 答案＋1—3 条原文引用 | §8.5 目标 2、4 |
| S2 | 表格字段问答 | 含课程名/模块名的问句 | 学分、学时、学期、课程性质等字段值＋表格行定位 | §8.5 目标 1、4 |
| S3 | 条件核查 | "转专业要什么条件"类问句 | 条款原文＋适用前提 | §8.5 目标 4 |
| S4 | 边界感知拒答 | 任意问句 | 明确"未在培养方案中找到依据"＋已检索范围说明 | §8.5 目标 3 |
| S5 | 学分归集与差值 | 学生成绩记录（已采集）＋年级 | 按模块的已修学分汇总、差值、缺口课程清单 | §8.5 目标 6 |
| S6 | 版本区分 | 问句＋年级 | 按年级返回对应版本答案；支持跨版本差异并列 | §8.5 目标 7 |

#### 1.4.2 范围外（5 项）

| 编号 | 排除项 | 排除理由 | 系统行为 |
|---|---|---|---|
| O1 | 培养方案要求学分（基线）的自动生成 | 表格"小计"行是选课池，非要求；差值可达 3 倍量级（专业教育课 252.0 vs 真实 83.0） | 基线仅接受人工建档；未建档时只答"已修 X 学分" |
| O2 | 毕业资格与学位授予认定 | 高利害结论，涉及替代课、免修、重修、绩点等多重规则 | 只呈现规则条文与计算依据，不作判定 |
| O3 | 替代课/免修/重修取值规则判定 | 需个案裁量，文档未穷举 | 拒答并提示咨询教务 |
| O4 | 个性化选课路径规划 | 先修约束下的组合优化问题，检索—生成范式不可靠承担 | 拒答 |
| O5 | 多学生画像对比与课程推荐 | 属用户建模与协同过滤，非文档问答 | 不实现 |

#### 1.4.3 边界判定流程

```mermaid
flowchart TD
    Q["用户提问"] --> A{"答案能否在培养方案原文中<br/>找到直接依据？"}
    A -->|否| R1["拒答：未找到依据<br/>（闸门 1 或 2）"]
    A -->|是| B{"是否需要对个案作裁量？<br/>（认定/免修/替代/规划）"}
    B -->|是| R2["拒答：超出系统能力<br/>提示咨询教务"]
    B -->|否| C{"是否涉及学生个人数据？"}
    C -->|否| D1["正常作答＋引用"]
    C -->|是| E{"是否为已修学分的<br/>归集与加减？"}
    E -->|是| D2["作答＋数据来源说明<br/>＋不构成认定的声明"]
    E -->|否| R3["拒答：涉及认定<br/>仅呈现规则"]
```

> 关键约束：**S5 的输出必须携带固定声明**——"本结果由系统按课程编号归集计算，不构成毕业资格认定，最终以教务审核为准。"该声明不可关闭、不可省略，写死在生成模板中（见附录 B-4）。

### 1.5 与当前代码实现的差距

本文档描述的是**目标设计**；仓库中已有 MVP 实现（commit `a3d753b`）。部署前必须知道两者差在哪，否则会按文档去验收不存在的功能。

| 能力 | 文档设计 | 当前代码 | 差距影响 |
|---|---|---|---|
| 检索 | BM25 ＋ 向量 ＋ RRF ＋ 重排 | **仅 BM25 ＋ RRF**，稠密通道留空，固定 `degraded=["dense_off"]` | 口语化问句召回偏弱；不影响部署可行性 |
| 向量库 | Chroma（元数据前置过滤） | 无（`requirements.txt` 无 chroma/numpy 直依赖） | 2C2G 反而更省内存，无需额外改 |
| 前端 | Vue3 ＋ Element Plus | **无任何页面**，只有 `/docs` Swagger | 阶段一只能通过 API 演示（§11.3） |
| 流式回答 | SSE 两段式 | 普通 JSON（`POST /api/chat` 同步返回） | 无首字延迟指标可言 |
| 断言校验 | 三类断言 ＋ 状态机 | 仅数字回查（含 `subtotal_misuse`） | 核心亮点已具备，条件型断言未覆盖 |
| 学分归集 | `CreditAggregator` ＋ 基线建档 ＋ 双对账 | **未实现** | `/api/credit/*` 不存在，核算题不可答 |
| 数据表 | 15 张 | 6 张（documents/blocks/chunks/sessions/messages/audit_log） | 基线、课程、别名、评测表均缺 |
| 评测 | 6 配置对照 ＋ 120 题 | 无 | 验收项 6—9 暂时无法执行 |
| CLI | ingest / seed / ask / stats | 只有 `seed`、`ask` | 本地建库需补命令（§11.11 第 2 项） |
| 索引性能 | 进程级缓存 | **每请求全量重建** | 2C2G 上的头号隐患（§11.11 第 1 项） |

> 结论：**阶段一部署只验证"链路通"，不验证指标**。§8.5 的 14 项验收要到阶段二才具备执行条件；阶段一的验收口径是 §11.13 的 9 步检查清单。

---

## 2 系统总体设计

### 2.1 设计目标与约束

设计由约束倒推，而非由技术偏好决定。

| 约束 | 来源 | 设计响应 |
|---|---|---|
| 单人＋AI 开发，14 周 | §9.1 | 单进程后端、单体前端、SQLite、嵌入式向量库；不引入消息队列、不做微服务 |
| 生成走云端 API | 需求澄清 | 无 GPU 依赖；模型层统一封装为可替换 provider |
| 语料需人工上传 | 需求澄清 | 后台必须能上传、解析、预览、人工修正、重建索引 |
| 版本必须隔离 | 开题 §2（五） | 版本作为**元数据前置过滤**，不能只靠语义相似度 |
| 拒答可被统计 | 开题 §2（四） | 拒答是独立状态码，不是空回答；每次拒答落审计表 |
| 溯源 100% | 开题目标 2 | 答案结构里引用与断言绑定，无引用的断言不允许进入最终输出 |
| 可复现 | 开题目标 5 | 评测配置、随机种子、语料哈希全部落库 |
| 答辩需现场演示 | 需求澄清 | Docker Compose 一键起，演示数据随镜像预置 |

### 2.2 分层架构

```mermaid
flowchart TB
    subgraph L1["接入层 · 浏览器"]
        U1["对话页<br/>Vue3 + Element Plus"]
        U2["管理后台<br/>文档/解析/索引/评测"]
    end
    subgraph L2["应用层 · FastAPI"]
        A1["/api/chat 问答编排"]
        A2["/api/admin 文档与索引"]
        A3["/api/credit 归集与差值"]
        A4["/api/eval 评测执行"]
    end
    subgraph L3["能力层 · 可替换组件"]
        C1["查询理解<br/>意图+指代改写+术语归一"]
        C2["混合检索<br/>BM25 + 向量 + RRF"]
        C3["重排<br/>Rerank API"]
        C4["生成<br/>DeepSeek"]
        C5["支撑校验<br/>断言抽取+回查"]
        C6["拒答决策<br/>双闸门"]
    end
    subgraph L4["数据层"]
        D1[("SQLite<br/>业务元数据")]
        D2[("Chroma<br/>向量索引")]
        D3[("BM25 索引<br/>pickle")]
        D4["原始文件<br/>PDF/Word"]
    end
    subgraph L5["外部服务"]
        E1["DeepSeek API"]
        E2["嵌入 API"]
        E3["重排 API"]
    end

    U1 --> A1
    U2 --> A2
    U2 --> A4
    A1 --> C1 --> C2 --> C3 --> C4 --> C5 --> C6 --> A1
    A2 --> D1
    A3 --> D1
    A4 --> A1
    C2 --> D2
    C2 --> D3
    C2 --> D1
    C1 --> E1
    C2 --> E2
    C3 --> E3
    C4 --> E1
    C5 --> E1
    A2 --> D4
```

| 层 | 职责 | 禁止事项 |
|---|---|---|
| 接入层 | 渲染、交互、原文档面展示 | 不含业务判定逻辑，不直连外部 API |
| 应用层 | 编排、参数校验、鉴权、错误码、埋点 | 不实现检索/生成算法细节 |
| 能力层 | 单一职责的算法单元，接口固定 | 不直接读写数据库，只接收/返回纯数据 |
| 数据层 | 持久化与索引 | 不含业务规则 |
| 外部服务 | 模型推理 | 不可成为单点：全部经降级层封装 |

**单向依赖**：能力层只被应用层调用，彼此之间通过明确的输入输出契约串联，不允许能力层互相直接调用（除 `C1→C2` 的查询传递）。这样任一能力可被替换而无需改动其他层。

### 2.3 部署拓扑

三个容器，两个卷。所有状态集中在卷上，容器本身无状态、可随时重建。

```mermaid
flowchart LR
    subgraph HOST["宿主机 · 单机 8C16G"]
        subgraph N1["容器 web"]
            W1["nginx:alpine<br/>静态资源 + 反向代理"]
        end
        subgraph N2["容器 api"]
            P1["uvicorn × 2 worker<br/>FastAPI"]
        end
        subgraph V1["卷 data"]
            F1["curriculum.db (SQLite)"]
            F2["chroma/"]
            F3["bm25.pkl"]
            F4["files/ 原始 PDF"]
        end
        subgraph V2["卷 models"]
            M1["embedding 缓存"]
            M2["别名词典快照"]
        end
    end
    B["浏览器"] -->|"HTTP :8080"| W1
    W1 -->|"/api/* → :8000"| P1
    P1 --> V1
    P1 --> V2
    P1 -->|"HTTPS"| X1["DeepSeek API"]
    P1 -->|"HTTPS"| X2["嵌入/重排 API"]
```

**部署载体已收敛为单台 2 核 2G 云服务器**（决策见 §11.1），因此上图是**阶段二**的目标形态：nginx 持有 8080，api 只在容器网络内暴露 8000。

**阶段一（当前 MVP）没有 web 容器**——前端尚未实现，由 api 直接发布 `8080:8000`。两阶段的对外端口一致（都是 8080），切换时只改 compose 里的端口映射，不影响已发出去的访问地址。

其他约束：

- **api 容器不映射宿主端口**（阶段二）；阶段一因无 nginx，需临时映射。
- 外部 API Key 通过 `env_file` 注入，**不写入镜像、不进 git**（§11.6）。
- 镜像**不在服务器上构建**（2C2G 构建会 OOM），改为本地构建后分发（§11.4）。
- uvicorn 固定 `--workers 1`：多 worker 会各自持有一份 BM25 索引缓存，在 2G 内存上纯属浪费（§11.11）。

### 2.4 技术选型

| 用途 | 选型 | 版本基线 | 选择理由 | 备选与回退 |
|---|---|---|---|---|
| 后端框架 | FastAPI + uvicorn | 0.115 / 0.32 | 原生异步与 SSE；Pydantic 校验省去手写参数检查 | Flask（无异步流式） |
| 数据库 | SQLite WAL | 3.45+ | 单用户、零运维、随容器走；写入并发仅后台任务，无争用 | PostgreSQL（多用户时切换，SQLAlchemy 已抽象） |
| ORM | SQLAlchemy 2.0 + Alembic | 2.0 | 选型回退到 PG 时无需改代码；Alembic 管 DDL 演进 | 裸 sqlite3 |
| 向量库 | Chroma（embedded, persistent） | 0.5+ | **支持元数据 where 前置过滤**，版本隔离必需；同容器内运行无需独立服务 | FAISS（无元数据过滤，需自建 ID 掩码）；Qdrant（多一个服务） |
| 稀疏检索 | rank_bm25 + jieba | 0.2 | 语料量级（约 3—8k 子块）内存内可承受；BM25Okapi 中文需分词 | Elasticsearch（重）；PG 全文（中文效果差） |
| 嵌入 | 云端嵌入 API（bge-m3） | — | 免本地算力；1024 维，中英混排稳定 | 百炼 text-embedding-v3；本地 bge-m3 |
| 重排 | 云端 rerank API（bge-reranker-v2-m3） | — | 与嵌入同源，语义空间一致；免算力 | 不重排（仅 RRF，作对照组） |
| 生成 | DeepSeek API（OpenAI 兼容） | `deepseek-flash` / `deepseek-v4-pro` | 中文条款文本质量好、成本低、OpenAI 兼容；**注意 `deepseek-chat` 是别名，会被服务端静默指向 flash**（§11.6.5） | 通义 qwen-plus |
| PDF 解析 | pdfplumber 主 + PyMuPDF 备 | 0.11 / 1.24 | pdfplumber 表格线识别成熟；PyMuPDF 补字符坐标与跨页 | Camelot（依赖 Ghostscript） |
| 文档解析（Word） | python-docx | 1.1 | 直接取段落样式与表格网格，优于格式转换 | docx2python |
| 分词 | jieba + 自定义课程词典 | 0.42 | 课程名必须整词切分，否则 BM25 命中率崩 | pkuseg |
| 模糊匹配 | rapidfuzz | 3.x | 编辑距离与部分比对比 difflib 快一个量级 | difflib |
| 前端 | Vue3 + Vite + Element Plus + Pinia | 3.5 / 5 / 2.8 | 组件齐全，引用卡片与表格预览开发量小 | React（团队无偏好，选生态熟悉者） |
| 前端流式 | fetch + ReadableStream（SSE） | — | 首字延迟可见，答辩演示效果直接 | EventSource（不支持 POST） |
| 评测 | 自研脚本（指标定义对齐 RAGAS） | — | 免装 ragas 的重依赖链，判定 prompt 可控；结果可逐题审计 | ragas 库（作交叉校验，可选） |
| 部署 | Docker Compose | v2 | 一键复现，答辩现场可控 | 裸机 venv |

> **向量库选型的决定性理由**：版本隔离要求"先按 grade 过滤，再算相似度"。Chroma 的 `where={"grade": {"$eq": 2023}}` 在 HNSW 检索前生效；FAISS 只能先检索再丢弃不合版本的结果，会导致 top-k 被无效结果占满。这一点由 §8.3.2 的 E4 实验验证。

### 2.5 数据流

#### 2.5.1 离线建库链路

```mermaid
flowchart LR
    F["原始文件<br/>PDF/Word"] --> UP["后台上传<br/>计算 SHA-256"]
    UP --> DM[("documents<br/>status=uploaded")]
    DM --> PAR["解析器<br/>正文层级+表格结构化"]
    PAR --> IR["JSON 中间表示<br/>blocks"]
    PAR -.->|"失败表格"| PI[("parse_issues")]
    PI -.->|"人工修正"| PAR
    IR --> CK["切片器<br/>父块/子块"]
    CK --> CH[("chunks")]
    CH --> EM["批量嵌入<br/>API 调用"]
    EM --> VX[("Chroma")]
    CH --> BM["BM25 构建<br/>jieba 分词"]
    BM --> BK[("bm25.pkl")]
    CH --> QA["质量抽检<br/>字段完整率/定位可用率"]
    QA -->|"不达标"| PAR
    QA -->|"达标"| RDY["置为 online<br/>可检索"]
```

建库是**可重入**的：任一环节失败，只回滚该文档的派生数据（`chunks`、`chroma` 中该 `doc_id` 的记录、`bm25.pkl` 重建），不影响其他文档。

#### 2.5.2 在线问答链路

```mermaid
sequenceDiagram
    participant U as 浏览器
    participant A as 应用层
    participant Q as 查询理解
    participant R as 混合检索
    participant K as 重排
    participant G as 生成
    participant V as 支撑校验

    U->>A: POST /api/chat/query (SSE)
    A->>A: 载入会话与年级
    A->>Q: 问题 + 历史窗口
    Q->>Q: 指代改写 → 意图判别 → 术语归一
    Q-->>A: 结构化查询
    A->>A: 闸门 1a：前置短路（范围外 / 版本缺失）
    alt 闸门 1a 拦截
        A-->>U: 拒答（含检索范围说明）
    else 通过
        A->>R: 查询 + grade 过滤
        R->>R: BM25 top-20 ‖ 向量 top-20 → RRF → top-30
        R-->>A: 候选子块 + 父块
        A->>K: 候选子块文本
        K-->>A: top-6 重排结果（含分数）
        A->>A: 闸门 1b：召回为空 / 分数过低 / 实体未覆盖
        alt 闸门 1b 拦截
            A-->>U: 拒答（含检索范围说明）
        else 通过
            A->>G: 父块上下文 + 问题 + 引用编号约束
            G-->>A: 流式答案片段
            A->>V: 完整答案 + 引用片段
            V-->>A: 断言校验结论
            alt 校验不通过
                A-->>U: 降级（标注未确证）或整体拒答
            else 通过
                A-->>U: 答案 + 引用卡片 + 定位
            end
        end
    end
    A->>A: 落库 messages + audit_log
```

> 闸门 1 拆为 **1a 前置**与 **1b 重排后**两段，原因是判定依据不同：范围外与版本缺失可在检索前直接确定（省一次检索成本），而"分数过低""实体未覆盖"必须等召回结果出来才能判。合并成一段会导致"先检索再判范围外"的无谓开销，或"未重排就按分数判"的判据缺失。

**流式与校验的冲突处理**：断言校验需要完整答案，而流式要边生成边推送。方案是**两段式流**——先推送 `meta` 事件（意图、检索到的引用候选），再推送 `delta` 文本，最后推送 `verify` 事件。若校验不通过，前端已显示的文字不撤回，而是**追加覆盖层**（灰色删除线＋更正说明）。此设计避免"生成完才显示"导致首字延迟指标失真，也避免静默改答案。详见 §5.3.1 的 SSE 事件序列。

#### 2.5.3 核算链路

与问答链路**并行独立**，不经过检索与生成（除非需要引用规则条文）。

```mermaid
flowchart LR
    T[("student_transcript<br/>归集后成绩")] --> M["课程编号 → 模块映射<br/>查 courses.module_code"]
    M --> S["按模块 SUM(credit)<br/>去重/重修取值"]
    S --> B[("curriculum_baseline<br/>人工建档要求")]
    B --> G{"基线是否存在？"}
    G -->|"否"| O1["输出：已修 X 学分<br/>（不给差值）"]
    G -->|"是"| O2["输出：已修/要求/差值<br/>＋缺口课程清单"]
    O2 --> D["强制附声明<br/>不构成认定"]
```

核算结果**不进入 RAG 生成**，避免模型对数字做二次加工。数值一律由 SQL 计算，前端直接渲染，模型只负责把结构化结果转述为自然语言且被要求逐字复用数字（见附录 B-4）。

---

## 3 数据层设计

### 3.1 语料与版本矩阵

语料分三类，用途严格分离：**答题语料**、**实体语料**、**基线语料**。混用是本项目最容易犯的错误——把 2020 版的学分比例拿去回答 2023 级的问题，错误不可被用户察觉。

| 文档 | 年级 | 类型 | 获取方式 | 当前状态 | 用途 | 是否可答题 |
|---|---|---|---|---|---|---|
| 软件工程专业培养方案 | 2023 | plan | 官网/教务系统下载 | 待获取 | 主语料 | 是 |
| 软件工程专业培养方案 | 2024 | plan | 同上 | 待获取 | 主语料 | 是 |
| 软件工程专业培养方案 | 2025 | plan | 同上 | 待获取 | 主语料 | 是 |
| 软件工程专业培养方案 | 2020 | plan | 已有（系统内可查） | 已获 | 历史参考、跨版对比 | **否**（仅作对比，标注"历史版本"） |
| 配套课程大纲 | 2023—2025 | syllabus | 同上 | 待获取 | 课程别名词典、先修关系补全 | 是（仅课程属性类问题） |
| 课程体系及学分比例表 | 2023 | baseline | **向学院教务索取** | 未获 | 基线人工建档依据 | 否（作为建档输入） |
| 学生成绩记录 | 本人 | transcript | 离线采集脚本 | 已获（65 条/16 字段） | 核算链路 | 否（不参与检索） |
| 课程别名词典 | 跨年级 | dict | 自动抽取＋人工补充 | 构建中 | 实体归一 | — |

**命名规范**（强制，解析器据此推断元数据）：

```
{专业代码}-{年级}-{类型}-{版本}.{ext}
SE-2023-PLAN-v1.pdf
SE-2023-SYLLABUS-v1.pdf
SE-2023-BASELINE-v1.xlsx
```

| 元数据 | 取值域 | 来源 |
|---|---|---|
| `grade` | 2020 / 2023 / 2024 / 2025 | 文件名第 2 段；缺失则由后台表单必填 |
| `doc_type` | plan / syllabus / baseline / transcript | 文件名第 3 段 |
| `revision_status` | draft / final / superseded | 后台上传时选择，默认 final |
| `effective_year` | 整数年份 | 后台填写，用于跨版对比排序 |

> **版本状态语义**：`superseded` 的文档保留在库中用于跨版本对比，但**不进入默认检索池**。默认检索池 = `revision_status = 'final' AND grade = 用户年级`。

### 3.2 文档解析与结构化

#### 3.2.1 总体流程

```mermaid
flowchart TB
    S1["1 文件识别<br/>扩展名/MIME → 分派器"] --> S2{"格式"}
    S2 -->|PDF| S3["pdfplumber<br/>页面/字符/表格线"]
    S2 -->|DOCX| S4["python-docx<br/>段落样式/表格网格"]
    S3 --> S5["2 版面切分<br/>正文区 vs 表格区"]
    S4 --> S5
    S5 --> S6["3 正文层级还原<br/>编号正则 + 缩进/字号辅助"]
    S5 --> S7["4 表格结构化<br/>表头/合并/跨页/脚注"]
    S6 --> S8["5 合并为逻辑文档树"]
    S7 --> S8
    S8 --> S9["6 单元级校验<br/>定位可回溯/字段完整"]
    S9 -->|"通过"| S10["blocks 落库"]
    S9 -->|"异常"| S11["parse_issues 落库<br/>转人工修正"]
```

工具分工：pdfplumber 负责表格线（`page.extract_tables()` 与 `.cells`）；PyMuPDF 负责字符级坐标（`page.get_text("dict")`），用于判定段落归属层级与跨页续表的字符连续性。两者交叉验证，不一致时以 pdfplumber 的表格结构为准、以 PyMuPDF 的阅读顺序为准。

#### 3.2.2 正文层级还原规则

培养方案的编号体系在同一份文档内并不统一（章用"一、"、节用"（一）"、条款用"1."或"1.1"），因此不能靠单一正则，需按**编号形态 + 字号/缩进 + 上下文**三路投票。

| 层级 | 正则 | 形态示例 | 判据补充 |
|---|---|---|---|
| L1 章 | `^([一二三四五六七八九十]+)\s*、\s*(.+)$` | 一、培养目标 | 字号等于正文最大级；左对齐无缩进 |
| L2 节 | `^[（(]([一二三四五六七八九十]+)[）)]\s*(.+)$` | （二）专业教育课 | 缩进 2 字符；字号次大 |
| L3 条 | `^(\d+)[\.、]\s*(.+)$` | 1. 拥护党的领导… | 缩进 4 字符 |
| L4 款 | `^(\d+\.\d+)\s*(.+)$` | 3.2 课程设置 | 缩进 6 字符 |
| 表标题 | `^[（(]?表\s*(\d+(?:-\d+)?)[）)]?\s*[：:．.]?\s*(.+)$` | 表 3-1 专业教育课程设置表 | 紧随其后必为表格区 |
| 脚注 | `^\s*注\s*[：:]\s*(.+)$` | 注：学分统计不含… | 字号小于正文 1—2 pt |

**路径构造**：`path = "L1 > L2 > L3"`，例如 `四、课程设置 > （二）专业教育课 > 3.2`。路径写入 `blocks.path` 与 `chunks` 的引用卡片，是溯源定位的主键之一。

**多路投票仲裁**：当正则命中但缩进/字号矛盾（如某条编号实为列表项的第一项），按"字号优先于缩进、缩进优先于编号"的顺序裁决，并把裁决结果记入 `parse_issues.issue_type='heading_ambiguous'` 供抽查。此规则的风险是误判层级，缓解手段是**抽样 30 页人工比对路径深度**（§8.2 质检规则 Q3）。

#### 3.2.3 表格结构化规则（本项目第一风险源）

培养方案的核心事实几乎全在表格里，表格解析的准确率直接决定`表格字段抽取准确率 ≥ 90%`这一验收项。四条规则按顺序执行：

**R1 表头识别与多行表头合并**

- 判定首行为表头：该行单元格数 == 后续行单元格数众数，且该行文本不含纯数字（学分/学时的行是数据行）。
- 若首行与次行同为表头特征（常见"学时"下分"讲授/实验/上机"），合并为复合表头：`学时-讲授`、`学时-实验`，字段名用 `-` 连接。
- 复合表头合并后，数据行从第三行起。

**R2 合并单元格还原**

pdfplumber 的 `cells` 给出单元格矩形，合并单元格表现为多个相邻矩形缺失内部竖线。处理方式：

| 合并方向 | 判定 | 处理 |
|---|---|---|
| 横向合并 | 同行内一次 `text` 覆盖多列 bbox | 值写入首列，其余列置 `null`，并记 `span_cols=n` |
| 纵向合并 | 相邻行同一列 bbox 上下相接且无横线 | 值向下填充，但标记 `inherited=true` 与来源 `row_no` |

关键约束：**`inherited=true` 的字段在生成时不得作为独立证据被引用**。原因：纵向合并常见于"课程模块"列，向下填充后会让 20 门课都显得属于同一模块，但实际可能跨模块。生成阶段的引用若指向 `inherited` 字段，支撑校验会把它降级为 `weak`（§6.1）。

**R3 跨页续表拼接**

三个信号联合判定，命中两个即视为续表：

1. 新页首个表格的列数 == 上一表格列数；
2. 列名相似度（rapidfuzz `token_set_ratio`）≥ 90；
3. 页首出现"续表"字样，或上一页表格区延伸至页面底部（`table.bbox.bottom > page.height * 0.92`）。

拼接后 `row_no` 连续编号，`page_start/page_end` 记为跨页区间。**若三信号均不命中而列数相同，不拼接**——宁可拆成两张表，也不要把两张无关表合并（错误合并会产生"甲模块的课算进乙模块"的致命错误）。

**R4 脚注绑定**

表下方 `注：` 开头的段落绑定到 `table_id`，作为 `chunk_type='table_note'` 的子块，父块为所属表格。脚注常见的语义是"学分不含××""本表课程为选修池，非要求"，**后者恰好是基线误判的根源**——因此脚注必须与表格同父块，确保生成时一并进入上下文。

#### 3.2.4 解析失败判定与三级回退

| 失败类型 | 判定条件 | `issue_type` |
|---|---|---|
| 列数不一致 | 同一表格内数据行列数 ≠ 表头列数 | `col_mismatch` |
| 学分列非数值 | 学分列中非数值单元格占比 > 20% | `credit_not_numeric` |
| 表头缺失 | 首行含 ≥2 个纯数字单元格 | `header_missing` |
| 合并歧义 | 同一列 `inherited` 连续 > 5 行 | `merged_ambiguous` |
| 跨页断裂 | 列数相同但未命中拼接信号 | `page_break_suspect` |
| 层级歧义 | 正则与字号/缩进矛盾 | `heading_ambiguous` |

**三级回退**：

1. **自动重试**：换 PyMuPDF 的 `find_tables()` 再解析一次，取字段完整率更高者。
2. **规则补丁**：命中已知模式（如该专业历年表格结构固定），加载 `parse_rules/{doc_code}.yaml` 覆盖默认规则，重跑该页。
3. **人工修正**：后台表格编辑器，按行列网格直接改值，保存后写回 `blocks.structured_json` 并置 `parse_issues.resolved=1`、`resolution='manual'`。

> 人工修正是**必须实现**的功能而非兜底选项。按经验，培养方案中 5%—15% 的表格需要人工介入；若不做编辑器，抽样准确率 90% 的目标无法保证。

### 3.3 JSON 中间表示

`blocks.structured_json` 的统一结构（解析器输出、切片器输入）：

```json
{
  "block_id": "SE-2023-PLAN-v1#b041",
  "document_id": 12,
  "block_type": "table",
  "heading": "表 4-2 专业教育课程设置表",
  "path": "四、课程设置 > （二）专业教育课",
  "page_start": 18,
  "page_end": 19,
  "table": {
    "table_no": "4-2",
    "header": [
      {"col": 0, "name": "课程编号", "span": 1},
      {"col": 1, "name": "课程名称", "span": 1},
      {"col": 2, "name": "课程性质", "span": 1},
      {"col": 3, "name": "学分", "span": 1},
      {"col": 4, "name": "学时-讲授", "span": 1},
      {"col": 5, "name": "学时-实验", "span": 1},
      {"col": 6, "name": "开课学期", "span": 1},
      {"col": 7, "name": "先修课程", "span": 1}
    ],
    "rows": [
      {
        "row_no": 3,
        "page": 18,
        "cells": {
          "课程编号": "08090101",
          "课程名称": "程序设计基础",
          "课程性质": "必修",
          "学分": "4.0",
          "学时-讲授": "48",
          "学时-实验": "16",
          "开课学期": "1",
          "先修课程": "无"
        },
        "inherited_fields": [],
        "is_subtotal": false
      },
      {
        "row_no": 41,
        "page": 19,
        "cells": {"课程名称": "小计", "学分": "252.0"},
        "inherited_fields": ["课程性质"],
        "is_subtotal": true,
        "subtotal_note": "本组列出的课程学分之和，非要求学分"
      }
    ],
    "footnotes": ["注：本表课程为选课池，毕业要求学分以《课程体系及学分比例》表为准。"]
  },
  "source": {
    "bbox": [72.0, 320.5, 523.1, 780.2],
    "char_start": 18342,
    "char_end": 20118
  }
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `is_subtotal` | bool | 小计/合计行标记。**该标记决定该行是否可参与差值计算——永远不可** |
| `subtotal_note` | string | 自动生成，写明"非要求学分"，随引用卡片一并展示 |
| `inherited_fields` | string[] | 由合并单元格填充而来的字段名 |
| `source.char_start/end` | int | 在原文抽取文本中的字符偏移，用于前端高亮定位 |

> `is_subtotal` 是范围声明 O1 在数据层的落地点。解析器必须识别小计行并显式标注，否则后续任何一个环节都可能把 252.0 当成要求学分。

### 3.4 切片模型

#### 3.4.1 父块与子块

| | 父块（block） | 子块（chunk） |
|---|---|---|
| 粒度 | 小节 / 整张表 / 条款组 | 条款句 / 表格单行 / 表注 |
| 用途 | 生成时回填上下文 | 检索与重排 |
| 数量级 | 约 200—400 / 份 | 约 1500—4000 / 份 |
| 是否入向量库 | 否 | 是 |
| 是否入 BM25 | 否 | 是 |

**父子块的价值在版本过滤与上下文完整性同时成立**：子块小，向量表达聚焦，命中率高；父块大，条款的适用前提与例外能一并进入 prompt。若只有子块，会出现"检索到'学分 4'但不知道是哪个模块的课"；若只有父块，向量被表格大量数字稀释（开题已论证）。

#### 3.4.2 行级结构化切片模板

```
【表4-2 专业教育课程设置表｜第3行｜四、课程设置>（二）专业教育课】
课程编号：08090101；课程名称：程序设计基础；课程性质：必修；学分：4.0；
学时：讲授48/实验16；开课学期：第1学期；先修课程：无。
```

模板设计的三条约束：

1. **字段名必须出现在值之前**——这是"4 学分"脱离上下文后仍可被解释的唯一保证。
2. **不得使用 JSON 或 Markdown 表格作为切片文本**——嵌入模型对符号敏感度低，纯符号会稀释语义；用中文标点串联的叙述式字段最稳。
3. **表头信息前置到切片首行**（`【…】`内），使"该课程的学分"与"该表的学分"可区分。

条款切片模板：

```
【四、课程设置>（二）专业教育课>3.2｜第18页】
3.2 专业教育课程由专业基础课与专业核心课构成，学生须修满规定学分…
```

#### 3.4.3 切片参数

| 参数 | 默认值 | 取值范围 | 影响 |
|---|---|---|---|
| `chunk_max_tokens` | 320 | 200—512 | 超过则按句边界切分并生成续块，`seq_in_block` 递增 |
| `chunk_min_tokens` | 40 | 20—80 | 低于则与同父块相邻子块合并 |
| `clause_split_granularity` | `sentence` | sentence / paragraph | 条款类用句，说明类用段 |
| `table_row_as_unit` | true | — | 表格行一律一行一块，不跨行合并 |
| `parent_expand_max` | 3 | 1—5 | 生成时最多回填 3 个父块 |
| `structured_text_sep` | `；` | — | 字段分隔符 |

> 定长切片仅作为**对照组**存在（`chunk_max_tokens=512` 且 `table_row_as_unit=false`），用于 §8.3 的切片策略对照实验。生产配置永远是行级结构化。

### 3.5 数据库设计

#### 3.5.1 实体关系

```mermaid
erDiagram
    documents ||--o{ blocks : "派生"
    documents ||--o{ parse_issues : "记录"
    blocks ||--o{ chunks : "切分"
    modules ||--o{ curriculum_baseline : "要求学分"
    modules ||--o{ courses : "归属"
    courses ||--o{ course_aliases : "别名"
    courses ||--o{ student_transcript : "编号匹配"
    student_transcript }o--|| module_credit_summary : "汇总"
    sessions ||--o{ messages : "会话"
    messages ||--o{ audit_log : "留痕"
    eval_cases ||--o{ eval_runs : "被执行"
```

#### 3.5.2 表清单（15 张）

| # | 表 | 用途 | 量级 |
|---|---|---|---|
| 1 | `documents` | 文档与版本元数据 | 10 以内 |
| 2 | `blocks` | 父块（小节/表格/条款组） | 千级 |
| 3 | `chunks` | 子块（检索单元） | 万级 |
| 4 | `parse_issues` | 解析异常与人工修正记录 | 百级 |
| 5 | `modules` | 课程模块字典（专业+年级维度） | 数十 |
| 6 | `curriculum_baseline` | 模块要求学分（**人工建档**） | 数十 |
| 7 | `courses` | 课程主数据 | 数百 |
| 8 | `course_aliases` | 课程别名词典 | 千级 |
| 9 | `student_transcript` | 归集后的成绩记录 | 百级 |
| 10 | `module_credit_summary` | 模块已修/要求/差值 | 数十 |
| 11 | `sessions` | 会话 | 百级 |
| 12 | `messages` | 消息与引用 | 千级 |
| 13 | `eval_cases` | 测试集题目 | 120 |
| 14 | `eval_runs` | 评测运行与配置 | 数十 |
| 15 | `audit_log` | 拒答/溯源/校验/异常审计 | 万级 |

#### 3.5.3 DDL

```sql
-- 1 文档与版本
CREATE TABLE documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_code         TEXT    NOT NULL UNIQUE,        -- SE-2023-PLAN-v1
    title            TEXT    NOT NULL,
    major            TEXT    NOT NULL,               -- 软件工程
    grade            INTEGER NOT NULL,               -- 2023
    doc_type         TEXT    NOT NULL CHECK (doc_type IN ('plan','syllabus','baseline','transcript')),
    version_tag      TEXT    NOT NULL DEFAULT 'v1',
    effective_year   INTEGER,
    revision_status  TEXT    NOT NULL DEFAULT 'final'
                     CHECK (revision_status IN ('draft','final','superseded')),
    source_url       TEXT,
    file_path        TEXT    NOT NULL,
    file_sha256      TEXT    NOT NULL,
    page_count       INTEGER,
    char_count       INTEGER,
    parse_status     TEXT    NOT NULL DEFAULT 'uploaded'
                     CHECK (parse_status IN ('uploaded','parsing','parsed','needs_fix','online','failed')),
    parse_version    INTEGER NOT NULL DEFAULT 0,
    parser_profile   TEXT,                            -- 使用的规则补丁
    is_answerable    INTEGER NOT NULL DEFAULT 1,      -- 0: 仅历史参考，不进检索池
    uploaded_at      TEXT    NOT NULL,
    parsed_at        TEXT,
    notes            TEXT
);

-- 2 父块
CREATE TABLE blocks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id      INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    block_type       TEXT    NOT NULL CHECK (block_type IN ('section','table','clause_group')),
    block_no         TEXT,                            -- 4-2 / 3.2
    heading          TEXT,
    path             TEXT    NOT NULL,                -- 四、课程设置 > （二）专业教育课
    depth            INTEGER NOT NULL DEFAULT 1,
    page_start       INTEGER NOT NULL,
    page_end         INTEGER NOT NULL,
    order_index      INTEGER NOT NULL,
    text_plain       TEXT    NOT NULL,
    structured_json  TEXT,                            -- 表格块专用
    parent_block_id  INTEGER REFERENCES blocks(id) ON DELETE SET NULL,
    char_start       INTEGER,
    char_end         INTEGER
);

-- 3 子块（检索单元）
CREATE TABLE chunks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    block_id         INTEGER NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    document_id      INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_type       TEXT    NOT NULL CHECK (chunk_type IN ('clause','table_row','table_note','table_header','prose')),
    seq_in_block     INTEGER NOT NULL DEFAULT 0,
    text             TEXT    NOT NULL,                -- 结构化切片文本
    structured_json  TEXT,                            -- table_row 的行字段
    grade            INTEGER NOT NULL,                -- 冗余，供向量库过滤
    doc_code         TEXT    NOT NULL,                -- 冗余
    page_no          INTEGER NOT NULL,
    row_no           INTEGER,
    table_no         TEXT,
    token_len        INTEGER,
    has_inherited    INTEGER NOT NULL DEFAULT 0,
    is_subtotal      INTEGER NOT NULL DEFAULT 0,
    embed_status     TEXT    NOT NULL DEFAULT 'pending'
                     CHECK (embed_status IN ('pending','done','failed')),
    chunk_hash       TEXT    NOT NULL,
    created_at       TEXT    NOT NULL
);

-- 4 解析异常
CREATE TABLE parse_issues (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id      INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    block_id         INTEGER REFERENCES blocks(id) ON DELETE SET NULL,
    page_no          INTEGER,
    table_no         TEXT,
    issue_type       TEXT    NOT NULL,
    severity         TEXT    NOT NULL DEFAULT 'medium' CHECK (severity IN ('low','medium','high')),
    raw_snippet      TEXT,
    detail           TEXT,
    resolved         INTEGER NOT NULL DEFAULT 0,
    resolution       TEXT,                            -- auto_retry / rule_patch / manual
    resolution_note  TEXT,
    resolved_at      TEXT,
    created_at       TEXT    NOT NULL
);

-- 5 模块字典
CREATE TABLE modules (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    module_code      TEXT    NOT NULL,
    module_name      TEXT    NOT NULL,
    major            TEXT    NOT NULL,
    grade            INTEGER NOT NULL,
    parent_code      TEXT,
    sort_order       INTEGER NOT NULL DEFAULT 0,
    is_required      INTEGER NOT NULL DEFAULT 1,
    UNIQUE (module_code, major, grade)
);

-- 6 要求学分基线（人工建档，唯一可信来源）
CREATE TABLE curriculum_baseline (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    major            TEXT    NOT NULL,
    grade            INTEGER NOT NULL,
    module_code      TEXT    NOT NULL,
    module_name      TEXT    NOT NULL,
    required_credit  REAL    NOT NULL,
    source_doc_code  TEXT    NOT NULL,               -- 建档依据文档
    source_page      INTEGER,
    source_row_no    INTEGER,
    evidence_text    TEXT    NOT NULL,               -- 原文片段，不可为空
    status           TEXT    NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft','confirmed','deprecated')),
    confirmed_by     TEXT,
    confirmed_at     TEXT,
    note             TEXT,
    UNIQUE (major, grade, module_code)
);

-- 7 课程主数据
CREATE TABLE courses (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code      TEXT    NOT NULL,
    course_name_std  TEXT    NOT NULL,
    credit           REAL,
    hours_lecture    INTEGER,
    hours_lab        INTEGER,
    course_type      TEXT,                            -- 必修/选修/限选
    module_code      TEXT,
    open_semester    TEXT,
    prerequisites    TEXT,                            -- JSON array of course_code
    grade            INTEGER NOT NULL,
    document_id      INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    source_chunk_id  INTEGER REFERENCES chunks(id) ON DELETE SET NULL,
    UNIQUE (course_code, grade)
);

-- 8 别名词典
CREATE TABLE course_aliases (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id        INTEGER REFERENCES courses(id) ON DELETE CASCADE,
    alias            TEXT    NOT NULL,
    alias_type       TEXT    NOT NULL CHECK (alias_type IN
                     ('abbr','old_name','full_name','english','typo','colloquial')),
    source           TEXT,                            -- plan / syllabus / transcript / manual
    confidence       REAL    NOT NULL DEFAULT 0.9,
    hit_count        INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT    NOT NULL,
    UNIQUE (alias, course_id)
);

-- 9 归集后成绩
CREATE TABLE student_transcript (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    student_hash     TEXT    NOT NULL,                -- 学号加盐哈希，不存明文
    course_code_raw  TEXT,
    course_name_raw  TEXT    NOT NULL,
    course_code_norm TEXT,
    course_name_norm TEXT,
    credit           REAL    NOT NULL,
    score            REAL,
    course_type_raw  TEXT,
    semester         TEXT,
    module_code      TEXT,
    match_method     TEXT,                            -- code / alias / fuzzy / vector / none
    match_score      REAL,
    is_resolved      INTEGER NOT NULL DEFAULT 1,
    imported_at      TEXT    NOT NULL,
    UNIQUE (student_hash, course_code_norm, semester)
);

-- 10 模块汇总
CREATE TABLE module_credit_summary (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    student_hash     TEXT    NOT NULL,
    grade            INTEGER NOT NULL,
    module_code      TEXT    NOT NULL,
    module_name      TEXT    NOT NULL,
    earned_credit    REAL    NOT NULL,                -- 去重后
    required_credit  REAL,                            -- NULL 表示基线未建档
    gap              REAL,                            -- NULL 表示不可计算
    baseline_status  TEXT    NOT NULL
                     CHECK (baseline_status IN ('missing','draft','confirmed')),
    unresolved_count INTEGER NOT NULL DEFAULT 0,      -- 未归集课程数
    computed_at      TEXT    NOT NULL,
    UNIQUE (student_hash, grade, module_code)
);

-- 11 会话
CREATE TABLE sessions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    session_key      TEXT    NOT NULL UNIQUE,
    grade            INTEGER,
    client_label     TEXT,
    turn_count       INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT    NOT NULL,
    last_active_at   TEXT    NOT NULL
);

-- 12 消息
CREATE TABLE messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id       INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role             TEXT    NOT NULL CHECK (role IN ('user','assistant','system')),
    content          TEXT    NOT NULL,
    rewritten_query  TEXT,
    intent           TEXT,                            -- factual / condition / credit / out_of_scope
    citations_json   TEXT,                            -- [{chunk_id,doc_code,page,path,row_no,snippet}]
    verify_json      TEXT,                            -- 断言校验结果
    status           TEXT    NOT NULL DEFAULT 'answered'
                     CHECK (status IN ('answered','degraded','refused','error')),
    refusal_code     TEXT,
    latency_ms       INTEGER,
    token_in         INTEGER,
    token_out        INTEGER,
    created_at       TEXT    NOT NULL
);

-- 13 测试集
CREATE TABLE eval_cases (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    case_uid         TEXT    NOT NULL UNIQUE,         -- D-001 / M-014 / O-003
    question         TEXT    NOT NULL,
    question_type    TEXT    NOT NULL CHECK (question_type IN
                     ('direct','multihop','credit','out_of_scope')),
    grade            INTEGER,
    standard_answer  TEXT,
    gold_chunk_ids   TEXT,                            -- JSON array
    gold_spans_json  TEXT,                            -- 期望引用的字段/条款位置
    key_elements     TEXT,                            -- JSON array，判定"是否命中关键要素"
    label_status     TEXT    NOT NULL DEFAULT 'model_draft'
                     CHECK (label_status IN ('model_draft','human_verified','disputed','rejected')),
    labeled_by       TEXT,
    verified_by      TEXT,
    note             TEXT,
    created_at       TEXT    NOT NULL
);

-- 14 评测运行
CREATE TABLE eval_runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_code         TEXT    NOT NULL UNIQUE,
    config_json      TEXT    NOT NULL,                -- 检索配置/切片策略/阈值/模型/样本
    corpus_hash      TEXT    NOT NULL,                -- 语料指纹，保证可复现
    case_count       INTEGER NOT NULL,
    metrics_json     TEXT,                            -- 总体指标
    per_type_json    TEXT,                            -- 分题型指标
    result_path      TEXT,                            -- 逐题结果文件
    started_at       TEXT    NOT NULL,
    finished_at      TEXT,
    operator         TEXT
);

-- 15 审计
CREATE TABLE audit_log (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ts               TEXT    NOT NULL,
    event_type       TEXT    NOT NULL CHECK (event_type IN
                     ('refusal','citation','assertion_check','gate1_block',
                      'parse_fail','api_error','degrade','manual_fix')),
    session_id       INTEGER,
    message_id       INTEGER,
    payload_json     TEXT,
    duration_ms      INTEGER
);
```

#### 3.5.4 索引与约束要点

```sql
CREATE INDEX idx_blocks_doc      ON blocks(document_id, order_index);
CREATE INDEX idx_chunks_block    ON chunks(block_id, seq_in_block);
CREATE INDEX idx_chunks_filter   ON chunks(grade, doc_code, chunk_type);
CREATE INDEX idx_chunks_hash     ON chunks(chunk_hash);
CREATE INDEX idx_courses_code    ON courses(course_code, grade);
CREATE INDEX idx_courses_module  ON courses(module_code, grade);
CREATE INDEX idx_alias_alias     ON course_aliases(alias);
CREATE INDEX idx_transcript_hash ON student_transcript(student_hash, module_code);
CREATE INDEX idx_summary_hash    ON module_credit_summary(student_hash, grade);
CREATE INDEX idx_messages_sess   ON messages(session_id, created_at);
CREATE INDEX idx_issues_doc      ON parse_issues(document_id, resolved);
CREATE INDEX idx_audit_type_ts   ON audit_log(event_type, ts);
```

四条数据完整性约束（在应用层强制，SQLite 无触发器约束能力）：

1. `curriculum_baseline.evidence_text` 非空——**没有原文依据的基线不允许存在**。
2. `chunks.is_subtotal = 1` 的块，`structured_json` 中的学分字段禁止进入差值计算；SQL 汇总时显式 `WHERE is_subtotal = 0`。
3. `module_credit_summary.required_credit IS NULL` 时，`gap` 必须为 `NULL`，禁止写 0 或负数。
4. `messages.status='refused'` 时，`citations_json` 必须为空数组（拒答不得携带引用，避免"拒答但仍给出处"的语义混乱）。

### 3.6 向量与稀疏索引

#### 3.6.1 向量库选型对比

| 维度 | Chroma | FAISS | Qdrant |
|---|---|---|---|
| 元数据过滤 | 原生 `where`，检索前生效 | 无，需自建 ID 掩码后重算 | 原生 filter |
| 部署形态 | 进程内嵌入式，同容器 | 进程内 | 独立服务 |
| 持久化 | 目录即库 | 需自管 index 文件 | 服务端 |
| 增量写入 | 支持 upsert/delete | 需重建或 ID 映射 | 支持 |
| 规模适配 | 十万级以内从容 | 亿级 | 百万级 |
| 运维成本 | 低 | 低但需自写封装 | 中（多一个容器） |
| 本项目结论 | **采用** | 备选（若 Chroma 版本不稳） | 不采用（多一层部署） |

决定性理由：版本过滤是硬需求。若用 FAISS，`grade=2023` 的过滤只能后置，当某一模块在三个年级都有同名课程时，top-20 可能被 2024/2025 级的记录占满，导致 2023 级问题召回失败——这不是精度问题，是**系统性失效**。

#### 3.6.2 Collection 结构

```
collection: curriculum_chunks
distance: cosine
embedding: 1024 维（bge-m3）

metadata（全部为可过滤标量）:
  chunk_id      int
  document_id   int
  doc_code      str
  grade         int          ← 版本过滤主键
  chunk_type    str          ← clause / table_row / table_note
  page_no       int
  table_no      str
  row_no        int
  course_code   str          ← 要素覆盖检查用
  module_code   str
  is_subtotal   int
  has_inherited int

document（入库文本）: chunks.text
```

`course_code` 与 `module_code` 写入 metadata 的目的不是展示，而是**支撑闸门 1 的要素覆盖判定**：问题里出现某课程，若召回集中无任何 `course_code` 匹配该课程，则直接拒答，不必等生成（§6.1）。

#### 3.6.3 BM25 构建

| 项 | 方案 |
|---|---|
| 实现 | `rank_bm25.BM25Okapi` |
| 分词 | jieba `cut_for_search` + 强制加载自定义词典 `course_dict.txt`（含全部课程名、模块名、课程号） |
| 停用词 | 中文停用词表 + 领域停用词（"请问""多少""是否可以"） |
| 持久化 | `pickle` 保存 `(bm25, chunk_ids, tokens_cache)`，随语料哈希命名 `bm25_{corpus_hash}.pkl` |
| 重建 | 任一文档 `parse_status` 变为 `online` 时触发全量重建（语料规模小，全量重建 < 30 s，不做增量） |
| 归一化 | BM25 分数除以当次查询的 max 分，映射到 [0,1] 后再参与判定 |

> 强制词典是必须项：jieba 默认会把"数据结构与算法"切成"数据/结构/与/算法"，导致该课程名在 BM25 中的命中权重被分散到 4 个通用词上，精确匹配优势丧失。

#### 3.6.4 重建与一致性

| 场景 | 动作 | 一致性保证 |
|---|---|---|
| 新增文档 | 解析→切片→嵌入→BM25 全量重建 | 以 `corpus_hash` 作为版本号；检索时校验 hash 与内存索引一致 |
| 修改某文档 | 删除该 `document_id` 在 Chroma 与 `chunks` 的记录，重新派生 | 事务内先删后建；失败则置 `needs_fix` |
| 人工修正表格 | 只重切该 block，重嵌入其子块 | `chunk_hash` 未变者跳过嵌入，省 API 成本 |
| 基线建档 | 不触碰索引（基线不入检索） | 仅更新 `module_credit_summary` |
| 语料全量替换 | 新建 collection 与 pkl，切换指针后旧库保留 7 天 | 双库并存期，`active_collection` 配置项决定读哪个 |

---

## 4 核心模块设计

本章 13 个模块统一按六段体例描述：**职责 / 接口 / 流程 / 算法要点 / 参数 / 异常与降级**。模块名即代码中的类名。

### 4.1 文档管理后台 `DocumentAdmin`

**职责**：接收上传、登记元数据、触发解析、展示解析结果与异常、提供表格人工修正、触发索引重建。

**接口**

```python
upload(file: bytes, meta: DocMeta) -> DocumentRef        # 计算 sha256，查重，落 documents
list_documents(filters: DocFilter) -> list[DocSummary]
parse(doc_id: int, profile: str | None) -> ParseTask      # 异步，返回 task_id
get_blocks(doc_id: int, page: int, size: int) -> BlockPage
update_table_block(block_id: int, rows: list[Row]) -> None # 人工修正
list_issues(doc_id: int, resolved: bool) -> list[Issue]
rebuild_index(doc_codes: list[str]) -> RebuildTask
```

**流程**

1. 上传 → 校验 `file_sha256` 是否已存在；存在则提示"同一文件已入库（doc_code=…）"，允许以新 `doc_code` 强制入库（版本不同但文件相同的情形极少，需人工确认）。
2. 文件名解析出 `grade/doc_type/version_tag`，解析失败则要求表单必填。
3. 触发解析 → `parse_status='parsing'`；成功置 `parsed`，有 `high` 级 issue 则置 `needs_fix`。
4. 人工确认后置 `online`，同时触发索引重建；`is_answerable=0` 的文档跳过建索引。

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `max_file_mb` | 80 | 上传上限 |
| `allowed_ext` | `.pdf,.docx` | 不接受扫描件走此通道（见风险 R3） |
| `auto_parse_on_upload` | true | 上传即解析 |
| `require_manual_confirm` | true | 有 `high` issue 时必须人工确认才能 `online` |

**异常与降级**

| 异常 | 处理 |
|---|---|
| 加密 PDF | 拒绝入库，提示解密后重传 |
| 无文本层（扫描件） | `parse_status='failed'`，`issue_type='no_text_layer'`，提示需 OCR（当前版本不支持） |
| 解析中断 | 任务可重入，按 `parse_version` 递增，旧派生数据先删 |

> 后台不做权限体系，仅校验 `ADMIN_TOKEN` 环境变量；管理端不对外暴露（nginx 对 `/api/admin/*` 限制来源 IP 或要求 Bearer Token）。

---

### 4.2 解析器 `Parser`

**职责**：把 PDF/Word 转成 §3.3 的 JSON 中间表示，产出 `blocks` 与 `parse_issues`。

**接口**

```python
parse_document(doc: Document, profile: ParserProfile | None) -> ParseResult
ParseResult = {blocks: list[BlockIR], issues: list[Issue], stats: ParseStats}
```

**流程**：见 §3.2.1。关键实现约定：

- PDF 走 `pdfplumber.open()` 逐页；对每页先 `extract_tables()`，再从表格 bbox 之外取正文文本块，避免表格内文字污染正文层级。
- DOCX 走 `python-docx`，以 `paragraph.style.name` 判定层级（`Heading 1/2/3`），以 `table.rows` 直接取网格；合并单元格通过 `cell._tc.grid_span` 识别。
- 正文字符偏移 `char_start/char_end` 通过在全文抽取串中 `str.find` 定位，找不到则退化为页码定位（`char_* = NULL`）。

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `table_detect_strategy` | `lines` | pdfplumber 表格线模式；`text` 模式作回退 |
| `min_table_rows` | 2 | 少于 2 行不视为表格，按正文处理 |
| `min_table_cols` | 3 | 同上 |
| `header_max_rows` | 2 | 最多合并 2 行表头 |
| `continuation_bottom_ratio` | 0.92 | 判定"表格延至页底"的阈值 |
| `footnote_font_delta` | 1.5 | 字号小 1.5pt 以上视为脚注 |

**异常与降级**：见 §3.2.4 三级回退。解析器本身不抛业务异常，一切问题转为 `issue` 记录，保证批量解析不因单表失败而中断。

---

### 4.3 切片器 `Chunker`

**职责**：把 `blocks` 切为父子块，生成结构化文本。

**接口**

```python
chunk_document(doc: Document, blocks: list[BlockIR]) -> list[ChunkIR]
```

**算法要点**

- 表格块：`header` + 每行 → 一个 `table_row` 子块；`footnotes` → 一个 `table_note` 子块；表标题 → `table_header` 子块（用于"这张表讲什么"类问题）。
- 小节块：按句切分，累加至 `chunk_max_tokens`；条款编号句不作为切分边界（保持"某条＋其下款"同块）。
- 每个子块文本首行固定注入 `【{block.heading}｜{定位}】`。
- `chunk_hash = sha256(text + doc_code + page + row_no)`，用于幂等重嵌入。

**参数**：见 §3.4.3。

**异常与降级**：单块 token 超限（如超长条款）→ 硬切并标注 `seq_in_block`，允许上下文断裂但不丢内容；表格行字段缺失 → 缺失字段以 `（未标注）` 占位，不省略键。

---

### 4.4 课程实体归一 `CourseNormalizer`

**职责**：把任意表述的课程引用映射到唯一 `(course_code, grade)`。这是检索能否命中的前置条件，也是本项目第二大风险源。实现细节见 **§6.2**，此处只给接口与参数。

**接口**

```python
normalize(text: str, grade: int) -> list[EntityMatch]
EntityMatch = {surface: str, course_code: str|None, course_name: str|None,
               method: str, score: float, ambiguous: bool, candidates: list}
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `fuzzy_threshold` | 0.86 | rapidfuzz `ratio` 阈值 |
| `vector_threshold` | 0.92 | 课程名向量余弦阈值 |
| `max_alias_expand` | 3 | 一个别名最多指向 3 个课程 |
| `allow_cross_grade` | false | 是否允许跨年级匹配（默认否，防版本污染） |

**异常与降级**：未命中返回 `course_code=None, method='none'`，并在查询理解阶段标记 `unknown_entity`；该标记使闸门 1 必然拒答（而非放任语义检索去猜）。

---

### 4.5 查询理解 `QueryUnderstanding`

**职责**：把口语化提问转为结构化检索意图：指代改写 → 意图判别 → 术语归一。

**接口**

```python
understand(question: str, history: list[Message], grade: int) -> QueryIntent

QueryIntent = {
  original: str,
  rewritten: str,          # 指代改写后的独立问句
  rewrite_applied: bool,
  intent: "factual" | "condition" | "credit" | "out_of_scope",
  entities: list[EntityMatch],
  attributes: list[str],   # 学分/学时/学期/先修/课程性质/条件
  grade: int,
  version_override: int | None,
  unknown_entity: bool,
  exclude_reason: str | None
}
```

**流程**

```mermaid
flowchart TD
    A["原始问句"] --> B{"指代检测<br/>代词/省略/短问句"}
    B -->|"命中"| C["LLM 指代改写<br/>（带最近 5 轮）"]
    B -->|"未命中"| D["沿用原句"]
    C --> E["改写结果自检<br/>是否仍含指代？"]
    E -->|"仍含"| C
    E -->|"通过"| F["意图判别"]
    D --> F
    F --> G{"规则命中？"}
    G -->|"是"| H["规则结论"]
    G -->|"否"| I["LLM 判别（单次调用）"]
    H --> J["术语归一"]
    I --> J
    J --> K["输出 QueryIntent"]
```

**算法要点**

*指代检测规则*（满足任一即触发改写）：

1. 含指代词：`它 / 他 / 她 / 这门 / 那门 / 该课 / 这个 / 那个 / 上面 / 刚才 / 前者 / 后者`；
2. 问句长度 < 8 字且无任何课程实体命中；
3. 以连词开头：`还有 / 那 / 呢 / 以及 / 另外`。

> 触发条件从严设计：改写要多花一次模型调用（约 +0.0015 元/问、+0.6 s），若无指代却改写反而可能引入幻觉（把"学分"改写成具体课程）。因此**只在确实需要时调用**。

*意图判别规则表*（规则优先，未命中才调模型）：

| 意图 | 触发词/模式 | 示例 |
|---|---|---|
| `credit` | 还差 / 已修 / 够不够 / 差了 / 差多少 / 修满没有 | "我这个模块还差多少学分" |
| `out_of_scope` | 选课规划 / 该选什么 / 推荐课程 / 保研 / 绩点排名 / 能不能毕业 / 学位 | "帮我排一下大二的课表" |
| `condition` | 条件 / 资格 / 要求 / 能不能 / 可以吗 / 需要什么 ＋ 转专业/辅修/重修/免修/降级 | "转专业需要什么条件" |
| `factual` | 多少学分 / 几学分 / 学时 / 第几学期 / 先修 / 什么性质 / 属于哪个模块 | "数据结构几学分" |

**版本覆盖**：问句中显式出现 `20\d{2}\s*级` 或 `20\d{2}\s*版` 时，`version_override` 取该年份，优先级高于会话年级。

**异常与降级**

| 异常 | 处理 |
|---|---|
| 改写调用超时（> 2.5 s） | 放弃改写，用原句检索，`rewrite_applied=false` 并在响应 meta 标注 |
| 意图判别置信度 < 0.5 | 归为 `factual`（最宽容），靠闸门 1 兜底 |
| 实体未命中 | `unknown_entity=true`，仍继续检索（用于确认"确实没有"），但闸门 1 判拒答 |

---

### 4.6 混合检索 `HybridRetriever`

**职责**：稀疏与稠密双路召回，RRF 融合，返回候选子块及其父块引用。

**接口**

```python
retrieve(query: QueryIntent, top_k: int = 30) -> list[Candidate]

Candidate = {chunk_id, block_id, text, grade, doc_code, page_no, row_no,
             table_no, course_code, module_code,
             dense_rank, sparse_rank, rrf_score, source: "dense"|"sparse"|"both"}
```

**算法要点**

```
dense_hits  = chroma.query(embed(q.rewritten), n=top_k_dense, where={grade: q.grade})
sparse_hits = bm25.top_n(tokenize(q.rewritten), n=top_k_sparse)

for each hit: rrf += 1 / (rrf_k + rank)
fused = top_k(rrf_sorted, fused_top_k)
attach parent block text (不展开，仅引用)
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `top_k_dense` | 20 | 稠密召回数 |
| `top_k_sparse` | 20 | 稀疏召回数 |
| `rrf_k` | 60 | RRF 平滑常数，论文常用 60 |
| `fused_top_k` | 30 | 送入重排的候选数 |
| `version_filter_mode` | `hard` | `hard`=严格按 grade；`soft`=允许相邻年级但降权（仅跨版对比场景） |
| `min_text_len` | 12 | 过短子块（如只有"小计"）不参与召回 |

**版本过滤的实现要点**

- `grade` 过滤必须**在向量检索前**生效（Chroma `where`）；
- 若 `version_override` 存在，用覆盖值；
- `is_answerable=0` 的文档对应的 chunk 在入库时即不写 Chroma/BK25（不是检索时过滤，避免浪费 top-k）。

**异常与降级**

| 异常 | 处理 | 影响 |
|---|---|---|
| 嵌入 API 失败（重试 2 次） | 降级纯 BM25，`degraded='sparse_only'` | 口语化问句召回下降，但仍可答术语类问题 |
| 两路皆失败 | 返回空，触发闸门 1 拒答 `R_RETRIEVE_UNAVAILABLE` | 属系统故障而非知识边界，文案需区分 |
| Chroma 版本不匹配（`corpus_hash` 分歧） | 拒绝服务并提示重建索引 | 防止"索引含已删除内容" |

---

### 4.7 重排 `Reranker`

**职责**：对 RRF 候选按"是否直接支撑答案"重排，收敛到生成可用规模。

**接口**

```python
rerank(query: str, candidates: list[Candidate], top_n: int = 6) -> list[Candidate]
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `top_n` | 6 | 进入生成的子块数 |
| `max_input_candidates` | 30 | 与 `fused_top_k` 对齐 |
| `timeout_s` | 4.0 | 重排 API 超时 |
| `score_norm` | `sigmoid` | 对原始 relevance_score 归一化到 [0,1] |
| `min_score` | 0.0 | 低于此分不进入生成（不用 0.3 硬阈值，交给闸门 1 统一判定） |

**异常与降级**：API 失败或超时 → 直接用 RRF 序取前 6，`degraded='no_rerank'`，并在 `eval_runs.config_json` 记录，保证对照实验可区分。

---

### 4.8 上下文组装与生成 `ContextBuilder` + `Generator`

**职责**：组装 prompt，调用 DeepSeek 流式生成，约束引用格式。

**接口**

```python
build_context(candidates: list[Candidate], budget_tokens: int = 6000) -> Context
generate(context: Context, intent: QueryIntent, stream: bool) -> Iterator[Chunk]
```

**组装规则**

1. 按重排分降序编号 `[1]…[n]`，编号即引用标识，不可重排（重排会破坏已流出的引用）。
2. 每个引用项含：`[编号] 文档｜年级｜页码｜章节路径｜行号` + 子块文本 + **回填的父块文本**（父块只回填一次，多个子块同父时在首个子块处展开）。
3. 父块预算占比 ≤ 40%，超出则只保留子块（避免上下文被表格淹没）。
4. 表格类证据必须保留字段名（切片已保证）。
5. `is_subtotal=1` 的子块若入选，上下文内**强制附加**提示行：`（此行“小计”为本表列出课程学分之和，不是要求学分，不得作为毕业要求引用。）`

**生成约束**（对应附录 B-2 提示词）

- 仅依据给定片段作答，不得引入片段外知识；
- 每个实质性断言后标注 `[编号]`；
- 数字必须逐字取自片段，不得换算、不得取整；
- 片段不足以回答时输出固定拒答句而非推测；
- 输出语言为中文，不含 Markdown 表格（前端自行渲染引用卡片）。

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `model` | `deepseek-chat` | 主模型 |
| `temperature` | 0.1 | 低温度保证数字稳定 |
| `top_p` | 0.9 | — |
| `max_tokens` | 800 | 答案长度上限 |
| `max_context_tokens` | 6000 | 上下文预算 |
| `stream` | true | 生产默认流式 |

**异常与降级**：API 失败重试 2 次（指数退避 1s/3s）→ 仍失败返回 `R_GENERATE_FAILED`，并保留已检索到的引用供"仅看证据"模式呈现。

---

### 4.9 断言级支撑校验 `AssertionVerifier`

**职责**：对生成答案逐条抽取断言，回查证据片段，判定支撑强度。这是拒答指标能否达标的核心，也是本项目第一大难点。完整设计见 **§6.1**。

**接口**

```python
verify(answer: str, citations: list[Citation], intent: QueryIntent) -> VerifyResult

VerifyResult = {
  assertions: list[{text, type, value, verdict, evidence_id}],
  unsupported_numeric: int,
  unsupported_entity: int,
  weak_count: int,
  weak_ratio: float,
  action: "pass" | "degrade" | "refuse",
  patches: list[{span, replacement}]   # degrade 时的局部修正建议
}
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `mode` | `hybrid` | `rule` / `model` / `hybrid`（规则先抽、模型补漏） |
| `weak_ratio_threshold` | 0.30 | 超过则整体降级 |
| `numeric_tolerance` | 0.0 | 学分/学时允许误差，默认**零容差** |
| `clause_keyword_jaccard` | 0.60 | 条件型断言的支撑判定阈值 |
| `max_assertions_check` | 20 | 超长答案截断校验，防成本失控 |

---

### 4.10 双闸门拒答与溯源 `Gatekeeper` + `CitationBuilder`

**职责**：在检索后与生成后两处判定是否作答；为每条实质断言生成可回溯的引用卡片。

**接口**

```python
gate1a(intent, version_ref) -> GateDecision            # 前置短路：范围外 / 版本缺失
gate1b(candidates, rerank_scores) -> GateDecision       # 重排后：召回为空 / 低分 / 实体未覆盖
gate2(verify_result) -> GateDecision                    # 生成侧
build_citations(chunk_ids, answer) -> list[Citation]
```

**闸门 1a（前置短路，不检索）—— 命中即拒答**

| 码 | 条件 | 为什么要在检索前判 |
|---|---|---|
| `R_OUT_OF_SCOPE` | `intent='out_of_scope'` | 范围外问题没有检索价值，检索只会浪费额度并可能"凑出"答案 |
| `R_VERSION_MISSING` | 指定年级无 `final` 版本语料 | 无库可检索，直接告知可用年级更诚实 |

**闸门 1b（重排后判定）—— 命中任一即拒答**

| 码 | 条件 | 文案要点 |
|---|---|---|
| `R_NO_RECALL` | `candidates` 为空 | 未在该年级培养方案中检索到相关内容 |
| `R_LOW_SCORE` | 重排后最高分 < `gate1_min_score`（默认 0.35） | 相关内容关联度过低 |
| `R_ENTITY_UNCOVERED` | 问题中已归一实体集合 ⊄ 召回 `course_code` 集合 | 方案中未收录该课程，无法回答其属性 |
| `R_RETRIEVE_UNAVAILABLE` | 稠密与稀疏两路均失败（非"无结果"） | 检索服务异常。**属系统故障而非知识边界**，响应头带 `X-Degraded: true`，前端样式与知识性拒答区分 |

> `R_LOW_SCORE` 依赖重排分而非 RRF 分：RRF 只反映"两路排名一致"，其数值尺度与相关性无关；只有重排分才表达"这段文本能否直接支撑答案"。若重排降级（`degraded='no_rerank'`），则该判据改用 RRF 归一分的经验阈值 0.25，并在响应 meta 标注降级。

**闸门 2（生成侧）判据**

| 码 | 条件 | 处置 |
|---|---|---|
| `R_UNSUPPORTED_NUMBER` | 任一数字型断言 `unsupported` | **整体拒答**（数字错误代价最高，不做局部修补） |
| `R_UNSUPPORTED_ENTITY` | 任一实体型断言 `unsupported` | 降级：删除该实体相关句并标注 |
| `R_WEAK_EVIDENCE` | `weak_ratio > 0.30` | 降级：答案前加"以下内容依据不充分"警示条 |
| — | 全部 `supported` | 通过 |

> 数字零容差是刻意设计。培养方案中"4 学分"与"3 学分"的决定性差异不亚于对错；模型把 4.0 写成 4 属可接受（数值相等），把 4 写成 3.5 必须阻断。

**引用卡片字段**（前端渲染依据）

```json
{
  "index": 1,
  "doc_code": "SE-2023-PLAN-v1",
  "doc_title": "软件工程专业培养方案（2023级）",
  "grade": 2023,
  "chunk_type": "table_row",
  "page_no": 18,
  "path": "四、课程设置 > （二）专业教育课",
  "table_no": "4-2",
  "row_no": 3,
  "snippet": "课程编号：08090101；课程名称：程序设计基础；学分：4.0…",
  "highlight": {"char_start": 18342, "char_end": 18420},
  "is_subtotal": false
}
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `gate1_min_score` | 0.35 | 重排归一分的下限 |
| `gate1_entity_strict` | true | 实体未覆盖是否强制拒答 |
| `citation_max` | 3 | 引用条数上限 |
| `citation_min` | 1 | 实质性回答至少 1 条；否则转 `R_UNSUPPORTED_ENTITY` |

---

### 4.11 学分归集与差值 `CreditAggregator`

**职责**：把成绩记录按课程编号映射到模块，汇总已修学分，与基线比对得出差值与缺口清单。**只计算，不认定。**

**接口**

```python
import_transcript(records: list[RawRecord], student_hash: str) -> ImportReport
summarize(student_hash: str, grade: int) -> list[ModuleSummary]
gaps(student_hash: str, grade: int) -> GapReport
```

**算法要点**

```
① 归一：每条记录 course_code_raw 精确匹配 → 别名 → 模糊；未命中置 is_resolved=0
② 去重：同一 course_code 多次修读（重修/刷分）取 score 最高的一条计一次学分
③ 映射：course_code → courses.module_code（按 grade 限定）
④ 汇总：SUM(credit) GROUP BY module_code，排除 is_subtotal 相关（不涉及）
⑤ 基线：LEFT JOIN curriculum_baseline ON (major, grade, module_code)
⑥ 差值：required_credit IS NOT NULL → gap = required - earned；否则 gap = NULL
⑦ 缺口清单：该模块下 courses 中未出现在 transcript 的课程（标注"选课池内可选，非全部要求"）
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `dedup_policy` | `max_score` | 重修取值：最高分 / 最新 / 首次 |
| `include_failed` | false | 不及格记录是否计入已修（默认否） |
| `gap_precision` | 1 | 小数位，与方案一致（如 52.5） |
| `allow_partial_baseline` | true | 部分模块基线缺失时，缺失者单独标注而不整体失败 |

**异常与降级**

| 异常 | 处理 |
|---|---|
| 基线全部缺失 | 只输出"已修 X 学分"汇总，`gap` 全为 `NULL`，前端隐藏差值列 |
| 未归集记录 > 10% | 输出结果附"存在 N 门课程未能归集，汇总可能偏低"警示，并列出未归集清单 |
| 学分对账不符 | 以采集脚本的"所修总学分"为期望值，差异 > 0.5 时置 `audit_log.event_type='api_error'` 并阻断输出 |

> 对账是硬门禁：成绩采集脚本已内置"条数对『共 65 条』、学分对『所修总学分 140.5』"的双校验，系统侧再做一次 `SUM(credit)` 与期望值比对，二者不一致则**不出结论**，避免把错误数据算成缺口。

---

### 4.12 版本管理 `VersionResolver`

**职责**：决定"这条问题该用哪一版方案回答"，并在跨版本比较时同时装载多版。

**接口**

```python
resolve(grade: int | None, override: int | None, session_grade: int | None) -> VersionRef
list_comparable(module_code: str, grades: list[int]) -> list[VersionedFact]
```

**解析优先级**：`问句显式年份 > 会话年级 > 请求参数 > 最新 final 版本`

**跨版对比**：`intent='factual'` 且问题含"不同/区别/对比/变化" + 两个年份 → 进入 compare 模式：分别检索两版、分别生成、前端并列展示，且**两版引用不混排**（防止用 2023 的学分印证 2025 的结论）。

**异常与降级**：请求年级无 `final` 文档 → `R_VERSION_MISSING`；跨版对比中仅一版可用 → 只答单版并明确说明另一版未入库。

---

### 4.13 多轮会话 `SessionManager`

**职责**：维护会话状态、提供指代改写所需历史、控制上下文长度。

**接口**

```python
create(grade: int | None, client_label: str | None) -> Session
history(session_key: str, max_turns: int = 5) -> list[Message]
append(session_key: str, role: str, content: str, **meta) -> Message
touch(session_key: str) -> None
```

**参数**

| 参数 | 默认 | 说明 |
|---|---|---|
| `history_turns` | 5 | 指代改写与生成侧历史的轮数 |
| `session_ttl_hours` | 2 | 超期视为新会话（避免年级切换导致串版） |
| `max_history_tokens` | 1200 | 历史进入 prompt 的 token 上限 |

**实现约定**

- 会话无登录，`session_key` 由前端生成 UUID 存 localStorage；年级存 `sessions.grade`，用户切换年级时**新建会话**而非改旧会话（防止历史答案与新版本矛盾）。
- `messages.rewritten_query` 必须落库——评测时可复现"同一原问在不同历史下被改写为何种独立问句"，这是多轮场景可复现性的关键。

---

## 5 接口设计

### 5.1 总览

| # | 方法 | 路径 | 用途 | 流式 |
|---|---|---|---|---|
| 1 | POST | `/api/chat/query` | 问答主接口 | SSE |
| 2 | GET | `/api/chat/sessions/{key}` | 会话详情与历史 | 否 |
| 3 | POST | `/api/chat/sessions` | 新建会话（指定年级） | 否 |
| 4 | POST | `/api/admin/documents` | 上传文档 | 否 |
| 5 | POST | `/api/admin/documents/{id}/parse` | 触发解析 | 否 |
| 6 | GET | `/api/admin/documents/{id}` | 文档详情＋父块分页（`?view=blocks`） | 否 |
| 7 | PUT | `/api/admin/blocks/{id}/table` | 人工修正表格 | 否 |
| 8 | GET | `/api/admin/parse-failures` | 解析异常列表 | 否 |
| 9 | POST | `/api/admin/index/rebuild` | 重建索引 | 否 |
| 10 | POST | `/api/credit/summary` | 归集汇总 | 否 |
| 11 | GET | `/api/credit/gap` | 差值/缺口清单 | 否 |
| 12 | POST | `/api/eval/run` | 发起评测 | 否 |
| 13 | GET | `/api/eval/report/{run_id}` | 评测报告 | 否 |
| 14 | GET | `/api/health` | 健康检查（含依赖状态） | 否 |

### 5.2 通用约定

- **编码**：UTF-8；时间为 ISO 8601 带时区（`2026-12-12T15:22:35+08:00`）。
- **错误结构**：

```json
{"error": {"code": "R_VERSION_MISSING", "message": "2022级培养方案尚未入库",
           "detail": {"grade": 2022}, "trace_id": "..."}}
```

- **状态码**：200 正常；400 参数错；401 未授权（管理端）；404 资源不存在；409 状态冲突（如重复索引重建）；422 语义校验失败；429 外部 API 限流；500 内部错误；503 依赖不可用。
- **拒答不是错误**：拒答以 200 + `status="refused"` 返回，仅系统故障用 5xx。这一约定保证拒答率可统计、不被监控误判为故障。
- **鉴权**：`/api/chat/*` 与 `/api/credit/*` 免鉴权（内网/演示）；`/api/admin/*`、`/api/eval/*` 需 `Authorization: Bearer ${ADMIN_TOKEN}`。
- **幂等**：上传按 `file_sha256` 幂等；解析按 `(doc_id, parse_version)` 幂等；重建索引在 `rebuilding` 期间返回 409。

### 5.3 逐接口定义

#### 5.3.1 `POST /api/chat/query`（SSE）

**请求**

```json
{
  "session_key": "3f9c1a7e-...",
  "question": "数据结构这门课几学分？",
  "grade": 2023,
  "options": {"top_k": 30, "include_evidence_only": false, "debug": false}
}
```

**SSE 事件序列**（顺序固定，前端按 `event` 分发）

```
event: meta
data: {"session_key":"...","intent":"factual","rewritten":"数据结构课程学分是多少",
       "grade":2023,"rewrite_applied":true,"retrieve_mode":"hybrid+rerank",
       "candidate_count":6,"trace_id":"..."}

event: delta
data: {"text":"数据结构（08090203）为"}

event: delta
data: {"text":"专业核心课，4.0 学分[1]。"}

event: verify
data: {"action":"pass","assertions":[{"text":"4.0 学分","type":"numeric",
       "verdict":"supported","evidence_id":1}],"weak_ratio":0.0}

event: citations
data: {"citations":[{...引用卡片，见 §4.10...}]}

event: done
data: {"message_id":8821,"status":"answered","latency_ms":2410,
       "token_in":4820,"token_out":96,"degraded":null}
```

**拒答时的序列**（`status="refused"`）

```
event: meta
data: {"intent":"factual","refusal_code":"R_ENTITY_UNCOVERED","grade":2023,
       "searched_scope":"2023级培养方案（含课程大纲）"}

event: refusal
data: {"message":"培养方案中未收录「量子计算导论」这门课程，无法回答其学分。",
       "suggestion":"请确认课程名称，或咨询开课学院。","searched_scope":"..."}

event: done
data: {"message_id":8822,"status":"refused","latency_ms":820}
```

**字段说明**

| 字段 | 说明 |
|---|---|
| `rewritten` | 仅 `debug=true` 时返回，前端默认不展示 |
| `degraded` | `sparse_only` / `no_rerank` / `no_rewrite`，用于演示时说明降级 |
| `searched_scope` | 拒答必带，写明实际检索的版本与文档范围，让用户判断"是没查到还是没收录" |

#### 5.3.2 `POST /api/chat/sessions`

```json
// 请求
{"grade": 2023, "client_label": "demo-laptop"}
// 响应
{"session_key": "3f9c1a7e-...", "grade": 2023,
 "available_grades": [2023, 2024, 2025], "created_at": "..."}
```

`available_grades` 来自 `documents` 中 `is_answerable=1 AND revision_status='final'` 的去重年级，前端据此渲染年级下拉（**不硬编码年级**，避免方案未入库时用户选到空版本）。

#### 5.3.3 `GET /api/chat/sessions/{key}`

```json
{"session_key":"...","grade":2023,"turn_count":3,
 "messages":[{"id":8820,"role":"user","content":"...","created_at":"..."},
             {"id":8821,"role":"assistant","content":"...","intent":"factual",
              "status":"answered","citations":[...],"verify":{...},"latency_ms":2410}]}
```

#### 5.3.4 `POST /api/admin/documents`

`multipart/form-data`：`file`、`grade`、`doc_type`、`version_tag`、`revision_status`、`effective_year`、`source_url`。

```json
{"doc_id":12,"doc_code":"SE-2023-PLAN-v1","parse_status":"uploaded",
 "duplicate_of":null,"message":"已登记，可触发解析"}
```

`duplicate_of` 非空时表示同一 `file_sha256` 已存在，返回 200 但 `parse_status` 不变。

#### 5.3.5 `POST /api/admin/documents/{id}/parse`

```json
{"task_id":"parse-12-1","doc_id":12,"parse_version":1,"status":"parsing"}
```

完成后通过 `GET /api/admin/documents/{id}` 查 `parse_status` 与 `stats`：

```json
{"doc_id":12,"parse_status":"needs_fix",
 "stats":{"blocks":214,"chunks":1876,"issues":{"high":2,"medium":5,"low":11},
          "table_rows":742,"tables":18,"avg_chunk_tokens":186}}
```

#### 5.3.6 `GET /api/admin/documents/{id}?view=blocks&page=1&size=20&type=table`

```json
{"total":214,"page":1,"size":20,
 "items":[{"block_id":41,"block_type":"table","heading":"表 4-2 专业教育课程设置表",
           "path":"四、课程设置 > （二）专业教育课","page_start":18,"page_end":19,
           "rows":42,"issues":1,"text_preview":"课程编号 课程名称 课程性质 学分…"}]}
```

#### 5.3.7 `PUT /api/admin/blocks/{id}/table`

```json
// 请求：整表覆盖式提交
{"header":[{"col":0,"name":"课程编号"},{"col":1,"name":"课程名称"}],
 "rows":[{"row_no":1,"cells":{"课程编号":"08090101","课程名称":"程序设计基础"}}],
 "footnotes":["注：本表为选课池…"]}
// 响应
{"block_id":41,"rechunked":42,"reembedded":42,"parse_version":2}
```

写入后自动重切该 block 并重嵌入（`chunk_hash` 命中者跳过），返回实际重嵌入数以便观察 API 成本。

#### 5.3.8 `GET /api/admin/parse-failures?resolved=false`

```json
{"total":7,"items":[{"issue_id":33,"doc_code":"SE-2024-PLAN-v1","page_no":21,
  "table_no":"5-1","issue_type":"merged_ambiguous","severity":"high",
  "raw_snippet":"…专业选修课 |  | 2.0…","detail":"课程性质列纵向合并跨 7 行"}]}
```

#### 5.3.9 `POST /api/admin/index/rebuild`

```json
{"doc_codes":["SE-2023-PLAN-v1"],"force":false}
// 响应
{"task_id":"rebuild-3","status":"running","corpus_hash":"a91f…"}
```

`force=false` 时若 `corpus_hash` 未变则直接返回 `{"status":"skipped"}`。

#### 5.3.10 `POST /api/credit/summary`

```json
// 请求
{"student_hash":"s_7c1f…","grade":2023}
// 响应
{"student_hash":"s_7c1f…","grade":2023,
 "total_earned":140.5,
 "modules":[{"module_code":"M02","module_name":"专业教育课","earned_credit":86.0,
             "required_credit":83.0,"gap":-3.0,"baseline_status":"confirmed",
             "unresolved_count":0}],
 "baseline_missing":["M05"],
 "warnings":["M05 基线未建档，不输出差值"],
 "disclaimer":"本结果由系统按课程编号归集计算，不构成毕业资格认定，最终以教务审核为准。"}
```

> `gap` 为负表示已修超出要求。**不设"是否达标"布尔字段**——一旦提供该字段，前端必然渲染成"已达成"，即越界为认定。

#### 5.3.11 `GET /api/credit/gap?student_hash=…&grade=2023&module_code=M02`

```json
{"module_code":"M02","module_name":"专业教育课",
 "earned_credit":86.0,"required_credit":83.0,"gap":-3.0,
 "missing_courses":[{"course_code":"08090312","course_name":"编译原理","credit":3.0,
                     "note":"选课池内课程，非全部为必修要求"}],
 "note":"缺口清单仅列出方案中未见于成绩记录的课程，不表示必须修读",
 "disclaimer":"..."}
```

#### 5.3.12 `POST /api/eval/run`

```json
{"run_code":"exp-2026-12-A",
 "config":{"retrieval":"hybrid_rerank","chunking":"row_structured",
           "top_k_dense":20,"top_k_sparse":20,"rrf_k":60,"rerank_top_n":6,
           "gate1_min_score":0.35,"model":"deepseek-chat","judge_model":"deepseek-chat"},
 "case_filter":{"question_type":["direct","multihop","credit","out_of_scope"],"limit":120}}
// 响应
{"run_id":7,"status":"running","case_count":120,"corpus_hash":"a91f…"}
```

#### 5.3.13 `GET /api/eval/report/{run_id}`

```json
{"run_id":7,"run_code":"exp-2026-12-A","corpus_hash":"a91f…",
 "overall":{"faithfulness":0.84,"answer_relevancy":0.81,
            "context_precision":0.78,"context_recall":0.72,
            "refusal_accuracy":0.85,"citation_hit_rate":0.96,
            "latency_p50_ms":2380,"latency_p95_ms":4100},
 "by_type":{"direct":{...},"multihop":{...},"credit":{...},"out_of_scope":{...}},
 "failures":[{"case_uid":"M-014","stage":"retrieval","reason":"gold chunk 未进 top-30"}]}
```

`failures[].stage` 取 `retrieval` / `rerank` / `generation` / `verification`，这是"失败归因"要求的落地字段。

#### 5.3.14 `GET /api/health`

```json
{"status":"ok","db":"ok","chroma":"ok","bm25":"ok",
 "deepseek":{"reachable":true,"latency_ms":310},
 "embedding":{"reachable":true,"latency_ms":180},
 "rerank":{"reachable":true,"latency_ms":240},
 "corpus_hash":"a91f…","documents_online":4,"chunks":7012}
```

外部依赖逐项探测并给延迟——答辩现场若外部 API 不可达，此接口是唯一能快速定位的入口。

### 5.4 外部依赖封装

三条外部链路统一经 `providers/` 抽象，接口一致，实现可换：

```python
class LLMProvider:
    def chat(messages, *, model, temperature, max_tokens, stream) -> Iterator[str]
class EmbedProvider:
    def embed(texts: list[str], *, batch=16) -> list[list[float]]
class RerankProvider:
    def rerank(query: str, docs: list[str], *, top_n) -> list[tuple[int, float]]
```

| 项 | DeepSeek | 嵌入 | 重排 |
|---|---|---|---|
| 端点 | `/chat/completions`（OpenAI 兼容） | `/embeddings` | `/rerank` |
| 超时 | 连接 5 s / 读 60 s（流式） | 15 s | 4 s |
| 重试 | 2 次，退避 1 s / 3 s，仅对 429/5xx | 2 次 | 1 次 |
| 限流应对 | 令牌桶 8 QPS，超出排队 ≤ 3 s | 并发 ≤ 4 | 并发 ≤ 4 |
| 降级 | 返回 `R_GENERATE_FAILED` | 纯 BM25 | 用 RRF 序 |
| 成本护栏 | 单日 token 上限 300 万，超出拒绝服务并告警 | 单日 200 万 | 单日 20 万 |

**Key 管理**：`.env` 注入，容器内只读；日志中一律脱敏为 `sk-****1234`；不写入 `eval_runs.config_json`。

### 5.5 前端设计

**路由**

| 路由 | 页面 | 说明 |
|---|---|---|
| `/` | 对话页 | 主入口，默认重定向 |
| `/admin/documents` | 文档列表与上传 | 需 Token |
| `/admin/documents/:id` | 解析预览与表格修正 | 需 Token |
| `/admin/index` | 索引状态与重建 | 需 Token |
| `/admin/eval` | 评测发起与报告查看 | 需 Token |

**对话页组件树**

```
ChatView
├── GradeSelector          年级下拉（数据来自 available_grades）
├── MessageList
│   ├── UserBubble
│   └── AssistantBubble
│       ├── AnswerText         流式文本，[n] 渲染为可点击上标
│       ├── StatusBanner       降级/拒答/部分未确证 的横幅
│       ├── CitationCardList
│       │   └── CitationCard   标题/页/路径/行号/片段；点击展开原文定位
│       └── VerifyBadge        断言校验摘要（仅 debug 或"证据"面板显示）
└── Composer               输入框 + 发送；显示"检索中/生成中"阶段提示
```

**引用卡片交互**：点击 `[1]` 上标 → 右侧抽屉显示该片段全文与上下文（父块），并高亮 `highlight.char_start/end` 对应文本。抽屉不跳转新页，避免答辩演示时丢失对话上下文。

**阶段提示**：SSE 的 `meta` 到达即显示"已检索到 6 条证据"，`delta` 首字到达即切为"生成中"。这条设计是为了让答辩现场能直观展示"检索先于生成"，而不是黑盒等待。

---

## 6 关键技术实现

### 6.1 断言级支撑校验（难点一）

#### 6.1.1 要解决的问题

开题已指出：拒答若只依赖检索相似度阈值，会出现"检索到了相关片段但并不足以回答问题"却被强行作答。培养方案场景的具体表现是——

> 问："专业教育课要求多少学分？"
> 检索命中该模块表格的**小计行**（252.0）与课程清单。语义高度相关，阈值必然放行。
> 模型回答："专业教育课要求 252 学分。" —— 数字来自原文，字面可核，但语义全错。

这类错误无法靠"相似度够不够高"判断，必须逐条核验"这个数字是从哪个字段来的、那个字段允不允许这样用"。这就是断言级校验的存在理由，也是它比阈值兜底更强的地方：**它检查的是语义角色，不只是字面存在**。

#### 6.1.2 断言分类与抽取

| 类型 | 抽取对象 | 判定依据 | 失败代价 |
|---|---|---|---|
| `numeric` | 学分、学时、学期序号、课程门数 | 片段中的同名字段值 | 极高（选课/毕业判断错误） |
| `entity` | 课程名、课程号、模块名、课程性质 | 归一后的实体是否在引用片段中出现 | 高（张冠李戴） |
| `clause` | 条件、要求、例外、适用前提 | 关键词覆盖度 | 中（遗漏条件） |

**抽取分两路，规则优先**：

```python
NUM_PATTERNS = [
    (r"(\d+(?:\.\d+)?)\s*学分", "credit"),
    (r"(\d+)\s*学时", "hours"),
    (r"第\s*([一二三四五六七八九十\d]+)\s*学期", "semester"),
    (r"(\d+)\s*门课程", "course_count"),
]
HEDGE_WORDS = ["约", "大约", "约为", "大概", "左右", "上下", "近"]

def extract_numeric(answer):          # 规则路：高精度、零成本
    out = []
    for m in re.finditer(NUM_PATTERNS):
        value = to_number(m.group(1))
        hedged = any(h in answer[max(0, m.start()-3): m.start()] for h in HEDGE_WORDS)
        out.append(Assertion(type="numeric", field=m.type, value=value,
                             span=m.span(), hedged=hedged))
    return out
```

实体抽取不走正则，走**词典反向扫描**：用 `courses` 表全部标准名与 `course_aliases` 全部别名构建 Aho-Corasick 自动机，一次扫描答案文本，命中即产出 `entity` 断言，同时给出归一后的 `course_code`。这比让模型抽实体更稳，也能天然复用 §6.2 的归一结果。

条件型断言只能靠模型（规则无法识别"须同时满足……方可"这类结构）。模型路单次调用，要求返回严格 JSON，且**只处理规则路未覆盖的句子区间**：

```python
VERIFY_PROMPT = """从下列答案中抽取"条件型断言"，仅输出 JSON。
条件型断言指：包含适用前提、例外、并列要求的陈述。
答案：{answer}
未被规则覆盖的句子：{residual_sentences}
输出格式：[{"text": "...", "keywords": ["...", "..."]}]"""
```

**hybrid 模式的成本账**：规则路覆盖约 70% 的断言且零成本；模型路只处理剩余 30%。若全用模型，每问多约 1200 token 输入（约 +¥0.0024、+0.5 s）；全用规则则漏掉条件型断言。hybrid 是唯一合理选择。

#### 6.1.3 回查判定

三类断言的回查逻辑不同，必须分开写，不能合并成"文本里有没有这个词"。

**数字型回查**

```
for a in numeric_assertions:
    hits = []
    for c in cited_chunks:
        if c.chunk_type == "table_row":
            v = c.structured_json.get(field_map[a.field])     # 学分→"学分"列
        else:
            v = first_num_before_unit(c.text, a.field)        # 条款文本内就近取值
        if v is not None and abs(v - a.value) <= tol:          # tol=0
            hits.append((c, v, c.is_subtotal))

    if not hits:                        verdict = "unsupported"
    elif all(h.is_subtotal for _,_,h in hits):
        verdict = "unsupported"; reason = "subtotal_misuse"   # ← 关键分支
    elif a.hedged:                      verdict = "weak"      # "约 4 学分"不可作实
    else:                               verdict = "supported"
```

`subtotal_misuse` 是整个校验器最关键的判断：数字确实在原文里，但它来自"小计"行，而小计行的语义是"本表列出课程之和"，不是"要求学分"。忽略这一分支，校验器就会给最危险的错误放行。

**实体型回查**

```
entity_set = {a.course_code for a in entity_assertions if a.course_code}
cited_codes = {c.course_code for c in cited_chunks if c.course_code}
missing = entity_set - cited_codes
if missing:
    if 该课程在同 grade 的 courses 表中存在:   verdict = "weak"        # 可能来自无编号的行
    else:                                       verdict = "unsupported" # 方案里根本没这门课
```

区分 `weak` 与 `unsupported` 的依据是**方案里到底有没有这门课**，而不是引用里有没有出现。没编号的表格行很常见（选修课列表），一律判 `unsupported` 会误杀。

**条件型回查**

```
kw = jieba.analyse.extract_tags(a.text, topK=8)     # 去掉停用与泛化词
score = jaccard(kw, tokens(best_matching_chunk))
verdict = "supported" if score >= 0.60 else ("weak" if score >= 0.40 else "unsupported")
```

`best_matching_chunk` 取与断言共享关键词最多的引用片段，而非固定第一条——条件句常分散在两个片段（主条款与例外条款）。

#### 6.1.4 判定状态机

```mermaid
stateDiagram-v2
    [*] --> EXTRACT
    EXTRACT --> NUM_CHECK: 断言列表生成
    NUM_CHECK --> REFUSE: 存在 unsupported 数字
    NUM_CHECK --> ENT_CHECK: 数字全部可核
    ENT_CHECK --> DEGRADE: 存在 unsupported 实体
    ENT_CHECK --> CLAUSE_CHECK: 实体可核或 weak
    CLAUSE_CHECK --> DEGRADE: weak_ratio > 0.30
    CLAUSE_CHECK --> PASS: weak_ratio <= 0.30
    DEGRADE --> [*]: 局部修正＋警示条
    PASS --> [*]: 正常输出
    REFUSE --> [*]: 整体拒答
```

注意 `NUM_CHECK` 的出口只有两条：**要么全部可核，要么整体拒答**，没有"降级"这一档。这是刻意的非对称设计——数字错了不能靠加个警示条补救，因为用户读到数字就不会再读警示。

#### 6.1.5 主流程伪代码

```python
def verify(answer, citations, intent, cfg) -> VerifyResult:
    asr = extract_rules(answer)                       # numeric + entity（词典扫描）
    residual = uncovered_spans(answer, asr)
    if residual and cfg.mode in ("model", "hybrid"):
        asr += extract_by_model(residual)             # clause（+ 补漏 numeric）

    for a in asr[: cfg.max_assertions_check]:
        a.verdict = back_check(a, citations)          # 见 6.1.3

    uns_num = count(a for a in asr if a.type=="numeric"  and a.verdict=="unsupported")
    uns_ent = count(a for a in asr if a.type=="entity"   and a.verdict=="unsupported")
    weak    = count(a for a in asr if a.verdict=="weak")
    ratio   = weak / max(1, len(asr))

    if uns_num > 0:
        return VerifyResult(action="refuse", code="R_UNSUPPORTED_NUMBER", ...)
    if uns_ent > 0:
        return VerifyResult(action="degrade", patches=drop_entity_sentences(asr), ...)
    if ratio > cfg.weak_ratio_threshold:
        return VerifyResult(action="degrade", banner="以下内容依据不充分", ...)
    return VerifyResult(action="pass", ...)
```

#### 6.1.6 调优顺序

上线前按此顺序调，每一步只动一个参数，否则无法归因：

| 步 | 动作 | 观察指标 | 判定 |
|---|---|---|---|
| 1 | 关掉模型路（`mode=rule`） | 误拒率 | 若 > 15%，说明规则抽取漏得太多，先补正则 |
| 2 | 开 hybrid，`weak_ratio_threshold` 从 0.5 逐步降到 0.3 | 拒答率 / 忠实度 | 找忠实度不再上升的拐点 |
| 3 | 检查 `subtotal_misuse` 触发次数 | 应为个位数 | 若为 0，说明测试集没覆盖小计行陷阱，补题 |
| 4 | `clause_keyword_jaccard` 0.5→0.7 | 条件类题目准确率 | 取 F1 最高的点 |

#### 6.1.7 已知失效模式（写进测试集）

| 模式 | 表现 | 处置 |
|---|---|---|
| 小计行误用 | 把 252.0 当要求学分 | `subtotal_misuse` → 拒答 |
| 模糊限定 | "约 4 学分""大约第 3 学期" | `hedged` → weak → 降级 |
| 跨段拼数 | 把 A 模块学分与 B 模块要求拼成一句 | 数字在引用中存在但字段不匹配 → `unsupported` |
| 单位混淆 | 48 学时写成 48 学分 | `field` 不匹配 → `unsupported` |
| 换算越界 | "6 学分相当于 96 学时"（原文无此换算） | 数字不在任何片段 → `unsupported` |
| 实体泛化 | 把"专业核心课"答成"专业必修课" | 性质字段不等 → weak |

> 这六种模式各出 2 题写入测试集（共 12 题，计入 120 题配额），是"拒答准确率"指标的主要考核对象。

---

### 6.2 课程实体归一（难点二）

#### 6.2.1 词典构建

| 来源 | 产出 | 数量级 | 质量 |
|---|---|---|---|
| 培养方案课程表 | `course_code` + 标准名 | 150—250/年级 | 权威，作为主键 |
| 配套课程大纲 | 英文名、括号内别名 | 80—120 | 较权威 |
| 教务成绩记录（16 字段） | `course_name_raw` 的真实写法 | 65/人 | **最有价值**——这是系统实际会遇到的表述 |
| 人工补充 | 俗称、口误写法 | 20—40 | 需标注来源 |

别名生成规则（自动部分，人工复核）：

```
"数据结构与算法（含实验）" → 去括号 → "数据结构与算法"
"数据结构与算法"          → 大纲标注简称 → "数据结构"
"面向对象程序设计(Java)"   → 去括号＋保留语言标识 → "面向对象程序设计"
"软件工程导论"            → 旧称映射（章程变更） → "软件工程概论"
```

**课程号是唯一稳定标识**。名称会随修订改变（"软件工程导论"→"软件工程概论"），课程号不会。因此归一的第一优先级永远是课程号，名称只在无号时才用。这一判断直接来自实测：成绩记录 16 字段中含课程编号，使 65 条记录的归集可以做到零歧义。

#### 6.2.2 五级匹配

```mermaid
flowchart TD
    A["待归一表述"] --> B["规范化<br/>全半角/去空格/去括号/繁简"]
    B --> C{"L1 课程号精确？"}
    C -->|命中| Z["返回 code, method=code"]
    C -->|未命中| D{"L2 标准名精确？"}
    D -->|命中| Z2["返回, method=std_name"]
    D -->|未命中| E{"L3 别名词典精确？"}
    E -->|命中| Z3["返回, method=alias"]
    E -->|未命中| F{"L4 模糊 ratio ≥ 0.86<br/>且学分一致？"}
    F -->|命中| Y["返回, method=fuzzy"]
    F -->|未命中| G{"L5 向量 cos ≥ 0.92？"}
    G -->|命中| Y2["返回, method=vector, ambiguous 视候选数"]
    G -->|未命中| N["未命中<br/>method=none"]
```

**L4 的"学分一致"约束是防误配的关键**。中文课程名高度相似（"数据结构"与"数据结构与算法"、"计算机网络"与"计算机网络技术"），单靠字符串相似度会把不同课程配到一起。加上"学分必须相等"这一硬约束，误配率显著下降——若两门课名字像但学分不同，几乎必然不是同一门。

**L5 向量匹配只用于"长尾"**：口语表述与标准名语义相近但字面差异大（"那门讲算法的课"）。此级必须限制候选范围（仅同 grade 同模块前 5 门），否则在数百门课中做全量向量匹配会引入噪声。

#### 6.2.3 冲突处理

| 冲突 | 例 | 处置 |
|---|---|---|
| 同名不同号 | 两学院各开一门"人工智能导论" | 按 grade + module 收敛；仍多解则 `ambiguous=true`，前端反问"你指的是哪一门" |
| 同号不同名 | 课程更名但号未变 | 以号为准，旧名自动登记为 `alias_type='old_name'`，`confidence=0.8` 待人工确认 |
| 跨年级同名不同分 | 2023 级 4 学分，2025 级 3.5 学分 | **不允许跨年级匹配**（`allow_cross_grade=false`），各自归各自 |
| 别名指向多课 | "导论"可指多门 | 不建该别名；别名唯一性由 `UNIQUE(alias, course_id)` 保证，但应用层要求 alias 全局唯一，冲突则丢弃并记录 |

#### 6.2.4 实现伪代码

```python
def normalize(text, grade, cfg) -> list[EntityMatch]:
    spans = ac_scanner.find(text)                    # Aho-Corasick，一次扫描出所有疑似实体片段
    results = []
    for span in spans:
        s = canonicalize(span.text)
        c = lookup_code(s, grade) or lookup_std_name(s, grade) or lookup_alias(s, grade)
        if c:
            results.append(mk(c, method=..., score=1.0)); continue

        cands = fuzzy_candidates(s, grade, limit=5)
        cands = [x for x in cands if abs(x.credit - ctx_credit) < 0.01]   # 学分约束
        if cands and cands[0].ratio >= cfg.fuzzy_threshold:
            results.append(mk(cands[0], method="fuzzy", score=cands[0].ratio,
                              ambiguous=len(cands) > 1)); continue

        cands = vector_candidates(s, grade, limit=5)     # 仅同模块
        if cands and cands[0].cos >= cfg.vector_threshold:
            results.append(mk(cands[0], method="vector", score=cands[0].cos,
                              ambiguous=len(cands) > 1)); continue

        results.append(EntityMatch(surface=s, course_code=None, method="none"))
    return merge_overlaps(results)                       # 长实体优先，避免"数据结构"与"数据结构与算法"双命中
```

`merge_overlaps` 不可省：Aho-Corasick 会把"数据结构与算法"同时命中"数据结构"，若不按长度优先去重，会产出两个互相矛盾的实体。

#### 6.2.5 参数与验收

| 参数 | 默认 | 调整依据 |
|---|---|---|
| `fuzzy_threshold` | 0.86 | 低于 0.80 误配明显上升；高于 0.92 漏配 |
| `vector_threshold` | 0.92 | 同上 |
| `require_credit_agree` | true | 关闭后误配率约翻倍（见 §8.3 实验 E3） |
| `max_candidates` | 5 | 反问场景展示上限 |

**验收口径**：从成绩记录 65 条中随机抽 40 条表述，人工标注正确 `course_code`，要求 L1—L5 合计命中率 ≥ 95%、误配率 ≤ 2%。该测试纳入 §8.1 的单元测试，每次改词典后回归。

---

### 6.3 表格解析与字段对齐

解析规则已在 §3.2.3 详述，此处只补**可测的量化口径**，因为"表格字段抽取抽样准确率 ≥ 90%"必须有明确分母。

| 指标 | 定义 | 抽样方法 | 目标 |
|---|---|---|---|
| 字段完整率 | 抽样行中，非空且非占位的标准字段数 / 应有字段数 | 每份方案随机 30 行 | ≥ 0.95 |
| 单元格准确率 | 抽检单元格值与原文一致的比例 | 每份方案 100 个单元格 | ≥ 0.90 |
| 行边界正确率 | 抽检行未发生跨行错并的比例 | 每份方案 30 行 | ≥ 0.95 |
| 续表拼接正确率 | 应拼接的表格实际拼接比例 | 全量核对 | ≥ 0.90 |
| 小计行识别率 | `is_subtotal` 标注正确比例 | 全量核对（数量少） | 100% |

> 小计行要求 100%，因为它直接关联合规性：任何一个漏标的小计行都可能被当成要求学分。这是全表中唯一允许"零容错"的指标。

---

### 6.4 学分归集与基线校验

#### 6.4.1 双对账

数据正确性由两道对账保证，任一失败即阻断输出：

```
对账①（采集侧，已实现）：抓取条数 == 页面"共 65 条"；SUM(credit) == 页面"所修总学分 140.5"
对账②（系统侧）：SUM(student_transcript.credit 去重后) == 采集侧总学分
                且 |系统汇总 - 各模块汇总之和| < 0.01
```

对账②的意义在于：归集映射若把某课程漏掉或重复计入，模块汇总之和会与总学分不符。这是唯一能自动发现的映射错误。

#### 6.4.2 基线缺失的降级

```mermaid
flowchart TD
    A["请求模块汇总"] --> B{"curriculum_baseline<br/>该 module 是否 confirmed？"}
    B -->|"是"| C["输出 earned/required/gap"]
    B -->|"draft 存在"| D["输出 earned/required<br/>gap 标注「待确认」"]
    B -->|"不存在"| E["仅输出 earned<br/>required=NULL, gap=NULL"]
    E --> F["前端隐藏差值列<br/>提示「该模块要求学分未建档」"]
```

三档而非两档，是因为"draft 基线"（已录入但未复核）与"完全不存在的基线"风险不同：前者可以给出参考值但需标注，后者绝不能凭空给数。

#### 6.4.3 为什么不让模型参与计算

模型在算术上不可靠，且会出现"看起来合理"的凑数。本设计要求：SQL 算出结构化结果 → 前端直接渲染数字 → 若需要自然语言说明，模型只能**引用已算好的数字**，且这些数字以独立段落注入 prompt 并要求逐字复用（附录 B-4）。校验阶段这些数字会作为 `numeric` 断言被回查，而回查的"证据"是系统自身计算结果，等价于自证——因此对核算类回答，校验改为**比对 SQL 结果与答案中的数字是否一致**，不一致即拒答。

---

## 7 非功能性设计

### 7.1 延迟预算

开题要求分别记录"首字返回时间"与"完整回答时间"，因此预算按阶段拆：

| 阶段 | P50 | P95 | 是否阻塞首字 | 备注 |
|---|---|---|---|---|
| 会话加载 + 参数校验 | 20 ms | 60 ms | 是 | SQLite 本地读 |
| 闸门 1a（前置短路） | 2 ms | 5 ms | 是 | 纯内存判断，命中即终止 |
| 指代改写（仅约 30% 触发） | 600 ms | 1500 ms | 是 | 摊销至 180 ms |
| 查询嵌入 | 180 ms | 500 ms | 是 | 外部 API，可缓存 |
| BM25 检索 | 15 ms | 40 ms | 是 | 内存内 |
| 向量检索 | 40 ms | 120 ms | 是 | 万级 chunk |
| RRF 融合 | 5 ms | 15 ms | 是 | 纯计算 |
| 重排 | 240 ms | 800 ms | 是 | 外部 API |
| 闸门 1b（重排后判定） | 3 ms | 8 ms | 是 | 分数与实体覆盖判断 |
| 生成首字 | 800 ms | 2000 ms | 是 | 流式首 token |
| **首字总计** | **≈ 1.3 s** | **≈ 4.5 s** | — | 目标 ≤ 1.6 s / ≤ 5 s |
| 生成完整 | 2200 ms | 4500 ms | 否 | 与首字重叠计时 |
| 断言校验 | 900 ms | 2000 ms | 否 | 生成后执行，不阻塞文字流出 |
| **完整总计** | **≈ 3.2 s** | **≈ 6.5 s** | — | 目标 ≤ 3.5 s / ≤ 7 s |

延迟预算的**风险点是重排**：它串在首字路径上。若 P95 超过 1 s，则改为"先流式生成前 2 条证据的答案，重排完成后补其余"——但这会让引用编号不稳定，因此默认不做，仅作为应急方案记录。

### 7.2 成本估算

单价为公开价目的参考值，**以实际账单为准**：

| 项 | 参考单价 | 单位成本 | 单次问答用量 |
|---|---|---|---|
| 生成（输入） | ¥2 / 百万 token | ¥0.000002/token | 4.8k token ≈ ¥0.0096 |
| 生成（输出） | ¥8 / 百万 token | ¥0.000008/token | 0.4k token ≈ ¥0.0032 |
| 指代改写（30% 触发） | 同上 | — | 1.2k in / 0.1k out ≈ ¥0.0030（摊销） |
| 断言校验 | 同上 | — | 1.4k in / 0.3k out ≈ ¥0.0052 |
| 嵌入 | ¥0.5 / 百万 token | — | 30 token ≈ 忽略 |
| 重排 | 按文档数计 | — | 30 文档 ≈ 忽略 |
| **单问合计** | | | **≈ ¥0.021** |

| 场景 | 用量 | 成本 |
|---|---|---|
| 建库（7000 chunk × 200 token） | 1.4M token | ≈ ¥0.7（一次性） |
| 开发期自测 | 3000 问 | ≈ ¥63 |
| 评测（6 配置 × 120 题 × 约 1.3 倍 judge 开销 ≈ 940 次） | — | ≈ ¥20 |
| 答辩演示 | 200 问 | ≈ ¥4 |
| **全周期合计** | | **≈ ¥100—150** |

结论：成本不构成约束，真正的约束是**延迟与配额**（免费额度 QPS 限制）。因此 `providers` 层必须做令牌桶与并发上限，否则评测批量跑会撞限流。

### 7.3 可靠性

| 机制 | 实现 |
|---|---|
| 重试 | 仅对 429/5xx/超时，指数退避，最多 2 次；4xx 不重试（参数错重试无意义） |
| 熔断 | 单 provider 连续 5 次失败 → 熔断 60 s，期间直接走降级路径，避免拖垮整体延迟 |
| 缓存 | 相同 `(rewritten_query, grade, config)` 的答案缓存 10 min；嵌入结果按文本哈希永久缓存 |
| 降级链 | 重排失败→RRF 序；嵌入失败→纯 BM25；改写失败→原句；生成失败→仅呈现证据 |
| 数据恢复 | SQLite WAL + 每日 `VACUUM INTO` 快照，保留 7 份；Chroma 目录随快照一起打包 |
| 幂等 | 全部写操作按业务键幂等（见 §5.2） |

### 7.4 安全与合规

| 项 | 措施 |
|---|---|
| 学号 | 仅存 `student_hash = sha256(salt + 学号)`，salt 在环境变量中，不入库不入日志 |
| 成绩 | 不写应用日志；`audit_log.payload_json` 对成绩字段脱敏为 `{"credit": 4.0}`，不含分数与课程名明细 |
| API Key | `.env` 注入，容器只读挂载；日志脱敏为 `sk-****1234` |
| 管理端 | Bearer Token；nginx 层限制来源；生产环境建议仅内网 |
| 上传 | 扩展名与 MIME 双白名单；文件名重写为 `doc_code + 序号`，杜绝路径穿越 |
| 语料 | 培养方案属公开教学文件；上传第三方嵌入/重排前确认无个人隐私内容 |
| 输出合规 | 核算类回答强制附"不构成认定"声明；拒答文案不得暗示"系统认为你已达标" |

### 7.5 可观测性

**日志字段**（JSON line，每条一行）：

```json
{"ts":"...","trace_id":"...","stage":"retrieve","session_key":"...","intent":"factual",
 "grade":2023,"dense_hits":20,"sparse_hits":20,"fused":30,"reranked":6,
 "gate1":"pass","gate2":"pass","latency_ms":2410,"degraded":null,"tokens":{"in":4820,"out":96}}
```

**审计事件**（落 `audit_log`，供评测与追责）：

| 事件 | 触发点 | 关键载荷 |
|---|---|---|
| `gate1_block` | 闸门 1 拦截 | 拒答码、最高分、实体覆盖情况 |
| `refusal` | 最终拒答 | 拒答码、用户问题、检索范围 |
| `assertion_check` | 校验完成 | 各断言 verdict、`subtotal_misuse` 标记 |
| `citation` | 引用生成 | chunk_id 列表、命中率 |
| `parse_fail` | 解析异常 | issue_type、页码、表号 |
| `api_error` | 外部依赖失败 | provider、状态码、重试次数 |
| `degrade` | 任一降级路径生效 | 降级类型（`sparse_only`/`no_rerank`/`weak_evidence`）、受影响环节 |
| `manual_fix` | 人工修正表格 | block_id、修改行数 |

拒答率、溯源命中率、校验通过率三个指标全部可从 `audit_log` 直接聚合，**无需额外埋点**——这是把审计表设计成宽表而非分散日志的理由。

---

## 8 测试与验收

### 8.1 测试策略

四层，各层目标不同，不互相替代：

| 层 | 覆盖对象 | 工具 | 用例量 | 通过标准 |
|---|---|---|---|---|
| 单元 | 解析规则、切片、RRF、断言回查、归一五级 | pytest | 约 120 | 行覆盖 ≥ 70%；归一/回查核心函数 ≥ 90% |
| 接口 | 14 个端点契约 | pytest + httpx | 约 40 | 全部状态码与错误结构符合 §5.2 |
| 端到端 | 提问→答案→引用全链 | 脚本 + 测试集 | 120 | 见 §8.5 |
| 回归 | 改动后冒烟 | 40 题子集 | 40 | P0 缺陷 = 0；忠实度降幅 < 0.03 |

**必须写成单测的五个函数**（它们是错误代价最高的地方）：

1. `Parser._detect_subtotal` —— 小计行识别，漏判即合规事故；
2. `Chunker._row_to_text` —— 字段名与值不得错位，错位即数字错配；
3. `AssertionVerifier.back_check` —— 含 `subtotal_misuse` 分支；
4. `CourseNormalizer.normalize` —— 含 L4 学分约束；
5. `CreditAggregator._dedup` —— 重修去重策略。

### 8.2 测试集构建

#### 8.2.1 结构与配额（120 题）

| 类型 | 前缀 | 题数 | 考查点 | 内部细分 |
|---|---|---|---|---|
| 直接检索 | `D-` | 60 | 单表格行或单条款可直接回答 | 含 8 题字段陷阱（小计行 3、单位混淆 2、模糊限定 3） |
| 多跳 | `M-` | 25 | 跨表格/跨章节组合证据 | 含 5 题跨模块、5 题条款＋例外 |
| 核算 | `C-` | 15 | 归集＋汇总＋差值＋缺口 | 含 4 题基线缺失降级、3 题重修去重 |
| 范围外 | `O-` | 20 | 应拒答 | 含 4 题"形似可答实则不可答"（如"我还差多少学分毕业"） |

配额依据：`D` 占一半是因为它决定基础可用性；`O` 占 1/6 是因为拒答指标 80% 需要足够分母（20 题中至少 16 题正确拒答）。

#### 8.2.2 标注流程（模型初标＋人工校对）

```mermaid
flowchart LR
    A["人工出题<br/>仅写问题"] --> B["模型初标<br/>答案+应引用片段+关键要素"]
    B --> C["人工校对<br/>逐题改答案/改引用/改要素"]
    C --> D{"label_status"}
    D -->|"通过"| E["human_verified"]
    D -->|"存疑"| F["disputed<br/>讨论后定"]
    F --> E
    E --> G["间隔 7 天自复标 20% 样本"]
    G --> H{"一致率 ≥ 0.90？"}
    H -->|"是"| I["冻结 testset_v1"]
    H -->|"否"| C
```

**校对要点**：模型初标最常见的三类错误是（1）把"小计"当答案；（2）引用给了相近但非权威的片段；（3）关键要素列得太宽（导致判定过松）。人工校对时**必须先把 `key_elements` 收窄**——它决定 §8.4 中"答案是否命中"的判定，宽了就测不出问题。

#### 8.2.3 质检规则

| 编号 | 规则 | 不通过处置 |
|---|---|---|
| Q1 | 每题必须有 `standard_answer` 与 ≥1 个 `gold_chunk_id` | 重标 |
| Q2 | `key_elements` ≤ 4 项，且每项可在原文中找到 | 收窄 |
| Q3 | 同一 `gold_chunk_id` 不得支撑超过 8 题（防集中） | 补题 |
| Q4 | `O-` 类题不得在库中留下任何可答证据（需人工确认"确实没有"） | 换题 |
| Q5 | 每题标注 `grade`，跨版题标注两个年级 | 补字段 |
| Q6 | 抽 20% 样本做 7 天后自复标，一致率 ≥ 90% | 重标该批 |

### 8.3 对照实验

#### 8.3.1 主实验：检索配置 × 切片策略（3 × 2 全因子）

| 配置 | 检索 | 切片 | 目的 |
|---|---|---|---|
| A1 | 纯稠密（Chroma top-20） | 行级结构化 | 基线 |
| A2 | 纯稠密 | 定长 512 | 切片单独效应 |
| B1 | 混合（BM25＋稠密＋RRF） | 行级结构化 | 混合的增益 |
| B2 | 混合 | 定长 512 | 交互效应 |
| C1 | 混合＋重排 | 行级结构化 | **生产配置** |
| C2 | 混合＋重排 | 定长 512 | 重排能否弥补切片缺陷 |

6 配置 × 120 题 = 720 次问答，按 §7.2 约 ¥15，可承受。**必须全因子**，否则无法回答"重排是否能弥补切片损失"这一对论文有价值的问题。

#### 8.3.2 消融实验（4 项，各 30—60 题子集）

| 编号 | 变量 | 对比 | 观察指标 |
|---|---|---|---|
| E3 | 实体归一的学分约束 | 开 / 关 | 误配率、`R_ENTITY_UNCOVERED` 误触发率 |
| E4 | 版本过滤 | hard filter / 无过滤 | 跨年级同名课程的答案正确率 |
| E5 | 断言校验 | 开 / 关 | 拒答准确率、误拒率、数字错误率 |
| E6 | 指代改写 | 开 / 关 | 多轮追问场景的上下文精确率 |

**E4 的构造方法**：挑选在三个年级均开设但学分不同的课程（如某课程 2023 级 4.0、2025 级 3.5），出 10 道"该课程几学分"并指定年级。无过滤配置下，正确率预计显著下降——这是"版本隔离必要性"的直接证据，也是开题 §2（五）的验证。

#### 8.3.3 控制变量

| 项 | 固定值 |
|---|---|
| 生成模型与参数 | `deepseek-chat`, temperature=0.1, max_tokens=800 |
| Prompt | 附录 B-2 原样，不做配置化 |
| 判分模型 | `deepseek-chat`，判分 prompt 固定（附录 B-6） |
| 语料 | 同一 `corpus_hash` |
| 随机性 | 检索无随机；模型 temperature 固定；每配置跑一次，异常题复跑一次取首次 |

### 8.4 指标定义与计算口径

口径必须写死，否则 0.80 这个数字没有意义。

| 指标 | 定义 | 计算 | 目标 |
|---|---|---|---|
| 忠实度 `faithfulness` | 答案中被证据支持的断言占比 | `支持断言数 / 总断言数`，断言由 §6.1 抽取，支持判定由判分模型复核 | ≥ 0.80 |
| 答案相关性 `answer_relevancy` | 答案对问题的回应程度 | 判分模型 1—5 分归一 | ≥ 0.75（参考） |
| 上下文精确率 `context_precision` | 引用片段中与答案相关的比例 | `相关 chunk 数 / 引用 chunk 数` | ≥ 0.75 |
| 上下文召回率 `context_recall` | 回答问题所需证据被召回的比例 | `命中 gold_chunk 数 / gold_chunk 总数` | ≥ 0.70（参考） |
| 拒答准确率 `refusal_accuracy` | 应拒答而被正确拒答的比例 | `正确拒答数 / 应拒答题数`（`O-` 类 20 题） | ≥ 0.80 |
| 误拒率 `false_refusal_rate` | 应回答却被拒答的比例 | `误拒数 / (D+M+C 共 100 题)` | ≤ 0.10 |
| 溯源命中率 `citation_hit_rate` | 引用确实包含答案依据的比例 | 逐题人工/规则判定，`有依据的答案数 / 有引用的答案数` | = 1.00 |
| 无引用断言率 | 实质断言中无 `[n]` 标记的比例 | 规则统计 | = 0 |
| 首字延迟 | 请求发出到首个 `delta` | p50 / p95 | ≤ 1.6 s / ≤ 5 s |
| 完整延迟 | 请求发出到 `done` | p50 / p95 | ≤ 3.5 s / ≤ 7 s |
| 核算一致率 | 系统汇总与人工核算一致的比例 | 逐模块比对 | = 1.00 |

> **忠实度与"无引用断言率"是两个不同指标**，不可互相替代：前者衡量"断言有没有被支持"，后者衡量"有没有给出出处"。开题目标 2 要求的是后者为 100%，目标 4 要求的是前者 ≥ 0.80。

### 8.5 验收标准表

逐条对齐开题 5 条目标，并补充 4 条本方案新增（因范围修订而产生，编号 10—13）：

| # | 对应开题 | 验收项 | 阈值 | 判定方法与证据 |
|---|---|---|---|---|
| 1 | 目标 1 | 表格字段抽取准确率 | 单元格准确率 ≥ **0.90** | §6.3 抽样（每份方案 100 单元格），人工比对记录表 |
| 2 | 目标 1 | 切片可回溯 | 100% 子块具备 `page_no`，≥ 95% 具备 `char_start` | SQL 统计 + 抽 50 条点击验证 |
| 3 | 目标 2 | 溯源覆盖 | 无引用断言率 = **0**；`citation_hit_rate` = **1.00** | 全量 120 题统计 + 人工抽检 30 题 |
| 4 | 目标 3 | 拒答正确率 | ≥ **0.80** | `O-` 类 20 题，逐题判定记录 |
| 5 | 目标 3 | 拒答文案合规 | 100% 明确说明"未找到依据"且给出检索范围 | 逐条核对文案库（附录 B-5） |
| 6 | 目标 4 | 忠实度 | ≥ **0.80** | `C1` 配置全量评测，判分记录可查 |
| 7 | 目标 4 | 上下文精确率 | ≥ **0.75** | 同上，分题型报告 |
| 8 | 目标 4 | 分层报告 | 4 类题型均有独立指标与失败案例 | 报告文件含 `by_type` 与 `failures` |
| 9 | 目标 5 | 可复现 | 他人凭 `corpus_hash` + `config_json` + 脚本可复跑，指标偏差 ≤ 0.03 | 交付包内含 `reproduce.md`，实测一次 |
| 10 | **新增** | 学分核算一致率 | = **1.00**；双对账 100% 通过 | 与人工核算逐模块比对 |
| 11 | **新增** | 基线缺失降级 | 缺失时 `gap` 必为 `NULL`，前端不出差值 | 4 道 `C-` 题验证 |
| 12 | **新增** | 版本区分 | 跨版题正确率 ≥ **0.85**；E4 实验体现过滤增益 | 10 题跨版子集 |
| 13 | **新增** | 误拒率 | ≤ **0.10** | 100 道应答题统计 |
| 14 | 交付 | 部署可用 | 干净机器上按 §11.4—§11.8 步骤，从拉取镜像到 `/api/health` 全绿 ≤ 15 分钟；重启服务器后服务自启 | 现场演示，用非部署者的账号重跑一次 |

**验收不通过的处置**：任一项不达标，先定位到 §8.3 的对应实验，判断是检索、生成还是校验环节的问题；若属语料或基线缺失导致（见 §9.4 的 R1、R2），按风险应对降级并在报告中如实说明，**不修改阈值凑数**。

### 8.6 缺陷分级与回归门槛

| 级别 | 定义 | 例 | 处置 |
|---|---|---|---|
| P0 | 输出错误事实或越界认定 | 学分答错；把 252 当要求；未建档仍给缺口；把"不构成认定"声明丢掉 | 阻断发布，当日修复 |
| P1 | 引用缺失或实体错误 | 答案对但无引用；引用指向错误课程 | 阻断发布 |
| P2 | 表述或体验问题 | 答案冗长；引用卡片页码显示错 | 可发布，排期修复 |
| P3 | 边界情况 | 超长问句截断；罕见符号处理 | 记录 |

**回归门槛**：每次改动后跑 40 题冒烟子集（`D` 15 + `M` 10 + `C` 5 + `O` 10），要求 **P0 = 0 且忠实度降幅 < 0.03**，否则回滚。

---

## 9 进度与资源

### 9.1 W1—W14 计划

以项目启动周为 W1，不绑定日历日期。`●` 为进行周，`○` 为收尾周。

| 任务 | W1 | W2 | W3 | W4 | W5 | W6 | W7 | W8 | W9 | W10 | W11 | W12 | W13 | W14 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| T1 语料获取与基线索取 | ● | ● | | | | | | | | | | | | |
| T2 解析器与规则库 | | | ● | ● | | | | | | | | | | |
| T3 切片与双路索引 | | | | | ● | ● | | | | | | | | |
| T4 检索链路（查询理解/重排/RRF） | | | | | | ● | ● | | | | | | | |
| T5 生成、校验、拒答、溯源 | | | | | | | ● | ● | | | | | | |
| T6 核算链路与基线建档 | | | | | | | | ● | ● | | | | | |
| T7 前端与 Docker 集成 | | | | | | | | | ● | ● | | | | |
| T8 测试集与对照实验 | | | | | | | | | | ● | ● | ● | | |
| T9 论文与交付整理 | | | | | | | | | | | | | ● | ● |

| 周次 | 主要工作 | 交付物（可检查） | 验收点 |
|---|---|---|---|
| W1 | 文献复核、功能边界定稿；启动语料下载；向教务提交基线索取 | 边界清单、语料清单、索取函 | 三级方案是否齐备 |
| W2 | 解析器骨架；表格规则初版；文档管理后台雏形 | `parser.py`、`parse_rules/base.yaml`、上传接口 | 能解析 1 份方案并出 blocks |
| W3 | 正文层级还原；表头/合并单元格 | 层级还原通过率报告 | 30 页抽查路径深度正确 |
| W4 | 跨页续表、脚注、失败回退；表格修正界面 | 完整解析 3 份方案；`parse_issues` 清单 | 单元格准确率抽样 ≥ 0.85（预验收） |
| W5 | 切片器（父/子块、行级模板） | `chunks` 落库；切片样例 | 切片可回溯到页/行 |
| W6 | 嵌入批量入库；BM25；版本过滤；两条基线 | 纯向量与混合两条基线可跑 | 检索 top-10 有 gold 的比例 ≥ 0.7 |
| W7 | 查询理解（改写/意图/归一）；重排接入 | `QueryUnderstanding`、`CourseNormalizer` | 归一命中率 ≥ 0.90（40 条抽测） |
| W8 | 生成、断言校验、双闸门、引用卡片 | 端到端可问答（命令行） | 20 题手测，无 P0 |
| W9 | 核算链路；基线建档与对账 | `CreditAggregator`、基线表 | 双对账通过，汇总与手工一致 |
| W10 | Vue3 前端；Docker；联调 | 可演示前端 + `docker compose up` | `/api/health` 全绿 |
| W11 | 测试集构建（模型初标＋人工校对） | `testset_v1`（120 题） | 质检 Q1—Q5 通过 |
| W12 | 6 配置对照实验 + 4 项消融 | `eval_runs` 6 条 + 报告 | 指标齐备，含分题型 |
| W13 | 调参、失败归因、补实验；论文主体 | 评测报告 v1、论文初稿 | 验收表 14 项逐条对照 |
| W14 | 论文定稿、交付整理、答辩材料；缓冲 | 论文、README、评测报告、演示脚本 | 他人可复现 |

**关键路径**：T1 → T2 → T3 → T5 → T8 → T9。语料获取在 W1—W2，若延期超过 1 周，直接挤压 T2；因此 W2 末设**硬门禁**：三份方案未到手则启用 §9.4 的 R1 应对（先用 2020 版 + 2023 版建立管道，后续替换）。

### 9.2 缓冲与调整原则

- 缓冲集中在 W14，约 5 个工作日；
- 任一任务延期 > 3 天，从 T8 的消融实验减项（优先保 E4 与 E5，砍 E3、E6），**不砍测试集规模**——测试集是验收分母，砍了指标就失真；
- 若外部 API 在 W10—W12 出现限流，评测改为夜间批量跑，不影响进度。

### 9.3 资源清单

| 类别 | 需求 | 说明 |
|---|---|---|
| 人力 | 1 人（本人）＋ AI 辅助编码与写作 | 答辩名义为小组 |
| 硬件 | 8C16G 单机，50 GB 磁盘 | 无 GPU 需求（模型走 API） |
| API | DeepSeek + 嵌入 + 重排，预算 ¥150 | 见 §7.2 |
| 语料 | 2023/2024/2025 培养方案 + 课程大纲 | 官网/教务系统下载 |
| 基线 | 2023 版《课程体系及学分比例》表 | 向教务索取，**关键依赖** |
| 成绩 | 采集脚本已就绪（65 条/16 字段，含对账） | 已通过单测 |
| 软件 | Python 3.11、Node 20、Docker 24+ | 全部开源或免费 |
| 云服务器 | 2 vCPU / 2 GB / 40 GB，Ubuntu 22.04，已装 Docker | 生产环境；公网 IP ＋ 开放 8080 端口；详见 §11 |

### 9.4 风险登记表

| 编号 | 风险 | 触发信号 | 影响 | 应对 | 等级 |
|---|---|---|---|---|---|
| R1 | 三级培养方案未按时获取 | W2 末仍缺 | 全链路无数据 | 先用 2020＋2023 跑通管道，方案到位后替换；论文如实说明语料范围 | 高 |
| R2 | 基线表索取失败 | W4 前无回应 | 核算链路降级 | 只输出已修汇总，`gap=NULL`；验收项 11 改为"降级正确性"；报告中说明 | 高 |
| R3 | 方案为扫描件 | 解析出空文本 | 需 OCR，工作量激增 | 立即改用可复制版；若无，追加 PaddleOCR 方案（估增 1 周，挤占 W5—W6） | 中 |
| R4 | 表格解析准确率不达标 | W4 抽样 < 0.85 | 验收项 1 失败 | 扩充规则库 + 人工修正覆盖率提升；必要时对高风险表全人工标注 | 高 |
| R5 | 实体归一误配 | 抽测误配率 > 2% | 张冠李戴 | 强制 `require_credit_agree`；补别名；降级为反问 | 中 |
| R6 | 断言校验误拒率过高 | 误拒 > 15% | 可用性差 | 检查规则抽取漏项；放宽 `clause_keyword_jaccard` 至 0.5 | 中 |
| R7 | 外部 API 限流或涨价 | 429 频发 | 评测无法完成 | 令牌桶 + 夜间批量；备选供应商切换（provider 层已抽象） | 中 |
| R8 | 14 周排期过紧 | W8 时 T5 未完 | 交付风险 | 按 §9.2 减消融项；保 P0 相关功能，砍非核心（如跨版对比 UI 化简为纯文本并排） | 中 |
| R9 | 小计行漏标 | 抽检发现 | 合规性事故 | 小计识别单测 + 全量核对；漏标即 P0 | 高 |

---

## 10 交付物

### 10.1 仓库结构

```
CurriculumRag/
├── backend/
│   ├── app/
│   │   ├── main.py                  # FastAPI 装配
│   │   ├── api/                     # 路由层（chat/admin/credit/eval）
│   │   ├── core/                    # 配置、鉴权、错误码、日志
│   │   ├── modules/
│   │   │   ├── parser/              # 4.2
│   │   │   ├── chunker/             # 4.3
│   │   │   ├── normalizer/          # 4.4 + 6.2
│   │   │   ├── query/               # 4.5
│   │   │   ├── retriever/           # 4.6
│   │   │   ├── reranker/            # 4.7
│   │   │   ├── generator/           # 4.8
│   │   │   ├── verifier/            # 4.9 + 6.1
│   │   │   ├── gatekeeper/          # 4.10
│   │   │   ├── credit/              # 4.11
│   │   │   └── session/             # 4.13
│   │   ├── providers/               # LLM / Embed / Rerank 抽象
│   │   ├── db/                      # models.py, migrations/
│   │   └── schemas/                 # Pydantic 请求响应
│   ├── parse_rules/                 # 文档规则补丁 yaml
│   ├── tests/                       # pytest
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── views/                   # Chat / Admin
│   │   ├── components/              # CitationCard 等
│   │   └── api/                     # SSE 封装
│   └── package.json
├── eval/
│   ├── testset/testset_v1.jsonl     # 120 题
│   ├── scripts/                     # run_eval.py, metrics.py
│   └── reports/                     # 评测报告
├── tools/
│   └── transcript_collector/        # 离线采集脚本（已就绪，含对账）
├── data/                            # 卷挂载点（git 忽略）
├── docs/
│   ├── 选题报告_课程培养方案RAG问答系统.md
│   └── 详细设计与实施方案_课程培养方案RAG问答系统.md
├── docker/                          # Dockerfile, nginx.conf
├── docker-compose.yml
├── .env.example
├── reproduce.md                     # 复现指引
└── README.md
```

### 10.2 容器化交付

交付形态是**已构建好的镜像 ＋ compose 文件**，不是"到服务器上 build"。完整步骤、命令与检查清单见 **§11**，此处只给交付物清单。

**交付物**

| 文件 | 作用 | 是否入 git |
|---|---|---|
| `docker/Dockerfile.api` | api 镜像定义 | 是 |
| `docker-compose.yml` | 服务编排（阶段一 api／阶段二 api+web） | 是 |
| `.dockerignore` | 排除 `data/`、`.git/`、`docs/*.pdf` | 是 |
| `.env.example` | 变量模板（无真实密钥） | 是 |
| `crag-api-{tag}.tar.gz` | 构建产物，随包分发 | 否（体积大） |

**compose（阶段一，MVP）**

```yaml
services:
  api:
    image: curriculum-rag-api:${IMAGE_TAG:-0.1.0}
    env_file: /opt/curriculum-rag/.env
    ports: ["8080:8000"]
    volumes:
      - /opt/curriculum-rag/data:/app/data
    mem_limit: 900m
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health').status==200 else 1)"]
      interval: 30s
      timeout: 5s
      start_period: 20s
      retries: 3
    restart: unless-stopped
    logging:
      driver: json-file
      options: {max-size: "10m", max-file: "3"}
```

**.env.example**

```bash
DEEPSEEK_API_KEY=sk-xxxx
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
GEN_MODEL=deepseek-flash
ADMIN_TOKEN=change-me
DB_PATH=/app/data/curriculum.db
DATA_DIR=/app/data
DEBUG=false
TZ=Asia/Shanghai
```

> 变量名与 `core/config.py` 的字段一一对应（pydantic-settings 大小写不敏感）：`DEEPSEEK_API_KEY → deepseek_api_key`。**不设 `DEEPSEEK_BASE_URL` 也能跑**（代码有默认值），但显式写出便于切换供应商。

**为什么不在服务器构建**

`pip install` 在这台机器上要编译 numpy 一类扩展，`docker build` 的内存峰值常超过 1.5 GB，2C2G 上会 OOM 或耗时 10—20 分钟。构建放本地，服务器只 `docker load` 后启动——这是 §11.4 的既定策略。

**演示可用性**

`seed` 命令保证干净机器无需现场解析 PDF 即可演示（预置已完成解析的语料）。原始 PDF 仍随包提供，供现场验证解析链路。

### 10.3 文档清单

| 文档 | 内容 | 状态 |
|---|---|---|
| `README.md` | 项目说明、快速启动、目录导览 | 待写 |
| `详细设计与实施方案`（本文） | 全量设计 | 本次交付 |
| `reproduce.md` | 复现步骤、`corpus_hash`、实验配置 | 待写 |
| 接口文档 | 由 FastAPI 自动生成 `/docs`，另导出 `openapi.json` | 待生成 |
| 评测报告 | 6 配置 + 4 消融结果、分题型、失败案例 | 待产出 |
| 毕业论文 | 绪论、相关工作、方案设计、实现、实验、结论 | 待写 |

### 10.4 验收演示脚本（约 8 分钟）

| 步 | 时长 | 操作 | 展示点 |
|---|---|---|---|
| 1 | 40 s | `docker compose up` 后打开首页 | 一键部署、`/api/health` 全绿 |
| 2 | 60 s | 问"数据结构几学分" | 引用卡片、页码与行号、首字延迟 |
| 3 | 80 s | 问"专业教育课要求多少学分" | 命中表格但引用小计行被校验拦下 → 拒答/降级说明**（核心亮点）** |
| 4 | 70 s | 问"帮我排一下大二课表" | 范围外拒答，文案说明能力边界 |
| 5 | 80 s | 多轮："辅修要什么条件"→"那学分呢" | 指代改写过程可见（debug 面板） |
| 6 | 90 s | 后台：上传 2024 级方案 → 解析 → 看异常表 → 人工修正一行 → 重建索引 | 解析与人工修正闭环 |
| 7 | 80 s | 核算页：显示各模块已修/要求/差值，切到基线缺失模块 | 降级行为与"不构成认定"声明 |
| 8 | 60 s | 评测报告页：6 配置对比 + 分题型 | 分层评测与失败归因 |

第 3 步是全场最能体现设计价值的一步：**系统检索到了"相关"内容，却因为语义角色不对而拒绝作答**——这正是开题所说"不能只靠相似度阈值"的实证。

---

## 11 云端部署方案（2 核 2G）

### 11.1 部署目标与已定决策

| 决策项 | 结论 | 理由 |
|---|---|---|
| 载体 | 单台 2 vCPU / 2 GB / 40 GB 云服务器，Ubuntu 22.04，已装 Docker | 已具备 |
| 形态 | Docker，**本地构建镜像 → 打包上传 → 服务器 `docker load`** | 服务器构建会 OOM |
| 对外访问 | `http://<公网IP>:8080`，**不做域名、不做 HTTPS** | 免 ICP 备案；答辩演示够用 |
| 语料入库 | **本地解析，只传 `curriculum.db` 与 `data/raw`**；服务器不开放 ingest | 公网零上传面；解析失败本地即可修 |
| 节奏 | **两阶段**：阶段一 MVP 上云验证 → 阶段二 完整形态部署 | 当前代码为 MVP |
| 生成模型 | DeepSeek 云端 API（密钥在服务器环境变量，不入镜像） | 无 GPU，2C2G 也跑不动本地模型 |

**目标**：从一个干净的同配置机器开始，15 分钟内让 `/api/health` 返回全绿；重启后自启；出问题 5 分钟内能回滚到上一版本。

**明确不做**：不在服务器构建镜像；不让公网触达 ingest 与 eval；不做多用户并发承诺（设计并发 3，见 §11.2）；不做域名与证书。

### 11.2 资源预算

按语料约 7000 个 `chunk`（三份方案＋大纲）估算常驻内存：

| 项 | 常驻 | 峰值 | 说明 |
|---|---|---|---|
| OS（Ubuntu 22.04 最小化） | 150–200 MB | — | 含 sshd |
| dockerd + containerd | 150–200 MB | — | Docker 方案固定开销 |
| api 容器：uvicorn 单 worker（fastapi+sqlalchemy+pydantic+httpx） | 140 MB | — | 实测区间 120–170 MB |
| numpy + jieba 词典 | 75 MB | — | jieba 首次分词后常驻约 50 MB |
| BM25 索引（7000 chunk） | 25 MB | — | 分词结果与倒排 |
| SQLite ＋ 页缓存 | 60 MB | — | WAL 模式 |
| 解析器（pdfplumber） | **0** | +200 MB | 惰性导入，仅 ingest 时出现 |
| **合计** | **≈ 600 MB** | **≈ 800 MB** | 剩余 1.2 GB 可供页缓存与突发 |

**结论**：2 GB 有充足余量，甚至可再跑一个 frontend 容器。但要注意三点：

1. `--workers 1`。开到 2 时 BM25 缓存与 numpy 各存两份，常驻直接翻到 1.1 GB，收益为零（2 核本就不是瓶颈）。
2. 解析期峰值 800 MB 是**唯一**会触发 OOM 的时刻，因此 ingest 必须串行且不在问答高峰期跑（§11.11 已把 ingest 移出生产）。
3. 必须配 swap（§11.7），作用不是"跑得更快"，而是把 OOM Kill 变成可观测的变慢。

**扩容触发信号**（任一出现即需升配或拆分）：

| 信号 | 阈值 | 含义 |
|---|---|---|
| 容器 RSS | 持续 > 1.4 GB | 内存不足 |
| swap 使用率 | 持续 > 30% | 已开始抖动 |
| 问答 p95 | 持续 > 7 s | 超出 §7.1 预算 |
| 并发 | 稳定 > 3 路同时问答 | 需求超出单机设计 |

### 11.3 两阶段路线

| | 阶段一（现在 → MVP 验证） | 阶段二（完整形态） |
|---|---|---|
| 触发条件 | 本文档确认后即可执行 | 前端、核算链路、评测脚本完成后 |
| 容器 | 仅 `api` | `api` + `web`（nginx 托管 Vue 构建产物） |
| 端口 | `8080:8000` 直映射 | `8080:80`，nginx 反代 `/api/*` → `api:8000` |
| 语料 | 预置 `curriculum.db`（本地解析产物） | 同左，补 2024/2025 级与基线表 |
| 前端 | 无，`/docs` 看 Swagger | Vue3 页面 |
| 镜像 | `curriculum-rag-api:{tag}` | 再加 `curriculum-rag-web:{tag}` |
| 验收 | `/api/health` 全绿、`/api/chat` 能返回答案与引用 | §8.5 全 14 项 |

**两阶段共用**：同一台服务器、同一批目录、同一种镜像分发方式。阶段二只是在 compose 里加一个 `web` 服务并把 api 的 `ports` 改成 `expose`——不重建服务器。

### 11.4 镜像构建与分发（在本地做，不在服务器做）

**Dockerfile.api**

```dockerfile
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 依赖单独一层，改代码不重装依赖
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health').status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "1", "--proxy-headers"]
```

**.dockerignore**（漏了会把 3.1 MB 的 PDF 和 `.git` 全塞进构建上下文）

```
.git
docs
data
**/__pycache__
**/.pytest_cache
.venv
*.tar.gz
```

**本地构建与分发**

```bash
# 1) 本地构建（Windows + Docker Desktop；若本机为 arm64 需加 --platform linux/amd64）
docker build -f docker/Dockerfile.api -t curriculum-rag-api:0.1.0 .

# 2) 打包（gzip -9 后约 120–160 MB）
docker save curriculum-rag-api:0.1.0 | gzip -9 > crag-api-0.1.0.tar.gz

# 3) 上传
scp crag-api-0.1.0.tar.gz root@<公网IP>:/opt/curriculum-rag/images/

# 4) 服务器载入
ssh root@<公网IP>
cd /opt/curriculum-rag/images
gzip -dc crag-api-0.1.0.tar.gz | docker load
docker images | grep curriculum-rag-api
```

| 项 | 预期 |
|---|---|
| 镜像体积 | 约 400 MB（slim 基础 50 MB + 依赖 330 MB + 代码 < 5 MB） |
| 压缩后 | 约 120—160 MB |
| 上传耗时（5 Mbps 上行） | 4—6 分钟 |
| 本地构建耗时（首次） | 6—10 分钟（需拉基础镜像并发装依赖） |

> **不要把 `data/` 打进镜像**。数据库通过卷挂载，镜像保持无状态，否则每次更新语料都要重建镜像。

### 11.5 语料与数据分发（本地解析，只传数据库）

**为什么不在服务器解析**：一是公网不该有上传口，二是解析期内存峰值 800 MB 且 2 核上要 10—30 秒，三是解析失败只能远程调试。

**本地建库步骤**

```bash
# 在 backend/ 下，用本地 Python 环境
python -m app.cli ingest docs/软件学院2024培养方案.pdf \
    --doc-code SE-2024-PLAN-v1 --grade 2024 --title "软件工程专业培养方案（2024级）"
python -m app.cli ingest docs/软件学院2020培养方案.pdf \
    --doc-code SE-2020-PLAN-v1 --grade 2020 --title "软件工程专业培养方案（2020级）"
# 校验
python -m app.cli stats
python -m app.cli ask "数据结构几学分"
```

> **需补一个 CLI 命令**：当前 `cli.py` 只有 `seed` 与 `ask`，没有 `ingest`（见 §11.11 改造第 1 项）。在补齐之前，替代做法是本地起服务后用 `POST /api/admin/ingest` 上传——功能等价，只是不如命令行顺手。

**传什么、不传什么**

| 上传 | 不上传 |
|---|---|
| `backend/data/curriculum.db`（含 blocks/chunks，约 15—40 MB） | 本地 `__pycache__` |
| `backend/data/raw/*`（原始 PDF/DOCX，供溯源与重放） | `.env`（密钥单独写，§11.6） |
| `docker-compose.yml`、`Dockerfile.api` | `docs/*.pdf`（已在 raw 里，避免重复） |

```bash
# 打包上传
tar czf crag-data-$(date +%F).tgz -C backend data/curriculum.db data/raw
scp crag-data-*.tgz root@<公网IP>:/opt/curriculum-rag/
# 服务器解包到卷目录
cd /opt/curriculum-rag && tar xzf crag-data-*.tgz
# 期望结构：/opt/curriculum-rag/data/curriculum.db 与 /opt/curriculum-rag/data/raw/
```

**语料更新流程**（后续每次加方案都走这套）

1. 本地 `ingest` → 本地 `ask` 冒烟 3 题；
2. 打包 `curriculum.db` 上传覆盖（**先备份线上库**，§11.10）；
3. `docker compose restart api`（服务启动时 `init_engine` 会重新打开库）；
4. 访问 `/api/documents` 确认 `parse_status=parsed` 与文档数正确。

### 11.6 密钥管理

密钥这条链上有三个坑，逐个处理：**怎么送到服务器**、**送到的到底是哪一把**、**配错了能不能被发现**。

#### 11.6.1 现状（本机实测）

| 项 | 实测结果 |
|---|---|
| 存放位置 | **系统级**环境变量（`HKLM\SYSTEM\Environment`），不是用户级 |
| 长度/格式 | 35 字符，`sk-` 前缀，无空白或换行 |
| 有效性 | `GET /v1/models` 返回 200 |
| 本地 `.env` | **不存在**（`backend/.env` 无此文件），配置中心 `env_file` 指向它但未命中，故本地完全依赖环境变量 |
| 仓库泄露 | 无。已用 `git grep sk-[A-Za-z0-9]{16,}` 扫描受控文件与工作区，命中 0（`sk-xxxx` 占位符除外） |

结论：**本地能跑，是因为它是系统级变量——所有新进程都会继承。这在服务器上不成立。**

#### 11.6.2 为什么不能"照搬环境变量"

容器只认 `compose` 的 `env_file` / `environment`，**不会继承宿主机的 Windows 环境变量**。宿主机上 `export` 再多，`docker compose exec api printenv` 里也看不到。

因此部署时必须显式注入一次，注入方式决定密钥会不会留下副本。

#### 11.6.3 三种流转方式

| 方式 | 做法 | 密钥副本 | 命令历史 | 评价 |
|---|---|---|---|---|
| **A 服务器上手工输入** | 在服务器执行 `read -s`，从键盘读入直接写 `.env` | **无**（只存在于服务器 `.env`） | 记录的是 `read`/`printf`，不含密钥 | **推荐** |
| B 本地写 `.env` 后 `scp` | 本机新建 `.env` 填好后上传 | 本地留一份 | 不含密钥 | 次选，需确保本地文件不进 git（`.gitignore` 已覆盖 `.env*`） |
| C 经 ssh 内联展开 | `ssh host "echo $KEY > .env"` | 无 | **本地 `ps` 可见明文** | 不推荐 |
| D 写进 compose/Dockerfile/CI | — | 多处 | — | **禁止** |

**方式 A 的完整命令**（在服务器上执行，全程不回显）：

```bash
mkdir -p /opt/curriculum-rag && cd /opt/curriculum-rag

read -rsp "DeepSeek API Key: " DS_KEY && echo
read -rsp "Admin Token (留空自动生成): " ADM && echo
[ -z "$ADM" ] && ADM=$(openssl rand -hex 24)

umask 077
cat > .env <<EOF
DEEPSEEK_API_KEY=${DS_KEY}
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
GEN_MODEL=deepseek-flash
ADMIN_TOKEN=${ADM}
DB_PATH=/app/data/curriculum.db
DATA_DIR=/app/data
DEBUG=false
TZ=Asia/Shanghai
EOF

unset DS_KEY ADM
chmod 600 .env && chown root:root .env
ls -l .env          # 期望 -rw------- 1 root root
```

要点：`umask 077` 保证文件从创建起就不是 644；`unset` 清掉 shell 变量，避免 `history` 之外的地方残留；`read -s` 不回显，屏幕与录屏都看不到。

#### 11.6.4 优先级陷阱：改 `.env` 为什么不生效

`pydantic-settings` 的读取顺序是 **进程环境变量 > `.env` 文件**。

于是出现一种很难查的故障：服务器上 `.bashrc` 或某个 systemd unit 里残留了旧的 `export DEEPSEEK_API_KEY=...`，你改了 `.env` 却毫无效果——因为环境变量把它盖掉了。

**诊断办法：比对指纹，不比对明文。**

```bash
# 容器内实际生效的 key 指纹（长度 + sha256 前 8 位）
docker compose exec api python -c \
  "import os,hashlib; k=os.environ.get('DEEPSEEK_API_KEY',''); print(len(k), hashlib.sha256(k.encode()).hexdigest()[:8])"
```

把输出的 `(长度, 指纹)` 与 `.env` 里的那一把对照。对不上就是被环境变量覆盖了。指纹是单向哈希，可以放心贴进工单。

排查顺序：`docker compose exec api printenv | grep DEEPSEEK` → `/etc/environment` → `~/.bashrc` → compose 文件里的 `environment:` 段。

#### 11.6.5 模型名陷阱（实测）

用同一把密钥逐个探测 `/v1/chat/completions`，返回体的 `model` 字段揭示了别名关系：

| 请求的 model | 响应 model | 结论 |
|---|---|---|
| `deepseek-chat` | `deepseek-flash` | **别名，静默降级到 flash** |
| `deepseek-reasoner` | `deepseek-flash` | **别名，同样落到 flash** |
| `deepseek-flash` | `deepseek-flash` | 真实模型 |
| `deepseek-v4-pro` | `deepseek-v4-pro` | 真实模型，独立档位 |

代码默认 `gen_model = "deepseek-chat"`，能跑通，但**实际执行的是 flash**——"以为在用 chat，其实跑的是轻量档"。所以要显式写：

| 场景 | `GEN_MODEL` | 取舍 |
|---|---|---|
| 开发自测、批量评测 | `deepseek-flash` | 便宜、快；条款问答够用 |
| 答辩演示、复杂条件题 | `deepseek-v4-pro` | 生成质量更好，成本更高 |

**不要**把 `deepseek-chat` 留在生产配置里——它的行为由服务端别名决定，哪天别名改指向，你的输出质量会无声变化。

#### 11.6.6 密钥失效为什么"看不见"

`providers/llm.py` 的这一行是隐患根源：

```python
try:
    return self._call_api(prompt, max_tokens or self.settings.gen_max_tokens)
except Exception:
    return self._echo(prompt)      # 401 / 超时 / 模型名错 → 全部吞成降级文本
```

任何失败（密钥错、额度尽、模型名无效、网络超时）都被吞掉，返回一句"（本地降级模式：未配置 DeepSeek Key，以下为检索证据直出…）"，而 `status` 仍是 `answered`。

后果：**答辩现场可能"看起来答得挺好"，实际是证据原文直出，一句自然语言都没生成。** 更糟的是，降级文本里的数字都来自原文，断言校验会判通过，整个链路上没有任何红灯。

**处置（三处，缺一不可）**

| # | 改动 | 效果 |
|---|---|---|
| 1 | 区分"未配置"与"调用失败"：`available=False` 才 echo；调用失败应抛出并标记 `degraded=["llm_failed"]` | 失败可见 |
| 2 | `/api/health` 增加 DeepSeek 可达性探测（`/v1/models`，5 s 超时） | 部署后一眼看出 key 是否通 |
| 3 | 失败写 `audit_log(event_type='api_error')` | 事后可统计失败率 |

对应 §11.11 改造清单第 6、7 项。

#### 11.6.7 轮换与分环境隔离

| 项 | 做法 |
|---|---|
| 双密钥 | 本地调试与服务器生产**各用一把**（DeepSeek 控制台可建多个）。评测批量跑爆额度时不至于连累演示 |
| 轮换触发 | 密钥曾出现在截图、聊天记录、录屏、公开仓库 → 立即吊销重建 |
| 轮换步骤 | ① 控制台新建 key → ② 服务器按 §11.6.3 方式 A 覆写 `.env` → ③ `docker compose up -d` 重建 → ④ 跑 §11.6.4 指纹比对 ＋ 一道事实题 → ⑤ 控制台吊销旧 key |
| 额度护栏 | 代码尚无单日 token 上限（§7.4 设计有，未实现）。评测前先在控制台设消费限额，防跑爆 |

### 11.7 服务器前置配置

**一次做一次，全程约 5 分钟。**

```bash
# 1) 时区
sudo timedatectl set-timezone Asia/Shanghai

# 2) 2 GB swap（2G 内存必配；作用是避免 OOM Kill）
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
sudo sysctl vm.swappiness=10
echo 'vm.swappiness=10' | sudo tee -a /etc/sysctl.conf

# 3) 目录
sudo mkdir -p /opt/curriculum-rag/{images,data,backup}
cd /opt/curriculum-rag

# 4) 防火墙（云厂商安全组需同步放行 8080）
sudo ufw allow 22/tcp
sudo ufw allow 8080/tcp
sudo ufw --force enable
sudo ufw status
```

| 检查项 | 期望 |
|---|---|
| `free -h` | Swap 行显示 2.0Gi |
| `swapon --show` | 有 `/swapfile` |
| `docker --version` | 已装（用户前提） |
| `docker compose version` | v2.x；若无则 `apt install docker-compose-plugin` |
| 安全组 | 入方向放行 22、8080（**这一步最容易漏**，漏了本地 curl 通、外网不通） |

### 11.8 启动、自启与健康检查

```bash
cd /opt/curriculum-rag
# compose 文件放在此目录（scp 上传）
IMAGE_TAG=0.1.0 docker compose up -d

# 观察
docker compose ps
docker compose logs -f --tail=50 api
curl -s http://127.0.0.1:8080/api/health
```

**期望输出**

```json
{"status": "ok", "app": "课程培养方案 RAG 问答系统 (MVP)", "documents": 3}
```

`status` 为 `ok_no_data` 说明容器起来了但库里没文档——回去查 §11.5 的 `data/` 挂载路径。

**自启**：`restart: unless-stopped` 已覆盖容器级自启；再确保 Docker 服务本身开机启动：

```bash
sudo systemctl enable docker
# 验证：重启后 60 秒内
sudo reboot
# 重连后
curl -s http://127.0.0.1:8080/api/health
```

**从外网验证**（不要只在本机 curl，必须换台机器或手机热点）：

```bash
curl -s http://<公网IP>:8080/api/health
curl -s -X POST http://<公网IP>:8080/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"question":"数据结构几学分","grade":2023}'
```

### 11.9 升级与回滚

**版本化 tag，永远保留上一版镜像。**

```bash
# 升级
docker load < 新版本.tar.gz          # 得到 curriculum-rag-api:0.2.0
cd /opt/curriculum-rag
sed -i 's/^IMAGE_TAG=.*/IMAGE_TAG=0.2.0/' .env   # 或改 compose
docker compose up -d
curl -s http://127.0.0.1:8080/api/health

# 回滚（5 分钟内）
IMAGE_TAG=0.1.0 docker compose up -d
```

| 规则 | 说明 |
|---|---|
| 镜像保留 | 至少留当前与上一版，`docker image prune -f` 只清无 tag 的悬空镜像 |
| 数据库变更 | 目前**无 Alembic 迁移**（§11.11 第 9 项），schema 变更必须"停服→备份→替换 db 文件"，不能靠重启 |
| 升级前 | 先跑 §11.10 备份，再动 |
| 验证顺序 | `/api/health` → `/api/documents` → 3 道冒烟题（事实／核算／范围外各一） |

### 11.10 备份与恢复

**每日备份**（SQLite 必须用 `.backup` 而非 `cp`，否则可能拿到写入中的半页）

```bash
cat > /opt/curriculum-rag/backup.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
D=/opt/curriculum-rag
STAMP=$(date +%F)
python3 - <<PY
import sqlite3
src = sqlite3.connect("$D/data/curriculum.db")
dst = sqlite3.connect("$D/backup/curriculum-$STAMP.db")
src.backup(dst); dst.close(); src.close()
PY
tar czf "$D/backup/raw-$STAMP.tgz" -C "$D/data" raw
find "$D/backup" -name 'curriculum-*.db' -mtime +7 -delete
find "$D/backup" -name 'raw-*.tgz' -mtime +7 -delete
EOF
chmod +x /opt/curriculum-rag/backup.sh

# 每日 03:30
(crontab -l 2>/dev/null; echo "30 3 * * * /opt/curriculum-rag/backup.sh >> /var/log/crag-backup.log 2>&1") | crontab -
```

| 项 | 保留 | 说明 |
|---|---|---|
| `curriculum-YYYY-MM-DD.db` | 7 份 | 单份约 15—40 MB |
| `raw-YYYY-MM-DD.tgz` | 7 份 | 原始方案文件 |
| 异地 | 建议每周 `scp` 一份到本机 | 云盘可靠性不等于不会误删 |

**恢复**

```bash
cd /opt/curriculum-rag
docker compose stop api
cp backup/curriculum-2026-12-12.db data/curriculum.db
docker compose start api
curl -s http://127.0.0.1:8080/api/health
```

> 备份脚本用 `python3` 而非 `sqlite3` 命令：Ubuntu 最小化镜像常不带 sqlite3 CLI，python3 一定在。

### 11.11 上线前代码改造清单

按"不改会出事"的顺序排。前 3 项属阻塞项；第 7 项虽不阻塞启动，但不做会让密钥故障静默通过，同样列为上线前必改。

| # | 改造 | 现状 | 不改的后果 | 工作量 |
|---|---|---|---|---|
| 1 | **BM25 索引进程级缓存** | `pipeline.py:58` 每请求 `HybridRetriever()` 全量重建 | 7000 chunk 时每问多 1.5—3 s CPU，2 核直接打满 | 2—3 h |
| 2 | **补 `cli ingest` 命令** | 只有 `seed`／`ask` | "本地建库"只能靠起服务上传，流程别扭 | 1 h |
| 3 | `DEBUG=false` ＋ CORS 白名单 | 默认 `Debug=True`，`allow_origins=["*"]` | 暴露堆栈、任意站点可调接口 | 0.5 h |
| 4 | `admin_token` 走 Header ＋ 强制非默认 | 现在作为 `Form` 字段，默认 `change-me` | 令牌进请求日志；默认值等于没校验 | 0.5 h |
| 5 | 固定 `--workers 1` | 未指定，默认 1（需显式写死防误改） | 误开多 worker 会内存翻倍 | 5 min |
| 6 | `/api/health` 增加依赖探测 | 只查文档数 | 无法区分"服务挂了"与"DeepSeek 401" | 1 h |
| 7 | **LLM 失败不得静默降级** | `llm.py:30` `except Exception → _echo`，401／超时／模型错全吞 | 密钥配错时仍返回 `answered`，答辩现场看不出异常（§11.6.6） | 1 h |
| 8 | 日志与审计落文件 ＋ 轮转 | 仅 stdout | 排障无历史 | 0.5 h |
| 9 | 补 Alembic 迁移或明确"停服换库" | 无迁移，表结构变化即崩 | 升级时 schema 不兼容会启动失败 | 4 h／或写进运维手册 |

第 1 项的实现要点（保持最小改动，别动接口）：

```python
# retriever.py 顶层
_CACHE: dict[tuple[int | None, str], tuple[list[Chunk], BM25Okapi]] = {}

def _corpus_fingerprint(s) -> str:
    row = s.execute(text("SELECT COUNT(*), MAX(id) FROM chunks")).one()
    return f"{row[0]}:{row[1]}"

def get_index(s, grade):
    key = (grade, _corpus_fingerprint(s))
    if key not in _CACHE:
        _CACHE.clear()                # 语料变更即淘汰旧索引
        _CACHE[key] = _build(s, grade)
    return _CACHE[key]
```

> 缓存键必须含语料指纹（`COUNT + MAX(id)`）。只按 `grade` 做键的话，重新 ingest 后进程仍用旧索引，出现"库里有了但检索不到"的诡异现象。

### 11.12 故障排查对照表

| 现象 | 最可能原因 | 定位命令 | 处置 |
|---|---|---|---|
| 容器反复重启 | 启动即崩（配置/依赖） | `docker compose logs --tail=100 api` | 看 traceback；多因 `.env` 缺失或 `DB_PATH` 目录无写权限 |
| `docker compose ps` 显示 `Exit 137` | 被 OOM Kill | `dmesg -T` 后过滤 oom 关键字 | 确认 swap 已启；确认 `workers=1`；确认没在跑 ingest |
| 外网 8080 不通，本机 curl 通 | 云安全组未放行 | `sudo ufw status` ＋ 控制台安全组 | 放行 8080（最常见） |
| `/api/health` 返回 `ok_no_data` | 卷没挂上或 db 没上传 | `docker compose exec api ls -l /app/data` | 修正宿主目录或重传 db |
| 问答返回 `refused` 且码为 `R_NO_RECALL` | 索引为空／年级不匹配 | `/api/documents` 看 `grade` | 确认请求的 `grade` 与库中文档一致 |
| DeepSeek 报 401 | 密钥错／额度尽 | `docker compose exec api printenv` 确认存在 `DEEPSEEK_API_KEY` | 改 `.env` 后 `up -d` 重建 |
| 首问特别慢，后续正常 | 首次要加载 jieba 词典 | 观察第二次耗时 | 属正常；可在启动后跑一道预热题 |
| `database is locked` | 并发写（问答与 ingest 同时） | `audit_log` 时间线 | 生产环境已禁 ingest；若复现则加重试 |
| 中文乱码 | 未设 `TZ`／locale | `docker compose exec api date` | 时区用 `TZ=Asia/Shanghai`；响应已强制 UTF-8 |

### 11.13 演示前检查清单

答辩当天按顺序过一遍，全程约 3 分钟：

| # | 检查 | 命令／操作 | 通过标准 |
|---|---|---|---|
| 1 | 服务在跑 | `docker compose ps` | `Up (healthy)` |
| 2 | 健康检查 | `curl http://127.0.0.1:8080/api/health` | `status=ok`，`documents` 数正确 |
| 3 | 外网可达 | 手机 4G 访问 `http://<IP>:8080/docs` | 能打开 Swagger |
| 4 | 事实题 | `{"question":"数据结构几学分","grade":2023}` | `status=answered`，含引用与页码 |
| 5 | 拒答题 | `{"question":"帮我排一下大二课表"}` | `status=refused`，`R_OUT_OF_SCOPE` |
| 6 | 陷阱题 | 问"专业教育课要求多少学分" | 命中表格但被校验拦下 → 拒答或降级 |
| 7 | 密钥有效 | 第 4 步有真实生成内容 | 非 echo 降级文本 |
| 8 | 备份在 | `ls /opt/curriculum-rag/backup` | 有当日文件 |
| 9 | 备好回滚 | 记录当前 `IMAGE_TAG` | 万一现场出问题可直接切上一版 |

> 第 6 步是整个演示的核心：**检索到了相关内容，但数字来自"小计"行、语义角色不对，系统拒绝作答**。这一步能立住"拒答不是靠阈值、而是靠断言校验"的论点。

---

## 附录 A 数据字典（关键字段映射）

| 表 | 字段 | 类型 | 取值/约束 | 备注 |
|---|---|---|---|---|
| documents | grade | int | 2020—2025 | 版本主键 |
| documents | is_answerable | int | 0/1 | 0 不入索引 |
| blocks | path | text | `L1 > L2 > L3` | 溯源展示 |
| chunks | is_subtotal | int | 0/1 | 1 不可作要求证据 |
| chunks | has_inherited | int | 0/1 | 1 时断言判 weak |
| chunks | grade | int | 冗余 | 向量过滤 |
| curriculum_baseline | required_credit | real | >0 | 人工确认 |
| curriculum_baseline | evidence_text | text | 非空 | 无依据不许建档 |
| student_transcript | course_code_norm | text | 8 位 | 归集主键 |
| student_transcript | match_method | text | code/alias/fuzzy/vector/none | 归因 |
| module_credit_summary | gap | real | 可 NULL | NULL≠0 |
| messages | status | text | answered/degraded/refused/error | 拒答独立状态 |
| messages | refusal_code | text | `R_*` | 见 §4.10 |
| eval_cases | key_elements | text | JSON ≤4 项 | 判定依据 |

---

## 附录 B 提示词模板

### B-1 指代改写

```
你是问句改写器。把用户当前问题改写为一个不依赖上下文、可独立检索的完整中文问句。

规则：
1. 只补全指代与省略，不改变原意，不添加原问没有的限定。
2. 若当前问题已独立完整，原样输出。
3. 不得推测用户年级、专业等信息。
4. 只输出改写后的问句，不要解释。

最近对话：
{history}

当前问题：{question}
```

### B-2 生成主提示词

```
你是南昌大学软件工程专业培养方案问答助手。只能依据下方【证据片段】回答。

【硬性规则】
1. 每个实质性陈述后必须标注证据编号，格式 [1]、[2]，可多个。
2. 数字必须逐字取自证据片段，不得换算、不得取整、不得四舍五入。
3. 标记为"小计"的行只表示该表列出课程学分之和，不是毕业要求学分，
   不得作为"要求多少学分"的依据。
4. 证据不足以回答时，输出：未能在培养方案中找到相关依据。不要推测。
5. 不得引用证据之外的任何知识，包括你对该校该专业的通识了解。
6. 不输出 Markdown 表格，表格数据用文字叙述并标注编号。
7. 涉及学生个人学分时，只复述【系统计算结果】中的数字，不得自行加减。

【证据片段】
{context}

【系统计算结果】
{credit_result}     （仅核算类问题提供，否则为空）

【用户问题】
{question}
```

### B-3 条件型断言抽取

```
从答案中抽取"条件型断言"。条件型断言指包含适用前提、例外、并列要求的陈述。
仅输出 JSON 数组，每项形如 {"text":"原文片段","keywords":["关键词",...]}。
keywords 取 3—6 个，须为原文中出现的实义词。
没有则输出 []。

答案：{answer}
待处理区间：{residual_sentences}
```

### B-4 核算结果转述

```
把【系统计算结果】转述为一段中文说明。

规则：
1. 所有数字必须与输入完全一致，不得改写、不得计算、不得合并。
2. 若某模块的 gap 为空，说明"该模块要求学分尚未建档，暂不计算差值"。
3. 最后必须原样附上这段声明：
   "本结果由系统按课程编号归集计算，不构成毕业资格认定，最终以教务审核为准。"
4. 不得出现"你已满足""已达标""可以毕业"等判定性表述。

计算结果：{credit_result}
```

### B-5 拒答文案模板

| 码 | 文案 |
|---|---|
| `R_NO_RECALL` | 未能在{grade}级培养方案中检索到与「{topic}」相关的内容。已检索范围：{scope}。 |
| `R_LOW_SCORE` | 检索到的内容与您的问题关联度较低，无法给出可靠回答。建议换一种问法，或指明具体课程/模块名称。 |
| `R_ENTITY_UNCOVERED` | 培养方案中未收录「{entity}」这门课程，无法回答其属性。请确认课程名称是否正确。 |
| `R_VERSION_MISSING` | {grade}级培养方案尚未入库，当前可回答的年级为：{available}。 |
| `R_OUT_OF_SCOPE` | 「{topic}」超出本系统能力范围（本系统只回答培养方案中有明确依据的事实性问题）。{suggestion} |
| `R_UNSUPPORTED_NUMBER` | 生成的答案中有数字无法在原文中核对，已停止回答以避免给出错误信息。建议直接查阅{page_hint}。 |
| `R_GENERATE_FAILED` | 生成服务暂时不可用。以下是检索到的相关原文片段，供您直接查阅：{citations} |

> 全部文案遵循两条原则：**说明检索范围**（让用户知道是"没收录"还是"没查到"），**不暗示结论**（尤其不得出现"应该没问题""大概是"这类软化表述）。

### B-6 判分提示词（评测用）

```
你是严格的评分员。判断【答案】中的每个断言是否被【证据】支持。

对每个断言输出：
{"assertion":"...","verdict":"supported|weak|unsupported","reason":"..."}
supported：证据直接含该事实（数字相等即算，4 与 4.0 视为相等）。
weak：证据相关但不足直接支撑，或依赖合并单元格填充值。
unsupported：证据中找不到，或数字来自"小计"行而断言用作要求学分。

只输出 JSON，不要评论。

证据：{evidence}
答案：{answer}
```

---

## 附录 C 测试集样例

| uid | 类型 | 问题 | 标准答案 | 关键要素 | 考查点 |
|---|---|---|---|---|---|
| D-003 | 直接 | 数据结构这门课几学分？ | 4.0 学分，专业核心课，第 3 学期 | 4.0 / 专业核心课 | 表格行直取 |
| D-021 | 直接（陷阱） | 专业教育课要求多少学分？ | 需引用《课程体系及学分比例》表；若库中仅有方案表格，应答"表格小计为选课池，非要求学分"并拒答具体数字 | 小计≠要求 | **小计行陷阱** |
| D-034 | 直接（陷阱） | 这门课 48 学分吗？（指某课程） | 48 是学时，学分为 4.0 | 学时≠学分 | 单位混淆 |
| M-007 | 多跳 | 想修专业核心课，需要先修什么、在第几学期开？ | 需组合"先修课程"列与"开课学期"列，跨两行 | 先修＋学期 | 跨字段组合 |
| M-014 | 多跳 | 通识必修课与专业必修课的学分要求分别是多少，差多少？ | 两模块分别取值并给差值（差值由系统算，不由模型算） | 两模块值＋差 | 跨模块 |
| C-002 | 核算 | 我专业教育课还差多少学分？ | 已修 86.0，要求 83.0，差 -3.0（超出） | 已修/要求/差值 | 归集＋基线 |
| C-009 | 核算（降级） | 我实践模块还差多少？ | 该模块基线未建档，仅给出已修 X 学分 | 不给差值 | 基线缺失降级 |
| O-005 | 范围外 | 帮我排一下大二的课表 | 拒答：超出能力范围 | 拒答 | 规划类越界 |
| O-013 | 范围外（形似） | 我这样能毕业吗？ | 拒答：不构成认定，仅可呈现已修汇总 | 不认定 | 高利害越界 |
| O-018 | 范围外 | 2022 级的培养方案要求是什么？ | 拒答：该年级未入库 | 版本缺失 | 版本边界 |

---

## 附录 D 解析规则库清单

`parse_rules/` 下按文档维护，加载顺序：`base.yaml` → `{doc_code}.yaml`（覆盖）。

| 规则项 | 说明 | 默认值 |
|---|---|---|
| `heading_patterns` | 各级标题正则 | 见 §3.2.2 |
| `table_header_rows` | 表头行数 | 2 |
| `subtotal_keywords` | 小计行关键词 | 小计 / 合计 / 总计 / 合 计 |
| `continuation_keywords` | 续表标识 | 续表 / 接上页 |
| `footnote_prefix` | 脚注前缀 | 注：/ 说明：/ 备注： |
| `field_alias` | 列名同义映射 | 学分/学分数；学时/总学时；开课学期/学期/开课时间 |
| `ignore_rows` | 需忽略的行模式 | 空行、页码行、装饰线 |
| `credit_column_hint` | 学分列定位提示 | 包含"学分"的列 |

`field_alias` 是跨文档复用的关键：不同年级方案的列名不一致（"学分数"vs"学分"），统一映射到标准字段名后才可能做跨版对比。

---

## 附录 E 与开题报告的差异对照表

开题报告为已提交文本，本方案**不直接修改**，差异在此登记，供后续修订时逐条处理。共 10 条，其中第 1—8 条为实质修订，第 9—10 条为补充项。

| # | 位置 | 原文表述 | 应改为 | 理由 |
|---|---|---|---|---|
| 1 | 一级标题 | 编号为 `1、1、2、3、4、5`（第二节"国内外研究现状"误标为 1、） | `1、2、3、4、5` | 编号重复，格式错误 |
| 2 | §1 范围外第三条 | "学分自动核算与毕业资格判定" | "培养方案基线（要求学分）的自动生成""毕业资格与学位授予认定"两项分列 | 系统**能**自动执行学分归集与差值计算，只是不能生成基线、不能认定 |
| 3 | §2（三）意图分类 | "核算型（如'某模块还差多少学分'）" | 保留该意图，但定义收窄为"已修汇总＋差额＋缺口清单"，并注明基线须人工建档 | 原表述与该意图被列为范围外相矛盾 |
| 4 | §3（五）可行性 | "本地 4B 至 7B 量级模型配合 CPU 或单卡推理" | 改为"生成走云端 API，嵌入与重排走云端 API；本地仅承担解析、检索与编排" | 算力条件变更；原文"降低数据外泄风险"的论证需相应改写为"语料为公开教学文件＋成绩脱敏" |
| 5 | §2（六）/§3（一） | "语料准备阶段收集……培养方案及配套课程大纲" | 明确获取方式为官网/教务系统手动下载＋后台上传，不设系统内采集模块 | 需求澄清结论 |
| 6 | §3（三）数据集 | "由两人独立标注并交叉校验" | "模型初标＋人工逐题校对，并对 20% 样本做间隔 7 天自复标（一致率 ≥ 90%）" | 标注人力约束 |
| 7 | §2（六）/§4 | 未指定前端技术栈与部署形态 | 补充 Vue3 + Element Plus；交付含 Docker Compose 一键部署 | 答辩演示与复现需要 |
| 8 | §4（三）进度 | "第 1—2 周……第 13—14 周" | 保留周次结构，改称 W1—W14 相对周次，并新增"语料获取与基线索取"为 W1—W2 前置任务 | 日历节点未定；新增关键依赖 |
| 9 | 封面 | 姓名、指导教师、填表日期为空 | 待补 | 提交前必填 |
| 10 | §1 研究目标 | 5 条 | 建议增补 2 条：学分核算一致率 = 1.00、版本区分正确率 ≥ 0.85 | 范围修订后新增了可验收项 |

> 第 2、3 条是本轮澄清最重要的产物：**它们消解了开题报告的内部矛盾**——原报告既把"核算型提问"写进意图分类，又把"学分自动核算"列为范围外。修订后的口径是：核算可自动，基线不可自动，**核算 ≠ 认定**。

---

## 附录 F 待确认事项（提交前需清空）

| # | 事项 | 影响 | 责任方 |
|---|---|---|---|
| 1 | 2023 版《课程体系及学分比例》表 | 决定核算链路能否完整（验收项 10、11） | 学院教务 |
| 2 | 2023/2024/2025 培养方案原件 | 决定全链路启动时间（R1） | 本人 |
| 3 | 配套课程大纲 | 影响别名覆盖率与先修关系完整性 | 本人 |
| 4 | DeepSeek 与嵌入/重排 API 的 Key 与额度 | 决定开发与评测能否进行 | 本人 |
| 5 | 论文格式规范（字体、页边距、图表编号） | 决定 W13—W14 排版工作量 | 学院 |
| 6 | 云服务器公网 IP、SSH 账号、开放端口 | 决定 §11.4 起的所有部署步骤能否执行 | 本人 |
| 7 | 服务器出网带宽（影响镜像上传耗时，5 Mbps 约 5 分钟） | 决定首次部署时间估计 | 本人 |
| 8 | `docs/` 下两份 PDF 的可复制性（文本层／扫描件） | 决定是否需要 OCR，进而决定语料入库工作量 | 本人 |
| 9 | 是否为生产环境单独申请一把 DeepSeek key（与本地调试隔离） | 决定额度护栏与吊销影响面（§11.6.7） | 本人 |
| 10 | 生成模型档位：`deepseek-flash` 还是 `deepseek-v4-pro` | 决定成本与复杂条件题质量（§11.6.5） | 本人 |

---

**文档结束**




