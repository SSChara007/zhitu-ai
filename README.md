# ZhiTu AI (职途 AI)

> **A single-user career agent for students and early-career job seekers** — diagnose a resume, match it against a job description, rehearse an interview with adaptive follow-ups, review a scored report, and export an optimized resume. It runs as a **local Flask app on `127.0.0.1`**: no account, no hosted service, no telemetry. It is **local-first, not offline** — the resume, JD and interview answers you submit are sent to the model endpoint you configure. See [Privacy & Compliance](#privacy--compliance).

[![Version](https://img.shields.io/badge/version-3.1.0-blue.svg)](docs/RELEASE.md)
[![Release](https://img.shields.io/badge/release-v3.0.0-2ea44f.svg)](https://github.com/SSChara007/zhitu-ai/releases/tag/v3.0.0)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.x-green.svg)](https://flask.palletsprojects.com/)
![Platform](https://img.shields.io/badge/Platform-Windows%20(primary)%20%7C%20macOS%2FLinux%20(untested)-lightgrey)

`README.zh-CN.md` is the Chinese edition. The full layer-by-layer breakdown, request trace and file table live in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Three things this project does differently

These are the three claims worth checking first — and the order in which they are usually demonstrated.

1. **Five layers of follow-up, not one question per answer.**
   After each interview answer the model makes one small judgment: *is this answer specific enough, or is there a concrete thread worth pulling?* In **deep** mode it can follow up up to **5 rounds**, stopping early as soon as the answer holds up. **Fast** mode caps it at 1. The user can stop at any time. The judgment is isolated in `services/interview.decide_followup()`; the state transition is isolated in `services/interview_flow.py`. Every follow-up carries a one-line "why this question" (what is missing from your last answer: no result, no numbers, avoided the conflict …), and when a question closes the page says why (you filled in the action and result / reached the round cap / you clicked 够了). Both come from the same judgment call (`why` / `reason`); if the model omits them they are simply not shown.
2. **Data stays on this machine — with one explicit exception.**
   No account, no server-side database, no telemetry, no CDN. Uploaded files are parsed **in memory**, not in temp files. Persisted user data is a short whitelist under `%USERPROFILE%\.zhitu_ai\` (API key, opt-in interview review, score trail), and **none of those files contain the resume body**. The exception is deliberate and disclosed: resume / JD / answer text is sent to the model provider you configure, unredacted.
3. **A loop from resume to retrospective, not a one-shot generator.**
   Upload → diagnose → match a JD → interview → scored report → three concrete next actions → per-question deep training → optimized resume and export. Successful diagnoses and interviews add a score point to a local trail, so the same person can see whether the next attempt actually improved.

---

## What it does

There are two entry points. Both use the same local knowledge base and the same model endpoint.

### Entry 1 — the full five-step flow

The top step bar tracks five steps; the evaluation report is produced inside step 4, and optimization is step 5.

| Step | What happens |
|---|---|
| **1. Upload** | Paste text or upload PDF / DOCX / TXT. Parsing happens in memory; oversized inputs are rejected with a readable message. |
| **2. Diagnose** | The model returns a scored list of issues (quantification, layout, keywords, phrasing), each with a quote from the resume and a fix. |
| **3. Match** | Let the AI recommend directions and positions from your resume and draft a typical JD (editable), or upload/paste your own JD; get a match score, missing keywords, and a direction for improvement. |
| **4. Interview** | Generate six personalized questions (two behavioral, two technical, two stress). Answer one at a time with adaptive multi-round follow-ups. The evaluation then returns per-question feedback, expression/logic analysis, professional advice, and an overall score. |
| **5. Optimize** | One-click rewrite of key sections; export `.txt` / `.docx` / `.pdf`. |

The report page also exposes:

- **Three next actions** derived by rules from the report (lowest-scoring question, a weakness repeated across questions, the first improvement plan) — see [design decisions](#design-decisions-worth-knowing).
- **Per-question deep training** — tell the model what confused you about a question and get a method for that class of question.
- **On-demand model answers** — a full sample answer is generated only when you open it, keeping the report itself fast.
- **Opt-in local review** — save the report to this machine, or delete it later from the review page.

### Entry 2 — the training ground

`/train` is the “experienced user” shortcut: no resume and no JD required.

Pick a category (behavioral / technical / stress) or let it choose, answer one question, take up to 5 follow-ups, see a model answer, then retry the same question or draw a new one. It does not create a report and does not touch the interview state; it stores its state under `data["trainer"]`, while the report page’s deep-training chats use `data["train"]`.

### Supporting pages

- `/progress` — read-only five-step timeline; completed steps link back to their results without another model call.
- `/interview/history` — local interview review plus the score trail; both can be deleted independently.
- `/kb` — browse and edit the three local corpora (resume pitfalls, JD keywords, interview questions).
- `/health` — a one-sentence model connectivity check with plain-language error explanations.
- `/` — daily career-tip carousel, dual entry points, and first-run API-key setup (three-step key guide + a no-key sample entry); with a key, the balance of DeepSeek / SiliconFlow is shown on the home page.
- `/example` — a no-key, no-upload sample experience: one handwritten resume diagnosis and one follow-up exchange.

---

## How it's built

```mermaid
graph TD
  B["Browser<br/>server-rendered HTML"] --> T["Page layer · templates/<br/>Jinja2, no front-end framework"]
  T --> W["Controller layer · web/ + routes_analyze.py<br/>parse → call service → render/redirect"]
  W --> S["Domain layer · services/<br/>state machines, LLM orchestration, rules"]
  W --> M["In-memory sessions<br/>_SESSIONS, 30 min TTL"]
  W --> D["Data layer · store/<br/>atomic local JSON"]
  S --> L["External · llm.py<br/>user-configured model (the only user-data flow)"]
  W --> I["External · services/intel.py<br/>dev console only · public job/career sources (no login)"]
  S --> K["knowledge_base/*.json<br/>question bank, keywords, pitfalls"]
  D --> F["%USERPROFILE%/.zhitu_ai/<br/>config.json · history.json · trail.json"]
```

Three sentences are enough to place any change:

- **Page layer** is server-rendered Jinja2; there is no front-end build step and no JavaScript framework.
- **Controller layer** (`web/*.py`) only parses the request, calls a service, and renders or redirects. State transitions such as “ask another follow-up or advance” live in `services/`.
- **Domain layer** (`services/`) operates on plain dicts and is testable without Flask; `store/` owns local persistence; `app.py` only assembles the app, injects shared objects through `_APP_DEPS`, and runs the port self-check.

Read [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the layer rules, a step-by-step trace of `POST /interview/answer`, the per-file responsibility table, and the exact disk whitelist.

<img src="docs/screenshots/architecture.png" alt="Layered architecture" width="900"/>

Every module in that picture is the real one — line counts included.

---

## Design decisions worth knowing

1. **Dependency injection instead of `from app import ...`.**
   Running `python app.py` makes the entry module `__main__`; a route that does `import app` executes `app.py` a second time as module `app`, creating two `_SESSIONS` dicts. The routes would write one and the context processor would read the other — the step bar would never show completed steps. `app.py` therefore builds `_APP_DEPS` and passes the same session store and lock into every `register(app, deps)`.

2. **SSE streaming is wired on the report page; interview answers stay synchronous.**
   `llm.chat_stream()` now drives the report's model-answer and deep-training blocks (`/report/answer/<qid>/stream`, `/report/train/<qid>/stream`, consumed with `ZT.streamSSE`); the first chunk arrives in roughly 3-4 s instead of waiting for the whole answer. Neither flow switches page state, so the old "state switch after the stream ends" problem does not apply.
   Interview answers still use the synchronous page: `/interview/answer_stream` only emits the follow-up as one block after a synchronous JSON decision, so streaming brings no per-token benefit and switching state would still need a full re-render.

3. **Questions are a bank-first pipeline, not free generation.**
   A model asked to invent questions from scratch drifts toward “tell me about yourself”. The 12 stable skeletons in `knowledge_base/seed_interview_questions.json` own *what* is asked (category, focus, follow-up direction); the model only rewrites the wording for this resume and this JD. A validator then rejects blacklisted prompts, questions outside 8–80 characters, and duplicates; failed items get one retry, then fall back to the skeleton. Placeholders such as `{keywords}` are filled before display.

4. **The report’s “three next actions” are computed by rules, not by another model call.**
   The evaluation already takes roughly 10–12 seconds. Asking the model to decide what to do next adds latency and makes the result non-reproducible. `services/report_actions.derive()` deterministically picks the lowest-scoring question, the weakness repeated across questions, and the first improvement plan (or a sensible fallback), always returning exactly three actions with stable ordering.

5. **Interview review and score trail are two files, and neither is SQLite.**
   `history.json` holds at most 20 review records (questions, answers, scores/comments), while `trail.json` holds at most 500 lightweight points (score, time, kind, job label). Making them separate means clearing scores does not delete reviews (and vice versa), and drawing a growth curve does not need to load answers. For a single-user local app, atomic JSON writes are enough; a database would add a dependency and a file-locking surface without buying anything. Both files use field whitelists, so a future caller cannot accidentally persist the resume body.

6. **The LLM cache is session-scoped and only covers judgment-type actions.**
   `extract`, `diagnose`, `match`, `questions` and `answer` are cached under a key of `sha256(action + normalized input + model)`; changing one character in the resume or JD causes a miss, and switching models causes a miss. Rewrite-type calls (`optimize`, `build`) are never cached because one character must recompute. Each session gets at most 32 entries (FIFO), and the cache lives exactly as long as the 30-minute session. `cache_util.drop_sid()` is called both on session expiry and on real invalidation, so expired sessions do not leave orphaned cache buckets behind.

7. **Binding to `127.0.0.1` is an architectural constraint, not a deployment preference.**
   There is no account model, no authentication, and no per-user isolation: a browser cookie holds a random `sid`, and `_SESSIONS` is one process-wide dict. Exposing that port would let any client with a `sid` read the corresponding session. The app is built for one machine and one user; adding a public URL would require a real identity and authorization layer first.

8. **The scored report arrives first; sample answers are lazy.**
   Asking for a 200-word model answer for every question turned evaluation into a 40-second wall. The report prompt explicitly forbids `model_answer`; the report returns in roughly 10–15 seconds, and `POST /report/answer/<qid>` generates a sample only when the user opens that question.

---

## Quick start

### Prerequisites

- Python 3.10+
- An API key for one supported provider:
  - **SiliconFlow** (default; free tier available): [cloud.siliconflow.cn](https://cloud.siliconflow.cn/)
  - **DeepSeek official**: [platform.deepseek.com](https://platform.deepseek.com/api_keys)
  - **Zhipu GLM**: [open.bigmodel.cn](https://open.bigmodel.cn/usercenter/apikeys)
  - **Kimi (Moonshot)**: [platform.moonshot.cn](https://platform.moonshot.cn/console/api-keys)
  - **Qwen (Alibaba Cloud Bailian)**: [bailian.console.aliyun.com](https://bailian.console.aliyun.com/?apiKey=1)
  - Any other OpenAI-compatible platform: choose "Other platform" in the home page setup and fill in the endpoint and model

### Install and run

```bash
git clone https://github.com/SSChara007/zhitu-ai.git
cd zhitu-ai

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# reproducible (same versions as the released exe): pip install -r requirements.lock

# Option A — SiliconFlow
export SILICONFLOW_API_KEY=sk-xxxx        # Windows: set SILICONFLOW_API_KEY=sk-xxxx

# Option B — DeepSeek official
# export DEEPSEEK_API_KEY=sk-xxxx
# export ZHITU_PROVIDER=deepseek

python app.py
```

Open <http://127.0.0.1:5000>. If the port is busy, the app tries the next port up to 5019 and reports the actual port in the footer.

> **No key at launch?** The home page shows a setup box. The key is written only to `%USERPROFILE%\.zhitu_ai\config.json` (Windows) or `~/.zhitu_ai/config.json`; it is never written into source or uploaded. The in-page box uses the provider selected by `ZHITU_PROVIDER` (default: SiliconFlow), so set that variable before first launch if you intend to use DeepSeek official.

### Five-minute walkthrough

The repository ships five paired resume + JD sample sets under `examples/` (plus a test-upload PDF):

1. Home → **Upload resume** → paste `examples/sample_resume.txt` (or upload the matching PDF).
2. **Diagnose** → inspect the scored findings.
3. **Choose a job direction** → let the AI recommend directions/positions from your resume (or paste `examples/sample_jd.txt`) → inspect the match score and missing keywords.
4. **Mock interview** → answer or skip the questions; the report button appears after all questions have been handled.
5. **Optimize** → export `.txt` / `.docx` / `.pdf`.

The sets cover a tech backend role, an operations role, a flawed-vs-excellent comparison, and a career-switch case.

### Health check

Open <http://127.0.0.1:5000/health>. It performs a tiny model call and explains missing-key, quota, and network failures in plain language.

---

## Configuration

Configuration is environment-driven, with a local fallback file for the API key and provider overrides.

| Variable | Default | Purpose |
|---|---|---|
| `SILICONFLOW_API_KEY` | *(empty)* | Key for the OpenAI-compatible endpoint. If unset, read from the local config file. |
| `DEEPSEEK_API_KEY` | *(empty)* | DeepSeek official key. Used when the provider resolves to `deepseek`. |
| `ZHITU_PROVIDER` | inferred | `siliconflow` / `deepseek` / `zhipu` / `moonshot` / `dashscope` / `custom`. If unset, a machine with only `DEEPSEEK_API_KEY` resolves to DeepSeek; otherwise SiliconFlow. |
| `SILICONFLOW_BASE_URL` | provider default | Override the endpoint (also the way to point at a self-hosted OpenAI-compatible server). |
| `SILICONFLOW_MODEL` | provider default | Model name. SiliconFlow defaults to `deepseek-ai/DeepSeek-V3`; DeepSeek official defaults to `deepseek-flash`. |
| `SESSION_TTL_SECONDS` | `1800` | In-memory session lifetime. |
| `LLM_TIMEOUT_SECONDS` | `45` | Per-call timeout (retries: 3 attempts total). |
| `LLM_MAX_RETRIES` | `3` | Attempts per call for transient failures (4xx are not retried). |
| `ZT_DATA_DIR` | *(unset)* | Override `%USERPROFILE%\.zhitu_ai\`; used by tests and demos. |
| `ZT_HEADLESS` | *(off)* | Suppress popups / browser auto-open (used by automation). |

**Provider resolution order:** explicit environment variables → local `config.json` (`api_key`, `provider`, `base_url`, `model`) → provider defaults. Saving a key in the UI writes `api_key`, `provider` and that provider's `base_url`/`model` into `config.json` (for "Other platform" these are the ones you filled in); you may also edit it by hand.

**Note:** `SILICONFLOW_BASE_URL` / `SILICONFLOW_MODEL` are legacy names: they take highest precedence and apply to *every* provider (explicit env > local config > provider defaults). To change the endpoint/model for one provider only, use "Other platform" in the UI or set `base_url` / `model` in `config.json`.

**Model choice:** use a non-reasoning model. Reasoning models add a 40–100 s thinking chain and break the interaction budget. Latency is variable even on the recommended models: the same kind of call has been measured anywhere from about 11 s to 27 s, so allow demo headroom.

---

## Tests

The unit suite lives in `tests/unit/` and uses Python’s built-in `unittest`. Every model call is mocked; no API key is needed.

**Current baseline: 116 files / 1094 tests.**

```bash
# Full suite (Windows: python -m unittest discover -s tests\unit -t .)
python -m unittest discover -s tests/unit -t .

# A single file
python tests/unit/test_concurrency.py
python tests/unit/test_interview_flow.py
```

Coverage highlights:

- **`test_concurrency.py`** — multithreaded collisions on the session / task / cache locks, using `threading.Barrier`; verifies snapshot reads and guards against lost updates.
- **`test_interview_flow.py` / `test_followup_rounds.py`** — the per-question state machine, fast/deep limits, early stop, skip paths and duplicate-question rejection.
- **`test_question_bank.py`** — skeleton selection, blacklist, length validation, fallback and `{keywords}` filling.
- **`test_report_actions.py`** — deterministic three-action derivation and truncation.
- **`test_cache_util.py` / `test_cache_effective.py`** — hit/miss semantics, session isolation, entry cap and `drop_sid()`.
- **`test_history.py` / `test_trail.py` / `test_history_entry.py`** — field whitelists, bounded retention, atomic writes and independent deletion.
- **`test_eval_alignment.py`** — report entries aligned by question id when the model returns them out of order.
- **`test_trainer.py`**, **`test_viz.py`**, **`test_schema_coercion.py`**, **`test_export.py`**, **`test_input_pipeline.py`** — the remaining domain surfaces.

The `tests/e2e_*.py`, `tests/real_e2e.py` and `tests/launch_smoke.py` scripts start a real server and call a real provider. They need a valid key and **will consume tokens**; they are not part of the pre-commit suite.

---

## Packaging a single-file executable

A preconfigured PyInstaller spec is included:

```bash
pip install pyinstaller
python -m PyInstaller --noconfirm 职途AI.spec
```

Output: `dist/职途AI.exe` — currently **82,151,736 bytes (≈78 MB)** (v3.1.0 candidate build; the v3.0.0 release asset is 82,098,331 bytes), built 2027-01-02, with the icon and templates/static/examples/knowledge-base embedded. Build artifacts are not committed; keep them outside the source tree.

- The exe runs `--windowed`; if it fails to start, rebuild with `console=True` to capture logs.
- The first build takes roughly 3–8 minutes.
- On first launch it opens the browser and offers in-page API-key setup.

---

## Screenshots

<table>
  <tr>
    <td align="center">
      <img src="docs/screenshots/home.png" alt="Home & daily tips" width="400"/><br/>
      <sub>Home — daily career tips and both entry points</sub>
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
      <sub>Mock interview with adaptive AI follow-ups</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/report.png" alt="Evaluation report" width="400"/><br/>
      <sub>Scored report with three next actions and per-question feedback</sub>
    </td>
    <td align="center">
      <img src="docs/screenshots/optimized.png" alt="Optimized resume" width="400"/><br/>
      <sub>One-click optimized resume, exportable to Word/PDF</sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/screenshots/training.png" alt="Training ground" width="400"/><br/>
      <sub>Training ground — one question at a time, no resume or JD required</sub>
    </td>
    <td align="center">
      <sub>The second entry point. Drill a single question, take up to five adaptive<br/>
      follow-ups, compare with a model answer, then redo it or draw another.</sub>
    </td>
  </tr>
</table>

<p align="center"><img src="docs/screenshots/followup.gif" alt="Adaptive follow-up with a why and a closing reason" width="640"/><br/><sub>Adaptive follow-up: each question says why it is asked; the closing reason is shown when a question ends (GIF, ~8s)</sub></p>

---

## Project layout

```
app.py                # Flask assembly, DI, in-memory sessions, context processor, port probe
web/                  # 9 files: home / resume / flow / interview / report / trainer / system / common
routes_analyze.py     # async thinking flow: POST /api/analyze + polling GET
services/             # 24 files: domain logic and LLM orchestration (interview, question bank, cache, intel, ...)
store/                # 4 modules: paths / atomic JSON / interview review / score trail
templates/            # 18 Jinja2 pages
static/               # local CSS/JS only (no CDN, no front-end build)
config.py             # provider resolution, version, TTL, resource paths
llm.py                # OpenAI-compatible client: timeout / retry / error normalisation
thinking.py           # async task state machine + watchdog
resume_parser.py      # PDF/DOCX/TXT → clean text, in memory
kb.py                 # knowledge-base prompt injection
tests/unit/           # 116 test files / 1094 tests (no live model, no live network)
examples/             # five paired resume + JD sample sets + test_upload.pdf
knowledge_base/       # three JSON corpora, embedded in the exe
docs/                 # ARCHITECTURE.md, HANDOFF.md, RELEASE.md, screenshots/
```

For the responsibility of every file, including non-empty line counts, see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Privacy & Compliance

- **Local-first, not offline.** All user data lives in process memory and, for uploaded files, is parsed directly from memory — no temporary file copy is written. Nothing is written to disk persistently except (a) the API key you store in your user profile, (b) the knowledge-base JSON under `knowledge_base/`, if you edit it on `/kb`, (c) **optional** interview review — only when you tick “save to this machine” on the report page; it goes to `%USERPROFILE%\.zhitu_ai\history.json`, keeps the last 20 records (questions, your answers, scores/comments, and a truncated job label from the JD — **never the resume body**), and can be wiped at any time from “Interview review”; and (d) a **score trail** — only the score, timestamp, kind and an optional target-job label (**never resume content**), appended automatically after a diagnosis or interview so the growth curve can work; it goes to `%USERPROFILE%\.zhitu_ai\trail.json`, keeps the last 500 points, and can be wiped separately from the same page.
- **One outbound *user-data* flow:** the text of your resume, JD and interview answers is sent to the LLM provider you configure (defaults: SiliconFlow or DeepSeek official, depending on your key) so it can perform the analysis. It is **not anonymized**. If that is not acceptable, point `SILICONFLOW_BASE_URL` at a self-hosted OpenAI-compatible endpoint and keep the data inside your own network.
- **Developer console feed fetch (dev builds only).** When the app is started with `--dev` / `ZT_DEV=1`, the local developer console fetches public job/career sources — Google News Chinese topic queries, Nowcoder search results and GitHub search (no login required) — to show a “what’s happening in the industry” reference block plus a daily brief and a 7-day report. The requests carry only a `ZhituAI-Dev/1.0` User-Agent — **no resume, JD, answer text or other local data**. Fetched items are cached in `%USERPROFILE%\.zhitu_ai\intel_cache.json`; one line per day is appended to `%USERPROFILE%\.zhitu_ai\opc_reports\intel_history.jsonl` and the weekly report is written to `opc_reports\intel_week_YYYYMMDD.md`. Without the dev flag the module is not loaded, no request is made, and `/__dev/intel` does not exist.
- **No telemetry, no account, no identity collection.** A single in-memory session id ties the current browser session together; nothing is tied to the real user across sessions, and no analytics or error-reporting calls leave the process. Page assets are local — there is no CDN or third-party script.
- **Loopback only.** The server binds `127.0.0.1`; there is no authentication. Do not put it behind a public reverse proxy: the in-memory session model assumes one trusted machine.
- Every page renders **“AI-generated content is for reference only; please review manually.”**

---

## Troubleshooting

**`ModuleNotFoundError: No module named 'flask'` even though dependencies installed.**
If Python sits at a *drive root* (`D:\python.exe`), `sys.prefix` becomes `D:` with no separator, so site-packages resolves relative to the current directory. The bundled `sitecustomize.py` repairs this for source runs from the project root; the clean fix is a normal install directory (e.g. `D:\Python314`) or a virtualenv built from one.

**Port 5000 is busy / the page will not load after closing the browser.**
The app probes upward from 5000 and reports the port it took. Closing the browser does not stop the packaged exe; end the `职途AI` process from Task Manager and launch again.

**Chinese text in exported PDFs shows boxes.**
`reportlab` needs a CJK font: SimSun/YaHei on Windows, Droid/Noto on Linux, PingFang on macOS. Without one it falls back to Helvetica, which cannot render Chinese.
The app now probes for a font at startup; when none is found the export pages show a plain notice next to "Download PDF" telling you to use Word (.docx needs no font) instead of letting you find out after the download.

**A step seems to take much longer than usual.**
Provider latency varies. The same kind of call has been measured between roughly 11 s and 27 s; the UI shows staged progress rather than pretending a fixed duration. For a live demo, run one warm-up call and keep buffer time.

---

## Roadmap

- [x] v2.0 — Core five-step flow, local-first compliance wording
- [x] v3.0 — Async “typewriter” progress, adaptive multi-round follow-ups, report dashboard, Word/PDF export
- [x] Trainer entry (`/train`), question-bank pipeline, rule-derived report actions, session-scoped cache
- [x] Local interview review and score trail, both independently removable
- [x] `web/` + `services/` + `store/` split with dependency injection
- [x] Re-wire front-end streaming after the end-of-stream state-switch fix (2027-01-01: report page's model-answer and deep-training blocks now stream over SSE; interview answers stay synchronous, see HANDOFF 51)
- [x] Demo GIF of the follow-up interaction (2027-01-01: docs/screenshots/followup.gif, 3 frames)
- [x] First-run onboarding with a three-step “get a key” guide (2027-01-01: home three steps + `/example` sample readable without a key)
- [x] Startup CJK-font self-check for PDF export (2027-01-01: when no CJK font is found the export pages tell you to use Word)
- [x] Mobile-friendly interview rehearsal view (2027-01-01: usable at 390/360px; browser, not a native app)
- [x] Additional drop-in LLM providers (2027-01-01: Zhipu GLM / Kimi / Qwen are now built-in choices; custom endpoints still available)

---

## Contributing

1. Fork and create a feature branch.
2. Keep changes minimal and consistent with the existing style.
3. Add or update unit tests; the full suite must stay green.
4. Run `python -m unittest discover -s tests/unit -t .` before submitting.
5. Open a PR with a clear description of the change and why.

For the release checklist (version bump, screenshots, packaging, license audit), see [`docs/RELEASE.md`](docs/RELEASE.md). For current internals and known traps, see [`docs/HANDOFF.md`](docs/HANDOFF.md).

---

## License

[MIT](LICENSE) © ZhiTu AI contributors

---

<div align="center">
  <sub>Open source (MIT) · Runs locally · Human-verified AI</sub>
</div>
