"""旧版方正 FzBookMaker PDF 的字体感知 ToUnicode 与 CFF CharString 指纹 CMap 修复模块。

职责：
    针对历史培养方案 PDF 中 FzBookMaker 子集字体 ToUnicode 缺失或映射错乱的问题，
    优先提取嵌入 CFF 字体的 CharString 字节流 SHA-256 指纹还原真实 Unicode 字符；
    若无 CFF 流可用，则退化为按子集字体名（DlFont*）查静态兜底表。

输入 / 输出：
    - 输入：PDF 文件路径、CFF 字体字节流，或 `pdfplumber` 的 Page 对象。
    - 输出：`(fontname, raw_char) -> 真实 Unicode 字符` 映射表，并原地修改 `page.chars`。

上下游调用关系：
    - 上游依赖：`pymupdf`（按需懒加载提取嵌入字体）、标准库 `hashlib`。
    - 下游调用方：`app.modules.parser.parser`、`app.modules.parser.college_splitter`。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

# CFF CharString 轮廓字节流 SHA-256[:16] -> 真实 Unicode 字符（基于南昌大学 2020 版 PDF 标定）。
# 采用轮廓哈希而非字形编码，是因为不同 PDF 子集中同一字形的 GID/编码可能漂移，而 CharString 字节稳定不变。
CFF_HASH_TO_CHAR: dict[str, str] = {
    "017ace7eda861567": "2",
    "4579510bffac8aae": "0",
    "ed25972b377664ef": "1",
    "b02fc4b256052029": "9",
    "8dab266f7cae82da": "4",
    "fa8cdfa8f5ad0699": "3",
    "63eea9620a6bab38": "5",
    "e83a8f4117bbdfb1": "7",
    "94961f258fee5c93": ".",
    "0a8ee6576d9d953a": "C",
    "a1ace42cf96519c7": "o",
    "5ab6989f85cbe1f9": "m",
    "1f217ca0df850457": "p",
    "e153c5225c19cb29": "u",
    "ec693c1fa695466c": "t",
    "c2ce63ca75b80ad5": "e",
    "e5d347b281e7b32b": "r",
    "71689197648b6ace": "a",
    "c8bd0bdfe5599abb": "g",
    "f702838cfc3545e7": "y",
    "0f51843ac80d93f6": "8",
    "fc47b514ed6fb403": "S",
    "784cdce14af68b36": "c",
    "1b1f2769b48d5c4b": "i",
    "93062dcb22245be6": "n",
    "f57e9a44f8e49631": "d",
    "94578eb06e8b4720": "T",
    "38cbf604802809dd": "h",
    "0791a202619e7705": "l",
    "7703d5692abd81ba": "6",
    "cfa4254d704b08be": "E",
    "3be8d2a1f3487e3a": "x",
    "921152acc7f0ef9b": "P",
    "cfff92c97961ef36": "j",
    "4d77a953ae8fff87": "D",
    "f74da50482a606de": "B",
    "3a9446cf0ead2914": "%",
    "b3310abda3c453f3": "+",
    "25cdf2e82b5623e8": "G",
    "79159e94a751507d": "I",
    "0db8829581ee0bad": "M",
    "ce3fd3f8890827ea": "v",
    "2205a568810fa7a1": "s",
    "7f5b82341d57e220": "f",
    "d3917791fc9690fd": "L",
    "a6325231f1cbda6b": "w",
    "81ce33eb4881b1a5": "O",
    "fd1df9927fcef134": "H",
    "23724034126e5835": "Z",
    "6cbed467b3659e1b": "X",
    "9dc6e525ae6e8212": "Y",
    "a17c58b8ed19047d": "A",
    "69265160f86d1b57": "b",
    "42f3c2944f7bb9b9": "V",
    "eff90dda02e8909f": "：",
    "1760d389555878da": "X",
    "7887a7faa5743700": "N",
    "3807d0f30c081580": "z",
    "94838f45d75252ae": "k",
    "d55abaf622b3ab3a": "J",
    "a8fff4d518f1c0e0": "W",
    "9f990794e004de25": "V",
    "f37f55b0735b4cd4": " ",
    "42b408fde171f749": "F",
    "f915734de01d9671": "q",
    "bedf67ef7706e0b7": "R",
    "d07f947098192523": "c",
    "dfc2b22c70fae732": "d",
    "a367d6e10e4fc94d": " ",
    "f4acfd29a592185b": "2",
    "5ed82fd5552843ff": "3",
    "d7f96c8ad1388fc1": "4",
    "fe2c18a3eb39de77": "5",
    "fd7f1b72d053dd4f": "6",
    "806f656fb6571ccf": "7",
    "21407dd8a761c9f4": "8",
    "817eabb7291fad06": "1",
    "86300f75659d97cb": "0",
    "cece95bb5c0bbb4d": " ",
    "19e8a950899ec15a": "《",
    "339a9c9ae148f2d8": "—",
    "8c302d7585fbbe11": "4",
    "33caa8c65f958f42": "Ⅱ",
    "0c69b9aea9e8cf9b": "（",
    "7a4dad6fc788ac5a": "）",
    "ae4aa3fb514149ba": "：",
    "d9036b65521cb7b3": "。",
    "0b4de498074ca421": "，",
    "e872567c34005ccf": "、",
    "bee832c76606ad56": "《",
    "40536423faab8637": "》",
    "ddd1a538f944bdfc": "。",
    "0977db9134323b95": "（",
    "0933e19edb8d3154": "）",
    "e82988617c407ef4": "：",
    "4786c66a4f49cca7": "，",
    "4ddcac44e2d6faab": "、",
    "73b71eb83405650c": "（",
    "0661ac21817324b8": "）",
    "93b4c37fc8847a7d": "；",
    "56a4445e1402b7c9": "”",
    "5791fb3cd404bea7": "Ⅰ",
    "4865059395a11af9": "Ⅱ",
}

# 静态兜底表：当嵌入字体不是 CFF 或无法提取字节流时，按 FzBookMaker2DlFont2 做一对一字符还原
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
    "!": "Ⅰ",
    '"': "Ⅱ",
}

FBM037_MAP: dict[str, str] = {
    "!": " ",
    '"': "《",
    "#": "—",
    "*": "0",
    "$": "4",
}


def _read_cff_index(buf: bytes, pos: int) -> tuple[list[bytes], int]:
    """读取 CFF 二进制流中的一个 INDEX 结构，返回条目字节列表与结束偏移。"""
    count = int.from_bytes(buf[pos : pos + 2], "big")
    pos += 2
    if count == 0:
        return ([], pos)
    off_size = buf[pos]
    pos += 1
    offsets = [
        int.from_bytes(buf[pos + i * off_size : pos + (i + 1) * off_size], "big")
        for i in range(count + 1)
    ]
    # CFF INDEX 的偏移量规定为 1-based，因此数据区起点需要减 1
    data_start = pos + (count + 1) * off_size - 1
    items = [buf[data_start + offsets[i] : data_start + offsets[i + 1]] for i in range(count)]
    return (items, data_start + offsets[-1])


def _parse_cff_dict(raw: bytes) -> dict[Any, list[Any]]:
    """解析 CFF TopDICT 字节流，返回 `{操作码: 操作数列表}`。"""
    out: dict[Any, list[Any]] = {}
    stack: list[Any] = []
    i = 0
    while i < len(raw):
        b0 = raw[i]
        if b0 <= 21:
            op: Any = b0
            i += 1
            # 12 为双字节转义操作码前缀，需再读取下一字节组成元组键
            if op == 12 and i < len(raw):
                op = (12, raw[i])
                i += 1
            out[op] = list(stack)
            stack.clear()
        elif b0 == 28 and i + 2 < len(raw):
            stack.append(int.from_bytes(raw[i + 1 : i + 3], "big", signed=True))
            i += 3
        elif b0 == 29 and i + 4 < len(raw):
            stack.append(int.from_bytes(raw[i + 1 : i + 5], "big", signed=True))
            i += 5
        elif 32 <= b0 <= 246:
            stack.append(b0 - 139)
            i += 1
        elif 247 <= b0 <= 250 and i + 1 < len(raw):
            stack.append((b0 - 247) * 256 + raw[i + 1] + 108)
            i += 2
        elif 251 <= b0 <= 254 and i + 1 < len(raw):
            stack.append(-(b0 - 251) * 256 - raw[i + 1] - 108)
            i += 2
        elif b0 == 30:
            # 浮点 BCD 编码操作数在 TopDICT 偏移定位中用不到，扫描至半字节 0xF 结束符后以 0.0 占位
            i += 1
            while i < len(raw) and (raw[i] & 0x0F) != 0x0F and (raw[i] >> 4) != 0x0F:
                i += 1
            i += 1
            stack.append(0.0)
        else:
            i += 1
    return out


def extract_cff_glyph_hashes(cff_bytes: bytes) -> dict[str, str]:
    """解析嵌入的 CFF Type1 字体流，返回 `{字形名: CharString SHA-256 前 16 位}`。"""
    if len(cff_bytes) < 4:
        return {}
    hdr_size = cff_bytes[2]
    # 依次跳过 Name INDEX，解析 TopDICT INDEX 与 String INDEX
    _names, pos = _read_cff_index(cff_bytes, hdr_size)
    top_dicts, pos = _read_cff_index(cff_bytes, pos)
    if not top_dicts:
        return {}
    strings, _pos = _read_cff_index(cff_bytes, pos)
    td = _parse_cff_dict(top_dicts[0])
    # TopDICT 操作码 17 指向 CharStrings INDEX，操作码 15 指向 charset 表
    if 17 not in td:
        return {}
    cset_off = int(td.get(15, [0])[0])
    cs_off = int(td[17][0])
    cstrings, _ = _read_cff_index(cff_bytes, cs_off)

    # 解析 charset 将 GID 映射到 SID（GID 0 固定为 .notdef）
    sids = [0]
    if cset_off > 2 and cset_off < len(cff_bytes):
        fmt = cff_bytes[cset_off]
        p = cset_off + 1
        if fmt == 0:
            while len(sids) < len(cstrings) and p + 1 < len(cff_bytes):
                sids.append(int.from_bytes(cff_bytes[p : p + 2], "big"))
                p += 2
        elif fmt in (1, 2):
            # format 1/2 采用区间游程压缩，区别仅在 nLeft 字段为 1 字节或 2 字节
            cb = 1 if fmt == 1 else 2
            while len(sids) < len(cstrings) and p + 2 + cb <= len(cff_bytes):
                first = int.from_bytes(cff_bytes[p : p + 2], "big")
                p += 2
                n_left = int.from_bytes(cff_bytes[p : p + cb], "big")
                p += cb
                for k in range(n_left + 1):
                    if len(sids) < len(cstrings):
                        sids.append(first + k)

    gmap: dict[str, str] = {}
    for gid in range(1, min(len(cstrings), len(sids))):
        sid = sids[gid]
        # CFF 规范规定 0..390 为标准字符串，SID >= 391 才从自定义 String INDEX 读取字形名（如 G2A）
        gname = (
            strings[sid - 391].decode("latin1")
            if sid >= 391 and (sid - 391) < len(strings)
            else f"SID{sid}"
        )
        gmap[gname] = hashlib.sha256(cstrings[gid]).hexdigest()[:16]
    return gmap


def build_pdf_font_char_map(pdf_path: Path | str) -> dict[tuple[str, str], str]:
    """扫描 PDF 中嵌入的 FzBookMaker CFF 字体，构建 `(fontname, raw_char) -> 真实字符` 映射表。"""
    import pymupdf  # lazy import

    mapping: dict[tuple[str, str], str] = {}
    doc = pymupdf.open(str(pdf_path))
    seen_xrefs: set[int] = set()
    try:
        for page in doc:
            for f in page.get_fonts(full=True):
                xref, basefont = int(f[0]), str(f[3] or "")
                # 按 xref 去重并仅处理 FzBookMaker 字体，避免重复解析大字体流
                if xref in seen_xrefs or "FzBookMaker" not in basefont:
                    continue
                seen_xrefs.add(xref)
                try:
                    _name, ext, _sub, raw_font = doc.extract_font(xref)
                except Exception:
                    continue
                if ext != "cff" or not raw_font:
                    continue
                gmap = extract_cff_glyph_hashes(raw_font)
                # 同时写入去前缀的短字体名，兼容 pdfplumber 可能剥离随机子集前缀的情况
                short_font = basefont.split("+")[-1]
                for gname, h in gmap.items():
                    true_ch = CFF_HASH_TO_CHAR.get(h)
                    # 方正子集字形名形如 Gxx，后两位为十六进制原始字符码
                    if not true_ch or not (gname.startswith("G") and len(gname) == 3):
                        continue
                    try:
                        code = int(gname[1:], 16)
                    except ValueError:
                        continue
                    raw_ch = chr(code)
                    mapping[(basefont, raw_ch)] = true_ch
                    mapping.setdefault((short_font, raw_ch), true_ch)
                    # PDF 文本提取时常把 ASCII ' / ` 转为中文/排版弯引号，需同步挂载别名
                    if code == 0x27:
                        mapping[(basefont, "\u2019")] = true_ch
                        mapping.setdefault((short_font, "\u2019"), true_ch)
                    elif code == 0x60:
                        mapping[(basefont, "\u2018")] = true_ch
                        mapping.setdefault((short_font, "\u2018"), true_ch)
    finally:
        doc.close()
    return mapping


def map_char_for_font(ch: str, fontname: str) -> str:
    """无 CFF 映射时，按 PDF 子集字体名兜底映射单个字符。"""
    # 常规汉字已能正常解码，直接跳过；仅放行易与方正编码混淆的弯引号
    if not ch or (ord(ch) >= 0x4E00 and ch not in ("\u2018", "\u2019")):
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


def repair_pdfplumber_page(
    page: Any,
    pdf_font_map: dict[tuple[str, str], str] | None = None,
) -> int:
    """原地修复 `pdfplumber.Page.chars` 中损坏的 FzBookMaker 字形文本，返回修复字符数。"""
    repaired = 0
    for ch in page.chars:
        orig = ch.get("text", "")
        fn = ch.get("fontname", "") or ""
        mapped = orig
        # 查找顺序：完整字体名 CFF 指纹 -> 去子集前缀短名 CFF 指纹 -> 字体名静态兜底表
        if pdf_font_map and "FzBookMaker" in fn:
            hit = pdf_font_map.get((fn, orig))
            if hit is None:
                hit = pdf_font_map.get((fn.split("+")[-1], orig))
            if hit is not None:
                mapped = hit
            else:
                mapped = map_char_for_font(orig, fn)
        else:
            mapped = map_char_for_font(orig, fn)
        if mapped != orig:
            ch["text"] = mapped
            repaired += 1
    return repaired


def repair_text_fallback(text: str) -> str:
    """缺乏字体元信息时的字符串兜底修复（主要用于还原数字与课程编码）。"""
    if not text:
        return text
    return "".join(FBM2_MAP.get(ch, ch) for ch in text)
