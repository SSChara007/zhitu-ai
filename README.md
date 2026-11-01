# ZhiTu AI (职途 AI)

> **An AI career assistant for students & early-career job seekers** — upload a resume, get an instant diagnostic, match it against a job description, rehearse a mock interview with live AI follow-up questions, receive a scored evaluation, and export an optimized resume. Runs **locally as a single-user app** — no account, no server-side storage, nothing persisted — but it is **not offline**: the text of your resume, the job description and your interview answers are sent to the LLM provider you configure. See [Privacy & Compliance](#privacy--compliance).

[![Version](https://img.shields.io/badge/version-3.0.0-blue.svg)](docs/RELEASE.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.0-green.svg)](https://flask.palletsprojects.com/)
![Platform](https://img.shields.io/badge/Platform-Windows%20(primary)%20%7C%20macOS%2FLinux%20(untested)-lightgrey)

`README.zh-CN.md` is the original Chinese edition. This is the English/English-primary edition.

---

## Table of Contents

- [Why ZhiTu AI](#why-zhitu-ai)
- [Feature Screenshots](#feature-screenshots)
- [Core Workflow](#core-workflow)
- [Tech Stack](#tech-stack)
- [Architecture](#architecture)
- [Getting Started](#getting-started)
- [Configuration](#configuration)
- [Testing](#testing)
- [Packaging a Single-File Executable](#packaging-a-single-file-executable)
- [Project Layout](#project-layout)
- [Privacy & Compliance](#privacy--compliance)
- [Troubleshooting](#troubleshooting)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

---

## Why ZhiTu AI

Many students and early-career job seekers struggle with three expensive, high-friction needs:

1. **Resumes that don't get interviews** — weak quantification, no target-keyword alignment, unstructured experiences.
2. **Unprepared interviews** — no way to rehearse against realistic, personalized questions before the real thing.
3. **No affordable feedback** — professional interview coaching can cost hundreds of dollars.

ZhiTu AI packages a **personal career-coaching agent** into a single local application: upload a resume, and the agent analyzes it; paste a job description, and it tells you exactly what's missing; rehearse an interview where the AI asks follow-up questions based on your actual answers; then walk away with a scored evaluation and an optimized resume.

**Local-first, not offline.** Files are parsed on your machine and inputs live in memory or in temporary files that are deleted immediately; no account is needed and nothing is written to a database. The text of your resume, the job description and your interview answers **are sent to the configured LLM provider** for semantic analysis — they are **not anonymized or redacted**, so treat that as third-party processing governed by the provider's own policy. ZhiTu AI operates no servers and keeps no record of you.

---

## Feature Screenshots

<table>
  <tr>
    <td align="center">
      <img src="docs/screenshots/home.png" alt="Home & daily tips" width="400"/><br/>
      <sub>Home — daily career tips carousel</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/diagnosis.png" alt="Resume diagnosis" width="400"/><br/>
      <sub>Resume diagnosis with scored findings</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/jd_match.png" alt="JD matching" width="400"/><br/>
      <sub>Job-description matching with missing-keyword map</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/interview.png" alt="Mock interview" width="400"/><br/>
      <sub>Mock interview with live AI follow-up questions</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/report.png" alt="Evaluation report" width="400"/><br/>
      <sub>Scored evaluation report with per-question feedback</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/optimized.png" alt="Optimized resume" width="400"/><br/>
      <sub>One-click optimized resume, exportable to Word/PDF</sub>
    </td>
  </tr>
</table>

---

## Core Workflow

A guided, step-by-step pipeline — each step runs independently and returns its own result (no long blocking calls):

```
Upload Resume  →  Structured Parsing  →  Resume Diagnosis
      →  Paste JD  →  JD Matching  →  Mock Interview (5–8 questions)
      →  Scored Evaluation  →  One-click Optimization  →  Export (Word/PDF)
```

| Step | Description |
|------|-------------|
| **Upload Resume** | Paste text or upload PDF/Word. Parsed locally; temp files deleted after processing. |
| **Structured Parsing** | AI extracts education / experience / projects / skills; the user can edit the result manually. |
| **Resume Diagnosis** | A scored list of weaknesses (quantification, layout, keywords, phrasing) — each with an exact quote from the resume and an actionable fix. |
| **JD Matching** | Paste a job description; get a match score, missing keywords, and direction for improvement. |
| **Mock Interview** | Generates 5–8 personalized questions (behavioral / technical / stress). The AI then asks **adaptive multi-round follow-ups** (up to 5): it judges whether your answer is specific enough, asks another follow-up only when needed, and stops as soon as it is. |
| **Evaluation** | Per-question feedback, expression, logic gaps, and professional advice, plus an overall score. |
| **Optimization** | One-click rewrite of key sections, exportable as `.txt` / `.docx` / `.pdf`. |

### Highlights

- **Adaptive multi-round follow-ups in interviews** — after each answer the AI judges whether it is specific enough and asks another targeted follow-up only if needed (up to 5 rounds; it stops early once the answer holds up). You can stop at any time ("that's enough, next question") or switch to fast mode, which caps follow-ups at 1 round.
- **Deep-training per question** — on the report page, tell the AI which question confused you and get a method to master that class of question.
- **Daily career tips** — a self-contained 7-item tip carousel on the home page; zero network requests.
- **Curated knowledge base** — user-editable (add/remove/search) across three corpora: resume pitfalls, JD keywords, and high-frequency interview questions.
- **Server-rendered, zero front-end framework** — most reliable UI with no build step.

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| **Language** | Python 3.10+ |
| **Web framework** | Flask 3.0 |
| **Templating** | Jinja2 (server-side rendering) |
| **LLM provider** | SiliconFlow — DeepSeek-V3 via an OpenAI-compatible API |
| **LLM client** | `openai` SDK (version-tolerant) |
| **PDF parsing** | `pdfplumber` |
| **DOCX parsing** | `python-docx` |
| **PDF generation** | `reportlab` (+ system CJK fonts; Chinese PDF output needs SimSun/YaHei on Windows or Droid/Noto on Linux — macOS/Linux paths are untested and fall back to Helvetica without them) |
| **Packaging** | PyInstaller (single-file `--windowed` executable) |
| **Testing** | `unittest` (unit + concurrency + e2e) |
| **Concurrency** | `threading` with reentrant locks + read-side snapshot isolation |

---

## Architecture

ZhiTu AI is a **monolithic Flask application** with a clean internal separation between the request layer, the LLM/domain services, and the in-memory session store. It is structured for both source mode and single-file PyInstaller packaging.

```
                 ┌────────────────────────────────────────────────────┐
                 │                     Browser                         │
                 └───────────────┬────────────────────────────────────┘
                                 │  HTTP (server-rendered HTML + JSON API)
                 ┌───────────────▼────────────────────────────────────┐
   Flask app  ──▶│  Routes layer (app.py)                             │
                 │   ├─ web/ (home/resume/flow/interview/report/system) │
                 │   └─ routes_analyze.py   async typewriter flow     │
                 └───────────────┬────────────────────────────────────┘
                                 │  deps injection (single shared state)
                 ┌───────────────▼────────────────────────────────────┐
   Services    ──▶│  services/   (domain logic, LLM-aware)             │
                 │   extract · diagnosis · matching · interview        │
                 │   optimize · build_resume · export · kb_admin      │
                 │   cache_util (per-session LLM result cache)        │
                 ├─────────────────────────────────────────────────────┤
   Infrastructure│  llm.py (unified LLM client: timeout/retry/errors)  │
                 │  thinking.py (async task state machine + watchdog) │
                 │  resume_parser.py (PDF/DOCX/text → clean text)     │
                 │  kb.py (knowledge-base injection into prompts)     │
                 │  config.py (env-driven configuration)              │
                 └───────────────┬────────────────────────────────────┘
                                 │  Python objects (in-memory, no DB)
                 ┌───────────────▼────────────────────────────────────┐
   State       ──▶│  _SESSIONS (sid → dict) — in-memory, TTL-cleaned   │
                 │  _CACHE (sid → cache) — per-session LLM cache       │
                 │  _TASKS (task_id → dict) — async job state          │
                 └────────────────────────────────────────────────────┘
```

### Key design decisions

**1. Dependency injection to eliminate the "double-module session split".**
The routes modules never `import app`. Instead `app.py` assembles `_APP_DEPS` and passes the shared session store, session lock, and helpers into each `register(app, deps)`. Because `python app.py` and `import app` would otherwise create two independent copies of `_SESSIONS` (one written by routes, one read by the context processor), this injection guarantees every thread — front-end request and background analysis alike — operates on the **same** state. This was the root cause of a step-indicator bug (steps never showing as done).

**2. Session-scoped caching of deterministic actions.**
Only *judgment-type* LLM calls (`extract`, `diagnose`, `match`, `questions`) are cached, keyed by `sha256(action + normalized input + model)`. Rewrite-type calls (`optimize`, `build`) are **never** cached — changing a single character must recompute. The cache is per-session, non-persistent, and follows the same 30-minute TTL as the session.

**3. Async "typewriter" thinking flow.**
Heavy LLM steps are submitted as background tasks: `POST /api/analyze` creates a task → a daemon thread runs the service → the front end polls `GET /api/analyze/<task_id>` and animates staged progress. A watchdog thread force-errors any task that runs past a hard timeout (`MAX_TASK_SECONDS = 300`), so the front end never polls a zombie forever.

**4. Concurrency safety via locks + read-side snapshots.**
Three reentrant locks protect the shared dict datastructures:
- `_SESSIONS_LOCK` — get-or-create and TTL cleanup (prevents `RuntimeError: dictionary changed size during iteration`, and concurrent first-visit clobbering).
- `_TASKS_LOCK` — task creation/update/cleanup; reads build a snapshot inside the lock.
- `_CACHE_LOCK` — cache get/put/drop.

LLM and network calls **never** hold a lock. Readers take `copy.deepcopy` (for the interview state consumed by the background evaluator) or a shallow copy (for render reads), giving zero lock contention under read/write load.

---

## Getting Started

### Prerequisites

- Python 3.10+
- An API key for SiliconFlow (free tier available) — sign up at [cloud.siliconflow.cn](https://cloud.siliconflow.cn/) and issue an `sk-` key.

### Install & run from source

```bash
# 1. Clone
git clone https://github.com/SSChara007/zhitu-ai.git
cd zhitu-ai

# 2. Create a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Set your API key
export SILICONFLOW_API_KEY=sk-xxxx   # Windows: set SILICONFLOW_API_KEY=sk-xxxx

# 5. Run
python app.py
```

Open http://127.0.0.1:5000 in your browser. If the port is busy, the app automatically tries the next available port.

> **No API key?** You can still launch — the home page shows a "Set API Key" box where you enter the key once. It is stored only on your local machine (see [Configuration](#configuration)).

### Try the full flow in minutes

Use the bundled sample data under `examples/` — no real resume needed:

1. Home → **Upload Resume** → paste `examples/sample_resume.txt`.
2. **Diagnose** → see the scored findings.
3. **Paste JD** → paste `examples/sample_jd.txt` → see the match score.
4. **Mock Interview** → answer or skip all questions → see the evaluation report (the report button appears only after every question has been handled).
5. **Optimize** → export.

There are six paired sample sets covering: tech back-end, operations/marketing, flawed-vs-excellent comparison, and a career-switch case.

### Health check

Open http://127.0.0.1:5000/health — it verifies the model is reachable and replies with a short sentence. Errors (missing key / quota / network) are explained in plain language.

---

## Configuration

All configuration is environment-driven (or stored in your local user profile for the API key):

| Variable | Default | Purpose |
|----------|---------|---------|
| `SILICONFLOW_API_KEY` | *(empty)* | SiliconFlow API key. If unset, read from the local user config file. |
| `SILICONFLOW_BASE_URL` | `https://api.siliconflow.cn/v1` | LLM provider base URL (override to switch providers). |
| `SILICONFLOW_MODEL` | `deepseek-ai/DeepSeek-V3` | Model name. **Use DeepSeek-V3**, not V3.2/V3.2-R1 — reasoning models carry a 40–100 s thinking chain and will blow the ≤30 s interaction budget. |
| `SESSION_TTL_SECONDS` | `1800` | In-memory session expiration (seconds). |
| `LLM_TIMEOUT_SECONDS` | `60` | Per-LLM-call timeout. |
| `LLM_MAX_RETRIES` | `4` | Retry count on transient failures. |
| `ZT_HEADLESS` | *(off)* | Suppresses popups / browser auto-open (used by tests). |

**Where the API key lives:** if not provided via environment, the key is stored in `%USERPROFILE%\.zhitu_ai\config.json` (Windows) or `~/.zhitu_ai/config.json` (macOS/Linux). It never leaves the machine and is never written into source code. Delete that file to clear the key.

---

## Testing

The unit suite under `tests/unit/` uses Python's built-in `unittest` and needs no live LLM — every model call is mocked. Run it from the project root with one command (19 files / **189 tests**):

```bash
# Full suite (Windows: python -m unittest discover -s tests\unit -t .)
python -m unittest discover -s tests/unit -t .

# Or a single file
python tests/unit/test_concurrency.py
python tests/unit/test_interview_state.py
```

The `tests/e2e_*.py`, `tests/real_e2e.py` and `tests/launch_smoke.py` scripts are different: they start a real server
and call a real provider, so they need a valid API key and **will consume tokens**.

The suite covers:
- **`test_concurrency.py`** — multithreaded stress tests using `threading.Barrier` to collide on the session / task / cache locks and verify snapshot reads. Guards against the `RuntimeError` and lost-update races.
- **`test_interview_state.py`** — the full interview state machine, adaptive multi-round follow-up logic, and deep-training flow.
- **`test_evaluate_answers.py`** — the unified answer-collection contract across sync and async paths.
- Plus cache, input-pipeline, thinking state machine, KB CRUD, and export tests.

---

## Packaging a Single-File Executable

A preconfigured PyInstaller spec is included. Building produces a self-contained exe with all resources embedded:

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm 职途AI.spec
```

Output: `dist/职途AI.exe` (~76 MB), with a custom icon, template/static/examples/knowledge-base embedded. On first launch it auto-opens the browser and offers an in-page API-key setup.

> The `.spec` dynamically resolves the `pdfminer/cmap` data directory from the installed package rather than hardcoding a local machine path, so it builds reliably on any machine.

**Packaging notes:**
- The exe runs `--windowed` (no console). If it fails to start, rebuild with `console=True` to capture logs.
- First build is slow (3–8 minutes).

---

## Project Layout

```
app.py                # Flask entry, DI assembly, in-memory sessions, context processor, port self-check
web/                  # Routes split by stage: home / resume / flow / interview / report / system
routes_analyze.py     # Async thinking flow: POST /api/analyze + polling GET + background handlers
config.py             # Env-driven configuration (API key / model / timeouts)
llm.py                # Unified SiliconFlow client: timeout / retry / error normalization / JSON fallback
thinking.py           # Async task state machine (+ watchdog + TTL cleanup)
kb.py                 # Knowledge-base injection into prompts
resume_parser.py      # PDF/DOCX → text → cleaning → size guards
services/             # extract · diagnosis · matching · interview · optimize · build_resume · export · cache_util · kb_admin
templates/            # Jinja2 pages (progress timeline · kb_admin)
static/css/           # Deep-space theme styling (CSS variables driven)
tests/                # Unit (tests/unit/*) + e2e / smoke scripts
examples/             # 6 paired sample resume+JD sets + test PDF
knowledge_base/       # Three JSON corpora (shipped in the exe)
```

---

## Privacy & Compliance

- **Local-first, not offline:** all user data lives only in server memory and in temporary files that are deleted immediately after processing. Nothing is written to disk persistently except (a) the API key you store in your user profile, (b) the knowledge-base JSON under `knowledge_base/`, if you edit it on the `/kb` page, (c) **optional** interview history — only when you tick "save to this machine" on the report page; it goes to `%USERPROFILE%\.zhitu_ai\history.json`, keeps the last 20 sessions (questions, your answers, scores — never the resume body), and can be wiped at any time from the "Interview review" page, and (d) a **score trail** — only the score, timestamp, and target job title (never resume content), appended automatically after a diagnosis or interview so the growth curve can work; it goes to `%USERPROFILE%\.zhitu_ai\trail.json`, keeps the last 500 points, and can be wiped separately from the same page.
- **One outbound data flow:** the text of your resume, JD and interview answers is sent to the LLM provider you configure (default: SiliconFlow) so it can perform the analysis. It is **not anonymized** — if that is not acceptable, point `SILICONFLOW_BASE_URL` at a self-hosted OpenAI-compatible endpoint and keep the data inside your own network.
- **No telemetry, no account, no identity collection.** A single in-memory session id ties the current browser session together; nothing is tied to the real user across sessions, and no analytics or error-reporting calls leave the process.
- Every page renders **"AI-generated content is for reference only; please review manually"** — the product is designed for human oversight of AI output.

---

## Troubleshooting

**`ModuleNotFoundError: No module named 'flask'` even though `pip install -r requirements.txt` succeeded.**
Look at where Python itself lives. If the interpreter sits at a *drive root* (`D:\python.exe`), `sys.prefix` comes out as `D:` with no separator, so site-packages resolves relative to whatever directory you are standing in — imports then fail whenever you run from a folder on that drive. The bundled `sitecustomize.py` repairs this for source runs launched from the project root; the clean fix is to install Python into a normal directory (e.g. `D:\Python314`) or to use a virtualenv built from such an interpreter.

**Port 5000 is busy / the page won't load after closing the browser.**
The app probes upward from 5000 and reports the port it actually took (also shown in the footer). Closing the browser does not stop the packaged exe — end the `职途AI` process from Task Manager, then launch again.

**Chinese text in exported PDFs shows boxes.**
`reportlab` needs a CJK font: SimSun/YaHei on Windows, Droid/Noto on Linux. Without one it falls back to Helvetica, which cannot render Chinese.

---

## Roadmap

- [x] v2.0 — Core 5-step flow, local-first compliance
- [x] v3.0 — Async "typewriter" thinking flow, live interview follow-ups, report dashboard, export to Word/PDF
- [x] Curated / user-editable knowledge base
- [ ] Cloud deployment reference (self-hosted) for teams
- [ ] More LLM providers as drop-in backends
- [ ] Interview history persistence (opt-in)
- [ ] Mobile-friendly interview rehearsal view

---

## Contributing

Contributions are welcome. Please:

1. Fork the repo and create a feature branch.
2. Keep changes minimal and consistent with the existing style.
3. Add/update unit tests; ensure the full suite stays green.
4. Open a PR with a clear description of the change and why.

Run the tests with `python -m unittest discover -s tests/unit -t .` before submitting.

For the release checklist (version bump, screenshots, packaging, license audit), see [`docs/RELEASE.md`](docs/RELEASE.md).

---

## License

[MIT](LICENSE) © ZhiTu AI contributors

---

<div align="center">
  <sub>Open source (MIT) · Runs locally · Human-verified AI</sub>
</div>
