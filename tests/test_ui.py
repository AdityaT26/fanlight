"""Browser tests for the web app. Skipped unless Playwright and Chromium are installed:

pip install playwright && python -m playwright install chromium
"""

from __future__ import annotations

import os
import socket
import threading
import time

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

import uvicorn  # noqa: E402

from fanlight.api import create_app  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def server(index, profiles, tmp_path_factory):
    from fanlight.config import Settings
    from fanlight.engine import Engine
    from fanlight.store import Store

    folder = tmp_path_factory.mktemp("ui")
    engine = Engine(
        index, profiles, store=Store(folder / "ui.db"), settings=Settings(state_dir=folder, cohorts=4)
    )
    port = _free_port()
    config = uvicorn.Config(create_app(engine), host="127.0.0.1", port=port, log_level="error")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    for _ in range(100):
        if instance.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        executable = os.environ.get("FANLIGHT_CHROME")
        try:
            instance = p.chromium.launch(executable_path=executable) if executable else p.chromium.launch()
        except Exception as exc:  # browser binary not installed
            pytest.skip(f"Chromium not available: {exc}")
        yield instance
        instance.close()


def _open(browser, url, **context):
    page = browser.new_context(**context).new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(url)
    page.wait_for_selector(".story")
    return page, errors


def test_desktop_feed_renders_and_reacts(browser, server):
    page, errors = _open(browser, server, viewport={"width": 1440, "height": 950})
    assert page.locator(".story").count() == 20
    assert page.locator(".wordmark").inner_text() == "Fanlight"
    assert page.locator("#shape .mix span").count() >= 1
    assert page.locator(".dock").is_hidden()

    page.locator(".story").nth(1).locator(".why").click()
    panel = page.locator(".story").nth(1).locator(".why-panel")
    assert panel.is_visible() and "Match" in panel.inner_text()

    page.locator("#new-reader").click()
    page.fill("input[name=name]", "Test reader")
    page.locator("#dialog-categories .chip").first.click()
    page.locator("#dialog-submit").click()
    page.wait_for_function("document.querySelector('#edition').textContent.includes('Test reader')")

    first = page.locator(".story").first.get_attribute("data-id")
    page.locator(".story").first.locator('[data-action="like"]').click()
    page.wait_for_function(f"document.querySelector('.story')?.dataset.id !== {first!r}")
    assert "1 liked" in page.locator("#reader-card").inner_text()
    assert not errors


def test_phone_layout_uses_sheets(browser, server):
    page, errors = _open(
        browser,
        server,
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        device_scale_factor=2,
    )
    assert page.locator(".dock").is_visible()
    reader_panel = page.locator("#panel-reader")
    assert not reader_panel.is_visible()
    page.locator('.dock button[data-sheet="panel-reader"]').click()
    page.wait_for_function("document.querySelector('#panel-reader').classList.contains('open')")
    page.wait_for_timeout(350)
    assert reader_panel.is_visible()
    page.locator("#scrim").click(position={"x": 20, "y": 20})
    page.wait_for_function("!document.querySelector('#panel-reader').classList.contains('open')")
    # Nothing overflows the viewport sideways.
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    assert not errors


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    from feedserver import FeedServer

    from fanlight.config import Settings
    from fanlight.engine import Engine

    folder = tmp_path_factory.mktemp("live-ui")
    with FeedServer() as feeds:
        settings = Settings(state_dir=folder, feeds_path=feeds.feeds_toml(folder / "feeds.toml"), public=True)
        engine = Engine.load(settings, source="live")
        port = _free_port()
        instance = uvicorn.Server(
            uvicorn.Config(create_app(engine), host="127.0.0.1", port=port, log_level="error")
        )
        thread = threading.Thread(target=instance.run, daemon=True)
        thread.start()
        for _ in range(100):
            if instance.started:
                break
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
        instance.should_exit = True
        thread.join(timeout=5)


def test_public_live_onboarding(browser, live_server):
    page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(live_server)
    page.wait_for_selector("#reader-dialog[open]")
    assert page.locator("#dialog-title").inner_text() == "Make your feed"
    assert "Live edition" in page.locator("#edition").inner_text()
    page.locator('#dialog-categories .chip:has-text("Technology")').click()
    page.locator("#dialog-submit").click()  # no name needed
    page.wait_for_selector(".story")
    assert page.locator(".story").first.locator(".headline").inner_text().startswith("Battery start-up")
    assert "ranked for You" in page.locator("#edition").inner_text()

    # Another browser starts from scratch and cannot see this reader.
    other = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True).new_page()
    other.goto(live_server)
    other.wait_for_selector("#reader-dialog[open]")
    assert other.locator("#reader-select option").count() == 0
    assert not errors


def test_demo_mode_on_a_phone(browser, server):
    """Fresh reader, topic picker, then swipes that are logged and change the ranking."""
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(server)
    page.wait_for_selector(".story")
    page.click(".demo-switch")
    page.wait_for_selector("#topics .chip")
    assert page.locator("#start").is_disabled()
    page.locator("#topics .chip", has_text="Sports").click()
    page.click("#start")
    page.wait_for_selector("#hint:not([hidden])")
    page.click("#hint-ok")
    page.wait_for_selector("#deck .card")

    def title() -> str:
        return page.locator("#deck .card .card-title").inner_text()

    def wait_new(old: str) -> None:
        page.wait_for_function(
            "t => { const c = document.querySelector('#deck .card:not(.leaving) .card-title');"
            " return c && c.textContent !== t; }",
            arg=old,
        )

    seen = [title()]
    box = page.locator("#deck .card").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 200, y, steps=6)
    page.mouse.up()  # a drag to the right is a like
    wait_new(seen[-1])
    for button in ("#btn-pass", "#btn-skip", "#btn-like"):
        seen.append(title())
        page.click(button)
        wait_new(seen[-1])
    assert len(set(seen)) == len(seen)  # every card is a new story
    assert page.locator("#tally").inner_text().startswith("4 seen: 2 liked, 1 not for me, 1 skipped")
    assert page.locator("#learning-list li").count() >= 1
    assert page.locator("#deck .card img").evaluate("img => img.complete && img.naturalWidth > 0")

    page.locator("#deck .card").click()  # a tap opens the story
    page.wait_for_selector("#sheet:not([hidden]) .bar")
    page.wait_for_timeout(350)
    cdp = context.new_cdp_session(page)

    def pull(distance: float, steps: int, pause_ms: int) -> None:
        y0 = page.locator("#sheet").bounding_box()["y"] + 150
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 200, "y": y0}]})
        for i in range(1, steps + 1):
            point = {"x": 200, "y": y0 + distance * i / steps}
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
            page.wait_for_timeout(pause_ms)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    pull(50, 5, 40)  # a short, slow pull springs back
    page.wait_for_timeout(450)
    assert page.locator("#sheet").is_visible()
    pull(300, 10, 20)  # pulling down from the top closes the story
    page.wait_for_selector("#sheet", state="hidden")

    saving = title()
    page.click("#btn-save")  # save it for later; the deck moves on
    wait_new(saving)
    page.click("#menu-button")
    assert page.locator("#open-saved").inner_text() == "Saved stories (1)"
    page.click("#open-saved")
    page.wait_for_selector(".saved-item")
    assert page.locator(".saved-title").inner_text() == saving
    page.click("#sheet-close")
    page.wait_for_selector("#sheet", state="hidden")
    page.click("#undo")  # undoing the save takes it off the list
    page.wait_for_function("t => document.querySelector('#deck .card-title').textContent === t", arg=saving)
    seen.append(saving)

    page.click("#break")  # a break from habits deals stories from outside the reader's topics
    page.wait_for_function("() => document.querySelector('#deck .card:not(.leaving) .badge.new')")
    assert page.locator("#break").get_attribute("aria-pressed") == "true"
    assert "On a break" in page.locator("#learning-label").inner_text()
    assert page.locator("#deck .card .badge").first.inner_text() != "Sports"
    page.click("#break")
    page.wait_for_function("() => document.querySelector('#break').getAttribute('aria-pressed') === 'false'")

    before = page.locator("#tally").inner_text()
    page.goto(server)  # demo mode stays on, and the cookie brings the same reader back
    page.wait_for_url("**/demo")
    page.wait_for_selector("#deck .card")
    assert page.locator("#welcome").is_hidden() and page.locator("#hint").is_hidden()
    assert page.locator("#learning-list li").count() >= 1
    assert page.locator("#tally").inner_text() == before
    reset = page.locator("#reset").bounding_box()
    menu = page.locator("#menu-button").bounding_box()
    assert abs((reset["x"] + reset["width"]) - (menu["x"] + menu["width"])) < 1  # right edges line up

    page.click("#reset")  # reset asks first; keeping the feed changes nothing
    page.wait_for_selector("#reset-dialog[open]")
    page.get_by_role("button", name="Keep my feed").click()
    page.wait_for_selector("#reset-dialog", state="hidden")
    assert page.locator("#deck .card").count() >= 1
    page.click("#reset")
    page.click("#reset-confirm")
    page.wait_for_selector("#topics .chip")
    assert not [c for c in context.cookies() if c["name"] == "fanlight_demo"]
    page.reload()  # a reset browser is someone new
    page.wait_for_selector("#topics .chip")
    page.click("#exit-welcome")
    page.wait_for_selector(".story")
    assert page.url.rstrip("/") == server
    assert not errors
    context.close()


def test_phone_panels_close_with_a_pull_and_the_name_field_says_what_it_wants(browser, server):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(server)
    page.wait_for_selector(".story")
    cdp = context.new_cdp_session(page)

    def pull(panel: str, distance: float) -> None:
        y0 = page.locator(panel).bounding_box()["y"] + 60
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 200, "y": y0}]})
        for i in range(1, 11):
            point = {"x": 200, "y": y0 + distance * i / 10}
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
            page.wait_for_timeout(20)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    for button, panel in (("Reader and tuning", "#panel-reader"), ("Feed shape", "#panel-shape")):
        page.get_by_role("button", name=button).click()
        page.wait_for_function(f"() => document.querySelector('{panel}').classList.contains('open')")
        page.wait_for_timeout(350)
        pull(panel, 40)  # a short pull springs back
        page.wait_for_timeout(450)
        assert page.locator(panel).evaluate("p => p.classList.contains('open')")
        pull(panel, 320)  # a long one closes it
        page.wait_for_function(f"() => !document.querySelector('{panel}').classList.contains('open')")
        page.wait_for_selector("#scrim", state="hidden")

    page.get_by_role("button", name="Reader and tuning").click()
    page.wait_for_timeout(350)
    page.check("#dial-break")  # a break from habits, with a way back
    page.wait_for_selector("#break-banner:not([hidden])")
    page.wait_for_function(
        "() => document.querySelectorAll('.story').length > 0 && !document.querySelector('#feed-list[aria-busy=true]')"
    )
    page.keyboard.press("Escape")
    page.wait_for_selector("#scrim", state="hidden")
    page.click("#end-break")
    page.wait_for_selector("#break-banner", state="hidden")
    assert not page.locator("#dial-break").is_checked()

    page.get_by_role("button", name="Reader and tuning").click()
    page.click("#new-reader")
    assert page.locator("#reader-dialog input[name=name]").get_attribute("placeholder") == "Your name"
    assert not errors
    context.close()


@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080), (2560, 1440)])
def test_demo_on_a_desktop_shows_the_story_beside_the_card(browser, server, size):
    """On a monitor the deck gets a details panel and keys, and nothing scrolls."""
    width, height = size
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(server.rstrip("/") + "/demo")
    page.locator("#topics .chip", has_text="Sports").click()
    page.click("#start")
    page.click("#hint-ok")
    page.wait_for_selector("#deck .card")
    assert page.locator("#insight").is_visible()

    def current() -> str:
        return page.locator("#deck .card:not(.leaving) .card-title").inner_text()

    assert page.locator("#insight h2").inner_text() == current()
    first = current()
    page.keyboard.press("ArrowRight")
    page.wait_for_function(
        "t => { const c = document.querySelector('#deck .card:not(.leaving) .card-title');"
        " return c && c.textContent !== t; }",
        arg=first,
    )
    assert page.locator("#insight h2").inner_text() == current()
    page.keyboard.press("s")
    assert page.locator("#insight .save-toggle").get_attribute("aria-pressed") == "true"

    sizes = page.evaluate(
        """() => ({ x: document.documentElement.scrollWidth - innerWidth,
                    y: document.documentElement.scrollHeight - innerHeight,
                    font: parseFloat(getComputedStyle(document.documentElement).fontSize) })"""
    )
    assert sizes["x"] <= 0 and sizes["y"] <= 0
    assert sizes["font"] >= 16
    assert not errors
    context.close()
