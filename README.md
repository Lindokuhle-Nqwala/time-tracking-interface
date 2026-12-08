# Time Tracking Interface

![tests](https://github.com/Lindokuhle-Nqwala/time-tracking-interface/actions/workflows/tests.yml/badge.svg)

A Flask web app for logging work hours against Jira tasks. You pick a project and task and say how long you worked; the app fits the time into the free parts of your working day and sends it to Jira or Tempo through their REST APIs.

I built it as my capstone project during a software development internship in 2026, from requirements and design through to testing and releases.

![Screenshot](images/app.jpg)

The project names in the demo data are made up.

## Why

Time was being logged in Tempo/Jira one entry at a time. It was slow, and it was easy to pick the wrong code, overlap two entries or round hours wrongly.

## Features

- New entries fill the earliest free time and skip lunch and existing entries, so nothing overlaps. Two hours logged at 11:00 becomes 11:00-12:00 and 13:00-14:00.
- Project and task dropdowns built from the Jira issue hierarchy
- Log the same time across a week or a month in one go
- Favourite codes
- Entries edited or deleted in Jira/Tempo are picked up by the app, and failed submissions can be retried
- Can send to Jira, to Tempo, or save locally only
- Keyboard navigation, labels and colour contrast checked

## Stack

Python, Flask, SQLite, plain HTML/CSS/JavaScript, Jira Cloud REST API v3, Tempo API v4, requests, pytest, GitHub Actions

## Structure

```
public/index.html          the page
server.py                  Flask routes
config.py                  settings from .env
lib/time_slot_manager.py   fits time into free working minutes
lib/hierarchy.py           builds project and task lists
lib/database.py            SQLite storage
lib/jira_api.py            Jira client
lib/tempo_api.py           Tempo client
tests/                     78 tests, including a fake Jira/Tempo server
```

## Testing

The 78 automated tests run against a fake Jira and Tempo server (`tests/fake_services.py`), so they don't need a real account. They run on every push.

During the internship I also wrote a test plan (19 system test cases, 8 usability checks, 4 speed checks), logged 17 defects and closed 15, and released versions 1.0 to 1.3.

## Problems I ran into

| Problem | Cause | Fix |
|---|---|---|
| Jira returned 404 | Placeholder site URL, then the wrong endpoint (`/projects` instead of `/project/search`) | Tested the API directly from PowerShell to narrow it down, fixed the endpoint and added a test |
| Jira returned 401 for some tokens | Tokens created with scopes only work through Atlassian's gateway address | The client now falls back to `api.atlassian.com/ex/jira/{cloudId}` |
| Crash on Windows | Windows has no time zone database, so `Africa/Johannesburg` wasn't found | Added `tzdata`, with a fixed +02:00 fallback |
| 1.5 hours logged as 1 hour | Rounding bug | Fixed in v1.1 with a regression test |

## Running it

```bash
git clone https://github.com/Lindokuhle-Nqwala/time-tracking-interface.git
cd time-tracking-interface
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # WORKLOG_TARGET=none runs it locally only
python server.py                 # http://localhost:3000
```

Tests: `pip install pytest`, then `python -m pytest -q`

## What I'd do next

- Let people type entries in plain language ("2h on the planning meeting"), confirming each one before it's logged
- A weekly summary chart
