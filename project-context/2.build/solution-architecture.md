# Solution Architecture Document (SAD)
# ALGO_BROWSE — Agentic Browser Automation

**Document ID:** ALGO_BROWSE-SAD-001  
**Version:** 0.1.0 (MVP)  
**Status:** Approved for Build phase  
**Inputs:** `project-context/1.define/prd.md`, `project-context/1.define/mrd.md`  
**Output path:** `project-context/2.build/solution-architecture.md`  
**Resolved runtime:** `crewai` (`AAMAD_TARGET_RUNTIME=crewai`)

> **Input path note:** PRD is authored at `project-context/1.define/prd.md` (AAMAD Define folder). References to `01-define` in requests map to this artifact.

---

## 1. Architecture Overview

### 1.1 Purpose

This SAD specifies the **MVP solution architecture** for ALGO_BROWSE: a **single sequential CrewAI crew** per user job that transforms a natural-language goal into a governed Playwright browser session and a structured summary. It consolidates PRD §3.2–§3.5 into implementable views, with explicit design for the **Browser Navigation Agent**, four custom Python tools, and **browser session context propagation** across tasks.

### 1.2 MVP architecture principles

| Principle | Implication |
|-----------|-------------|
| Single crew execution | One `Crew.kickoff()` per job; no nested crews in MVP |
| Session singleton per job | One Playwright `BrowserContext` per `job_id`; tools resolve session via registry |
| Serializable task handoffs | Tasks pass JSON-safe `BrowserJobState`; never serialize Playwright handles |
| Least privilege tools | Only Browser Navigation Agent receives DOM mutation tools |
| Fail closed on policy/bot | Halt crew; teardown session in `finally` |
| Reproducibility | `memory=False`; deterministic budgets from env |

### 1.3 Scope boundaries (MVP)

| In scope | Deferred (P1+) |
|----------|----------------|
| Single-site adapter (`amazon_us`) | Multi-retailer adapters |
| Sequential crew, 1 concurrent job/host | Job queue / worker pool |
| CLI entry (`algo-browse run`) | FastAPI + chat UI |
| Bot detect → halt | Headed human-assist resume |
| Four navigation tools + internal session layer | CAPTCHA solving services |

---

## 2. Stakeholders and Concerns

| Stakeholder | Concern | Architectural response |
|-------------|---------|---------------------------|
| End user | Accurate live results | Playwright-grounded extraction + provenance in summary |
| Operator | Security / abuse prevention | Allowlist, policy task, tool input validation |
| @backend.eng | Implementable contracts | YAML agents/tasks + Python tool modules |
| @qa.eng | Testability | Golden scenarios G1–G5; injectable bot-detection fixture |
| Legal/compliance | Site ToS | Read-only flows; operator attestation in README |

---

## 3. Correspondence Rules (PRD → Architecture)

| PRD ID | Architectural element |
|--------|----------------------|
| FR-001 | `kickoff(inputs={goal, job_id})` |
| FR-002 | `plan_task` → `ExecutionPlan` schema |
| FR-003, FR-004 | `browse_task` + Browser Navigation Agent tools |
| FR-005 | `extract_task` + `PageSnapshot` readers |
| FR-006 | `summarize_task` + output template |
| FR-007 | `BotSentinel` in tool layer + `BrowserJobState.blocked` |
| FR-008 | Crew `max_execution_time`, step counters in session |
| FR-009–FR-010 | `PolicyEngine` + `policy_check_task` |
| NFR 5.1 | Wall-clock ≤ 300s; navigator step budget 40 |

---

## 4. Single Execution Crew

### 4.1 Crew definition

One crew class (`AlgoBrowseCrew`) encapsulates all agents and tasks. **One kickoff = one browser job.**

```text
AlgoBrowseCrew
├── Process: sequential
├── max_iter: 12 (per agent, adapter-crewai)
├── max_execution_time: ALGO_BROWSE_MAX_SECONDS (default 300)
├── memory: false (all agents)
└── Tasks (ordered):
    1. plan_task
    2. policy_check_task
    3. browse_task          ← Browser Navigation Agent
    4. extract_task
    5. summarize_task
```

### 4.2 Agent roster (within the single crew)

| Agent | ID | Tools | Role |
|-------|-----|-------|------|
| Task Planner | `planner` | _(none — structured output only)_ | NL goal → `ExecutionPlan` |
| **Browser Navigation Agent** | `browser_navigator` | `click_element`, `input_text`, `search_and_filter`, `manage_tabs` | Execute plan in live browser |
| Data Extractor | `extractor` | `read_page_snapshot` _(session-aware, read-only)_ | Structured product records |
| Results Summarizer | `summarizer` | _(none — template + schema)_ | User-facing markdown summary |
| Policy Guardian | `guardian` | `validate_plan`, `validate_url` | Allowlist + prohibited intents |

**Design decision (ADR-001):** PRD lists five logical roles; they remain **agents in one crew**, not separate crews. Only `browser_navigator` performs DOM writes via the four specified tools.

### 4.3 Task orchestration and context chain

```mermaid
sequenceDiagram
    participant CLI
    participant Crew as AlgoBrowseCrew
    participant Reg as SessionRegistry
    participant PW as Playwright

    CLI->>Crew: kickoff(goal, job_id)
    Crew->>Crew: plan_task → ExecutionPlan
    Crew->>Crew: policy_check_task → PolicyVerdict
    Crew->>Reg: init_session(job_id)
    Reg->>PW: launch browser/context
    Crew->>Crew: browse_task (browser_navigator + tools)
    Note over Reg,PW: Tools mutate session via ContextVar job_id
    Crew->>Crew: extract_task → ExtractedItems
    Crew->>Reg: teardown_session(job_id)
    Crew->>Crew: summarize_task → SummaryMarkdown
    Crew-->>CLI: CrewOutput / JobResult
```

| Task | Agent | `context` (upstream tasks) | Primary output artifact |
|------|-------|---------------------------|-------------------------|
| `plan_task` | `planner` | — | `ExecutionPlan` (JSON) |
| `policy_check_task` | `guardian` | `plan_task` | `PolicyVerdict` (JSON) |
| `browse_task` | `browser_navigator` | `plan_task`, `policy_check_task` | `BrowserJobState` (JSON) |
| `extract_task` | `extractor` | `browse_task`, `plan_task` | `ExtractedItems` (JSON) |
| `summarize_task` | `summarizer` | `plan_task`, `browse_task`, `extract_task` | `SummaryDocument` (markdown) |

CrewAI YAML pattern:

```yaml
# config/tasks.yaml (excerpt)
browse_task:
  description: >
    Execute the approved ExecutionPlan using browser tools.
    Respect step and tab budgets. Emit BrowserJobState.
  expected_output: BrowserJobState JSON matching schema v1
  agent: browser_navigator
  context:
    - plan_task
    - policy_check_task
```

---

## 5. Browser Session Context Architecture

Playwright objects (`Browser`, `BrowserContext`, `Page`) are **process-local and non-serializable**. Cross-task continuity uses a **two-layer model**:

1. **`BrowserSessionContext`** (in-memory, registry-held) — live Playwright handles + mutable runtime state.  
2. **`BrowserJobState`** (JSON, task outputs) — audit-friendly snapshot for downstream tasks and logs.

### 5.1 `BrowserSessionContext` (runtime layer)

Held in `SessionRegistry` keyed by `job_id`. Created before `browse_task`, destroyed after `extract_task` (or on failure).

| Field | Type | Description |
|-------|------|-------------|
| `job_id` | `str` | UUID from kickoff |
| `playwright` | `Playwright` | Driver instance |
| `browser` | `Browser` | Chromium launch |
| `context` | `BrowserContext` | Isolated context per job |
| `pages` | `dict[str, Page]` | `tab_id` → `Page` |
| `active_tab_id` | `str` | Current tab for tools defaulting tab |
| `tab_counter` | `int` | Monotonic ID generator |
| `action_log` | `list[ActionLogEntry]` | Append-only tool audit trail |
| `policy` | `PolicyConfig` | Allowlist, budgets |
| `plan` | `ExecutionPlan` | Copy from plan_task |
| `status` | `SessionStatus` | `active` \| `blocked` \| `closed` |
| `step_count` | `int` | Navigator steps (FR-008) |
| `blocked_reason` | `str \| null` | Bot/policy halt message |

### 5.2 `BrowserJobState` (task handoff layer)

Emitted by `browse_task`; consumed by `extract_task` and `summarize_task`.

```json
{
  "schema_version": "1.0",
  "job_id": "uuid",
  "status": "active|blocked|completed|failed",
  "blocked_by_bot_detection": false,
  "failure_reason": null,
  "search_url": "https://www.amazon.com/s?k=...",
  "filters_applied": [{"name": "rating", "value": "4+"}],
  "tabs": [
    {"tab_id": "t0", "url": "...", "title": "...", "role": "search_results"},
    {"tab_id": "t1", "url": "...", "title": "...", "role": "detail"}
  ],
  "active_tab_id": "t0",
  "action_log_ref": "job_id",
  "navigator_step_count": 12,
  "truncated_tabs": false
}
```

### 5.3 Session lifecycle

| Phase | Trigger | Action |
|-------|---------|--------|
| **Init** | Start of `browse_task` (or `crew.before_kickoff` hook) | `SessionRegistry.create(job_id, policy, plan)` → launch Playwright → set `ContextVar` |
| **Use** | Each navigation tool call | `session = get_current_session()` → mutate pages/log → bot check |
| **Handoff** | End of `browse_task` | Serialize `BrowserJobState`; session stays open for `extract_task` |
| **Extract** | `extract_task` | `read_page_snapshot` reads DOM from registry pages (no new tabs) |
| **Teardown** | After `extract_task` or unhandled exception | `session.close()` → remove registry entry → clear `ContextVar` |

### 5.4 Context propagation mechanisms

Three complementary mechanisms ensure tools and tasks share the same browser session:

#### A. Kickoff inputs (immutable job identity)

```python
crew.kickoff(inputs={
    "goal": user_goal,
    "job_id": str(uuid4()),
})
```

`job_id` is interpolated into task descriptions and stored by crew bootstrap code.

#### B. `ContextVar` for tool resolution (within kickoff thread)

```python
# src/algo_browse/session/context.py
_current_job_id: contextvars.ContextVar[str] = contextvars.ContextVar("algo_browse_job_id")

def bind_job(job_id: str) -> contextvars.Token:
    return _current_job_id.set(job_id)

def get_current_session() -> BrowserSessionContext:
    job_id = _current_job_id.get()
    session = SessionRegistry.get(job_id)
    if session is None or session.status == "closed":
        raise SessionNotFoundError(job_id)
    return session
```

Set `bind_job(job_id)` immediately after registry `create()`; reset in `teardown` `finally`.

#### C. CrewAI `Task.context` for declarative data flow

- **Structured outputs** (`ExecutionPlan`, `PolicyVerdict`, `BrowserJobState`, `ExtractedItems`) pass via task context arrays.
- Extractor **does not** receive Playwright objects; it receives `BrowserJobState` plus uses `get_current_session()` only while session is still open.

```text
┌─────────────────────────────────────────────────────────────────┐
│                     kickoff inputs                               │
│              goal, job_id  ──► ContextVar + Registry             │
└───────────────────────────────┬─────────────────────────────────┘
                                │
 plan_task ──► ExecutionPlan ────┼──► policy_check_task
                                │         │
                                │         ▼
                                │    PolicyVerdict
                                │         │
                                ▼         ▼
                         browse_task (tools → SessionRegistry)
                                │
                                ▼
                         BrowserJobState ──► extract_task
                                │                │
                                │                ▼
                                │         ExtractedItems
                                ▼                │
                         summarize_task ◄───────┘
                                │
                                ▼
                         SummaryDocument
```

### 5.5 Concurrency and isolation (MVP)

- **One active session per process** (PRD NFR: concurrent jobs = 1).
- `SessionRegistry` is a module-level `dict[str, BrowserSessionContext]` guarded by `threading.Lock` for future worker safety.
- Attempting second `kickoff` while session exists → reject with `JobAlreadyRunningError`.

---

## 6. Browser Navigation Agent

### 6.1 Agent specification

```yaml
# config/agents.yaml (excerpt)
browser_navigator:
  role: Browser Navigation Specialist
  goal: >
    Execute the approved browsing plan on allowlisted sites using Playwright tools.
    Apply search and filters, open detail tabs within budget, and stop immediately
    if bot detection or policy violation occurs.
  backstory: >
    You operate a real Chromium browser. You never attempt login, checkout, or
    CAPTCHA bypass. You use only the provided tools and report partial failures honestly.
  allow_delegation: false
  max_iter: 12
  tools:
    - click_element
    - input_text
    - search_and_filter
    - manage_tabs
```

### 6.2 Supporting modules (non-LLM tools)

These are **Python services**, not CrewAI tools exposed to the LLM:

| Module | Responsibility |
|--------|----------------|
| `SessionRegistry` | create/get/teardown by `job_id` |
| `PolicyEngine` | allowlist, URL validation, prohibited intent patterns |
| `BotSentinel` | post-action DOM/URL heuristics (FR-007) |
| `SiteAdapter` | `amazon_us` selector maps for `search_and_filter` |
| `SelectorResolver` | priority: `data-testid` → aria → CSS from adapter |

---

## 7. Custom Python Tools (Browser Navigation Agent)

All tools subclass CrewAI `BaseTool`, use Pydantic `args_schema`, and call `get_current_session()`. Every tool:

1. Increments `session.step_count`; rejects if `>= max_navigator_steps` (40).
2. Runs `PolicyEngine.validate_url` before navigation side-effects.
3. Invokes `BotSentinel.check(session)` after DOM-changing actions.
4. Appends to `session.action_log`.

---

### 7.1 `click_element`

**Purpose:** Generic pointer interaction for filters, sort controls, cookie banners, and adapter-defined controls not covered by `search_and_filter`.

**Module:** `src/algo_browse/tools/click_element.py`

**Input schema (`ClickElementInput`):**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `selector` | `str` | yes | CSS or adapter-resolved selector |
| `selector_type` | `Literal["css","xpath","adapter"]` | no (default `css`) | Resolution strategy |
| `tab_id` | `str` | no | Target tab; default `active_tab_id` |
| `wait_until` | `Literal["load","domcontentloaded","networkidle"]` | no | Default `domcontentloaded` |
| `timeout_ms` | `int` | no | Default 15000; max 30000 |
| `expect_navigation` | `bool` | no | If true, wait for navigation after click |

**Behavior:**

1. Resolve `Page` from `session.pages[tab_id or active_tab_id]`.
2. Reject if selector targets `input[type=password]` or checkout CTAs (adapter blocklist).
3. `page.locator(selector).click(timeout=timeout_ms)`.
4. If `expect_navigation`, wait for navigation; validate resulting URL against allowlist.
5. `BotSentinel.check`; if blocked → set `session.status = blocked`, return error payload.

**Return schema (`ClickElementOutput`):**

```json
{
  "success": true,
  "tab_id": "t0",
  "url": "https://www.amazon.com/...",
  "message": "clicked",
  "blocked_by_bot_detection": false
}
```

**PRD traceability:** FR-003 (filter clicks), FR-007 (post-click bot check).

---

### 7.2 `input_text`

**Purpose:** Type into search boxes and text fields (never credentials).

**Module:** `src/algo_browse/tools/input_text.py`

**Input schema (`InputTextInput`):**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `selector` | `str` | yes | Field locator |
| `text` | `str` | yes | Max 500 chars; stripped |
| `tab_id` | `str` | no | Default active tab |
| `clear_first` | `bool` | no | Default true |
| `press_enter` | `bool` | no | Submit search when true |
| `delay_ms` | `int` | no | Per-keystroke delay (default 0; cap 50) |

**Behavior:**

1. Refuse `type=password` fields or elements with `autocomplete="current-password"`.
2. Refuse text matching credential patterns (`password`, `api_key`, etc.).
3. `fill()` or `type()` with optional Enter.
4. Allowlist check if navigation occurs.
5. Bot sentinel pass.

**Return schema (`InputTextOutput`):**

```json
{
  "success": true,
  "tab_id": "t0",
  "url": "...",
  "chars_entered": 18,
  "submitted": true,
  "blocked_by_bot_detection": false
}
```

**PRD traceability:** FR-003 (search query entry).

---

### 7.3 `search_and_filter`

**Purpose:** High-level site workflow composing search + filter + sort per `ExecutionPlan` (reference: Amazon 4K monitor scenario).

**Module:** `src/algo_browse/tools/search_and_filter.py`

**Input schema (`SearchAndFilterInput`):**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `site_adapter` | `Literal["amazon_us"]` | yes | MVP adapter id |
| `search_query` | `str` | yes | From `ExecutionPlan` |
| `filters` | `list[FilterSpec]` | no | `{name, value}` e.g. rating ≥ 4 |
| `sort_preference` | `str` | no | e.g. `price_asc` |
| `base_url` | `str` | no | Default from adapter config |

**`FilterSpec`:**

```json
{"name": "customer_rating", "value": "4_stars_and_up"}
```

**Behavior (amazon_us adapter):**

1. `manage_tabs` implicit: ensure tab `t0` at `base_url` (goto if needed).
2. Use adapter map: search box selector → `input_text(..., press_enter=True)`.
3. Wait for results container (adapter timeout).
4. For each filter: resolve adapter selector → `click_element` or checkbox pattern.
5. Apply sort via adapter sort menu selectors.
6. Record `filters_applied[]` with `partial: true` when control missing.
7. Update `session.plan` progress fields; bot check after each major step.

**Return schema (`SearchAndFilterOutput`):**

```json
{
  "success": true,
  "search_url": "https://www.amazon.com/s?k=4k+monitor",
  "filters_applied": [
    {"name": "customer_rating", "value": "4_stars_and_up", "applied": true},
    {"name": "resolution", "value": "4K", "applied": false, "reason": "control_not_found"}
  ],
  "sort_applied": "price_asc",
  "result_card_count_estimate": 24,
  "tab_id": "t0",
  "blocked_by_bot_detection": false
}
```

**PRD traceability:** FR-002, FR-003, reference scenario; supersedes PRD separate `browser_search` + `browser_apply_filter` for MVP implementation surface.

---

### 7.4 `manage_tabs`

**Purpose:** Multi-tab navigation for opening product detail pages (FR-004).

**Module:** `src/algo_browse/tools/manage_tabs.py`

**Input schema (`ManageTabsInput`):**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `action` | `Literal["open","close","switch","list"]` | yes | Operation |
| `url` | `str` | for `open` | Must pass allowlist |
| `tab_id` | `str` | for `close`/`switch` | Target tab |
| `source_tab_id` | `str` | no | Open link from this tab's context |
| `link_selector` | `str` | no | Open Nth result link via selector + index |
| `link_index` | `int` | no | 0-based index on results page |

**Behavior:**

| Action | Behavior |
|--------|----------|
| `list` | Return all tabs with url/title/role |
| `open` | `context.new_page()` if `len(pages) < policy.max_tabs`; optional goto url |
| `open` + `link_selector` | `page.locator(selector).nth(index).click(modifiers=Control)` or `new_page` + href extraction |
| `switch` | Set `active_tab_id`, bring page to front |
| `close` | Close page, remove from `pages`, reassign active |

Enforce `ALGO_BROWSE_MAX_TABS` (default 5, hard cap 10). Set `truncated_tabs=true` in `BrowserJobState` when budget prevents opens.

**Return schema (`ManageTabsOutput`):**

```json
{
  "success": true,
  "action": "open",
  "tabs": [
    {"tab_id": "t0", "url": "...", "title": "...", "role": "search_results"},
    {"tab_id": "t1", "url": "...", "title": "...", "role": "detail"}
  ],
  "active_tab_id": "t1",
  "truncated": false,
  "blocked_by_bot_detection": false
}
```

**PRD traceability:** FR-004, G5 tab budget scenario.

---

### 7.5 Tool registration (CrewAI)

```python
# src/algo_browse/crew.py (pattern)
from crewai import Agent, Crew, Process, Task
from algo_browse.tools import (
    ClickElementTool,
    InputTextTool,
    SearchAndFilterTool,
    ManageTabsTool,
)

click_element = ClickElementTool()
input_text = InputTextTool()
search_and_filter = SearchAndFilterTool()
manage_tabs = ManageTabsTool()

browser_navigator = Agent(
    config=agents_config["browser_navigator"],
    tools=[click_element, input_text, search_and_filter, manage_tabs],
)
```

---

## 8. Extractor and Read-Only Session Access

The **Data Extractor** agent does not receive the four mutation tools. It uses **`read_page_snapshot`**:

- Input: `tab_ids: list[str]` (from `BrowserJobState.tabs`)
- Reads visible DOM via adapter extractors (price, title, rating)
- Does not navigate or open new tabs in MVP

If session is already torn down, extractor uses **cached minimal HTML snippets** stored in `BrowserJobState` only when debug flag enabled; production path requires session open during `extract_task`.

**Ordering constraint:** `extract_task` runs **before** session teardown; teardown occurs in crew `after_kickoff` hook or post-extract finally block.

---

## 9. Logical View

```text
┌──────────────────────────────────────────────────────────────┐
│                        CLI / API (P1)                         │
└────────────────────────────┬─────────────────────────────────┘
                             │ goal, job_id
                             ▼
┌──────────────────────────────────────────────────────────────┐
│                     AlgoBrowseCrew (CrewAI)                   │
│  planner → guardian → browser_navigator → extractor → summarizer│
└─────┬──────────────────┬─────────────────────┬───────────────┘
      │                  │                     │
      ▼                  ▼                     ▼
 PolicyEngine      SessionRegistry         LLM Provider
 BotSentinel            │                  (env API key)
 SiteAdapter            ▼
                   Playwright Chromium
```

---

## 10. Deployment View (MVP)

| Component | Deployment unit |
|-----------|-----------------|
| Crew + tools | Python package `src/algo_browse/` |
| Playwright browsers | Installed on host (`playwright install chromium`) |
| Config | `config/agents.yaml`, `config/tasks.yaml` |
| Logs | `project-context/2.build/logs/{job_id}.json` (redacted) |
| Secrets | `.env` only |

**Runtime topology:** single process, single worker. No container requirement for MVP.

---

## 11. Data Schemas (canonical)

### 11.1 `ExecutionPlan` (plan_task output)

```json
{
  "target_site": "amazon_us",
  "search_query": "4K monitor",
  "filters": [{"name": "customer_rating", "value": "4_stars_and_up"}],
  "sort_preference": "price_asc",
  "max_tabs": 5,
  "success_criteria": "cheapest item matching filters",
  "assumptions": ["US marketplace", "USD prices"]
}
```

### 11.2 `ExtractedItems` (extract_task output)

```json
{
  "items": [
    {
      "title": "...",
      "price": {"amount": 249.99, "currency": "USD"},
      "rating": 4.5,
      "review_count": 1203,
      "url": "https://...",
      "source_url": "https://...",
      "extraction_timestamp": "2026-05-19T12:00:00Z",
      "fields_null": []
    }
  ]
}
```

### 11.3 `JobResult` (crew final output)

Combines `SummaryDocument`, `BrowserJobState`, `ExtractedItems`, and `blocked_by_bot_detection`.

---

## 12. Security Architecture

| Control | Implementation |
|---------|----------------|
| Allowlist | `PolicyEngine` in `validate_url`, all `goto` paths |
| No credentials | `input_text` rejects password fields; guardian rejects plans |
| No shell | Tools import only Playwright + internal modules |
| SSRF | Block private IP/localhost URLs in `open`/`goto` |
| Log redaction | Strip cookies, `Authorization`, API keys in `action_log` persistence |
| Step/tab budgets | Enforced in session policy before tool body executes |

---

## 13. Bot Detection (FR-007)

`BotSentinel.check(session)` runs after `click_element`, `input_text`, `search_and_filter`, and `manage_tabs` when URL/title/DOM matches:

- CAPTCHA iframe selectors (`iframe[src*='captcha']`, `#captchacharacters`)
- Title regex: `(?i)robot check|verify you are human|access denied`
- Amazon-specific: `form[action*='validateCaptcha']`

On positive match:

1. Set `session.status = blocked`, `blocked_by_bot_detection = true`
2. Tools return `success: false` with guidance string
3. `browse_task` ends early with partial `BrowserJobState`
4. `summarize_task` surfaces FR-007 user message pattern

---

## 14. Architectural Decisions (ADRs)

| ID | Decision | Rationale |
|----|----------|-----------|
| ADR-001 | Single crew, five agents | PRD workflow with one kickoff; simpler ops |
| ADR-002 | SessionRegistry + ContextVar | Playwright handles not serializable; tools need implicit session |
| ADR-003 | BrowserJobState JSON between tasks | Audit + extractor/summarizer without handle passing |
| ADR-004 | Composite `search_and_filter` tool | Reduces LLM step errors vs micro-calls for MVP |
| ADR-005 | Session survives through extract_task | FR-005 needs live DOM; teardown after extract |
| ADR-006 | memory=False | adapter-crewai reproducibility |
| ADR-007 | amazon_us only adapter in MVP | PRD assumption §Assumptions |

---

## 15. Repository Layout (target)

```text
src/algo_browse/
├── crew.py                 # AlgoBrowseCrew definition
├── main.py                 # CLI entry
├── session/
│   ├── context.py          # ContextVar bind/get
│   ├── registry.py         # SessionRegistry
│   └── models.py           # BrowserSessionContext, BrowserJobState
├── policy/
│   ├── engine.py
│   └── bot_sentinel.py
├── adapters/
│   └── amazon_us.py
├── tools/
│   ├── click_element.py
│   ├── input_text.py
│   ├── search_and_filter.py
│   ├── manage_tabs.py
│   └── read_page_snapshot.py
config/
├── agents.yaml
└── tasks.yaml
```

---

## 16. Implementation Sequence (@backend.eng)

1. Session layer (`registry`, `context`, models) + unit tests without LLM  
2. Policy + BotSentinel  
3. Four navigation tools + amazon_us adapter  
4. `read_page_snapshot` + extractor agent  
5. YAML agents/tasks + `AlgoBrowseCrew`  
6. CLI `algo-browse run` + golden scenario G1  
7. G2–G5 failure-path tests  

---

## 17. Risks

| Risk | Mitigation |
|------|------------|
| DOM drift on Amazon | Adapter version pin; partial filter success logging |
| LLM over-calling tools | Step budget; structured `search_and_filter` preferred in task prompt |
| ContextVar leak across jobs | `finally: teardown + reset token` on every kickoff |
| CrewAI context size | Truncate action_log in BrowserJobState summary (keep full log on disk) |

---

## 18. Future Work (explicit deferrals)

- Headed CAPTCHA human-assist (FR-011)  
- FastAPI job API (PRD §11)  
- Second site adapter (FR-012)  
- Playwright trace attachment (FR-015)  
- `project-context/1.define/sfs/*.md` per feature  

---

## Sources

| # | Artifact |
|---|----------|
| 1 | `project-context/1.define/prd.md` (ALGO_BROWSE-PRD-001) |
| 2 | `project-context/1.define/mrd.md` (ALGO_BROWSE-MRD-001) |
| 3 | `.cursor/agents/system-arch.md` |
| 4 | `.cursor/templates/sad-template.md` (structure reference) |
| 5 | `.cursor/rules/adapter-crewai.mdc` |
| 6 | User architecture request — single crew, Browser Navigation Agent, four tools, session passing |
| 7 | CrewAI `Task.context` / sequential process semantics |

---

## Assumptions

1. `AAMAD_TARGET_RUNTIME=crewai` for MVP build.  
2. PRD path `01-define` refers to `project-context/1.define/prd.md`.  
3. Build artifact path `02-build` maps to `project-context/2.build/`.  
4. Chromium-only for MVP; Firefox/WebKit out of scope.  
5. Extractor runs in same process/thread as browse_task (ContextVar valid).  
6. Guardian `validate_plan` runs before session init; browse_task skipped if `PolicyVerdict.allowed=false`.

---

## Open Questions

1. Should `browse_task` prompt **mandate** `search_and_filter` first call (deterministic) vs free tool choice?  
2. Store full `action_log` in `BrowserJobState` or only on disk by `job_id`?  
3. Confirm `extract_task` teardown: immediately after extract vs `after_kickoff` crew hook?  
4. Pin CrewAI and Playwright versions in `pyproject.toml` during @project.mgr setup?  

---

## Audit

| Field | Value |
|-------|--------|
| Timestamp | 2026-05-19T12:00:00Z |
| Persona | @system.arch (`system-arch`) |
| Action | create-sad (MVP-focused; user-requested path `solution-architecture.md`) |
| Resolved runtime | `crewai` |
| Model | (IDE agent session) |
| Temperature | N/A |
| Prompt Trace | Omitted — architecture specification artifact |
