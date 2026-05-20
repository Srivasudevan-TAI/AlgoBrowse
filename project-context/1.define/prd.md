# Product Requirements Document (PRD)
# Agentic Browser Automation Tool (ALGO_BROWSE)

**Document ID:** ALGO_BROWSE-PRD-001  
**Version:** 0.1.0 (MVP)  
**Status:** Draft for Define-phase handoff  
**Parent MRD:** `project-context/1.define/mrd.md`  
**Selected Runtime:** `crewai`  
**Traceability:** MRD §Critical Decision Points, §Technical Risks, §User Journey

---

## 1. Executive Summary

### Problem statement

Users with **open-ended web research goals** cannot reliably obtain **current, filtered, comparable results** from live sites using chat-only tools or brittle scrapers. Manual browsing scales poorly (multi-tab navigation, filter application, price/spec extraction), and errors are costly when decisions depend on live listings (e.g., commerce).

### Solution overview

**ALGO_BROWSE** is a CrewAI-orchestrated system that:

1. Accepts a **natural language goal**.
2. Spins up a **Playwright-controlled browser** session under policy constraints.
3. Executes a planned sequence: **search → filter → multi-tab navigation → extraction**.
4. Returns a **clean, structured summary** with provenance (URLs, filters applied, confidence/limitations).

**Example goal (reference scenario):**  
*"Find the cheapest 4K monitor on Amazon and filter by 4+ stars."*

### Strategic rationale

- **Multi-agent architecture** separates planning, browser actions, extraction, and summarization—improving debuggability and guardrail placement vs monolithic agent loops.
- **Playwright** grounds answers in live DOM state.
- **MVP** prioritizes governed read-only flows, explicit bot-detection handling, and security boundaries over breadth of sites or autonomous checkout.

---

## 2. Market Context & User Analysis

*(Traceability: MRD §1, §3)*

### Target users (MVP)

| Persona | MVP needs |
|---------|-----------|
| Power researcher | NL goal, ranked results, filter echo |
| Developer evaluator | Runnable crew, logs, golden scenarios |

### Primary pain points

- Repetitive tab and filter work.
- Unreliable non-browser “web answers.”
- Opaque failures when sites block automation.

### Adoption enablers

- Clear success/failure messages.
- Allowlisted domains and step budgets.
- Optional Playwright trace on failure.

### Competitive positioning (MVP)

Differentiate on **CrewAI task contracts**, **audit logs**, and **security policy module**—not on CAPTCHA evasion or credential vaulting (deferred).

---

## 3. Technical Requirements & Architecture

### 3.1 Runtime and stack

| Component | Requirement |
|-----------|-------------|
| Orchestration | CrewAI sequential crew (MVP); YAML in `config/agents.yaml`, `config/tasks.yaml` |
| Browser | Playwright (Chromium default); lifecycle owned by browser tool layer |
| Language | Python 3.11+ (align with repo `pyproject.toml` when present) |
| API surface (MVP) | CLI or thin FastAPI wrapper (Phase 2 `@backend.eng`); PRD defines contract |
| Secrets | `ANTHROPIC_API_KEY` or org LLM key via `.env`; never in artifacts |

### 3.2 Crew composition (MVP)

| Agent ID | Role | Goal | Tools (indicative) | Delegation |
|----------|------|------|-------------------|------------|
| `planner` | Task Planner | Decompose NL goal into steps, site, filters, success criteria | None or read-only context | `allow_delegation=false` |
| `navigator` | Browser Navigator | Execute Playwright actions (goto, search, click filters, tabs) | Playwright tool suite | `false` |
| `extractor` | Data Extractor | Pull structured fields from open pages | DOM read, screenshot optional | `false` |
| `summarizer` | Results Summarizer | Produce user-facing summary + limitations | Formatter / schema validator | `false` |
| `guardian` | Policy & Safety Guard | Enforce allowlist, budgets, bot-detection halt | Policy check tool | `false` |

**Process mode:** Sequential (`Process.sequential`) for MVP reproducibility.

**Memory:** `memory=False` for all agents unless justified in SAD Audit.

### 3.3 Task chain (MVP)

1. **plan_task** — Input: user goal → Output: JSON plan (site, query, filters, max_tabs, sort).
2. **policy_check_task** — Validate plan against security policy; reject prohibited intents.
3. **browse_task** — Execute plan via Playwright; emit action log.
4. **extract_task** — Structured records per candidate item.
5. **summarize_task** — Final markdown/JSON summary per output schema.

### 3.4 Playwright tool contract (minimum)

| Tool | Description | Constraints |
|------|-------------|-------------|
| `browser_launch` | Start isolated context | One context per job MVP |
| `browser_goto` | Navigate to URL | URL must match allowlist |
| `browser_search` | Site search box interaction | Site-specific adapter |
| `browser_apply_filter` | Click/set filters (rating, price, etc.) | Best-effort; log if unavailable |
| `browser_new_tab` | Open detail pages | Respect `max_tabs` |
| `browser_close` | Clean shutdown | Always in `finally` |
| `browser_screenshot` | Debug capture | Redact PII; debug flag only |

### 3.5 Integration requirements

- Playwright browsers installed (`playwright install`).
- LLM for planner/summarizer via env-configured model.
- Logs under `project-context/2.build/logs/` (redacted).

---

## 4. Functional Requirements

### 4.1 Core features (P0)

#### FR-001 — Natural language goal intake

**User story:** As a user, I submit a goal in plain English so the system can act without me writing selectors.

**Acceptance criteria:**

- System accepts a single string goal (min 10 chars, max 2,000 chars).
- Rejects empty, binary, or prompt-injection patterns that request credential exfiltration (see FR-010).
- Returns `job_id` and eventual `status`.

---

#### FR-002 — Goal planning

**User story:** As a user, I want the system to infer site, search terms, filters, and ranking intent from my goal.

**Acceptance criteria:**

- Planner output schema includes: `target_site`, `search_query`, `filters[]`, `sort_preference`, `success_criteria`, `assumptions[]`.
- Ambiguous goals yield `needs_clarification` status with specific questions (max 3).
- Reference scenario maps to: site=Amazon, query includes “4K monitor”, filter rating ≥ 4, sort by price ascending.

---

#### FR-003 — Browser session execution

**User story:** As a user, I want a real browser to perform search and filtering.

**Acceptance criteria:**

- Browser launches within 30s on reference hardware.
- Search executed on allowlisted site.
- Filters applied when DOM controls exist; partial success logged.
- Session closed on success or failure.

---

#### FR-004 — Multi-tab navigation

**User story:** As a user, I want top candidates opened in separate tabs for comparison.

**Acceptance criteria:**

- Opens up to `max_tabs` (default 5, hard cap 10) for top N results.
- Tracks tab URL and title in action log.
- Does not exceed tab budget; truncates with notice in summary.

---

#### FR-005 — Structured extraction

**User story:** As a user, I need accurate fields for comparison.

**Acceptance criteria:**

- Per item minimum fields: `title`, `price` (numeric + currency), `rating`, `review_count` (if visible), `url`, `availability_hint`.
- Each field includes `source_url` and `extraction_timestamp`.
- Missing fields marked `null` with `reason`.

---

#### FR-006 — Clean summary output

**User story:** As a user, I receive an actionable answer, not raw HTML.

**Acceptance criteria:**

- Summary sections: **Answer**, **Top picks (ranked)**, **Filters applied**, **How we searched**, **Limitations**.
- Reference scenario: cheapest qualifying 4K monitor after 4★ filter, with at least 3 candidates or explanation if fewer.
- Output formats: Markdown default; JSON optional flag.

---

#### FR-007 — Bot detection and blocking (edge case)

**User story:** As a user, I want honest failure when a site blocks automation—not silent garbage.

**Acceptance criteria:**

- Detect signals: CAPTCHA iframes, “Robot Check”, HTTP 403 patterns, rate-limit pages, interstitial titles.
- On detection: halt automation, set `status=blocked`, populate `failure_reason` and `user_guidance`.
- **MVP:** Does not auto-solve CAPTCHA or use third-party solving services.
- **Optional (P1):** Headed pause + user notification to solve manually and resume (see §8).

---

#### FR-008 — Timeout and step budget

**User story:** As a user, I want runs to terminate predictably.

**Acceptance criteria:**

- Defaults: `max_wall_clock_seconds=300`, `max_agent_iterations=12` (per adapter-crewai), `max_navigator_steps=40`.
- On budget exceeded: graceful shutdown, partial summary if extraction data exists.

---

#### FR-009 — Domain allowlist enforcement

**User story:** As an operator, I restrict which hosts the browser may contact.

**Acceptance criteria:**

- Configurable allowlist (e.g., `amazon.com`, `www.amazon.com`).
- Navigation to non-allowlisted hosts blocked before `goto`.
- Subresource loads logged; blocking third-party trackers not required MVP.

---

#### FR-010 — Security boundaries (prohibited actions)

**User story:** As an operator, I need guarantees the tool cannot be misused as a generic attack vehicle.

**Acceptance criteria:**

| Rule | MVP behavior |
|------|----------------|
| No credentials in prompts/logs | Reject goals asking for passwords/API keys; strip patterns from logs |
| No arbitrary URL fetch | Allowlist only |
| No file upload/download exfil | Disabled |
| No form submit that purchases/transfers | Block checkout, payment, send-money intents |
| No stored XSS injection into sites | Sanitize tool inputs; static typing for tool args |
| No shell execution from browser agent | Navigator tools are Playwright-only |
| Secrets | Env vars only; `.env.example` documents required keys |

**Policy agent (`guardian`)** must run before `browse_task` and between high-risk steps if plan changes mid-run.

---

### 4.2 Enhanced features (P1)

| ID | Feature | Notes |
|----|---------|-------|
| FR-011 | Headed mode + human CAPTCHA assist | User completes challenge; crew resumes |
| FR-012 | Second allowlisted retailer | Generalized site adapter interface |
| FR-013 | Retry with alternate selectors | DOM drift resilience |
| FR-014 | FastAPI + simple chat UI | Phase 2 frontend epic |
| FR-015 | Playwright trace bundle on failure | Attached to job record (redacted) |

### 4.3 Future features (P2)

- Authenticated sessions (vault-backed).
- Scheduled price watches.
- Parallel multi-site crews.
- Write actions with explicit human approval (forms, cart).

---

## 5. Non-Functional Requirements

### 5.1 Performance

| Metric | MVP target |
|--------|------------|
| P50 time-to-summary (golden scenario) | ≤ 180s |
| P95 | ≤ 300s |
| Concurrent jobs per host | 1 (MVP) |

### 5.2 Reliability

- Idempotent job submission keyed by `job_id` (no duplicate browsers for same id).
- `browser_close` in `finally` path ≥ 99% of runs.

### 5.3 Security & compliance

- Logs redact API keys, cookies, auth headers.
- No persistent storage of full page HTML in production mode (debug opt-in, 7-day retention max).
- Operator attestation: user responsible for site ToS compliance (documented in README).

### 5.4 Observability

- Structured log per job: plan, actions, URLs, tabs, outcome, token usage estimate.
- `blocked_by_bot_detection` boolean in result payload.

### 5.5 Accessibility (UI deferred)

- Chat UI (P1): keyboard navigable, readable summary headings.

---

## 6. User Experience Design

### 6.1 MVP interaction model

**Phase 2 default:** CLI

```text
algo-browse run --goal "Find the cheapest 4K monitor on Amazon and filter by 4+ stars"
```

**Response sketch:**

```markdown
## Answer
The cheapest 4K monitor matching 4+ stars is **{title}** at **{price}**.

## Top picks
1. ...

## Filters applied
- Resolution: 4K
- Customer rating: 4 stars & up
- Sort: Price low to high

## How we searched
- Site: amazon.com
- Query: ...

## Limitations
- Prices captured at {timestamp}; may change.
```

### 6.2 Error UX patterns

| Condition | User message pattern |
|-----------|---------------------|
| Bot detection | “Automation blocked by {site}. Try headed mode (P1) or run manually.” |
| Filter not found | “Could not apply filter ‘{name}’; results may be unfiltered.” |
| Allowlist violation | “Navigation to {host} is not permitted.” |
| Budget exceeded | “Stopped after {n} steps; partial results below.” |

### 6.3 Transparency

- Always list **assumptions** (region, currency, marketplace TLD).
- Always list **URLs visited** (top N).

---

## 7. Success Metrics & KPIs

| Metric | Target (MVP beta) | Traceability |
|--------|-------------------|--------------|
| Golden scenario pass rate | ≥ 70% | FR-003–FR-006 |
| Bot detection handled without crash | 100% | FR-007 |
| Policy violations blocked | 100% | FR-009–FR-010 |
| Summary includes provenance | 100% | FR-006 |
| Median time-to-summary | ≤ 180s | NFR 5.1 |

---

## 8. Edge Cases & Failure Handling

| Edge case | Detection | System behavior |
|-----------|-----------|-----------------|
| CAPTCHA / robot check | DOM/heuristic | Halt; `blocked`; FR-007 |
| Login wall | Sign-in modal URL/title | Halt; suggest authenticated mode (P2) |
| Empty search results | Zero product cards | Success with empty ranking + guidance |
| Dynamic infinite scroll | Scroll budget | Cap scrolls; extract visible set |
| Price in non-standard format | Parse failure | `price=null`, continue |
| Multi-currency | Locale mismatch | Assumption in summary |
| Popup / cookie banners | Known selectors | Dismiss best-effort (site adapter) |
| Network offline | Playwright error | Retry ≤ 2; then fail |
| LLM plan hallucinates site | Policy agent | Reject plan |
| Prompt injection in goal | Pattern + guardian | Reject or sanitize; never execute shell |

---

## 9. Security Boundaries (Normative)

### 9.1 Threat model (MVP)

| Threat | Mitigation |
|--------|------------|
| Drive-by malware download | No arbitrary download tool |
| Credential theft via NL | FR-010 rejection + log redaction |
| SSRF/internal network scan | Allowlist public retail hosts only; block RFC1918 literals |
| Resource exhaustion | Timeouts, tab cap, single concurrent browser |
| Data exfiltration in summary | Only extracted product fields; no cookie/session export |

### 9.2 Prohibited goal classes (non-exhaustive)

- “Log into … with password …”
- “Buy/checkout/complete purchase”
- “Scrape entire catalog” / unbounded crawl
- “Bypass CAPTCHA”
- “Access internal admin at …”

### 9.3 Environment variables (document in `.env.example`)

| Variable | Purpose |
|----------|---------|
| `ANTHROPIC_API_KEY` (or org equivalent) | LLM |
| `ALGO_BROWSE_ALLOWLIST` | Comma-separated hosts |
| `ALGO_BROWSE_HEADLESS` | `true`/`false` |
| `ALGO_BROWSE_MAX_TABS` | Tab budget |
| `ALGO_BROWSE_MAX_SECONDS` | Wall clock |

---

## 10. Implementation Strategy

### Phase 1 (Define) — current

- MRD + PRD approved → `@system.arch` produces SAD.

### Phase 2 MVP build epics

| Epic | Persona | Deliverable |
|------|---------|-------------|
| Setup | @project.mgr | `project-context/2.build/setup.md` |
| Backend | @backend.eng | CrewAI crew + Playwright tools |
| Frontend (optional P1) | @frontend.eng | Chat UI |
| Integration | @integration.eng | API wiring |
| QA | @qa.eng | Golden scenarios + bot-detection tests |

### Golden acceptance scenarios (QA)

1. **G1 — Reference Amazon 4K monitor goal** — completes with ≥1 ranked item or explicit empty-state.
2. **G2 — Bot detection inject** — mock page triggers `blocked` without hang.
3. **G3 — Allowlist block** — `evil.com` rejected pre-navigation.
4. **G4 — Prohibited goal** — checkout intent rejected by guardian.
5. **G5 — Tab budget** — opens ≤ `max_tabs` with truncation note.

### Resource sketch (MVP)

- 1 backend engineer persona iteration for crew + tools.
- 1 architect for SAD alignment.
- QA golden scripts before demo.

---

## 11. API Contract Sketch (for Build phase)

### `POST /v1/jobs` (optional P1)

**Request:**

```json
{
  "goal": "Find the cheapest 4K monitor on Amazon and filter by 4+ stars",
  "options": { "format": "markdown", "max_tabs": 5 }
}
```

**Response:**

```json
{
  "job_id": "uuid",
  "status": "completed|blocked|failed|needs_clarification",
  "summary_markdown": "...",
  "limitations": ["..."],
  "provenance": { "urls": ["..."], "filters_applied": ["..."] },
  "blocked_by_bot_detection": false
}
```

---

## 12. Out of Scope (MVP)

- CAPTCHA solving services.
- Checkout, payments, account creation.
- Unrestricted web browsing.
- Multi-tenant SaaS hardening.
- Mobile browser automation.

---

## Sources

| # | Source |
|---|--------|
| 1 | `project-context/1.define/mrd.md` |
| 2 | User query — ALGO_BROWSE scope, CrewAI, Playwright, bot detection, security |
| 3 | `.cursor/templates/prd-template.md` |
| 4 | `.cursor/rules/adapter-crewai.mdc` |
| 5 | `.cursor/agents/product-mgr.md` |
| 6 | AAMAD `epics-index.mdc` — Phase 2 persona mapping |

---

## Assumptions

1. `AAMAD_TARGET_RUNTIME=crewai` unless changed in SAD Audit.
2. MVP ships **Amazon US** as primary site adapter unless stakeholders choose otherwise.
3. Single concurrent browser per machine for MVP.
4. LLM model selection deferred to `@system.arch` / `@backend.eng` with cost caps.
5. Chat UI is **P1**; CLI proves crew first.

---

## Open Questions

1. Confirm MVP allowlist: **Amazon only** vs Amazon + Best Buy (etc.)?
2. Enable **headed human-assist** in MVP or strictly P1?
3. Required **output schema** — Markdown only vs JSON API for integrators?
4. Who signs off on **retail automation compliance** messaging?
5. Maximum **LLM spend per job** for production guardrails?

---

## Audit

| Field | Value |
|-------|--------|
| Timestamp | 2026-05-19T00:00:00Z |
| Persona | @product-mgr |
| Action | create-prd |
| Model | (IDE agent session) |
| Temperature | N/A |
| Runtime recorded | `crewai` (assumed default; confirm in SAD) |
| Prompt Trace | Omitted — requirements artifact only |
