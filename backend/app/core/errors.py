"""结构化应用异常与标准拒答文案模板（附录 B-5）。

职责：
- 定义统一映射到 API JSON 错误信封的 `AppError`；
- 集中维护问答门控与核验阶段的拒答码常量（`R_*`）及对应安全格式化模板。

输入/输出：
- 输入：错误码、提示信息、HTTP 状态码、扩展详情及模板填充参数；
- 输出：可序列化的错误信封字典或面向用户的中文拒答文案。

上下游调用关系：
- 上游：`app.main` 异常处理器、认证/管理/对话路由、`Gatekeeper`、`ChatPipeline`；
- 下游：纯标准库模块，无内部业务依赖。
"""
from __future__ import annotations

import uuid
from typing import Any


class AppError(Exception):
    """统一业务异常，映射为 §5.2 约定的 JSON 错误信封格式。"""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        detail: dict[str, Any] | None = None,
        trace_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail or {}
        self.trace_id = trace_id or uuid.uuid4().hex[:12]

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "detail": self.detail,
                "trace_id": self.trace_id,
            }
        }


# Refusal codes (§4.10)
R_NO_RECALL = "R_NO_RECALL"
R_LOW_SCORE = "R_LOW_SCORE"
R_ENTITY_UNCOVERED = "R_ENTITY_UNCOVERED"
R_VERSION_MISSING = "R_VERSION_MISSING"
R_OUT_OF_SCOPE = "R_OUT_OF_SCOPE"
R_UNSUPPORTED_NUMBER = "R_UNSUPPORTED_NUMBER"
R_UNSUPPORTED_ENTITY = "R_UNSUPPORTED_ENTITY"
R_WEAK_EVIDENCE = "R_WEAK_EVIDENCE"
R_GENERATE_FAILED = "R_GENERATE_FAILED"
R_RETRIEVE_UNAVAILABLE = "R_RETRIEVE_UNAVAILABLE"

REFUSAL_TEMPLATES: dict[str, str] = {
    R_NO_RECALL: "未能在{grade}级培养方案中检索到与「{topic}」相关的内容。已检索范围：{scope}。",
    R_LOW_SCORE: "检索到的内容与您的问题关联度较低，无法给出可靠回答。建议换一种问法，或指明具体课程/模块名称。",
    R_ENTITY_UNCOVERED: "培养方案中未收录「{entity}」这门课程，无法回答其属性。请确认课程名称是否正确。",
    R_VERSION_MISSING: "{grade}级培养方案尚未入库，当前可回答的版本为：{available}。",
    R_OUT_OF_SCOPE: "「{topic}」超出本系统能力范围（本系统只回答培养方案中有明确依据的事实性问题）。{suggestion}",
    R_UNSUPPORTED_NUMBER: "生成的答案中有数字无法在原文中核对，已停止回答以避免给出错误信息。建议直接查阅{page_hint}。",
    R_GENERATE_FAILED: "生成服务暂时不可用。以下是检索到的相关原文片段，供您直接查阅：{citations}",
    R_RETRIEVE_UNAVAILABLE: "检索服务暂时不可用（稠密与稀疏通道均异常），请稍后重试或联系管理员检查服务状态。",
}


def format_refusal_message(code: str, **kwargs: Any) -> str:
    """安全渲染附录 B-5 拒答文案模板；缺少参数时自动回退为中性默认值。"""
    tpl = REFUSAL_TEMPLATES.get(code)
    if not tpl:
        return kwargs.get("message", "无法回答该问题，请核对后重试。")
    defaults = {
        "grade": "当前",
        "topic": "该问题",
        "scope": "当前版本培养方案",
        "entity": "该课程",
        "available": "暂无可用版本",
        "suggestion": "如需选课规划或毕业资格认定，请咨询学院教务。",
        "page_hint": "对应培养方案原文",
        "citations": "暂无引用",
    }
    defaults.update({k: v for k, v in kwargs.items() if v is not None})
    return tpl.format(**defaults)
