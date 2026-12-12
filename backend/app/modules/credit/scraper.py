"""教务系统成绩单爬虫：通过 Tabbit CLI 读取浏览器中已打开的教务系统页面。

与前端协作的流程：
1. 前端「跳转登录」打开 CAS 登录页，学生手动登录后在融合门户点击进入「教务系统」；
2. 前端「抓取成绩」调用本模块：diagnose 定位教务系统（jwpt.ncu.edu.cn）标签页 →
   claim → 导航到「课程成绩查询」页 → 点击「查询」加载数据 → 抽取所有表格；
3. 表格矩阵交给 CreditAnalyzer.rows_from_tables 解析，再按课程编号归集模块。

说明：登录（含验证码/密码）始终由学生在浏览器中完成，本模块不接触凭证，
只读取用户已经打开的页面，且仅做只读抽取。
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

from app.core.config import get_settings


class ScrapeError(RuntimeError):
    """爬取过程中的可预期错误（message 可直接展示给前端）。"""


# 识别「教务系统成绩单」标签页的关键词（命中越多越优先）
_JW_KEYWORDS = [
    "成绩", "成绩单", "我的成绩", "课程成绩", "教务", "培养方案",
    "jwpt", "jsxsd", "jw", "xs", "xscj", "grade", "score", "ncu", "强智", "正方",
]

# 排除的标签页特征：本系统自身、纯登录页、Tabbit 会话页
_EXCLUDE_SUBSTR = ["127.0.0.1", "localhost", "cas.ncu.edu.cn:8443/cas/login", "web.tabbit.com"]

_TASK = "ncu-credit-scrape"

# 在教务系统标签页中：导航到「课程成绩查询」页 → 点「查询」加载数据 →
# 抽取所有 frame（含跨域 iframe）中的表格，返回 {url, title, tables}。
# __CJ_URL__ 由调用方替换为 settings.jw_cjcx_url。
_SCRAPE_JS = r"""
const cjUrl = __CJ_URL__;
const current = page.url();
// 不在成绩查询页时直接导航过去（教务系统 session cookie 随导航保留）
if (!current.includes('jwpt.ncu.edu.cn') || !current.includes('cjcx_frm')) {
  await page.goto(cjUrl, {waitUntil: 'domcontentloaded', timeout: 60000});
  await page.waitForTimeout(1500);
}
// 成绩数据需要点击「查询」按钮后才会加载
await page.evaluate(() => {
  const btns = Array.from(document.querySelectorAll('button, input[type=button], input[type=submit], a'));
  const target = btns.find((b) => ((b.textContent || '').trim() === '查询') || ((b.value || '') === '查询'));
  if (target) target.click();
});
// 等待结果表格出现（最多 6 秒）
try {
  await page.waitForFunction(() => {
    const tbs = Array.from(document.querySelectorAll('table'));
    return tbs.some((tb) => tb.querySelectorAll('tr').length > 1);
  }, {timeout: 6000});
} catch (e) {}
await page.waitForTimeout(800);

const tables = [];
for (const fr of page.frames()) {
  try {
    const extracted = await fr.evaluate(() => {
      return Array.from(document.querySelectorAll('table')).map((tb) =>
        Array.from(tb.querySelectorAll('tr')).map((tr) =>
          Array.from(tr.querySelectorAll('th,td')).map((c) =>
            (c.textContent || '').replace(/\s+/g, ' ').trim()
          )
        )
      );
    });
    tables.push(...extracted);
  } catch (e) {}
}
return { url: page.url(), title: await page.title(), tables };
"""


def _find_tabbit_cli() -> Path:
    settings = get_settings()
    if settings.tabbit_cli:
        p = Path(settings.tabbit_cli)
        if p.exists():
            return p
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local) / "Tabbit" / "LocalAgent" / "bin" / "tabbit-cli.exe",
        Path(local) / "Tabbit Browser" / "User Data" / "LocalAgent" / "bin" / "tabbit-cli.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    raise ScrapeError("未找到 tabbit-cli，请确认已安装 Tabbit 浏览器")


def _parse_json(text: str):
    """从 CLI 输出中提取第一个合法 JSON（兼容 stderr 上的实例 ID 提示行）。"""
    text = (text or "").strip()
    if not text:
        return None
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch in "{[":
            try:
                obj, _ = decoder.raw_decode(text[i:])
                return obj
            except json.JSONDecodeError:
                continue
    return None


def _run_cli(args: list[str], stdin_text: str | None = None, timeout_s: int = 60) -> dict:
    cli = _find_tabbit_cli()
    try:
        proc = subprocess.run(
            [str(cli), *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
    except FileNotFoundError as e:
        raise ScrapeError(f"无法执行 tabbit-cli：{e}") from e
    except subprocess.TimeoutExpired as e:
        raise ScrapeError("tabbit-cli 执行超时，请重试") from e

    out = proc.stdout or ""
    err = proc.stderr or ""
    data = _parse_json(out)
    if data is None:
        data = _parse_json(err)
    if data is None:
        raise ScrapeError(f"tabbit-cli 返回异常（无法解析）：{(err or out).strip()[:400]}")
    return data


def _collect_tabs(data: dict) -> list[dict]:
    """从 diagnose 输出中收集所有标签页（available / claimed / owned）。"""
    tabs: dict[int, dict] = {}

    def add(tab):
        if isinstance(tab, dict) and tab.get("tabId") is not None:
            tabs[tab["tabId"]] = tab

    avail = data.get("available") or {}
    for t in avail.get("tabs") or []:
        add(t)
    for g in avail.get("groups") or []:
        for t in g.get("tabs") or []:
            add(t)
    for c in data.get("claimed") or []:
        for t in c.get("tabs") or []:
            add(t)
        for g in c.get("groups") or []:
            for t in g.get("tabs") or []:
                add(t)
    owned = data.get("owned") or {}
    for t in owned.get("tabs") or []:
        add(t)
    for g in owned.get("groups") or []:
        for t in g.get("tabs") or []:
            add(t)
    return list(tabs.values())


def _pick_tab(tabs: list[dict]) -> dict:
    """从所有标签页中挑选最可能的教务系统成绩单页面。"""
    candidates: list[tuple[int, dict]] = []
    for t in tabs:
        url = (t.get("url") or "").lower()
        if any(x in url for x in _EXCLUDE_SUBSTR):
            continue
        title = (t.get("title") or "").lower()
        hay = f"{url} {title}"
        score = sum(1 for k in _JW_KEYWORDS if k.lower() in hay)
        # 教务系统主站强加权，避免与门户/知网等 ncu 子域混淆
        if get_settings().jw_host in url:
            score += 10
        candidates.append((score, t))

    if not candidates:
        raise ScrapeError(
            "未在浏览器中找到教务系统页面，请先在融合门户点击进入「教务系统」后再抓取"
        )

    # 分数降序；同分优先当前窗口选中的标签页
    candidates.sort(key=lambda x: (-x[0], not bool(x[1].get("active"))))
    best_score, best = candidates[0]
    if best_score == 0 and len(candidates) > 1:
        names = [c[1].get("title") or c[1].get("url") for c in candidates]
        raise ScrapeError(
            "无法确定哪个是成绩单页面，请关闭无关页面后重试；"
            f"当前候选：{names}"
        )
    return best


def _read_nodejs_value(data: dict):
    """读取 nodejs 命令的返回值（内联 value 或结果文件）。"""
    status = data.get("status")
    if status in ("queued", "running"):
        req_id = (data.get("result") or {}).get("requestId")
        if req_id:
            for _ in range(6):
                data = _run_cli(
                    ["receipt", "--task", _TASK, "--request-id", str(req_id), "--wait-ms", "20000"]
                )
                if data.get("status") not in ("queued", "running"):
                    break
        status = data.get("status")

    if status != "succeeded":
        result = data.get("result") or {}
        err = result.get("error") or result.get("errorCode") or data.get("error")
        raise ScrapeError(f"tabbit-cli 执行失败：{str(err)[:400]}")

    result = data.get("result") or {}
    if result.get("path"):
        p = Path(result["path"])
        if not p.exists():
            raise ScrapeError("爬取结果文件缺失，请重试")
        return json.loads(p.read_text(encoding="utf-8"))
    return result.get("value")


def scrape_transcript() -> dict:
    """定位并抽取教务系统成绩单页面，返回 {url, title, tables}。"""
    data = _run_cli(["diagnose"])
    if not data.get("ok"):
        err = (data.get("error") or {}).get("message") or json.dumps(data, ensure_ascii=False)
        raise ScrapeError(f"无法连接 Tabbit 浏览器：{str(err)[:300]}（请确认浏览器已启动）")

    tabs = _collect_tabs(data)
    tab = _pick_tab(tabs)
    if get_settings().jw_host not in (tab.get("url") or "").lower():
        raise ScrapeError(
            "请先在融合门户中点击进入「教务系统」，打开成绩查询页后再点抓取"
        )
    req_id = f"scrape-{uuid.uuid4().hex[:8]}"
    js = _SCRAPE_JS.replace("__CJ_URL__", json.dumps(get_settings().jw_cjcx_url))
    try:
        result = _run_cli(
            [
                "nodejs", "--task", _TASK, "--request-id", req_id,
                "--claim", f"tab:{tab['tabId']}", "--timeout-ms", "90000",
            ],
            stdin_text=js,
            timeout_s=120,
        )
        return _read_nodejs_value(result)
    finally:
        # 释放标签页所有权（页面本身保持打开）
        try:
            _run_cli(["finish", "--task", _TASK])
        except ScrapeError:
            pass
