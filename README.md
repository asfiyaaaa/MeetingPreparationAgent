# Meeting Preparation Agent

An autonomous executive briefing engine. It compiles today's meetings, the email
and Teams history behind them, and the related OneDrive documents into a single
briefing — then emails each organizer their slice of it, attachments included.

The system runs as **three independent processes on three ports**, wired
together by the **Model Context Protocol (MCP)** over an **SSE** transport.

| Tier | Port | Entry point | Responsibility |
|---|---|---|---|
| MCP server | `8100` | `python -m mcp_server.server` | Exposes Microsoft Graph as MCP tools. Owns *all* M365 credentials. |
| Backend API | `8000` | `python -m backend.app` | MCP **client** + Semantic Kernel orchestration. Holds no Graph credentials. |
| Frontend | `3000` | `python -m frontend.serve` | Static dashboard. Talks to the backend via CORS. |

---

## Architecture

```mermaid
graph TD
    subgraph FE ["Frontend — port 3000"]
        UI["index.html / main.js / style.css"]
    end

    subgraph BE ["Backend API — port 8000"]
        API["FastAPI /api/briefing, /api/health"]
        ORCH["MeetingPrepOrchestrator<br/>(Semantic Kernel)"]
        CLIENT["MCP Client<br/>(SSE)"]
        TOOLS["kernel_tools<br/>MCP schema to kernel function"]
    end

    subgraph MS ["MCP Server — port 8100"]
        FASTMCP["FastMCP<br/>SSE transport"]
        SVC["Calendar / Communications<br/>Documents / Mail services"]
        AUTH["MSAL auth + shared aiohttp session"]
    end

    LLM["Azure OpenAI / OpenAI"]
    GRAPH["Microsoft Graph API"]

    UI -->|"HTTP + CORS"| API
    API --> ORCH
    ORCH --> TOOLS
    TOOLS --> CLIENT
    ORCH <-->|"tool calls"| LLM
    CLIENT <-->|"MCP over SSE"| FASTMCP
    FASTMCP --> SVC --> AUTH --> GRAPH
```

**Why the split matters.** The backend never imports `msal`, never holds a
client secret, and never calls `graph.microsoft.com`. It only speaks MCP. Any
other MCP host (Claude Desktop, an IDE, another agent) can point at
`http://localhost:8100/sse` and get the same eight tools.

### MCP tools

| Tool | Purpose |
|---|---|
| `get_upcoming_meetings(start_time, end_time)` | Calendar events in an ISO-8601 window |
| `get_meeting_details(event_id)` | Body, organizer and attendees for one event |
| `get_event_attachments(event_id)` | Attachment **metadata** — never file bytes |
| `search_recent_emails(query_string)` | Outlook message search |
| `search_teams_chats(query_string)` | Teams conversation search |
| `search_onedrive_files(query)` | OneDrive file search |
| `get_file_content(file_id)` | Text extraction, truncated to 4000 chars |
| `send_meeting_reminder(to_address, subject, html_body, event_id?)` | Sends the briefing email; fetches and attaches the event's files server-side |

Attachment bytes never leave the MCP server. `get_event_attachments` returns
metadata only, and `send_meeting_reminder` loads the bytes itself at send time —
so base64 blobs never enter the LLM context or cross a process boundary.

---

## Automatic reminders

A scheduler inside the backend emails **the organizer and every attendee** a
briefing **15 minutes before it starts**. It is the only code path that sends
mail — opening a briefing in the dashboard never emails anyone, so the two
cannot double up.

One message is addressed to everyone, organizer first. Anyone who **declined**
is skipped, and a meeting with no attendees falls back to the organizer so a
solo booking still produces a reminder.

The organizer is added **explicitly**, not by hoping they appear among the
attendees. Graph omits the organizer from `attendees` on meetings called by
someone else, so keying off that list alone would silently drop the one person
who owns the meeting. Deduplication is case-insensitive at both the scheduler
and the send boundary, because Graph is not consistent about casing between the
organizer record and the attendee entries — a raw string compare mails them
twice.

Every minute it re-reads the calendar and sends for any meeting entering the
lead window. Per meeting it researches only that meeting (mail, Teams,
attachments, documents), formats an HTML email, and sends via
`send_meeting_reminder` with the invite's attachments.

| Setting | Default | Purpose |
|---|---|---|
| `REMINDERS_ENABLED` | `1` | Master switch for all automatic sending |
| `REMINDER_LEAD_MINUTES` | `15` | How long before the start to send |
| `REMINDER_POLL_SECONDS` | `60` | Calendar re-read interval |
| `REMINDER_ORGANIZED_BY_ME_ONLY` | `0` | Restrict to meetings `AZURE_TARGET_USER` organized |
| `REMINDER_EXCLUDE_ORGANIZER` | `0` | Drop the organizer from the recipient list |
| `REMINDER_STATE_FILE` | `data/sent_reminders.json` | Which meetings were already sent |

**`REMINDER_ORGANIZED_BY_ME_ONLY` decides how far the mail reaches — read this
before first run.** At the default `0`, every meeting on the calendar sends to
its own organizer and attendee list, including meetings you did not call and
any external people on them. All of it goes out from `AZURE_TARGET_USER`'s
mailbox, so a colleague receives a reminder about *their own* meeting, sent by
you.

That is the default because the alternative is worse in practice: most meetings
on a calendar are organized by someone else, so `1` leaves the scheduler silent
day after day and reads as a broken feature rather than a working filter.

Set it to `1` if the mailbox should only ever announce its owner's own
meetings. Combine with `AZURE_TARGET_USER` deliberately — that variable decides
whose calendar is read, and therefore what "my meetings" means.

**No duplicates.** A meeting is marked sent *before* the email goes out and the
marker is persisted, so a crash mid-send cannot cause a re-send on the next
poll. Compose mounts a volume at `/data` so restarts and redeploys stay quiet.
Markers older than 7 days are pruned.

**Times are UTC end to end.** `get_meetings_for_reminders` deliberately drops
the `Prefer: outlook.timezone` header so Graph returns UTC. Comparing a
mailbox-local wall clock against the process clock breaks the moment the two
differ, which they always do in a container (UTC by default).

The backend must be running for reminders to fire — under Compose it is
`restart: unless-stopped`. Check status any time:

```bash
curl http://localhost:8000/api/health     # look at the "reminders" block
```

---

## Request flow

1. The dashboard POSTs to `http://localhost:8000/api/briefing`.
2. The backend builds a kernel, discovers the MCP server's tools **live** over
   SSE, and registers each one as a kernel function.
3. The LLM autonomously calls those tools. Every call travels over MCP to
   port 8100, which executes it against Microsoft Graph.
4. The markdown briefing returns to the dashboard immediately.
5. In the background, the backend re-reads today's meetings and — for each
   organizer — asks the LLM to format that meeting's section as HTML, then calls
   `send_meeting_reminder`. Set `SEND_REMINDERS=0` to skip this entirely.

The agent is explicitly blocked from calling `send_meeting_reminder` itself
(`excluded_functions`), so email delivery stays deterministic rather than
depending on model judgement.

---

## Docker deployment

```bash
cp .env.example .env      # fill in credentials — do NOT quote the values
docker compose up --build
```

Open **http://localhost:3000**.

| Container | Image | Host port | Notes |
|---|---|---|---|
| `mcp-server` | `meetingprep-mcp` | *none* | Internal only. Holds every Graph credential. |
| `backend` | `meetingprep-api` | `8000` | Optional mapping, for hitting the API directly. |
| `frontend` | `meetingprep-web` | `3000` → `8080` | nginx: static files **and** the `/api` proxy. |

**Same-origin by design.** nginx proxies `/api/*` to the backend, so the browser
talks to one origin only. That removes CORS from the deployment path entirely
and keeps the backend hostname out of the shipped JavaScript. The image writes
`config.js` with an empty `API_BASE_URL`; the copy in the repo points at
`127.0.0.1:8000` for local `frontend.serve` runs.

**Bind address vs. client target.** These are separate settings and conflating
them is the classic container failure:

* `MCP_BIND_HOST` — where the MCP server *listens* (`0.0.0.0` in a container).
* `MCP_SSE_URL` — where the backend *dials it* (`http://mcp-server:8100/sse`).

Binding `0.0.0.0` and then dialling `0.0.0.0` happens to work on one host and
fails the moment the services are in separate containers.

**Startup order** is enforced with healthchecks — the backend waits for
`mcp-server` to pass its check rather than racing it.

**Long requests.** Briefing generation is a slow synchronous LLM + Graph round
trip, so nginx's proxy timeouts are raised to 600s. The 60s default would cut a
normal run off as a 504.

**Secrets** are supplied at runtime via `env_file` and never baked into a layer;
`.dockerignore` keeps `.env` and `venv/` out of every build context.

**Python is pinned to 3.12** in the Dockerfile — see the compatibility note
below for why `latest` would hang silently.

Dependencies are split per image: `requirements-mcp.txt` omits Semantic Kernel
(no model runs in that process), which keeps that image at ~250 MB against the
backend's ~805 MB. The backend declares no Graph dependency and contains none
of the `mcp_server` code — though `msal` still lands in its image transitively
via Semantic Kernel's Azure extras, unused. `requirements.txt` remains the
superset for local development.

Verified on build: `semantic_kernel` is absent from the MCP image, both Python
images run as non-root (`appuser`, uid 10001), and no `.env` is present in any
of the three.

---

## Setup

Requires **Python 3.10+**. Verified on 3.14 — see the compatibility note below
for the one workaround that makes 3.13+ work.

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env   # then fill in your credentials
```

Fill in `.env` — see `.env.example` for every variable. The Entra ID app needs
these Graph **application** permissions, admin-consented:
`Calendars.Read`, `Mail.Read`, `Mail.Send`, `Files.Read.All`, `Chat.Read.All`.

---

## Running

Start all three tiers, each in its own window:

```powershell
.\run.ps1
```

Or start them manually, in this order:

```powershell
.\venv\Scripts\python.exe -m mcp_server.server   # port 8100
.\venv\Scripts\python.exe -m backend.app         # port 8000
.\venv\Scripts\python.exe -m frontend.serve      # port 3000
```

Then open **http://localhost:3000**.

Check the wiring at any time:

```powershell
Invoke-WebRequest http://127.0.0.1:8000/api/health | Select-Object -Expand Content
```

A healthy response lists all eight tools and reports `"mcp_connected": true`.
The dashboard runs this check on load and shows a banner if either tier is down.

Every port is overridable via `.env` (`MCP_PORT`, `BACKEND_PORT`,
`FRONTEND_PORT`). The frontend also accepts `?api=http://host:port` if you move
the backend without rebuilding anything.

---

## Troubleshooting

**A meeting exists but the briefing says "no meetings scheduled".** Almost always
a recurring meeting. `/events` returns single instances and series *masters* — a
master's start date is when the series began, so a date-filtered `/events` query
never matches today's occurrence. `get_upcoming_meetings` therefore uses
`/calendarView`, which expands recurrences. Verify with:

```
GET /users/{user}/calendarView?startDateTime=YYYY-MM-DDT00:00:00&endDateTime=YYYY-MM-DDT23:59:59
```

Occurrences come back with `type=occurrence`. Note the window bounds carry no
`Z`: they are read in the mailbox timezone from `Prefer: outlook.timezone`.
Anchoring them to UTC shifts the day boundary and drops early or late meetings.

**Briefing finds the meeting but has no context.** Graph keyword search is fuzzy,
and generic subjects ("Daily … Discussion") make it worse. The agent is told to
strip filler words and search the distinctive part, to always search mail and
Teams regardless of how generic the subject looks, and to drop loose matches
(HR paperwork, newsletters) rather than pad the briefing.

**`404 Resource not found` from Azure OpenAI.** Semantic Kernel 1.44 defaults to
API version `2025-08-28`, which many Azure OpenAI resources reject — with a bare
404 that looks identical to a missing deployment. The backend pins `2024-10-21`
instead; override with `AZURE_OPENAI_API_VERSION`. To see what your resource
actually accepts, POST directly to
`{endpoint}/openai/deployments/{deployment}/chat/completions?api-version=...`
and vary the version.

**"Generation Failed" with no detail.** The dashboard now reports the root cause,
not the outermost wrapper class. SK nests the real error three or four levels
deep, so `backend/app.py` unwraps the `__cause__` chain before returning it.

**MCP server restarted while the backend was running.** The client detects the
dead SSE stream and reconnects on the next call, so the backend recovers without
a restart. `/api/health` sends a real MCP ping rather than trusting a cached
connection object, so a stale session reports `degraded` instead of a false `ok`.

---

## Logging

All three tiers share one configuration, `common/logging_config.py`. Each entry
point calls `setup_logging("<service>")` once at startup; every other module
uses a plain `logging.getLogger(__name__)` and inherits it.

Output goes to the console **and** to rotating files:

| File | Contents |
| --- | --- |
| `logs/mcp-server.log` | Everything from the MCP server, at `LOG_LEVEL` |
| `logs/mcp-server.error.log` | WARNING and above only |
| `logs/backend.log` | Backend API, including uvicorn request logs |
| `logs/backend.error.log` | WARNING and above only |
| `logs/frontend.log` | Dev static server (containers use nginx instead) |

The `.error.log` files exist so triage does not mean scrolling past thousands of
healthy INFO lines — start there, then correlate by timestamp with the full log.

Each service writes its **own** files rather than sharing one. Three processes
rotating a single file corrupts it: on Windows the rename fails while another
process holds the handle, and on Linux the losers keep writing to the unlinked
inode and their output silently disappears.

### Credential redaction

Every line is scrubbed before it is written — bearer tokens, bare JWTs,
`client_secret=`/`api_key=` pairs, and the literal values of any environment
variable whose name looks secret (`*_SECRET`, `*_API_KEY`, `*_TOKEN`,
`*_PASSWORD`, `*_CREDENTIAL`).

Redaction lives in a `Formatter`, not a `Filter`, specifically so it also covers
**tracebacks**. A filter only sees `record.msg`, which is rendered before the
exception text exists — and a Graph `401` body or an MSAL stack trace is exactly
where a secret would otherwise surface.

Log files are still not meant to be shared casually, but a leaked credential
will not be sitting in them.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | `DEBUG` also unmutes msal / aiohttp / httpx / openai |
| `LOG_DIR` | `logs` | Relative paths resolve from the project root |
| `LOG_TO_FILE` | `1` | `0` for console-only (read-only FS, or an external collector) |
| `LOG_MAX_BYTES` | `5242880` | 5 MB per file before rotating |
| `LOG_BACKUP_COUNT` | `5` | Caps each stream at ~30 MB however long it runs |

At `INFO` the noisy HTTP and auth libraries are pinned to `WARNING` so the
output stays readable. `LOG_LEVEL=DEBUG` lifts them back — at that point their
detail is the reason you set it.

If the log directory cannot be created (read-only filesystem, a bad `LOG_DIR`),
the service logs a warning and continues on console only. Logging must never be
the reason a tier fails to start.

### In Docker

Each Python service mounts its own named volume at `/app/logs`, so logs survive
`docker compose down` and a crash can still be diagnosed afterwards:

```powershell
docker compose logs -f backend          # live, via stdout
docker compose exec backend tail -50 /app/logs/backend.error.log
docker compose cp backend:/app/logs ./container-logs    # pull the whole set out
```

`/app/logs` is created and `chown`ed to `appuser` in the base image stage. That
matters: a named volume inherits the ownership of the directory it covers, so
without the `chown` the volume would land root-owned and the unprivileged
container user could not write to it.

---

## Compatibility note: Python 3.13+

Semantic Kernel 1.44 is only tested through Python 3.12. On 3.13+ its
`MCPSsePlugin.load_tools()` raises
`TypeError: 'member_descriptor' object is not iterable` — the `kernel_function`
decorator cannot parse the union return annotation of `MCPPluginBase.call_tool`.
Because the failure happens inside a background task whose exception is never
retrieved, the symptom is a **silent hang on startup**, not an error.

`backend/agent/kernel_tools.py` works around this: SK still owns the MCP
connection (`load_tools=False`), but the kernel functions are built locally with
a plain `-> str` annotation the decorator handles on every Python version. The
transport, handshake and tool invocation remain real MCP throughout.

If you move to Python 3.12, that module can be deleted and
`kernel.add_plugin(plugin)` used directly.

---

## Project layout

```text
MeetingPreparationAgent/
│
├── mcp_server/                 # ── Port 8100 · owns all Microsoft Graph access
│   ├── server.py               # FastMCP app, SSE transport, 8 tool definitions
│   ├── graph_client.py         # MSAL auth + shared aiohttp session + GET/POST
│   └── services/
│       ├── calendar.py         # Events, attendees, attachments
│       ├── communications.py   # Outlook + Teams search
│       ├── documents.py        # OneDrive search + text extraction
│       └── mail.py             # Graph sendMail
│
├── backend/                    # ── Port 8000 · no Graph credentials
│   ├── app.py                  # FastAPI, CORS, /api/briefing, /api/health
│   ├── scheduler.py            # Sends organizer reminders before each meeting
│   ├── mcp_client.py           # MCP client over SSE + direct call_tool
│   ├── config.py               # Ports, CORS origins, feature flags
│   └── agent/
│       ├── orchestrator.py     # Semantic Kernel setup + briefing workflow
│       ├── kernel_tools.py     # MCP tool schema to kernel function
│       └── prompts.py          # System instructions and templates
│
├── frontend/                   # ── Port 3000 · static only
│   ├── serve.py                # Static server
│   ├── index.html
│   ├── style.css
│   └── main.js                 # Calls the backend by absolute URL
│
├── common/                     # ── Shared by both Python images
│   └── logging_config.py       # Console + rotating files + secret redaction
│
├── logs/                       # Created at runtime; gitignored
│
├── Dockerfile                  # Multi-stage: mcp-server + backend targets
├── docker-compose.yml          # Three services, healthchecked ordering
├── docker/
│   ├── Dockerfile.frontend     # nginx: static files + /api proxy
│   └── nginx.conf              # Proxy rules, long timeouts, cache headers
├── .dockerignore               # Keeps .env and venv/ out of build contexts
│
├── run.ps1                     # Launches all three tiers locally
├── requirements.txt            # Local dev superset
├── requirements-mcp.txt        # MCP server image only
├── requirements-backend.txt    # Backend image only
└── .env.example
```
