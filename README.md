# AwardScout (ADK-Python Concierge Track Starter)

**AwardScout** is a strictly synthetic multi-agent concierge system built for the *AI in 5 Days Assessment Agent* project. It monitors mock US-to-international airline promotional award feeds, calculates effective credit-card transfer bonus value (cents-per-point), and pauses at a Human-in-the-Loop (HITL) confirmation gate before staging any simulated award hold.

> **Security notice:** This repository contains **100% synthetic/mock data** and zero real airline APIs, Google-internal code, URLs, credentials, or API keys.

## Architecture

```text
User Query
   │
   ▼
[awardscout_coordinator] (Gemini Flash)
   ├── System constitution, guardrails, history compaction, SQLite state
   └── Sequential Pipeline:
        ├── 1. [promo_feed_scanner] (Gemini Flash)
        │       └── get_user_points_wallet, search_international_award_promos
        ├── 2. [valuation_transfer_optimizer] (Gemini Pro)
        │       └── calculate_transfer_ratio_value (transfer bonus + CPP math)
        └── 3. [alert_hold_agent] (Gemini Flash · HITL Gate)
                └── stage_simulated_award_hold (requires confirmed=True)
   │
   └── Async background task: consolidate_preferences_async()
```

## Quickstart (Local Offline Synthetic Mode)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Run the offline demo (works with zero live API keys)
python3 -m awardscout.agent --demo

# Approve the simulated hold explicitly (HITL confirmed)
python3 -m awardscout.agent --demo --confirm-hold

# Run the automated evaluation suite
pytest evals/test_eval_suite.py
```

When `google-adk` is installed and `GEMINI_API_KEY` is set via environment or Secret Manager, `awardscout.agent.root_agent` is ready for `adk run awardscout` or `adk web`.

## Rubric Coverage Map (95 pts)

| Category | Criteria | Implementation |
| --- | --- | --- |
| Tool & Interface Design (20) | Docstrings, descriptive names, JSON schemas, guided errors | `awardscout/tools.py`, `awardscout/schemas.py` |
| Context & Memory (20) | System constitution, history compaction, SQLite state, async consolidation | `awardscout/agent.py`, `awardscout/memory.py` |
| Orchestration & Logic (20) | Coordinator + Sequential pattern, Flash/Pro routing, guardrails, HITL hook | `awardscout/agent.py`, `awardscout/guardrails.py` |
| Observability & Tracing (20) | JSON logs, intent vs. outcome, OpenTelemetry spans, PII redaction | `awardscout/observability.py` |
| Infrastructure & CI/CD (15) | Golden eval suite, Terraform IaC stub, Secret Manager loader | `evals/test_eval_suite.py`, `infra/`, `awardscout/secrets.py`, `.github/workflows/ci.yml` |
