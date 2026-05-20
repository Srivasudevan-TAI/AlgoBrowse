"""Regression: second visual search after user closes Chromium."""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from dotenv import load_dotenv

load_dotenv(os.path.join(ROOT, ".env"))

import browser_crew as bc
from playwright.sync_api import sync_playwright


def test_is_running_after_browser_close() -> None:
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    ctx = browser.new_context()
    page = ctx.new_page()
    sess = bc.BrowserSession(pw, browser, ctx, page)
    assert sess.is_running is True
    browser.close()
    assert sess.is_running is False, "is_running must be False after browser.close()"
    sess.stop()
    print("PASS: is_running after browser.close")


def test_prepare_wipes_dead_session() -> None:
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    ctx = browser.new_context()
    page = ctx.new_page()
    bc._SESSION = bc.BrowserSession(pw, browser, ctx, page)
    browser.close()
    assert bc._SESSION is not None
    bc._prepare_browser_runtime_for_run()
    assert bc._SESSION is None, "_SESSION must be None after prepare on dead browser"
    print("PASS: prepare wipes dead session")


def test_two_run_browser_crew_after_close() -> None:
    goal1 = "Search Google for wireless mice"
    goal2 = "Search Google for mechanical keyboards"

    r1 = bc.run_browser_crew(goal1, slow_mo_ms=0)
    assert "LIVE VISUAL OK" in r1 or "automation" in r1.lower(), r1
    print("PASS: first run_browser_crew:", r1[:80])

    with bc._SESSION_GUARD:
        sess = bc._SESSION
        assert sess is not None
        if sess.browser and sess.browser.is_connected():
            sess.browser.close()
            time.sleep(0.5)

    assert bc._SESSION is not None
    dead = bc._SESSION
    assert dead.is_running is False, "session must read dead after manual close"

    bc._prepare_browser_runtime_for_run()
    assert bc._SESSION is None, "prepare must clear dead cache before second run"

    r2 = bc.run_browser_crew(goal2, slow_mo_ms=0)
    assert "LIVE VISUAL OK" in r2 or "automation" in r2.lower(), r2
    assert bc._SESSION is not None and bc._SESSION.is_running
    print("PASS: second run_browser_crew:", r2[:80])

    with bc._SESSION_GUARD:
        if bc._SESSION:
            bc._SESSION.stop()
            bc._SESSION = None


def test_submit_two_kickoffs_after_close() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        print("SKIP: submit_two_kickoffs (no OPENAI_API_KEY)")
        return

    g1 = "Search Google for cats"
    g2 = "Search Google for dogs"

    f1 = bc.submit_visual_browser_kickoff(g1)
    out1 = f1.result(timeout=300)
    print("kickoff 1 done")

    def _close_on_worker() -> None:
        with bc._SESSION_GUARD:
            sess = bc._SESSION
            if sess and sess.browser:
                try:
                    sess.browser.close()
                except Exception:
                    pass

    bc._get_browser_executor().submit(_close_on_worker).result(timeout=60)
    time.sleep(0.5)
    bc._prepare_browser_runtime_for_run()

    tool_msg = bc.run_visible_browser_search(g2, headless=False)
    assert "LIVE VISUAL OK" in tool_msg, tool_msg
    print("PASS: second visible search after close (worker thread):", tool_msg[:80])

    f2 = bc.submit_visual_browser_kickoff(g2)
    raw2 = f2.result(timeout=300)
    text2 = getattr(raw2, "raw", None) or str(raw2)
    assert "LIVE VISUAL OK" in text2 or "Chromium" in text2, text2[:200]
    print("PASS: second full kickoff after close")


if __name__ == "__main__":
    test_is_running_after_browser_close()
    test_prepare_wipes_dead_session()
    test_two_run_browser_crew_after_close()
    test_submit_two_kickoffs_after_close()
    print("\nAll tests passed.")
