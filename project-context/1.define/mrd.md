# Market Research Document (MRD)
# Agentic Browser Automation Tool (ALGO_BROWSE)

**Document ID:** ALGO_BROWSE-MRD-001  
**Version:** 0.1.0 (MVP scope)  
**Status:** Draft for Define-phase handoff  
**Selected Runtime (downstream):** `crewai` (default; Playwright integration via backend tools)

---

## Executive Summary

**Market opportunity.** Teams and power users increasingly need to turn open-ended web research goals (“find the cheapest 4K monitor on Amazon with 4+ stars”) into reliable, auditable outcomes without hand-writing brittle scrapers or maintaining site-specific scripts. The intersection of **LLM-driven planning**, **multi-agent orchestration** (CrewAI), and **real browser automation** (Playwright) addresses a growing gap between chat-only assistants (no live web truth) and traditional RPA (high setup cost, fragile selectors).

**Technical feasibility.** CrewAI provides declarative agent/task orchestration suitable for MVP sequential crews. Playwright offers cross-browser control, multi-tab/window management, and resilient interaction primitives. Combined, a goal-to-summary pipeline is achievable for MVP on a bounded set of retail/search sites, with explicit degradation paths for bot detection and dynamic DOM.

**Recommended approach.** Ship an **MVP focused on read-only shopping/research flows** (search → filter → compare → summarize), single-user local or small-team deployment, strict **security boundaries** (domain allowlists, no credential harvesting, secrets via env only), and **transparent failure reporting** when automation is blocked. Defer account login, checkout, CAPTCHA solving-as-a-service, and large-scale parallel crawling to post-MVP.

---

## 1. Market Analysis & Opportunity Assessment

### Key insights

1. **Research and procurement workflows are repetitive.** Analysts, founders, and ops staff repeatedly open tabs, apply filters, and copy prices/specs into spreadsheets or chat—high time cost, low differentiation.
2. **Generic LLM web browsing is inconsistent.** Products that rely on summarization without a real browser session risk stale or hallucinated product data; users in commerce/research domains penalize inaccuracy heavily.
3. **RPA and no-code scrapers don’t generalize to NL goals.** Zapier/Make, traditional RPA, and CSS-selector scrapers require per-site maintenance; natural-language goals need adaptive planning with guardrails.
4. **Agentic browser startups validate demand.** Open-source and commercial “browser agents” (e.g., browser-use, Stagehand, Multion-style products, Playwright MCP ecosystems) signal active investment; differentiation is **governed automation**, **auditability**, and **enterprise-safe defaults**.
5. **Compliance and site policies are first-class risks.** Unauthorized scraping, credential abuse, and CAPTCHA bypass create legal and reputational exposure—products that document boundaries win trust.

### Data points (indicative; verify before GTM)

| Signal | Indicative range | Implication |
|--------|------------------|-------------|
| RPA / intelligent automation market growth | High single-digit to low double-digit CAGR (industry reports, 2024–2026) | Budget exists for automation that reduces manual web work |
| Playwright adoption | Widely used in QA and increasingly in agents | Mature tooling reduces MVP engineering risk |
| CrewAI adoption | Active OSS community, YAML-first crews | Fits AAMAD Phase 2 build pattern |

### Target audience (primary personas)

| Persona | Goals | Pain today | WTP (MVP) |
|---------|-------|------------|-----------|
| **Power researcher** | Compare products, specs, prices across sites | Tab overload, manual filtering | Medium (time savings) |
| **Ops / procurement** | Repeatable sourcing checks | Brittle scripts | Medium–high if auditable |
| **Developer / data team** | Prototype NL-driven browser tasks | Build custom Playwright + LLM glue | High for OSS + API |
| **QA / support (secondary)** | Reproduce user journeys | Manual regression | Lower for MVP scope |

### Competitive landscape (representative)

| Category | Examples | Strengths | Gaps ALGO_BROWSE can address |
|----------|----------|-----------|------------------------------|
| Chat + plugins | General assistants with browsing | Low setup | Weak multi-step filters, audit trail |
| Browser agent OSS | browser-use, Stagehand, Playwright MCP | Fast demos | Governance, security policy, CrewAI crew contracts |
| RPA | UiPath, Power Automate | Enterprise workflows | NL goals, adaptive planning |
| Vertical shoppers | Honey, price trackers | Domain-specific | Not general goal-driven |

### Business case (MVP)

- **Value proposition:** Natural-language goal → governed browser session → structured summary with provenance (URLs visited, filters applied, timestamps).
- **ROI hypothesis:** 30–60 minutes saved per complex product-research task for target persona; MVP validates task success rate and time-to-summary before monetization.

---

## 2. Technical Feasibility & Requirements Analysis

### CrewAI capabilities (for this use case)

- **Strengths:** Role-based agents, task chains, tool binding, YAML externalization (per adapter-crewai), guardrails on outputs.
- **Limits:** Non-deterministic planning; needs explicit budgets (`max_iter`, timeouts); tool errors must be surfaced to users; memory off by default for reproducibility.

### Playwright capabilities

- **Strengths:** Real DOM interaction, multi-tab, network idle waits, screenshots/traces for debugging, headless/headed modes.
- **Limits:** Bot detection, CAPTCHA, heavy SPAs, shadow DOM complexity; rate limits and ToS vary by site.

### Integration requirements (MVP)

- Python runtime, CrewAI crew entrypoint, Playwright browser lifecycle per job (or pooled with strict isolation policy—see PRD).
- LLM provider via environment variables (no keys in artifacts).
- Optional: trace/screenshot capture to `project-context/2.build/logs` (redacted).

### Technical risks & mitigations

| Risk | Severity | Mitigation |
|------|----------|------------|
| Bot detection / CAPTCHA | High | Detect, halt, user message; no auto-solve in MVP |
| DOM drift | Medium | Planner + fallback selectors; limit MVP sites |
| LLM plan errors | Medium | Validator agent/task; max retries; structured output schema |
| Runaway tabs/actions | Medium | Tab budget, step budget, domain allowlist |
| Data leakage in logs | High | Redact secrets; no full page dumps in prod |

### Infrastructure (MVP)

- Local or single-container deployment; one concurrent browser per job recommended initially.
- Headed mode optional for debugging; headless default for CI.

---

## 3. User Experience & Workflow Analysis

### Primary user journey

1. User submits a **natural language goal** (CLI or chat UI in Phase 2).
2. System **plans** sub-goals (site, search terms, filters, sort criteria).
3. **Browser agent** opens context, searches, applies filters, opens detail tabs as needed.
4. **Extractor** gathers structured fields (title, price, rating, URL).
5. System returns a **clean summary** (ranked list + rationale + limitations).

### Human-in-the-loop triggers

- CAPTCHA or “verify you are human” interstitial.
- Login/account required to see results.
- Ambiguous goal (missing site, currency, region).
- Low confidence in extracted numbers.

### Success metrics (research-aligned)

| KPI | MVP target (initial) |
|-----|----------------------|
| Task completion (no fatal error) | ≥ 70% on golden scenarios |
| Summary factual grounding | ≥ 90% fields cite live page URL |
| Time to summary (P50) | < 3 min simple search/filter |
| User trust (qualitative beta) | Clear failure reasons when blocked |

---

## 4. Production & Operations Requirements

### Deployment (MVP)

- Developer-local first; document Windows/macOS/Linux Playwright install.
- No multi-tenant SaaS in MVP.

### Observability

- Per-run: goal, plan steps, URLs, tab count, duration, outcome status, bot-detection flag.
- Playwright trace on failure (configurable).

### Security & compliance (market expectation)

- **No** storage of user passwords in prompts or artifacts.
- **No** CAPTCHA-solving bypass as a product feature in MVP.
- Respect `robots.txt` / site ToS where enforced by policy module (best-effort; legal review for production).
- GDPR-style minimization: don’t persist page HTML unless required for debug and retention-bounded.

### Cost structure (MVP)

- LLM tokens (planning + extraction) + compute for browser sessions; dominant cost is LLM calls per step.

---

## 5. Innovation & Differentiation Analysis

### Unique value propositions (target)

1. **Goal-native UX** — Users state outcomes, not selectors.
2. **Crew separation of concerns** — Plan / act / extract / summarize with auditable task outputs.
3. **Safety-by-default** — Domain allowlists, step budgets, explicit bot-detection handling.
4. **Explainable summaries** — Provenance links and applied filters echoed in output.

### Future trends (post-MVP)

- Scheduled re-runs and price alerts.
- Authenticated sessions with vault integration (enterprise).
- Parallel crews for multi-site comparison.
- Human approval gates before any write action (forms, cart).

### Monetization (deferred)

- OSS core + hosted runner; enterprise policy pack; API metering per job.

---

## Critical Decision Points

| Decision | Recommendation |
|----------|----------------|
| Go/No-Go | **Go** for MVP on read-only research flows with strict guardrails |
| Runtime | **CrewAI** + Playwright tools |
| MVP sites | Start with **1–2 allowlisted domains** (e.g., Amazon US + one alternate) |
| Bot detection | **Detect and stop**; optional headed pause for human solve (manual) |
| Auth/checkout | **Out of scope** MVP |

---

## Risk Assessment Matrix

| Level | Items |
|-------|--------|
| **High** | Bot blocking; ToS/legal misuse; credential phishing if scope creeps |
| **Medium** | DOM changes; LLM cost overrun; incorrect price/rating extraction |
| **Low** | Playwright install friction; local firewall blocking browser |

---

## Actionable Recommendations

### Immediate (48 hours)

- Lock MVP golden scenarios (see PRD acceptance tests).
- Confirm `AAMAD_TARGET_RUNTIME=crewai`.
- Define domain allowlist and prohibited actions.

### Short-term (30 days)

- Implement sequential crew MVP; golden-path demos.
- Add bot-detection classifier (URL/title/DOM heuristics).
- Publish `.env.example` for LLM and Playwright settings.

### Long-term (6–12 months)

- Policy engine per tenant; authenticated flows; horizontal scaling of isolated browsers.

---

## Sources

| # | Source | Use |
|---|--------|-----|
| 1 | User query (ALGO_BROWSE Define phase) | Core product scope, CrewAI + Playwright |
| 2 | AAMAD README.md | Phase structure, runtime adapters |
| 3 | `.cursor/agents/product-mgr.md` | Artifact paths and persona contract |
| 4 | `.cursor/templates/mr-template.md` | MRD section structure |
| 5 | `.cursor/rules/adapter-crewai.mdc` | CrewAI MVP execution constraints |
| 6 | Playwright documentation (conceptual) | Browser automation feasibility |
| 7 | CrewAI documentation (conceptual) | Multi-agent orchestration patterns |
| 8 | Public discourse on browser agents (browser-use, Stagehand, Playwright MCP — category level) | Competitive landscape |

*Note: Quantitative market statistics should be refreshed with primary research before external GTM; figures above are directional for internal planning.*

---

## Assumptions

1. MVP users accept **read-only** automation (no purchase, no account creation).
2. Initial deployment is **single-user / dev machine** or equivalent isolated runner.
3. **English-language** retail UIs for golden scenarios unless extended in PRD.
4. LLM access is available via org-standard API keys in environment variables.
5. Users can complete a **manual CAPTCHA** in headed mode when optional human-assist is enabled (post-MVP toggle; documented as optional in PRD).

---

## Open Questions

1. Which **exact allowlisted domains** for MVP sign-off (Amazon only vs multi-site)?
2. Is **headed human-assist** required in MVP or Phase 2?
3. Target **LLM model and budget** per job (cost ceiling)?
4. Legal review scope for **retail site automation** in target jurisdictions?
5. Will Phase 2 include a **chat UI** or CLI-only for first demo?

---

## Audit

| Field | Value |
|-------|--------|
| Timestamp | 2026-05-19T00:00:00Z |
| Persona | @product-mgr |
| Action | create-mrd |
| Model | (IDE agent session) |
| Temperature | N/A (artifact generation) |
| Prompt Trace | Omitted — planning artifact; no production runtime execution |
