"""Smoke test: voice query param populates search field without widget errors."""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from streamlit.testing.v1 import AppTest


def main() -> None:
    at = AppTest.from_file(os.path.join(ROOT, "src", "app.py")).run(timeout=30)
    assert not at.exception, f"startup failed: {list(at.exception)}"

    at.query_params["voice_input"] = "search flipkart for wireless mouse"
    at.run(timeout=30)
    assert not at.exception, f"voice query failed: {list(at.exception)}"

    goal = at.session_state["algo_browse_goal"]
    assert "wireless mouse" in goal.lower() or "flipkart" in goal.lower(), goal
    print("PASS: voice_input query param -> algo_browse_goal:", goal[:80])


if __name__ == "__main__":
    main()
