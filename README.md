# 课程培养方案 RAG 问答系统

基于《详细设计与实施方案》（`docs/详细设计与实施方案_课程培养方案RAG问答系统.md`）实现的
**MVP（最小可行版本）**，跑通「提问 → 检索 → 生成 → 引用」在线问答闭环。

## MVP 范围

**已实现（核心闭环）**：

| 模块 | 实现 |
|---|---|
| 数据模型 | SQLite（documents / blocks / chunks / sessions / messages / audit_log） |
| 解析器 | PDF（pdfplumber）与 DOCX（python-docx）→ blocks；含小计行识别 |
| 切片器 | 表格行级结构化模板 + 正文句子切片（父子块，含 page_no 溯源字段） |
| 检索 | BM25 稀疏检索 + RRF 融合 + 按年级版本过滤（向量通道留接口，未配置嵌入时降级纯 BM25） |
| 查询理解 | 规则版意图判别（factual / credit / out_of_scope）+ 课程五级归一（课程号>标准名>别名>模糊） |
| 双闸门 | 无召回 / 低分 / 版本缺失 / 实体未覆盖 → 结构化拒答（`R_*` 码） |
| 生成 | DeepSeek（OpenAI 兼容）provider，未配置 Key 时降级本地 echo |
| 断言校验 | 答案数字回溯核对；小计行数字作「要求学分」→ `subtotal_misuse` 拒答 |
| 溯源 | 每答引用卡片（文档/年级/页码/表号/行号/小计标记） |

**非 MVP（明确排除，后续迭代）**：Vue3 前端、管理后台 UI、人工表格修正界面、
评测系统（6 配置对照实验）、Docker 部署、学分核算链路完整版（基线建档/双对账）、
指代改写（多轮追问）、向量嵌入/重排接入。

## 目录结构

```
backend/
├── app/
│   ├── main.py            # FastAPI 装配
│   ├── cli.py             # seed / ask 命令行
│   ├── api/routes.py      # health / chat / sessions / documents / ingest
│   ├── core/              # 配置、prompts、pipeline 编排、ingest
│   ├── db/models.py       # SQLAlchemy 模型
│   ├── modules/           # parser / chunker / query / retriever / gatekeeper
│   │                      #   / generator / verifier / session
│   ├── providers/llm.py   # DeepSeek + echo 降级
│   ├── schemas/           # Pydantic 请求响应
│   └── seed/seed_data.py  # 演示语料（2023 级方案，占位数据）
├── tests/                 # pytest
└── requirements.txt
```

## 快速开始

```bash
cd backend
pip install -r requirements.txt

# 导入演示语料
python -m app.cli seed

# 命令行冒烟问答
python -m app.cli ask "数据结构与算法这门课几学分？"

# 启动服务
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 接口：GET /api/health、POST /api/chat、POST /api/admin/ingest
```

> 环境变量：配置 `DEEPSEEK_API_KEY` 走真实生成；未配置则自动降级本地 echo，
> 仍可跑通检索/闸门/引用全链路。

## 测试

```bash
cd backend
python -m pytest tests/ -v
```

覆盖：小计行识别、字段对齐、断言回查（含 subtotal_misuse）、意图判别、
规范化、端到端问答/拒答/版本缺失。

## 已知待办（TODO）

- [ ] 向量嵌入 / 重排接入（需 Embedding/Rerank API）
- [ ] 指代改写（多轮追问，需 LLM 改写链路）
- [ ] 学分核算链路（CreditAggregator + 基线建档 + 双对账）
- [ ] 真实培养方案语料接入（当前为占位演示数据）
- [ ] 测试集构建与评测系统（120 题，方案 §8）
- [ ] Vue3 前端 + Docker Compose 一键部署
- [ ] 管理后台（上传/人工修正/重建索引）
