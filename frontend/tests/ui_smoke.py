"""Run with Python Playwright against a local Vite server. All API calls use fixtures."""
import os
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

BASE = os.getenv("UI_BASE", "http://127.0.0.1:5187")
ROUTES = ["/login", "/register", "/", "/credit", "/admin/documents",
          "/admin/documents/1", "/admin/baselines", "/admin/index", "/admin/eval", "/admin/users"]


def respond(route):
    path = urlsplit(route.request.url).path
    data = {
        "/api/auth/me": {"user": {"id": 1, "username": "Test", "role": "super_admin",
                                  "default_major": "软件工程", "default_enrollment_ym": "2024-09"},
                         "available_majors": ["软件工程"]},
        "/api/health": {"status": "ok", "documents_online": 2, "chunks_embedded": 300, "chunks": 300},
        "/api/chat/sessions": [] if route.request.method == "GET" else {
            "session_key": "test", "major": "软件工程", "enrollment_ym": "2024-09",
            "grade": 2024, "available_grades": [2020, 2024], "version_rules": [],
            "created_at": "2026-01-01T00:00:00Z"},
        "/api/admin/documents/1": {"items": [], "id": 1, "title": "培养方案",
                                   "doc_code": "CS", "parse_status": "online", "parse_version": 1},
        "/api/admin/auth/users": {"items": [], "total": 0},
        "/api/eval/runs": {"items": [], "eval_cases_count": 0},
        "/api/credit/latest": {"summary": None, "rows": []},
    }
    route.fulfill(json=data.get(path, []))


def check_motion(page):
    page.goto(BASE + "/login")
    for label, feel, duration in [("利落", "crisp", 160), ("轻弹", "springy", 240), ("流畅", "silky", 220)]:
        page.wait_for_selector(".roles")
        page.wait_for_timeout(350)
        page.locator(".appearance").click()
        page.get_by_text(label, exact=True).click()
        page.locator("h1").click()
        page.goto(BASE + "/register")
        page.wait_for_selector(".roles")
        assert page.locator("html").get_attribute("data-motion-feel") == feel
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--dur-base').trim()") == f"{duration}ms"
        for index in [1, 0, 1]:
            page.locator(".roles button").nth(index).click()
            page.wait_for_timeout(100)
        page.wait_for_timeout(850)
        check_thumb(page)
        page.goto(BASE + "/login")
    page.emulate_media(reduced_motion="reduce")
    page.locator(".roles button").last.click()
    check_thumb(page)
    page.emulate_media(reduced_motion="no-preference")
    page.wait_for_timeout(350)
    page.locator(".appearance").click()
    page.locator(".theme-line .el-switch").click()
    page.wait_for_selector("html.dark")
    page.wait_for_timeout(500)
    page.reload()
    page.wait_for_selector("html.dark .roles")
    page.wait_for_timeout(350)
    page.locator(".appearance").click()
    page.locator(".theme-line .el-switch").click()
    page.wait_for_selector("html:not(.dark)")


def check_thumb(page):
    thumb = page.locator(".thumb").bounding_box()
    active = page.locator('.roles button[aria-pressed="true"]').bounding_box()
    assert all(abs(thumb[k] - active[k]) < 1 for k in ("x", "width")), (thumb, active)


def check_navigation(page):
    page.emulate_media(reduced_motion="no-preference")
    for path, nav in [("/", ".primary-nav"), ("/admin/documents", ".subnav-links")]:
        page.goto(BASE + path)
        page.wait_for_selector(nav + " a.active")
        page.wait_for_timeout(400)
        samples = page.locator(nav).evaluate("""async nav => {
          const line = nav.querySelector('.nav-rail')
          const frames = []
          nav.querySelectorAll('a')[1].click()
          const start = performance.now()
          do {
            await new Promise(requestAnimationFrame)
            const view = document.querySelector('.page-enter-active')
            frames.push([line.getBoundingClientRect().x, view ? +getComputedStyle(view).opacity : 1])
          } while (performance.now() - start < 1200)
          return frames
        }""")
        moving = len(set(round(x, 2) for x, _ in samples))
        fading = sum(0 < opacity < 1 for _, opacity in samples)
        print(nav, moving, "positions,", fading, "intermediate page frames", flush=True)
        assert moving >= 3 and fading >= 2
        for index in (0, 1, 0):
            page.locator(nav + " a").nth(index).click()
            page.wait_for_timeout(100)
        page.wait_for_timeout(900)
        line = page.locator(nav + " .nav-rail").bounding_box()
        active = page.locator(nav + " a.active").bounding_box()
        assert all(abs(line[k] - active[k]) < 1 for k in ("x", "width")), (line, active)
        assert page.locator(".app-main > *").count() == 1


with sync_playwright() as engine:
    browser = engine.chromium.launch()
    page = browser.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" or "hydration" in msg.text.lower() or "Failed to resolve component" in msg.text else None)
    page.route(BASE + "/api/**", respond)
    check_motion(page)
    page.add_init_script("""if (!['/login','/register'].includes(location.pathname))
      sessionStorage.setItem('crag_access_token','ui-test')
      else sessionStorage.removeItem('crag_access_token')""")
    check_navigation(page)
    for width in (390, 1366, 1440, 320, 768, 1024):
        page.set_viewport_size({"width": width, "height": 844})
        for path in ROUTES:
            page.goto(BASE + path)
            page.wait_for_selector(".app-main > *", state="attached")
            page.wait_for_timeout(200)
            assert urlsplit(page.url).path == path, page.url
            assert "undefined" not in page.locator("body").inner_text(), path
            overflow = page.evaluate("""[document.documentElement,document.querySelector('.app-main')]
                .map(el => el.scrollWidth - el.clientWidth)""")
            if max(overflow) > 0:
                errors.append((width, path, overflow))
            if path == "/" and width <= 760:
                page.locator(".sidebar-toggle").click()
                assert page.locator(".chat-sidebar").is_visible()
                page.locator(".chat-stage").wait_for(state="hidden")
                page.locator(".sidebar-toggle").click()
                page.locator(".chat-sidebar").wait_for(state="hidden")
                assert page.locator(".chat-stage").is_visible()
            if os.getenv("UI_SHOTS") and width in (390, 1440):
                page.screenshot(path=f"frontend/node_modules/{width}-{path.replace('/', '_')}.png")
        print(width, len(ROUTES), "routes", errors, flush=True)
    browser.close()
    assert not errors, errors
