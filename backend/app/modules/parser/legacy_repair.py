"""2020 版培养方案 PDF 的字符编码修复。

背景：2020 版 PDF 的 ToUnicode CMap 损坏，导致数字/英文/标点被映射到错误字符
（汉字正常）。经系统校准（以 2024 版正常 PDF 与表格序号连续整数为锚），建立如下映射。

数字映射（表格内）：
    " (0x22) → 0    # (0x23) → 1    ! (0x21) → 2    & (0x26) → 3
    % (0x25) → 4    ' (0x2019) → 5  > (0x3E) → 6    ( (0x28) → 7
    5 (0x35) → 8    $ (0x24) → 9    ) (0x29) → .    小数点
"""
from __future__ import annotations

import re

# 数字与小数点映射（表格数字列）
DIGIT_MAP = {
    '"': "0",  # 0x22
    "#": "1",  # 0x23
    "!": "2",  # 0x21
    "&": "3",  # 0x26
    "%": "4",  # 0x25
    "’": "5",  # 0x2019
    ">": "6",  # 0x3E
    "(": "7",  # 0x28
    "5": "8",  # 0x35
    "$": "9",  # 0x24
    ")": ".",  # 0x29
}

# 正文标点映射（提升可读性；数字不在其中）
PUNCT_MAP = {
    "#": "、",
    "$": "。",
    "%": "；",
    "&": "：",
    "’": "（",
    "(": "）",
    "+": "）",
    "*": "（",
    "-": "—",
    "=": "—",
    ":": "：",
    ";": "；",
    ",": "，",
    ".": "。",
    "/": "、",
    "\\": "、",
}

# 数字字符集（用于判断一个单元格是否"纯数字"、需要整体解码）
DIGIT_CHARS = set(DIGIT_MAP.keys())


def repair_digits(text: str) -> str:
    """解码单元格内的乱码数字（学分/学时/编码/序号）。"""
    if not text:
        return text
    return "".join(DIGIT_MAP.get(ch, ch) for ch in text)


def repair_number(text: str) -> float | None:
    """解码一个乱码数字单元格为 float；无法解析返回 None。"""
    if not text:
        return None
    decoded = repair_digits(text)
    m = re.search(r"-?\d+(?:\.\d+)?", decoded)
    return float(m.group()) if m else None


def repair_text(text: str) -> str:
    """解码正文文本的乱码标点（不触碰汉字与已解码数字）。"""
    if not text:
        return text
    return "".join(PUNCT_MAP.get(ch, ch) for ch in text)


def is_legacy_document(doc_code: str, filename: str = "") -> bool:
    """判断是否 2020 版乱码 PDF。"""
    return "2020" in doc_code or "2020" in filename
