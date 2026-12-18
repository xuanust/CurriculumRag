"""Font-aware ToUnicode CMap repair for legacy FzBookMaker PDFs (e.g. 2020 edition)."""
from __future__ import annotations

from typing import Any

# Exact 1-to-1 glyph mapping for FzBookMaker2DlFont2 (digits, ASCII, course codes, English names)
FBM2_MAP: dict[str, str] = {
    '"': "0",
    "#": "1",
    "!": "2",
    "&": "3",
    "%": "4",
    "\u2019": "5",
    "'": "5",
    ">": "6",
    "(": "7",
    "5": "8",
    "$": "9",
    ")": ".",
    "E": "%",
    "F": "+",
    "W": "：",
    "\\": "J",
    "]": "W",
    "^": "V",
    "[": "k",
    "@": "x",
    "\u2018": "F",
    "`": "F",
    "2": "a",
    "U": "b",
    "7": "c",
    ":": "d",
    "0": "e",
    "L": "f",
    "3": "g",
    "<": "h",
    "8": "i",
    "B": "j",
    "=": "l",
    ",": "m",
    "9": "n",
    "+": "o",
    "-": "p",
    "a": "q",
    "1": "r",
    "K": "s",
    "/": "t",
    ".": "u",
    "J": "v",
    "N": "w",
    "4": "y",
    "Z": "z",
    "T": "A",
    "D": "B",
    "*": "C",
    "C": "D",
    "?": "E",
    "G": "G",
    "P": "H",
    "H": "I",
    "M": "L",
    "I": "M",
    "Y": "N",
    "O": "O",
    "A": "P",
    "b": "R",
    "6": "S",
    ";": "T",
    "R": "X",
    "S": "Y",
    "Q": "Z",
    "_": " ",
}

# FzBookMaker4* / FzBookMaker5* Chinese punctuation sub-fonts
FBM4_MAP: dict[str, str] = {
    "!": "（",
    '"': "）",
    "#": "：",
    "$": "。",
    "%": "，",
    "&": "、",
    "\u2019": "《",
    "'": "《",
    "(": "》",
    ")": "。",
    "*": "（",
    "+": "）",
    ",": "，",
    "-": "；",
    ".": "”",
    "\u2018": "“",
    "`": "“",
}

FBM5_MAP: dict[str, str] = {
    "\u2019": "（",
    "'": "（",
    "(": "）",
    "!": "（",
    '"': "）",
    "#": "：",
    "%": "，",
    "&": "、",
}

FBM1_BODY_MAP: dict[str, str] = {
    "!": "软",
    '"': "网",
}

FBM037_MAP: dict[str, str] = {
    "!": " ",
    '"': "《",
    "#": "—",
    "*": "0",
    "$": "4",
}


def map_char_for_font(ch: str, fontname: str) -> str:
    """Map a single character using its PDF subset font name."""
    if not ch or ord(ch) >= 0x4E00 and ch not in ("\u2018", "\u2019"):
        return ch
    fn = fontname or ""
    if "DlFont2" in fn:
        return FBM2_MAP.get(ch, ch)
    if "DlFont4" in fn:
        return FBM4_MAP.get(ch, ch)
    if "DlFont5" in fn:
        return FBM5_MAP.get(ch, ch)
    if "DlFont1" in fn and ch in FBM1_BODY_MAP:
        return FBM1_BODY_MAP[ch]
    if "DlFont3" in fn:
        if ch == '"':
            return "2"
        return FBM037_MAP.get(ch, ch)
    if "DlFont7" in fn:
        if ch == "!":
            return "Ⅱ"
        return FBM037_MAP.get(ch, ch)
    if "DlFont0" in fn:
        return FBM037_MAP.get(ch, ch)
    return ch


def repair_pdfplumber_page(page: Any) -> int:
    """Repair broken FzBookMaker glyph texts in-place on a pdfplumber Page.chars list.

    Returns the number of repaired characters.
    """
    repaired = 0
    for ch in page.chars:
        orig = ch.get("text", "")
        mapped = map_char_for_font(orig, ch.get("fontname", ""))
        if mapped != orig:
            ch["text"] = mapped
            repaired += 1
    return repaired


def repair_text_fallback(text: str) -> str:
    """Fallback string repair (primarily digits/codes) when font metadata is unavailable."""
    if not text:
        return text
    out = []
    for ch in text:
        out.append(FBM2_MAP.get(ch, ch))
    return "".join(out)
