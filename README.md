# 课程培养方案 RAG 问答系统

基于《详细设计与实施方案》（`docs/详细设计与实施方案_课程培养方案RAG问答系统.md`）实现的课程培养方案
智能问答系统。已入库真实的两版培养方案（2020、2024），支持**网页问答**与**成绩学分分析**。

## 当前能力

| 模块 | 说明 |
|---|---|
| 语料入库 | 2020 / 2024 两版培养方案 PDF 解析入库（课程表 190+ / 94 门，含课程名/编码/学分/学时/学期/模块） |
| 2020 版修复 | 针对 2020 版 PDF 的字符编码错乱（数字/标点映射损坏）建立修复映射，学分/编码精确还原 |
| 检索问答 | BM25 混合检索（结构化课程行加权）+ 年级版本隔离 + 双闸门拒答 + 断言校验 + 引用卡片 |
| 成绩分析 | 跳转教务系统登录 → 从已打开的成绩单页面爬取（含课程编号）→ 课程归一 → 按模块汇总；另支持上传成绩文件 |
| 前端 | 单页 Web 界面：聊天问答（引用卡片、年级切换）+ 成绩上传分析 + 文档列表 |

## 快速开始

```bash
cd backend
pip install -r requirements.txt

# 入库两版培养方案（解析 docs/ 下 PDF）
python -m app.cli ingest-plans

# 启动服务（前端 + API）
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# 浏览器打开 http://127.0.0.1:8000/
```

> 环境变量 `DEEPSEEK_API_KEY`：配置后走真实大模型生成；未配置则降级本地 echo（仍可跑通检索/引用链路）。
>
> 「抓取成绩」功能依赖本机已安装 Tabbit 浏览器：前端「① 跳转教务系统登录」会在浏览器新标签页打开
> 南昌大学统一身份认证（`https://cas.ncu.edu.cn:8443/cas/login`），学生手动登录并进入「成绩单」页面后，
> 点击「② 抓取成绩并分析」由后端通过 Tabbit CLI 只读抽取当前成绩单表格（含课程编号）并归集。

## API

- `GET /api/health` — 健康检查
- `POST /api/chat` — 问答（`{question, grade?, session_key?}`）
- `GET /api/credit/config` — 成绩分析前端配置（教务系统登录地址）
- `POST /api/credit/scrape` — 从浏览器中已打开的教务系统成绩单页面爬取并归集分析
- `POST /api/credit/analyze` — 成绩分析（备用：上传 CSV/Excel/PDF/Word 成绩单）
- `GET /api/documents` — 已入库方案列表
- `POST /api/admin/ingest` — 上传新培养方案入库

## 目录结构

```
backend/
├── app/
│   ├── main.py            # FastAPI 装配 + 静态前端
│   ├── cli.py             # seed / ingest-plans / ask
│   ├── api/routes.py      # chat / credit / documents / ingest
│   ├── core/              # 配置、prompts、pipeline 编排、ingest
│   ├── db/models.py       # SQLAlchemy 模型
│   ├── modules/
│   │   ├── parser/        # PDF/DOCX 解析 + legacy 2020 修复 + 模块追踪
│   │   ├── chunker/       # 课程表行级切片
│   │   ├── query/         # 意图判别 + 课程归一
│   │   ├── retriever/     # BM25 + chunk_type 加权
│   │   ├── gatekeeper/    # 双闸门拒答
│   │   ├── generator/     # DeepSeek 生成
│   │   ├── verifier/      # 断言校验（数字回溯 / subtotal_misuse）
│   │   ├── credit/        # 成绩分析（归一 + 模块汇总）
│   │   └── session/       # 会话管理
│   ├── providers/llm.py   # DeepSeek + echo 降级
│   └── schemas/
├── static/index.html      # 前端单页
├── tests/                 # pytest
└── requirements.txt
```

## 测试

```bash
cd backend
python -m pytest tests/ -v
```

## 已知待办（TODO）

- [ ] 向量嵌入 / 重排接入（需 Embedding/Rerank API）
- [ ] 指代改写（多轮追问上下文）
- [ ] 模块要求学分（基线）建档与差值计算（当前 gap 输出 null，R2 降级）
- [ ] 前端流式输出（SSE）、管理后台（上传/人工修正）
- [ ] 测试集构建与评测（120 题，方案 §8）
- [ ] Docker Compose 一键部署
