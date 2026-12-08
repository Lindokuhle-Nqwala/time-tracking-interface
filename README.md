# ⏱️ Time Tracking Interface

![tests](https://github.com/Lindokuhle-Nqwala/time-tracking-interface/actions/workflows/tests.yml/badge.svg)

A Python/Flask web app that makes logging work time quick and accurate. You choose a project and a task and enter how long you worked. The app places the time into your working day and sends it to **Jira** or **Tempo** through their REST APIs.

I built it as my capstone project during a software development internship in 2026: requirements, design, code, testing, releases and documentation.

![App screenshot](images/app.jpg)
*Demo mode with made-up projects: three entries were placed automatically around the lunch break, and a fourth is being previewed.*

## 🎯 The problem

Staff log their time in Tempo/Jira against the right project codes. Doing this by hand, entry by entry, is slow, and it's easy to pick the wrong code, overlap entries or round the hours wrongly.

## ✨ Features

- **Automatic placement:** entries fill the earliest free working time and skip lunch and existing entries, so they never overlap. A 2-hour entry at 11:00 becomes 11:00–12:00 + 13:00–14:00.
- **Project → task dropdowns** built from the Jira issue hierarchy, plus an "Other work" option for each space.
- **Log for a day, a week or a month** in one go.
- **Favourites:** star the codes you use most.
- **Two-way sync:** entries edited or deleted in Jira/Tempo are updated in the app. Failed submissions can be retried.
- **Three targets:** Jira worklogs, the Tempo API, or local-only (safe for testing).
- **Accessibility:** labels and ARIA, keyboard navigation and colour-contrast checks.

## 🧰 Tech stack

Python 3 · Flask · SQLite · HTML/CSS/JavaScript (single page, no framework) · Jira Cloud REST API v3 · Tempo API v4 · `requests` · `unittest`/`pytest` · GitHub Actions

## 🏗️ Architecture

```
Browser (public/index.html)
        │  JSON over HTTP
        ▼
Flask app (server.py) ── config.py (.env)
        │
        ├── lib/time_slot_manager.py   places time into free working minutes (pure logic)
        ├── lib/hierarchy.py           builds project → task lists
        ├── lib/database.py            SQLite: time entries, favourites, cached codes
        ├── lib/jira_api.py            Jira Cloud REST client (both API token types)
        └── lib/tempo_api.py           Tempo REST client
```

**Main endpoints:** `GET /api/projects` · `GET /api/projects/<key>/codes` · `POST /api/time-entries` · `POST /api/time-entries/bulk` · `POST /api/time-entries/<id>/retry` · `GET /api/reports/summary` · `GET /health/api`

## ✅ Testing and quality

- **78 automated tests** run against a **fake Jira and Tempo server** (`tests/fake_services.py`), so no real account is needed. They run on every push with GitHub Actions.
- During the internship: a test plan with 19 system test cases, 8 usability checks and 4 speed checks (under 100 ms); **17 defects logged, 15 closed**; releases v1.0 to v1.3, deployed from a release zip into a clean environment.
- The design pack included a requirements spec (11 functional, 5 non-functional requirements), user stories, UML diagrams (use-case, class, sequence), an ERD and wireframes.

## 🐞 Debugging stories

| Problem | Cause | Fix |
|---|---|---|
| Jira returned **404** | First a placeholder site URL, then the wrong endpoint (`/projects` instead of `/project/search`) | Called the API directly from PowerShell to isolate it, then fixed the endpoint and added a test |
| Jira returned **401** with some API tokens | Tokens created "with scopes" only work through Atlassian's gateway address | Added an automatic fallback to the gateway (`api.atlassian.com/ex/jira/{cloudId}`) |
| App crashed on **Windows** | `Africa/Johannesburg` time zone not found (Windows has no time zone database) | Added `tzdata`, with a fixed +02:00 fallback |
| **1.5 h logged as 1 h** | A silent rounding defect | Fixed in v1.1, with a regression test that fails on v1.0 |

## ▶️ How to run it

```bash
git clone https://github.com/Lindokuhle-Nqwala/time-tracking-interface.git
cd time-tracking-interface
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # then set WORKLOG_TARGET=none for a safe local demo
python server.py            # open http://localhost:3000
```

The demo uses `data/projects.json` and `data/codes.json` (made-up projects). To connect a real Jira site, fill in `JIRA_INSTANCE_URL`, `JIRA_USERNAME` and `JIRA_API_TOKEN` in `.env`. **Never commit `.env`.**

**Run the tests:** `pip install pytest && python -m pytest -q`

## 💡 What I learned

- Test against a **fake server** so you can reproduce API errors (401, 404, scoped tokens) on demand.
- Keep core logic like time placement free of databases and APIs, so it's easy to test.
- Write a regression test *before* fixing a bug, so it can't quietly come back.
- I used Claude as a coding assistant. I learned to check, test and question its suggestions rather than accept them.

## 🔜 Next steps

- Natural-language logging ("2h on the planning meeting") using an LLM, with the user confirming each entry
- A weekly summary report chart

---
*Note: the project names in the demo data are fictional. No company or client data is included.*

👤 **Lindokuhle Nqwala** · [LinkedIn](https://www.linkedin.com/in/lindokuhle-nqwala) · [GitHub](https://github.com/Lindokuhle-Nqwala)
