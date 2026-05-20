"""
Live visual browser automation for AlgoBrowse.

Playwright runs inside a dedicated ThreadPoolExecutor so UI-driving code stays off the
Streamlit script thread. CrewAI tools call into Playwright synchronously on that pool
when `kickoff` is scheduled via `submit_visual_browser_kickoff`.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable
from urllib.parse import urlparse

from crewai import Agent, Crew, LLM, Task
from crewai.tools import BaseTool
from pydantic import BaseModel, Field
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------------
# Visible-session lifecycle (detach Playwright shutdown so Chromium stays usable)
# -----------------------------------------------------------------------------

_SESSION_GUARD = threading.Lock()
_SESSION_LOCK = _SESSION_GUARD  # backwards-compatible alias
_SESSION: "BrowserSession | None" = None

_EXECUTOR_LOCK = threading.Lock()
_BROWSER_EXECUTOR: ThreadPoolExecutor | None = None
_EXECUTOR_RESET_PENDING = threading.Event()


class BrowserSession:
    """Holds references to a reused visible Playwright/Chromium automation session."""

    def __init__(self, playwright: Any, browser: Any, context: Any, page: Any) -> None:
        self.playwright = playwright
        self.browser = browser
        self.context = context
        self.page = page
        self.status = "open"

    @property
    def is_running(self) -> bool:
        """Active probe — user-closed Chromium must read as not running."""
        if self.context is None or self.status == "closed":
            return False
        try:
            if self.browser is None or self.playwright is None:
                return False
            if not self.browser.is_connected():
                return False
            if self.context not in list(self.browser.contexts):
                return False

            pages = list(self.context.pages)
            if not pages:
                return False

            for page in pages:
                try:
                    if page.is_closed():
                        continue
                    # Live DOM touch — fails when the user closed the window.
                    page.evaluate("() => 1")
                    return True
                except Exception:
                    continue

            return False
        except Exception:
            return False

    def stop(self, reason: str = "") -> None:
        """Release browser + Playwright driver; mark session closed."""
        self.status = "closed"
        if reason:
            logger.info("%s — stopping discarded browser session", reason.rstrip("."))
        try:
            if self.browser is not None:
                self.browser.close()
        except Exception:
            logger.debug("browser.close() suppressed", exc_info=True)
        try:
            if self.playwright is not None:
                self.playwright.stop()
        except Exception:
            logger.debug("playwright.stop() suppressed", exc_info=True)
        finally:
            self.playwright = None
            self.browser = None
            self.context = None
            self.page = None

    def pick_work_page(self) -> Any | None:
        """Reuse first live tab or open a new one when the session is still running."""
        if not self.is_running:
            return None
        try:
            for p in list(self.context.pages):
                try:
                    if not p.is_closed():
                        self.page = p
                        return p
                except Exception:
                    continue
            self.page = self.context.new_page()
            return self.page
        except Exception:
            logger.debug("pick_work_page could not allocate a Page", exc_info=True)
            return None


def _get_browser_executor() -> ThreadPoolExecutor:
    global _BROWSER_EXECUTOR
    with _EXECUTOR_LOCK:
        if _BROWSER_EXECUTOR is None:
            _BROWSER_EXECUTOR = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="algobrowse_playwright",
            )
        return _BROWSER_EXECUTOR


def _reinit_browser_executor() -> None:
    """Shut down the worker pool and spawn a fresh single-thread executor for Playwright."""
    global _BROWSER_EXECUTOR
    with _EXECUTOR_LOCK:
        old = _BROWSER_EXECUTOR
        if old is not None:
            try:
                old.shutdown(wait=True, cancel_futures=False)
            except Exception:
                logger.debug("executor shutdown suppressed", exc_info=True)
        _BROWSER_EXECUTOR = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="algobrowse_playwright",
        )
        logger.info("Browser thread pool re-initialized after session reset.")


def _absolute_cache_wipe_locked() -> bool:
    """
    Force-clear a dead cached session. Returns True when the executor must be recycled.
    Callers must hold ``_SESSION_GUARD``.
    """
    global _SESSION
    if _SESSION is None:
        return False

    alive = False
    try:
        alive = _SESSION.is_running
    except Exception:
        alive = False

    if alive:
        return False

    logger.info(
        "Detected disconnected or manually closed browser window. Forcing a complete session reset."
    )
    try:
        _SESSION.stop()
    except Exception:
        pass
    _SESSION = None
    return True


def _on_browser_executor_thread() -> bool:
    return threading.current_thread().name.startswith("algobrowse_playwright")


def _reinit_browser_executor_if_safe() -> None:
    """Recycle the worker pool only off the Playwright worker thread (avoids self-deadlock)."""
    if _on_browser_executor_thread():
        _EXECUTOR_RESET_PENDING.set()
        return
    _EXECUTOR_RESET_PENDING.clear()
    _reinit_browser_executor()


def _apply_pending_executor_reset() -> None:
    """Main-thread hook: recycle worker pool after a worker detected a dead session."""
    if not _EXECUTOR_RESET_PENDING.is_set():
        return
    _EXECUTOR_RESET_PENDING.clear()
    _reinit_browser_executor()


def _prepare_browser_runtime_for_run() -> None:
    """Absolute reset before automation — stale session wipe + fresh executor when needed."""
    _apply_pending_executor_reset()

    reset_executor = False
    with _SESSION_GUARD:
        reset_executor = _absolute_cache_wipe_locked()

    if reset_executor:
        _reinit_browser_executor_if_safe()


def _teardown_visual_session_under_lock(reason: str) -> None:
    """Clear globals (`_SESSION = None`) and stop playback; callers must hold _SESSION_GUARD."""
    global _SESSION
    if _SESSION is None:
        return
    try:
        _SESSION.stop(reason)
    finally:
        _SESSION = None


@dataclass(frozen=True)
class _SiteProfile:
    label: str
    start_url: str
    search_selectors: tuple[str, ...]
    cookie_selectors: tuple[str, ...] = ()
    site_token: str = ""
    automation_mode: str = "retail"  # "retail" | "indian_rail"
    from_selectors: tuple[str, ...] = ()
    to_selectors: tuple[str, ...] = ()
    submit_selectors: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Domain allowlist (ALGO_BROWSE_ALLOWLIST) — env override, rail portals by default
# ---------------------------------------------------------------------------

_DEFAULT_ALLOWLIST: tuple[str, ...] = (
    "irctc.co.in",
    "www.irctc.co.in",
    "erail.in",
    "www.erail.in",
    "amazon.com",
    "www.amazon.com",
    "flipkart.com",
    "www.flipkart.com",
    "google.com",
    "www.google.com",
    "youtube.com",
    "www.youtube.com",
    "ebay.com",
    "www.ebay.com",
)


def get_allowlist_hosts() -> frozenset[str]:
    """Parse ``ALGO_BROWSE_ALLOWLIST`` or fall back to built-in defaults."""
    raw = os.getenv("ALGO_BROWSE_ALLOWLIST", "").strip()
    if raw:
        hosts = {h.strip().lower() for h in raw.split(",") if h.strip()}
    else:
        hosts = {h.lower() for h in _DEFAULT_ALLOWLIST}
    return frozenset(hosts)


def _host_from_url(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    return (parsed.netloc or "").lower()


def is_url_allowlisted(url: str) -> bool:
    host = _host_from_url(url)
    if not host:
        return False
    allow = get_allowlist_hosts()
    if host in allow:
        return True
    if host.startswith("www.") and host[4:] in allow:
        return True
    bare = host[4:] if host.startswith("www.") else host
    return f"www.{bare}" in allow


# ---------------------------------------------------------------------------
# Indian rail / travel routing
# ---------------------------------------------------------------------------

_RAIL_INTENT_WORDS: tuple[str, ...] = (
    "train",
    "trains",
    "railway",
    "railways",
    "irctc",
    "erail",
    "pnr",
    "rail",
)

# Broad state/region → major hub station (Coimbatore corridor into Kerala uses ERS).
_INDIAN_STATE_HUB_STATIONS: dict[str, tuple[str, str]] = {
    "kerala": ("Ernakulam JN", "ERS"),
    "tamil nadu": ("Chennai Central", "MAS"),
    "karnataka": ("Bangalore City", "SBC"),
    "maharashtra": ("Mumbai Central", "MMCT"),
    "delhi": ("New Delhi", "NDLS"),
    "uttar pradesh": ("Lucknow NR", "LKO"),
    "west bengal": ("Howrah JN", "HWH"),
    "gujarat": ("Ahmedabad JN", "ADI"),
    "rajasthan": ("Jaipur JN", "JP"),
    "andhra pradesh": ("Vijayawada JN", "BZA"),
    "telangana": ("Secunderabad JN", "SC"),
}

_CITY_STATION_ALIASES: dict[str, str] = {
    "coimbatore": "Coimbatore JN",
    "chennai": "Chennai Central",
    "mumbai": "Mumbai Central",
    "delhi": "New Delhi",
    "bangalore": "Bangalore City",
    "bengaluru": "Bangalore City",
    "hyderabad": "Secunderabad JN",
    "kochi": "Ernakulam JN",
    "ernakulam": "Ernakulam JN",
    "thiruvananthapuram": "Thiruvananthapuram Central",
    "trivandrum": "Thiruvananthapuram Central",
}


@dataclass(frozen=True)
class _RailJourney:
    from_station: str
    to_station: str
    destination_note: str = ""


_ERAIL_PROFILE = _SiteProfile(
    label="eRail",
    start_url="https://erail.in/",
    search_selectors=(),
    site_token="erail",
    automation_mode="indian_rail",
    from_selectors=(
        "input#txtSourceStation",
        'input[name*="source" i]',
        'input[placeholder*="From" i]',
        "input#fromStation",
    ),
    to_selectors=(
        "input#txtDestinationStation",
        'input[name*="dest" i]',
        'input[placeholder*="To" i]',
        "input#toStation",
    ),
    submit_selectors=(
        "input#btnFindTrain",
        "#btnFindTrain",
        'input[value*="Find Train" i]',
        'button:has-text("Find Train")',
        'a:has-text("Find Train")',
    ),
)

_IRCTC_PROFILE = _SiteProfile(
    label="IRCTC",
    start_url="https://www.irctc.co.in/nget/train-search",
    search_selectors=(),
    site_token="irctc",
    automation_mode="indian_rail",
    from_selectors=(
        'p-autocomplete[formcontrolname="origin"] input',
        'input[aria-label*="From" i]',
        'input[placeholder*="From" i]',
    ),
    to_selectors=(
        'p-autocomplete[formcontrolname="destination"] input',
        'input[aria-label*="To" i]',
        'input[placeholder*="To" i]',
    ),
    submit_selectors=(
        'button:has-text("Search")',
        'button.search_btn',
        'button[type="submit"]',
    ),
)


def _is_rail_intent(goal_lower: str) -> bool:
    if any(re.search(rf"\b{re.escape(w)}\b", goal_lower) for w in _RAIL_INTENT_WORDS):
        return True
    if re.search(r"\b(?:from|starting\s+from)\b", goal_lower) and re.search(
        r"\bto\b", goal_lower
    ):
        if re.search(r"\btrain", goal_lower):
            return True
    return False


def _resolve_rail_station(place: str, *, is_destination: bool) -> tuple[str, str]:
    """Map cities/states to station text suitable for autocomplete widgets."""
    raw = place.strip()
    key = raw.lower()

    if is_destination:
        for state, (hub, code) in _INDIAN_STATE_HUB_STATIONS.items():
            if re.search(rf"\b{re.escape(state)}\b", key):
                return hub, f"State «{raw}» -> hub {hub} ({code})"

    for alias, station in _CITY_STATION_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", key):
            return station, ""

    return raw.title(), ""


def parse_rail_journey(goal: str) -> _RailJourney | None:
    """Extract From/To stations; expand states like Kerala to hub stations."""
    goal_lower = goal.lower()
    if not _is_rail_intent(goal_lower):
        return None

    from_raw = to_raw = None
    patterns = (
        r"(?:check|find|search|look)\s+(?:for\s+)?trains?\s+(?:starting\s+from|from)\s+(.+?)\s+to\s+(.+?)\s*$",
        r"(?:starting\s+from|from)\s+(.+?)\s+to\s+(.+?)(?:\s*$|\s+by|\s+on|\s+via)",
        r"trains?\s+from\s+(.+?)\s+to\s+(.+?)\s*$",
    )
    for pattern in patterns:
        match = re.search(pattern, goal_lower, flags=re.I)
        if match:
            from_raw = match.group(1).strip(" .,;")
            to_raw = match.group(2).strip(" .,;")
            break

    if not from_raw or not to_raw:
        return None

    from_station, _ = _resolve_rail_station(from_raw, is_destination=False)
    to_station, dest_note = _resolve_rail_station(to_raw, is_destination=True)
    return _RailJourney(
        from_station=from_station,
        to_station=to_station,
        destination_note=dest_note,
    )


def resolve_rail_portal(goal: str) -> _SiteProfile:
    """Prefer eRail for train lookup; IRCTC when explicitly named."""
    if re.search(r"\birctc\b", goal, flags=re.I):
        return _IRCTC_PROFILE
    return _ERAIL_PROFILE


# Generic search inputs tried on every site (after site-specific selectors).
_GENERIC_SEARCH_SELECTORS: tuple[str, ...] = (
    'input[type="search"]',
    'input[name="q"]',
    'input[name="search"]',
    'input[name="query"]',
    'input[name="search_query"]',
    'input[name="field-keywords"]',
    'textarea[name="q"]',
    'input[placeholder*="Search" i]',
    'input[placeholder*="search" i]',
    'input[aria-label*="Search" i]',
    'input[aria-label*="search" i]',
    '[role="searchbox"]',
    "input#search",
    "#search-input",
)


def _merge_search_selectors(*groups: tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    merged: list[str] = []
    for group in groups:
        for sel in group:
            if sel not in seen:
                seen.add(sel)
                merged.append(sel)
    return tuple(merged)


def _profile(
    label: str,
    host: str,
    *,
    tld: str = "com",
    site_token: str,
    search_selectors: tuple[str, ...] = (),
    cookie_selectors: tuple[str, ...] = (),
) -> _SiteProfile:
    base = host.strip().lower().replace(" ", "")
    url = f"https://www.{base}.{tld}/"
    token = site_token or base
    return _SiteProfile(
        label=label,
        start_url=url,
        search_selectors=_merge_search_selectors(search_selectors, _GENERIC_SEARCH_SELECTORS),
        cookie_selectors=cookie_selectors,
        site_token=token,
    )


# Known platforms — keys are matched as whole words in the user goal (longest first).
_KNOWN_SITE_PROFILES: dict[str, _SiteProfile] = {
    "flipkart": _profile(
        "Flipkart",
        "flipkart",
        tld="com",
        site_token="flipkart",
        search_selectors=('input[name="q"]', 'input[title*="Search for"]'),
    ),
    "amazon": _profile(
        "Amazon",
        "amazon",
        site_token="amazon",
        search_selectors=(
            "input#twotabsearchtextbox",
            'input[name="field-keywords"]',
        ),
        cookie_selectors=("#sp-cc-accept", 'input#sp-cc-accept'),
    ),
    "ebay": _profile("eBay", "ebay", site_token="ebay"),
    "walmart": _profile("Walmart", "walmart", site_token="walmart"),
    "etsy": _profile("Etsy", "etsy", site_token="etsy"),
    "bestbuy": _profile("Best Buy", "bestbuy", site_token="bestbuy"),
    "target": _profile("Target", "target", site_token="target"),
    "youtube": _profile(
        "YouTube",
        "youtube",
        site_token="youtube",
        search_selectors=(
            'input[name="search_query"]',
            "yt-searchbox #search",
        ),
    ),
    "google": _profile(
        "Google",
        "google",
        site_token="google",
        search_selectors=("textarea[name='q']", "input[name='q']"),
        cookie_selectors=('button:has-text("Accept all")', 'button:has-text("I agree")'),
    ),
    "erail": _ERAIL_PROFILE,
    "irctc": _IRCTC_PROFILE,
}

_SITE_ALIAS_TO_KEY: dict[str, str] = {
    "flip kart": "flipkart",
    "you tube": "youtube",
    "best buy": "bestbuy",
}

_DEFAULT_SITE = _KNOWN_SITE_PROFILES["google"]


def _normalize_site_key(raw: str) -> str:
    return re.sub(r"[^a-z0-9]", "", raw.lower())


def build_site_profile_from_name(name: str) -> _SiteProfile:
    """Construct https://www.<name>.com/ when the user names a site we do not catalog."""
    key = _normalize_site_key(name)
    if key in _KNOWN_SITE_PROFILES:
        return _KNOWN_SITE_PROFILES[key]
    label = name.strip().title() or key.title()
    return _profile(label, key, site_token=key)


def resolve_site_from_goal(goal: str) -> _SiteProfile:
    """
    Detect an explicit target website in the user's objective.
    Indian train goals route to eRail/IRCTC; retail falls back to Google when unnamed.
    """
    goal_lower = goal.lower()

    if _is_rail_intent(goal_lower) or parse_rail_journey(goal) is not None:
        return resolve_rail_portal(goal)

    for alias, key in _SITE_ALIAS_TO_KEY.items():
        if alias in goal_lower and key in _KNOWN_SITE_PROFILES:
            return _KNOWN_SITE_PROFILES[key]

    for key in sorted(_KNOWN_SITE_PROFILES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(key)}\b", goal_lower):
            return _KNOWN_SITE_PROFILES[key]

    domain_match = re.search(
        r"\b(?:https?://)?(?:www\.)?([a-z0-9][-a-z0-9]*\.(?:com|in|org|net|co\.uk|io))\b",
        goal_lower,
    )
    if domain_match:
        host = domain_match.group(1)
        base = host.split(".")[0]
        return _profile(base.title(), base, site_token=_normalize_site_key(base))

    on_site = re.search(
        r"\b(?:on|in|from|at)\s+([a-z][a-z0-9-]{1,30})\b",
        goal_lower,
    )
    if on_site:
        token = on_site.group(1)
        if token not in ("the", "a", "an", "web", "internet", "online", "site", "store"):
            return build_site_profile_from_name(token)

    search_site = re.search(
        r"\bsearch\s+(?:for\s+)?(?:\w+\s+){0,4}(?:on|in|at|from)\s+([a-z][a-z0-9-]{1,30})\b",
        goal_lower,
    )
    if search_site:
        token = search_site.group(1)
        if token not in ("the", "a", "an", "google"):
            return build_site_profile_from_name(token)

    if "trailer" in goal_lower or "video" in goal_lower:
        return _KNOWN_SITE_PROFILES["youtube"]

    return _DEFAULT_SITE


def infer_site_profile(goal_lower: str) -> _SiteProfile:
    """Backwards-compatible wrapper."""
    return resolve_site_from_goal(goal_lower)


def extract_search_query(goal: str, site: _SiteProfile | None = None) -> str:
    """Extract product/keywords; strip explicit site names from the phrase."""
    cleaned = goal.strip()
    work = cleaned

    if site and site.site_token:
        work = re.sub(rf"\b{re.escape(site.site_token)}\b", " ", work, flags=re.I)
        work = re.sub(r"\b(?:on|in|from|at)\s+(?:the\s+)?\w+\s*$", " ", work, flags=re.I)

    work = re.sub(
        r"https?://\S+|\bwww\.\S+",
        " ",
        work,
        flags=re.I,
    )
    work = " ".join(work.split())

    patterns = (
        r"\bsearch\s+for\s+(.+?)(?:\s+(?:on|in|at|from)\s+[\w.-]+)?\s*$",
        r"\bsearch\s+(.+?)\s+(?:on|in|at|from)\s+[\w.-]+\s*$",
        r"\bfind\s+(.+?)(?:\s+(?:on|in|at)\s+[\w.-]+)?\s*$",
        r"\blook\s+for\s+(.+?)(?:\s+(?:on|in|at)\s+[\w.-]+)?\s*$",
        r"\bfor\s+(.+)$",
        r"\bsearch\s+(.+)$",
    )
    for pattern in patterns:
        match = re.search(pattern, work, flags=re.I)
        if match:
            phrase = match.group(1).strip(" .,;")
            phrase = re.sub(r"\s+(?:on|in|at|from)\s*$", "", phrase, flags=re.I).strip()
            if phrase and len(phrase) > 1:
                return phrase[:500]

    fallback = work
    fallback = re.sub(
        r"^(?:please\s+)?(?:search|find|look)\s+(?:for\s+)?",
        "",
        fallback,
        flags=re.I,
    ).strip(" .,;")
    fallback = re.sub(r"\s+(?:on|in|at|from)\s*$", "", fallback, flags=re.I).strip()
    return (fallback or cleaned)[:500]


def navigate_to_url(page, url: str) -> None:
    """Maps_to_url — always the first automation step when a target site is resolved."""
    if not is_url_allowlisted(url):
        raise ValueError(
            f"URL host not in ALGO_BROWSE_ALLOWLIST: {_host_from_url(url)}"
        )
    logger.info("navigate_to_url (Maps_to_url): %s", url)
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(500)


def _locate_first(page, selectors: tuple[str, ...], *, timeout_ms: int = 8_000):
    last_error: str | None = None
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=timeout_ms)
            return loc, None
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
    return None, last_error


def _fill_station_autocomplete(page, field, station_name: str) -> None:
    """Type a station, press Enter for suggestions, then pick the first match if shown."""
    field.click()
    field.fill("")
    page.wait_for_timeout(150)
    field.fill(station_name)
    page.wait_for_timeout(400)
    field.press("Enter")
    page.wait_for_timeout(500)
    for suggestion_sel in (
        ".ui-autocomplete li",
        ".autosuggest li",
        "[role='listbox'] [role='option']",
        "ul.typeahead li",
        "div.autocomplete-suggestion",
    ):
        try:
            opt = page.locator(suggestion_sel).first
            if opt.is_visible(timeout=1_500):
                opt.click(timeout=2_000)
                page.wait_for_timeout(300)
                return
        except Exception:
            continue


def _run_rail_search_sequence(
    page,
    browser,
    site: _SiteProfile,
    journey: _RailJourney,
    *,
    close_browser_if_search_miss: bool,
) -> tuple[bool, str | None]:
    """Maps_to_url → From/To station autocompletes → Find Trains (browser stays open)."""
    navigate_to_url(page, site.start_url)
    _dismiss_optional(page, site.cookie_selectors)

    from_box, from_err = _locate_first(page, site.from_selectors)
    to_box, to_err = _locate_first(page, site.to_selectors)
    if from_box is None or to_box is None:
        msg = (
            f"Could not find From/To fields on {site.label} "
            f"(from={from_err}, to={to_err})."
        )
        if close_browser_if_search_miss and browser.is_connected():
            try:
                browser.close()
            except Exception:
                pass
        return False, msg

    _fill_station_autocomplete(page, from_box, journey.from_station)
    _fill_station_autocomplete(page, to_box, journey.to_station)

    submit_btn, submit_err = _locate_first(page, site.submit_selectors, timeout_ms=10_000)
    if submit_btn is None:
        msg = f"Could not find «Find Trains» / Search on {site.label} ({submit_err})."
        if close_browser_if_search_miss and browser.is_connected():
            try:
                browser.close()
            except Exception:
                pass
        return False, msg

    submit_btn.click()
    page.wait_for_load_state("domcontentloaded", timeout=60_000)
    page.wait_for_timeout(3_500)
    return True, None


def _execute_site_automation(
    page,
    browser,
    site: _SiteProfile,
    goal: str,
    query: str,
    *,
    close_browser_if_search_miss: bool,
) -> tuple[bool, str | None]:
    journey = parse_rail_journey(goal)
    if site.automation_mode == "indian_rail" and journey is not None:
        return _run_rail_search_sequence(
            page,
            browser,
            site,
            journey,
            close_browser_if_search_miss=close_browser_if_search_miss,
        )
    return _run_search_sequence(
        page,
        browser,
        site,
        query,
        close_browser_if_search_miss=close_browser_if_search_miss,
    )


def _dismiss_optional(page, selectors: tuple[str, ...]) -> None:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=800):
                loc.click(timeout=2000)
                page.wait_for_timeout(300)
        except PlaywrightTimeoutError:
            continue
        except Exception:
            continue


def _locate_search_input(page, site: _SiteProfile) -> tuple[Any | None, str | None]:
    """Find the primary search field using site + generic DOM heuristics."""
    last_error: str | None = None
    for sel in site.search_selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=8_000)
            return loc, None
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            continue

    try:
        loc = page.get_by_role("searchbox").first
        loc.wait_for(state="visible", timeout=5_000)
        return loc, None
    except Exception as exc:  # noqa: BLE001
        last_error = str(exc)

    return None, last_error


def _run_search_sequence(
    page,
    browser,
    site: _SiteProfile,
    query: str,
    *,
    close_browser_if_search_miss: bool,
) -> tuple[bool, str | None]:
    """
    Drive search UI. Returns (ok, failure_note).
    Close the browser automatically on search-box misses only when
    ``close_browser_if_search_miss=True`` (ephemeral headless automation).
    """
    navigate_to_url(page, site.start_url)

    _dismiss_optional(page, site.cookie_selectors)

    search_box, last_error = _locate_search_input(page, site)
    if search_box is None:
        msg = (
            f"Could not find a search field on {site.label} ({last_error}). "
            "Try a clearer goal mentioning the site (e.g., Amazon)."
        )
        if close_browser_if_search_miss:
            try:
                if browser.is_connected():
                    browser.close()
            except Exception:
                pass
        return False, msg

    search_box.click()
    search_box.fill(query)
    page.wait_for_timeout(200)
    search_box.press("Enter")

    page.wait_for_load_state("domcontentloaded", timeout=45_000)
    page.wait_for_timeout(3500)
    return True, None


def _format_success_message(
    site: _SiteProfile,
    query: str,
    journey: _RailJourney | None,
    *,
    reused: bool,
) -> str:
    prefix = "navigated/reused" if reused else "opened"
    if journey and site.automation_mode == "indian_rail":
        hub = f" {journey.destination_note}" if journey.destination_note else ""
        return (
            f"LIVE VISUAL OK: {prefix} {site.start_url.rstrip('/')}, "
            f"From «{journey.from_station}» To «{journey.to_station}»{hub}, "
            f"clicked Find Trains on {site.label}. Chromium remains open for you."
        )
    return (
        f"LIVE VISUAL OK: {prefix} {site.start_url.rstrip('/')}, typed «{query}», "
        f"ran search on {site.label}. Chromium remains open for you."
    )


def run_browser_crew(goal: str, *, slow_mo_ms: int = 75) -> str:
    """Visible Chromium path: staleness guard, reuse surviving sessions, otherwise fresh launch."""
    global _SESSION

    # Absolute cache wipe before any reuse / launch decision.
    _prepare_browser_runtime_for_run()

    site = resolve_site_from_goal(goal)
    journey = parse_rail_journey(goal)
    if journey:
        query = f"{journey.from_station} → {journey.to_station}"
    else:
        query = extract_search_query(goal, site)
    if not query:
        return "No search query could be derived from the user goal."

    logger.info(
        "Routing goal to %s (%s) with query «%s»%s",
        site.label,
        site.start_url,
        query,
        f" ({journey.destination_note})" if journey and journey.destination_note else "",
    )

    reuse_sess: BrowserSession | None = None
    page_obj: Any | None = None

    with _SESSION_GUARD:
        holder = _SESSION
        if holder is not None:
            if holder.is_running:
                page_try = holder.pick_work_page()
                if page_try is not None:
                    reuse_sess = holder
                    page_obj = page_try
                else:
                    _teardown_visual_session_under_lock(
                        "no live tab available—user likely closed Chromium"
                    )
                    _reinit_browser_executor_if_safe()
            else:
                _teardown_visual_session_under_lock(
                    "cached session failed is_running probe before new goal"
                )
                _reinit_browser_executor_if_safe()

    pw = browser = ctx = pg = None
    try:

        if reuse_sess is not None and page_obj is not None:
            page_obj.set_default_timeout(45_000)
            try:
                ok, err = _execute_site_automation(
                    page_obj,
                    reuse_sess.browser,
                    site,
                    goal,
                    query,
                    close_browser_if_search_miss=False,
                )
            except Exception as reuse_exc:  # noqa: BLE001
                logger.info(
                    "Reuse path failed (%s); forcing fresh Chromium launch.",
                    reuse_exc,
                )
                with _SESSION_GUARD:
                    _teardown_visual_session_under_lock("reuse automation exception")
                _reinit_browser_executor_if_safe()
                ok, err = False, str(reuse_exc)

            if ok:
                with _SESSION_GUARD:
                    cur = _SESSION
                    if cur is reuse_sess:
                        reuse_sess.page = page_obj

                logger.info(
                    "Visual automation complete. Leaving browser window open for user interaction."
                )
                return _format_success_message(site, query, journey, reused=True)

            with _SESSION_GUARD:
                _teardown_visual_session_under_lock("reuse search sequence failed")
            _reinit_browser_executor_if_safe()

        pw = sync_playwright().start()
        browser = pw.chromium.launch(
            headless=False,
            slow_mo=slow_mo_ms,
            args=("--disable-blink-features=AutomationControlled",),
        )
        ctx = browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        pg = ctx.new_page()
        pg.set_default_timeout(45_000)

        ok, err = _execute_site_automation(
            pg,
            browser,
            site,
            goal,
            query,
            close_browser_if_search_miss=False,
        )
        if not ok:
            try:
                pw.stop()
            except Exception:
                logger.debug(
                    "playwright.stop() after failed visible launch suppressed",
                    exc_info=True,
                )
            finally:
                with _SESSION_GUARD:
                    sess = _SESSION
                    if (
                        sess is not None
                        and isinstance(sess, BrowserSession)
                        and sess.browser is browser
                    ):
                        _SESSION = None

            return err or "Search automation failed."

        fresh = BrowserSession(pw, browser, ctx, pg)

        with _SESSION_GUARD:
            _SESSION = fresh

        pw = browser = ctx = pg = None

        logger.info(
            "Visual automation complete. Leaving browser window open for user interaction."
        )
        return _format_success_message(site, query, journey, reused=False)

    except Exception as exc:  # noqa: BLE001
        orphan_pw = pw
        if orphan_pw:
            try:
                orphan_pw.stop()
            except Exception:
                logger.debug("playwright.stop() on error suppressed", exc_info=True)

            with _SESSION_GUARD:
                cur = _SESSION
                if (
                    cur is not None
                    and isinstance(cur, BrowserSession)
                    and cur.playwright is orphan_pw
                ):
                    _SESSION = None
            _reinit_browser_executor_if_safe()

        return (
            "Browser automation error. Install browsers with "
            '`playwright install chromium` then retry. Technical detail: '
            f"{exc!s}"
        )


def run_visible_browser_search(
    goal: str,
    *,
    headless: bool = False,
    slow_mo_ms: int = 75,
) -> str:
    """
    Launch Chromium, navigate, type query, submit.

    • `headless=True`: ephemeral session — browsers + Playwright are stopped when done.
    • `headless=False`: persists Playwright/driver + browser after automation so the user can
       keep interacting manually; skips stopping the driver unless the cached session dies.
    """
    site = resolve_site_from_goal(goal)
    journey = parse_rail_journey(goal)
    if journey:
        query = f"{journey.from_station} → {journey.to_station}"
    else:
        query = extract_search_query(goal, site)
    if not query:
        return "No search query could be derived from the user goal."

    if headless:
        try:
            with sync_playwright() as p_session:
                browser = p_session.chromium.launch(
                    headless=True,
                    slow_mo=slow_mo_ms,
                    args=("--disable-blink-features=AutomationControlled",),
                )
                context = browser.new_context(
                    viewport={"width": 1280, "height": 800},
                    locale="en-US",
                )
                page = context.new_page()
                page.set_default_timeout(45_000)

                ok, err = _execute_site_automation(
                    page,
                    browser,
                    site,
                    goal,
                    query,
                    close_browser_if_search_miss=True,
                )
                if not ok:
                    return err or "Search automation failed."

            return (
                f"HEADLESS OK: opened {site.start_url.rstrip('/')}, typed «{query}», "
                f"pressed Enter on {site.label}."
            )
        except Exception as exc:  # noqa: BLE001
            return (
                "Browser automation error. Install browsers with "
                '`playwright install chromium` then retry. Technical detail: '
                f"{exc!s}"
            )

    return run_browser_crew(goal, slow_mo_ms=slow_mo_ms)


class VisibleBrowserSearchArgs(BaseModel):
    user_goal: str = Field(
        ...,
        description="Verbatim Streamlit goal (e.g. 'Search Amazon for AirPods').",
    )


class VisiblePlaywrightSearchTool(BaseTool):
    name: str = "visible_playwright_search"
    description: str = (
        "Opens a REAL visible Chromium window (headless=False). Parses the user goal: "
        "retail sites (Flipkart, Amazon, …) use Maps_to_url then site search; Indian train "
        "goals open eRail.in or IRCTC, map states like Kerala to hub stations (e.g. Ernakulam JN), "
        "fill From/To, and click Find Trains. Browser stays open after automation. "
        "MUST be called exactly once before answering the user."
    )
    args_schema: type[BaseModel] = VisibleBrowserSearchArgs

    def _run(self, user_goal: str) -> str:
        return run_visible_browser_search(user_goal, headless=False)


def create_navigation_task(agent: Agent, objective: str) -> Task:
    """
    Build the CrewAI navigation task with dynamic retail + Indian rail instructions.
    """
    objective = objective.strip()
    rail_block = ""
    if _is_rail_intent(objective.lower()) or parse_rail_journey(objective):
        rail_block = (
            "\n\nINDIAN TRAINS / RAIL ENQUIRY (mandatory when the goal mentions trains):\n"
            "- The tool MUST navigate directly to a dedicated rail portal: "
            "https://erail.in (default) or https://www.irctc.co.in if IRCTC is named.\n"
            "- Parse origin and destination from the goal (e.g. «from Coimbatore to Kerala»).\n"
            "- If the destination is a broad STATE (e.g. Kerala, Tamil Nadu), do NOT type the "
            "state name in the «To» box. Map to a major hub station on the route — for Kerala "
            "from Coimbatore use «Ernakulam JN» (ERS) or «Palakkad» (PGT); the tool applies "
            "this automatically.\n"
            "- On the portal: Maps_to_url first, then fill the From box (e.g. Coimbatore), "
            "press Enter to accept autocomplete, fill To (hub station), press Enter, then "
            "click «Find Trains».\n"
            "- Never send train enquiries to Google when a rail portal applies.\n"
            "- Chromium must remain fully open and interactive for the user after the search.\n"
        )

    description = (
        f"The operator typed this goal verbatim:\n{objective}\n\n"
        "FIRST: call visible_playwright_search(user_goal=<that exact sentence>) exactly once. "
        "The tool auto-detects named retail sites (Flipkart, Amazon, …) and opens that URL "
        "via Maps_to_url—not Google—unless no site is named."
        f"{rail_block}\n"
        "SECOND: Respond with NOTHING except a TWO-LINE-high-level executive summary "
        "(line 1: which target site was opened and what route/query was run).\n"
        "(line 2: one reassuring note that the Chromium window is still open for manual use).\n"
        "Rules: ABSOLUTE maximum of TWO lines separated by newline, no bullets/markdown/URLs, "
        "no preamble, <= 260 characters total preferred."
    )

    return Task(
        description=description,
        expected_output=(
            "EXACT FORMAT: Exactly two plaintext lines summarizing automation + user-visible proof. "
            "Zero additional prose above or below those two lines."
        ),
        agent=agent,
    )


def kickoff_visual_browser_crew(
    user_goal: str,
    *,
    step_callback: Callable[..., None] | None = None,
) -> str | object:
    """Build and run Crew on the CURRENT thread — schedule via `_BROWSER_EXECUTOR`."""
    openai_llm = LLM(model="openai/gpt-4o-mini", temperature=0.2)
    browser_tool = VisiblePlaywrightSearchTool()

    navigator = Agent(
        role="Visual Web Operator",
        goal=(
            "Route each goal to the correct domain: retail/marketplace sites use their native "
            "search; Indian train enquiries use eRail.in or IRCTC with hub stations for states."
        ),
        backstory=(
            "You are a location-aware travel and shopping automator. Train goals (Coimbatore to "
            "Kerala, IRCTC, PNR, etc.) go to erail.in or irctc.co.in — never Google. States like "
            "Kerala map to Ernakulam JN. Retail goals open the named store first (Maps_to_url). "
            "Call visible_playwright_search once with the verbatim user_goal, then a two-line recap."
        ),
        tools=[browser_tool],
        llm=openai_llm,
        step_callback=step_callback,
        allow_delegation=False,
        verbose=False,
    )

    crew = Crew(
        agents=[navigator],
        tasks=[create_navigation_task(navigator, user_goal)],
        verbose=False,
    )
    return crew.kickoff()


def submit_visual_browser_kickoff(
    user_goal: str,
    *,
    step_callback: Callable[..., None] | None = None,
) -> Future:
    """Marshal the entire CrewAI + Playwright stack onto the browser thread pool."""
    _prepare_browser_runtime_for_run()
    worker = partial(
        kickoff_visual_browser_crew,
        user_goal,
        step_callback=step_callback,
    )
    return _get_browser_executor().submit(worker)
