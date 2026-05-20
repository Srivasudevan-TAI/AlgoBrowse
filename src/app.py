"""
AlgoBrowse — Streamlit front-end for live visible browser automation (Playwright + CrewAI).

CrewAI / tool code is marshalled onto a dedicated ThreadPoolExecutor (`browser_crew`) so
heavy Playwright work does not run on the Streamlit script thread.

Step callbacks still re-attach ScriptRunContext because agents may emit events from
worker threads inside the executor.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

import streamlit as st
from dotenv import load_dotenv

from streamlit.runtime.scriptrunner import (
    ScriptRunContext,
    add_script_run_ctx,
    get_script_run_ctx,
)
from streamlit.runtime.scriptrunner_utils.script_run_context import SCRIPT_RUN_CONTEXT_ATTR_NAME

load_dotenv()

from browser_crew import submit_visual_browser_kickoff


def _stringify_tool_input(tool_input: Any) -> str:
    if tool_input is None:
        return ""
    if isinstance(tool_input, str):
        return tool_input.strip()
    try:
        return json.dumps(tool_input, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(tool_input)


def _render_step_updates(step_output: Any) -> None:
    """Streamlit-safe UI assuming the current thread already has ScriptRunContext."""
    thought = getattr(step_output, "thought", None)
    log_text = getattr(step_output, "log", None) or getattr(step_output, "text", None)

    if thought:
        st.markdown(f"🤖 **Agent thought:** {thought}")
    elif log_text:
        st.markdown(f"🤖 **Agent thought:** {str(log_text)[:280]}")
    else:
        st.markdown("🤖 **Agent thought:** Processing…")

    tool_name = getattr(step_output, "tool", None)
    tool_input = getattr(step_output, "tool_input", None)

    if tool_name:
        st.markdown("**Tool call**")
        st.code(f"{tool_name}({_stringify_tool_input(tool_input)})", language="text")
    else:
        finish_values = getattr(step_output, "return_values", None)
        if finish_values:
            st.markdown("**Agent finished this turn**")
            st.json(
                finish_values
                if isinstance(finish_values, dict)
                else {"output": finish_values}
            )
        else:
            st.markdown("**Agent step**")

    if log_text and not thought:
        with st.expander("Raw reasoning (optional)", expanded=False):
            st.text(str(log_text))


def make_st_step_callback(streamlit_parent_ctx: ScriptRunContext | None):
    """Build a callback that re-attaches the main Streamlit context on worker threads."""

    def st_step_callback(step_output: Any) -> None:
        if streamlit_parent_ctx is None:
            return
        thread = threading.current_thread()
        previous_ctx = getattr(thread, SCRIPT_RUN_CONTEXT_ATTR_NAME, None)
        try:
            add_script_run_ctx(thread=thread, ctx=streamlit_parent_ctx)
            _render_step_updates(step_output)
        finally:
            if previous_ctx is None:
                if hasattr(thread, SCRIPT_RUN_CONTEXT_ATTR_NAME):
                    delattr(thread, SCRIPT_RUN_CONTEXT_ATTR_NAME)
            else:
                setattr(thread, SCRIPT_RUN_CONTEXT_ATTR_NAME, previous_ctx)

    return st_step_callback


_VOICE_QUERY_KEY = "voice_input"


def _apply_voice_query_param() -> None:
    """Apply voice transcript from URL before any widgets mount (avoids session_state conflicts)."""
    spoken = st.query_params.get(_VOICE_QUERY_KEY)
    if not spoken or not str(spoken).strip():
        return

    text = str(spoken).strip()
    if text != st.session_state.get("algo_browse_goal", ""):
        st.session_state.algo_browse_goal = text

    del st.query_params[_VOICE_QUERY_KEY]
    st.rerun()


def _voice_mic_html(mount_id: str) -> str:
    """Web Speech API control embedded via st.html (not sandboxed — microphone works)."""
    return f"""
<div id="{mount_id}" class="algobrowse-voice-wrap">
  <button type="button" class="algobrowse-voice-btn" title="Click to speak your search goal" aria-label="Voice search">
    <span class="algobrowse-voice-icon">🎤</span>
  </button>
  <p class="algobrowse-voice-status">Tap to speak</p>
</div>
<style>
  .algobrowse-voice-wrap {{
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: flex-start;
    padding-top: 1.85rem;
    gap: 0.25rem;
    min-width: 4.5rem;
  }}
  .algobrowse-voice-btn {{
    width: 3rem;
    height: 3rem;
    border-radius: 50%;
    border: 2px solid #ff4b4b;
    background: #ffffff;
    color: #ff4b4b;
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    box-shadow: 0 2px 8px rgba(255, 75, 75, 0.22);
  }}
  .algobrowse-voice-btn:hover {{ transform: scale(1.04); }}
  .algobrowse-voice-btn.listening {{
    background: #ff4b4b;
    color: #fff;
    animation: algobrowse-pulse 1.2s ease-in-out infinite;
  }}
  @keyframes algobrowse-pulse {{
    0%, 100% {{ box-shadow: 0 0 0 0 rgba(255, 75, 75, 0.4); }}
    50% {{ box-shadow: 0 0 0 9px rgba(255, 75, 75, 0); }}
  }}
  .algobrowse-voice-status {{
    margin: 0;
    font-size: 0.7rem;
    color: #6b7280;
    text-align: center;
    max-width: 5.5rem;
    line-height: 1.15;
    min-height: 2.2em;
  }}
  .algobrowse-voice-icon {{ font-size: 1.25rem; }}
</style>
<script>
(function () {{
  const root = document.getElementById("{mount_id}");
  if (!root || root.dataset.bound === "1") return;
  root.dataset.bound = "1";

  const btn = root.querySelector(".algobrowse-voice-btn");
  const statusEl = root.querySelector(".algobrowse-voice-status");
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

  function sendTranscript(text) {{
    const cleaned = (text || "").trim();
    if (!cleaned) return;
    const url = new URL(window.location.href);
    url.searchParams.set("{_VOICE_QUERY_KEY}", cleaned);
    window.location.assign(url.toString());
  }}

  if (!SpeechRecognition) {{
    statusEl.textContent = "Voice not supported here.";
    btn.disabled = true;
    return;
  }}

  const recognition = new SpeechRecognition();
  recognition.continuous = false;
  recognition.interimResults = true;
  recognition.lang = "en-IN";
  recognition.maxAlternatives = 1;

  let listening = false;
  let finalTranscript = "";

  function setListening(active) {{
    listening = active;
    btn.classList.toggle("listening", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  }}

  btn.addEventListener("click", function () {{
    if (listening) {{
      recognition.stop();
      return;
    }}
    finalTranscript = "";
    statusEl.textContent = "Listening…";
    setListening(true);
    try {{
      recognition.start();
    }} catch (err) {{
      setListening(false);
      statusEl.textContent = "Mic busy — tap again.";
    }}
  }});

  recognition.onresult = function (event) {{
    let interim = "";
    let final = "";
    for (let i = event.resultIndex; i < event.results.length; i++) {{
      const chunk = event.results[i][0].transcript;
      if (event.results[i].isFinal) final += chunk;
      else interim += chunk;
    }}
    if (final) finalTranscript += final;
    statusEl.textContent = (interim || finalTranscript || "Listening…").trim();
  }};

  recognition.onerror = function (event) {{
    setListening(false);
    if (event.error === "not-allowed") {{
      statusEl.textContent = "Allow microphone access.";
    }} else if (event.error === "no-speech") {{
      statusEl.textContent = "No speech heard.";
    }} else {{
      statusEl.textContent = "Voice error: " + event.error;
    }}
  }};

  recognition.onend = function () {{
    setListening(false);
    const text = finalTranscript.trim();
    if (text) {{
      statusEl.textContent = "Sending…";
      sendTranscript(text);
    }} else {{
      statusEl.textContent = "Tap to speak";
    }}
  }};
}})();
</script>
"""


def render_voice_mic_control() -> None:
    """Render inline mic button (transcript returns on next run via query param)."""
    mount_id = f"algobrowse-voice-{st.session_state.get('_voice_mount', 0)}"
    st.html(
        _voice_mic_html(mount_id),
        unsafe_allow_javascript=True,
    )


def enforce_two_line_summary(text: str, *, soft_char_cap: int = 320) -> str:
    """Hard-cap UI rendering to product spec (two textual lines maximum)."""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    clipped = lines[:2] if lines else [text.strip() or "—"]
    out = "\n".join(clipped).strip()
    if len(out) > soft_char_cap:
        head = clipped[0][: soft_char_cap // 2] if clipped else ""
        tail = clipped[1][: soft_char_cap // 2] if len(clipped) > 1 else ""
        parts = [p for p in (head, tail) if p]
        out = "\n".join(parts) if parts else out[:soft_char_cap]
        out += " …"
    return out


st.set_page_config(
    page_title="AlgoBrowse",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
      .algobrowse-hero-title {
        font-family: "Segoe UI", "Inter", system-ui, -apple-system, sans-serif;
        font-size: 2rem;
        font-weight: 600;
        letter-spacing: -0.03em;
        color: #0f172a;
        margin: 0 0 0.35rem 0;
        line-height: 1.2;
      }
      .algobrowse-hero-sub {
        font-family: "Segoe UI", "Inter", system-ui, -apple-system, sans-serif;
        font-size: 0.95rem;
        font-weight: 400;
        color: #64748b;
        margin: 0 0 1rem 0;
      }
    </style>
    <h1 class="algobrowse-hero-title">AlgoBrowse</h1>
    <p class="algobrowse-hero-sub">Autonomous visual web navigation</p>
    """,
    unsafe_allow_html=True,
)

if "algo_browse_goal" not in st.session_state:
    st.session_state.algo_browse_goal = ""
if "_voice_mount" not in st.session_state:
    st.session_state._voice_mount = 0

_apply_voice_query_param()

search_col, mic_col = st.columns([11, 1], gap="small", vertical_alignment="top")

with mic_col:
    render_voice_mic_control()

with search_col:
    user_goal = st.text_input(
        "What do you want to explore on the web today?",
        placeholder=(
            'Try: "Search Amazon for the best AirPods" or '
            '"Find the latest movie trailers on YouTube"'
        ),
        key="algo_browse_goal",
    )

run = st.button("Run visible browser automation", type="primary", use_container_width=False)

if run:
    if not user_goal or not user_goal.strip():
        st.warning("Please describe what you want to explore first.")
    elif not os.getenv("OPENAI_API_KEY"):
        st.error("Missing `OPENAI_API_KEY` in your environment or `.env` file.")
    else:
        main_script_ctx = get_script_run_ctx()
        if main_script_ctx is None:
            st.warning(
                "Streamlit session context is unavailable; live step updates will be skipped."
            )
        step_callback = make_st_step_callback(main_script_ctx)

        future = submit_visual_browser_kickoff(
            user_goal.strip(),
            step_callback=step_callback,
        )

        st.divider()
        st.info(
            "A Chromium window should appear on your desktop — keep it unobstructed "
            "while the agent types and submits."
        )

        summary_text: str
        exec_error: str | None = None

        wait_timeout_s = 420

        with st.status("🛰️ Browser pool running — mirrored agent telemetry", expanded=True):
            hint = st.empty()
            hint.caption(
                "Playwright + CrewAI execute on **`browser_crew` thread pool**; "
                "Chromium stays on-screen while telemetry mirrors here."
            )

            deadline = time.monotonic() + wait_timeout_s

            try:
                while True:
                    if future.done():
                        raw = future.result()
                        summary_text = getattr(raw, "raw", None) or str(raw)
                        break
                    if time.monotonic() > deadline:
                        raise TimeoutError("Visual automation exceeded time limit.")

                    hint.caption(
                        "_Executing on **`algobrowse_playwright`** worker … "
                        "focus the Chromium window to watch keystrokes live._"
                    )
                    # Short sleep frees the interpreter between polls (UI thread stays light).
                    time.sleep(0.35)
            except (TimeoutError, Exception) as exc:  # noqa: BLE001
                exec_error = str(exc)
                summary_text = f"Automation did not finish: {exec_error}"

        st.divider()
        if exec_error:
            st.error(f"Crew/browser pool halted: `{exec_error}`")
        else:
            st.success("Live automation sweep complete.")

        clipped = enforce_two_line_summary(summary_text)

        if exec_error:
            st.markdown(clipped)
        else:
            st.markdown("##### Executive Summary (≤ 2 lines)")
            st.markdown(clipped.replace("\n", "  \n"))
