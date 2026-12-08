# Social Engagement & API Responder

![Python](https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white)
![Meta Graph API](https://img.shields.io/badge/Meta%20Graph%20API-v27.0-0668E1?logo=meta&logoColor=white)
![Safety Guard](https://img.shields.io/badge/Safety-Anti--Repetition%20%26%20Ad--Shield-2EAD33)

API-driven inbound comment responder, DM triage, ad-shielded outbound niche engager, and LinkedIn routine manager with strict double-reply prevention and `<35%` rolling 72-hour anti-repetition enforcement.

## Architecture

```mermaid
flowchart LR
    A["Inbound Comments & DMs"] --> B["Meta Graph API Responder
(ig_replier.py, ig_dm_triage.py)"]
    B --> C["Double-Reply Prevention"]
    D["Following Feed"] --> E["Ad-Shield & Niche Guard
(ig_network_engager.py)"]
    E --> F["Anti-Repetition Engine (<35%)
(anti_repetition.py)"]
    G["LinkedIn Content Bank"] --> H["Routine & Outreach CLI
(linkedin_weekly_routine.py)"]
```

## Included Modules
- `src/ig_replier.py` — Zero-Playwright Meta Graph API comment responder with strict thread deduplication
- `src/ig_dm_triage.py` — Inbound DM classification & triage
- `src/ig_network_engager.py` — Ad-shielded, following-only outbound engager (capped daily rate)
- `src/core/anti_repetition.py` — Rolling 72-hour word-overlap guard (`<35%`)
- `src/linkedin_weekly_routine.py` — CLI for queued showcase posts & outreach templates

## Setup
```bash
cp .env.example .env
pip install -r requirements.txt
```
