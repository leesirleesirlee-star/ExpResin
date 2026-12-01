# ExpResin

AI-assisted digitalization pipeline for ion-exchange resin experiments (AI4S).
From raw Excel/CSV tables to structured experiment archives and template-based
Excel exports — **recognize → canonicalize → archive → export**.

This repository ships **source code and documents only**. Real experiment
workbooks, recognition caches, the local archive database and session uploads
stay on the machine that produced them (see
[Data & Local Files](#data--local-files-not-published)).

## Repository Layout

| Path | Description |
|---|---|
| `expresin-pipeline/` | FastAPI backend + core Python pipeline: L1/L2 table recognition, canonical long-table materialization, derived-quantity computation, record-template fill/export, user auth (`server/auth.py`), NAS publishing (`src/nas_adapter.py`) |
| `expresin-pipeline/config/templates/` | Per-experiment-type metadata/fill JSON configs: batch, column and four electrochemical variants (single-cell, two-chamber, three-chamber, bipolar) |
| `expresin-pipeline/config/record_templates/` | Record-table layouts; electrochemical variants use one block per chamber × ion with a row-level initial-concentration column |
| `expresin-portal/` | Vue 3 + Vite frontend workbench: welcome/sign-in, full-height hover navigation, modular personal workspace, AI growth reports, experiment setup, recognition review, archive, admin console, API docs, and the Jarvis glass-orb voice console |
| `expresin-voice/` | Doubao Seeduplex realtime voice gateway (port 8010): ticket-authenticated WebSocket bridge, server VAD, ASR/TTS streaming, page-aware instructions and ExpResin tool calls (form fill, page navigation); keeps provider keys server-side |
| `docs/` | Living documents, organized by purpose: |
| `docs/product/` | Product scope and planning: `ExpResin-PRD.md`, `ExpResin-Project-Roadmap-v2.0.md` |
| `docs/design/` | UI design: `ExpResin-UI-Design-Spec-v1.0.md`, `ExpResin-UI-Upgrade-Plan-v2.0.md`, `design-changelog.md` |
| `docs/research/` | Research directions: `research-opportunities.md` |
| `docs/evals/` | Benchmark baselines: `benchmark-v0.md`, `benchmark-hallucination-v0.md` |
| `docs/session-logs/` | Per-session progress logs (append-only history) |
| `materials/template-drafts/` | Original experiment template drafts from the advisor (transcribed into JSON configs under `expresin-pipeline/config/templates/`) |
| `materials/record-templates/` | Generated blank + example-filled record workbooks, incl. the electrochemical branch variants; used as benchmark fixtures |
| `outputs/` | Rendered research artifacts (benchmark reports, UI specimens); superseded previews are kept under `outputs/archive/` |

## Data & Local Files (not published)

Experiment data is deliberately kept out of the repository. The following paths
are git-ignored and hold only local copies:

| Local path | What it holds |
|---|---|
| `expresin-pipeline/data/raw/` | Raw workbooks uploaded per session |
| `expresin-pipeline/data/cache/` | Recognition result caches |
| `expresin-pipeline/data/nas_mirror/` | Per-experiment mirror (manifest / processed / canonical) |
| `expresin-pipeline/data/expresin.db` | Local SQLite archive of sessions, records, **user accounts and tokens** — never publish |
| `materials/data/` | Original experiment workbooks used by benchmark and pipeline scripts |
| `materials/guides/` | Research proposal and build/implementation guide documents (docx) |
| `expresin-portal/public/data/analysis.json` | Recognition output the portal uses as demo/fallback data |
| `expresin-pipeline/.dev-logs/` | Runtime logs of the local dev server / data-link pipeline |
| `.deepworks/` | Session scratch, runtime logs and isolated growth-test databases; never committed |
| `uploads/` | Session uploads (screenshots, pasted text) |

To reproduce a run locally, drop your own workbooks into `materials/data/` or
let the portal write them under `expresin-pipeline/data/raw/`. None of these
directories are needed to build or start the stack.

## Features

- **User accounts & data isolation**: open registration with pbkdf2-hashed
  passwords and revocable 7-day bearer tokens; every business endpoint requires
  a token and enforces ownership server-side (foreign resources answer 404).
  An admin console lists all users and experiments; the seeded admin is forced
  to change its password on first login.
- **Table recognition**: header detection, block segmentation, column mapping
  with confidence scores; human review before archiving. Uploads accept both
  Excel (`.xlsx`/`.xls`/`.xlsm`) and CSV (`.csv`, UTF-8/GBK/UTF-16 auto-detected).
- **Canonical long table**: data values are always re-read from the raw workbook
  (`data_only=True`), never stitched from recognition snapshots.
- **Record templates & export**: one-click Excel export per experiment type
  (batch / column / four electrochemical variants) via
  `GET /v1/experiments/{id}/export/template`; canonical CSV export included.
  Electrochemical variants record each **chamber × ion** as its own block with
  a row-level *Initial Concentration (mg/L)* column, so multi-round runs derive
  and export round by round.
- **Derived quantities**: batch (Ce, removal %, qe, equilibrium time),
  column (treated volume, BV, Ct/C0, breakthrough/exhaustion),
  electrochemical (current density, charge passed, energy consumption,
  per-chamber ion removal) — every derived value carries an explicit `method`;
  uncomputable inputs yield a `reason`, never a fabricated number.
- **NAS publishing**: archiving can mirror the raw file, canonical document and
  a manifest (sizes, sha256) to a NAS share — local directory/mapped drive or
  direct SMB via `smbprotocol`; failures degrade to `skipped`/`error` without
  blocking the archive, and the archive detail page offers one-click republish.
- **Modular workspace, AI growth reports & breakthrough curves**: the home
  workbench keeps one clear **Start experiment** action and hosts compact modules
  instead of duplicating large navigation cards. **Growth summary**, **experiment
  creation** and **breakthrough curves** are implemented. Experiment creation supports quick
  title/type/date setup, real backend sessions, the current user's six latest
  drafts, resume links and 450 ms debounced bulk auto-save (one SQLite transaction
  per batch). The growth report reads up to 20 archived experiments belonging to
  the signed-in user, combines deterministic archive statistics with AI-generated
  overall analysis, per-experiment growth observations, actionable improvement
  goals and data-gap notes, and supports copy/Markdown export. Ownership is
  enforced again on the server for every experiment; even an admin report contains
  only the admin's own archives. Empty, loading, failure and completed states are
  all shown honestly.
- **Breakthrough curve builder**: reads the signed-in user's archived
  `canonical_table_v1`, keeps only `sample_measurement` rows (calibration standards
  are excluded), resolves the influent concentration C₀ from experiment metadata
  or canonical capacity calculations, and plots C/C₀ against bed volume (BV),
  effluent volume (mL) or a time column when the canonical rows provide one. It
  marks the 5%/10% breakthrough threshold and the 95%
  saturation threshold with linear interpolation between adjacent samples, shows
  per-series metrics, and exports SVG, 2× PNG or CSV. Experiments without usable
  sample rows get an explicit state; demo data is never substituted.
- **Jarvis voice assistant**: a full-screen `/jarvis` page renders a WebGL glass
  orb that reacts to live microphone and playback levels, with centred live
  captions, a growing composer, voice/colour settings and a JARVIS status capsule.
  The browser exchanges its login token for a one-time ticket from
  `expresin-voice`, so the Doubao key never reaches the client. A draggable
  floating orb is available on `/`, `/setup`, `/recognize` and `/archive`; hover
  reveals mic and exit actions, a long press closes it, a long press on any page
  area summons it at the pointer, and it morphs into a compact composer. When the
  voice bridge is offline, submissions fall back to the portal chat and the reply
  is spoken locally.
- **Page-aware voice agent**: every page registers a compact profile (what it can
  do, its form fields, its own nudge text) and the bridge injects that profile
  plus a trimmed tool set into each session. On `/setup` the assistant fills the
  left-hand form while it speaks — "把交换容量改成 3.2 mmol/g" lands in the form and
  in the shared draft, not in chat. On `/jarvis` it says it may only keep a draft
  there and offers to open the setup page instead, deep-linking with
  `?session=<id>` so the same experiment stays loaded. Unlisted pages fall back to
  a generic profile that refuses to invent page facts.
- **Voice that survives navigation**: the realtime session is a module-level
  singleton, so moving between `/setup`, `/recognize`, `/jarvis` and the archive
  page keeps the microphone and transcript alive; the floating orb re-attaches to
  the live session instead of dialling a second one, and the Jarvis page restores
  the transcript when you return. Opening a different experiment closes the old
  session and reconnects against the new one.
- **Matching "thinking" feedback**: the floating orb and the full-screen stage
  share one glass state machine, so a thinking turn shows the same orbiting dot
  ring, scale and composer placeholder on both.
- **Resilient upstream dialing**: the Volcengine hostname rotates across a dozen
  addresses and a few of them black-hole the TCP handshake. The bridge probes the
  candidates in parallel, pins the TCP target to a reachable IP (Host header and
  TLS SNI stay on the domain) and surfaces connection failures to the user as a
  toast instead of a silent no-op.
- **Portal UI**: warm, token-driven design system
  (`expresin-portal/src/styles/tokens.css`). The four primary destinations live in
  a full-height left navigation drawer opened from the ExpResin brand; it overlays
  content, uses matching right-hand corner radii and a directional shadow, and
  supports hover, touch and keyboard dismissal. On the two Chat workbench pages,
  the central Chat scales in for 400 ms while the two floating side panels enter
  from their respective sides for 800 ms, all starting together with spring easing.
  The wizard pages share a numbered `Setup → Recognize → Archive` step indicator (numbered
  circles, completed steps swap to a check mark, current step marked
  `aria-current="step"`) whose resting position is pixel-identical across pages —
  route-level transitions add no horizontal translation, so the bar never slides.

## Quick Start

### Backend (port 8000)

```bash
cd expresin-pipeline
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt -r server/requirements.txt
copy .env.example .env   # fill in your DeepSeek API key
python -m uvicorn app:app --app-dir server --port 8000
```

The server creates `data/raw/`, `data/cache/` and `data/expresin.db` on first
use; they are local-only and git-ignored. SQLite runs in WAL mode with one
connection per FastAPI worker thread and a 30-second busy timeout, so concurrent
auth, session and archive requests do not share a single unsafe connection.

On first start the server also seeds an `admin` account
(`EXPRESIN_ADMIN_PASSWORD`, default `admin123`) that must change its password
on first login. Set the optional `NAS_*` variables in `.env` to enable NAS
publishing (see `.env.example` for local and SMB modes). AI chat and growth
reports use the configured DeepSeek chat-JSON interface. If its API key or network
is unavailable, growth-report generation returns 503 and the workbench shows a
retryable error; it does not fabricate a fallback report.

### Frontend (port 5173)

```bash
cd expresin-portal
npm install
npm run dev
```

Open http://localhost:5173/ — you land on the welcome page; register an
account or sign in as `admin`, then pick any archived experiment for
**Export Template Excel** and **Export CSV**. On the home workbench, open
**Growth Summary** and choose **Generate growth report** to analyze your own archived experiments;
an optional focus can steer the improvement goals. Open **Breakthrough Curves**, pick a
column experiment with sample rows, confirm the influent concentration C₀, choose
BV or effluent volume and the 5%/10% breakthrough threshold, then export SVG, PNG
or CSV. The chart reports breakthrough and saturation points per analyte group.

### Voice gateway (port 8010, optional)

The Jarvis orb talks to the Doubao Seeduplex bridge. Add `DOUBAO_API_KEY` to the
repository-root `.env` first — the key stays server-side and is never exposed to
the browser.

```bash
cd expresin-voice
.\.venv\Scripts\python.exe doubao_server.py
```

Without a key, `GET /api/voice/status` reports `configured:false`; the orb still
renders but cannot open a live session. Set `VITE_VOICE_API_BASE` in the portal
to override the default `http://127.0.0.1:8010`. The legacy `stepfun_server.py`
bridge is kept for rollback only: the portal speaks the same small JSON protocol,
so either bridge can serve port 8010.

## API Overview

Voice gateway (`expresin-voice`, port 8010, outside the `/v1` API):

- `GET  /api/voice/status` (configuration and missing environment variables)
- `POST /api/voice/session` (bearer token → one-time ticket + `ws_url`)
- `WS   /api/voice/stream` (ticket-authenticated voice proxy)

Auth & admin:

- `POST /auth/register` · `POST /auth/login` · `POST /auth/logout`
- `GET  /auth/me` · `POST /auth/change-password`
- `GET  /admin/users` · `GET /admin/experiments`

Portal drafts:

- `GET /portal/assistant/sessions` (current user's unfinished drafts)
- `PATCH /portal/assistant/sessions/{id}/drafts` (bulk auto-save)

Experiment workflow (all `/v1` endpoints require
`Authorization: Bearer <token>`):

- `POST /v1/sessions` · `POST /v1/ingest` · `POST /v1/recognize`
- `GET  /v1/experiments` · `GET /v1/experiments/{id}`
- `GET  /v1/experiments/{id}/data/canonical[.csv|.json]`
- `POST /v1/experiments/{id}/archive`
- `POST /v1/growth-reports` (AI growth summary for the current user's archives)
- `GET  /v1/experiments/{id}/export/template`
- `POST /v1/experiments/{id}/nas/publish` (republish to NAS)

Growth reports accept an optional JSON body such as
`{"focus": "improve data review", "limit": 20}`. `limit` is capped at 20; user
ownership always comes from the bearer token, never from client-supplied IDs.

The full endpoint specification lives in `docs/` and the in-app API Docs page.

## Verification

From the repository root, run the isolated smoke tests and frontend production
build:

```bash
python expresin-pipeline/scripts/smoke_growth_report.py
python expresin-pipeline/scripts/smoke_session_drafts.py
python expresin-pipeline/scripts/smoke_store_concurrency.py
python expresin-pipeline/scripts/smoke_canonical_breakthrough.py
python -m compileall -q expresin-pipeline/server/app.py expresin-pipeline/server/services.py expresin-pipeline/server/store.py
python -m unittest discover -s expresin-voice/tests
cd expresin-portal
npm run test:curve
npm run build
```

All smoke suites use temporary SQLite databases under the git-ignored
`.deepworks/tmp/` directory, so they never touch the real archive. The growth
suite also uses a fake structured LLM response and incurs no model charges. Its
17 checks cover registration, empty archives, authentication, deterministic
statistics, focus forwarding, cross-user isolation, admin self-scope, malformed
model output (502) and unavailable AI configuration (503). The 33 draft/chat checks
cover local conversation intent, contextual guidance, bounded chat timeouts,
empty-extraction replies, bulk persistence, one batch save per request, list
summaries, cross-user isolation, confirmed-session locking, query indexes and
legacy migration order. The concurrency suite runs 8 threads × 40 rounds of auth,
session, draft and message access against one Store, then forces a second-row
failure to prove a bulk upsert rolls back atomically. The canonical breakthrough
suite adds 14 checks for time retention, reported-only concentration rows and
derived BV/mL from flow rate. The frontend breakthrough suite adds 36 deterministic
checks for C₀ extraction, unit conversion, calibration-row exclusion,
computed/reported concentration fallback, C/C₀ ratios, linear threshold
interpolation, saturation reporting and scale ticks. The current suites pass, as
does the frontend build. Real model latency and report quality still require a
configured live-model check.

## License

Source code is released under the [MIT License](LICENSE). Note that the
license covers the code and documents in this repository only — experiment
data stays local (see [Data & Local Files](#data--local-files-not-published))
and is not part of the distribution.

## Status

Active development. Design decisions are recorded in
`docs/design/design-changelog.md`; per-session progress in `docs/session-logs/`.
This README evolves with the project.
