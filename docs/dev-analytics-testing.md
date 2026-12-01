# Development analytics testing

Use this when ChatSurfer is not available. Development ingest does not
read Navixy. Analytics can still be filled from TACREP text produced by
[navtracker_tacrep](https://github.com/mawood33/navtracker_tacrep) and
from a Navixy JSON replay. TransloadOracle is a separate program. It
reads this API when it wants to. NavTracker does not call it.

Commands are `python` invocations. They do not use a shell `NAME=value`
prefix, so the same lines work in VS Code's terminal on Windows
(PowerShell or Command Prompt) and on Linux. `python -m analytics.main`
and `python -m app.main` load `.env` from the working directory when
that file exists. A variable already set in the environment is kept.

## What you can exercise

| Goal | Input | Where it shows up |
| --- | --- | --- |
| TACREP parse, tracks, correlations | `fixtures/dev/tacrep_track.txt` (also `.json`) | `GET /tracks`, `GET /v1/events/correlations`, the dashboard Tracks list |
| Navixy-shaped fixes | `fixtures/dev/navixy_halt.json` | `POST /v1/dev/fixes` (development only), then the same tracks |
| Transload near an MSR | The TACREP fixture plus `fixtures/dev/reference/` | `GET /aois` and the dashboard Sites list after analysis |
| An external consumer | The same running API | See TransloadOracle below |

`fixtures/dev/tacrep_track.txt` is five MTI lines in the companion shape:

```text
REAPER 21//TACREP 1//1 MVR SW//BULL-1//01000//N3712.34 E12812.34//MSR BURGUNDY//-//1910Z//1 MVR, 9 MPH, SW IVO 10105
REAPER 21//TACREP 2//1 MVR HALT//BULL-1//01000//N3713.10 E12812.00//MSR BURGUNDY//-//1915Z//1 MVR HALT IVO 10105
```

`TACREP 1` is the serial. `01000` is the LINK-16 track number and stays
constant for REAPER 21, so those reports are one track `link16:01000`.
A track number is exactly five letters or digits, kept as written aside
from upper case (`A1B2C` and `a1b2c` are `link16:A1B2C`). It is not a
decimal or octal number, and it is not zero-padded: `1000` is four
characters, so that field is ignored and a warning is logged. REAPER 22
uses `01001`. `1 MVR` is one moving vehicle. The movement field `1 MVR SW` is heading 225. `SW` in the fill-ins is not a heading. `9 MPH`
is stored as meters per second. `1 MVR HALT` has no speed or direction;
the track point is 0 m/s. `IVO 10105` is the place name.
`MSR BURGUNDY` is the route. The two halts at 1915Z and 1920Z are five
minutes apart, which is long enough for a stop. A second mover halts
beside site `10105` on that MSR, which is the transload case.

Checked-in sample files:

- `fixtures/dev/tacrep_track.txt`
- `fixtures/dev/tacrep_track.json`
- `fixtures/dev/navixy_halt.json` (`gps.speed` is km/h; `36` becomes 10 m/s)
- `fixtures/dev/reference/sites.csv` (site `10105`, type `transload`)
- `fixtures/dev/reference/msr_burgundy.kml`

## 1. Local analytics process

From the repository root:

```text
python -m pip install -r requirements-dev.txt
```

Copy the example environment and edit `.env` in an editor (not with a
shell prefix):

```text
copy .env.example .env
```

On Linux the copy is `cp .env.example .env`. Set these lines in `.env`:

```text
APP_ENV=development
CHAT_SURFER_API_KEY=dev
CHAT_SURFER_ENCRYPTION_REQUIRED=false
CHAT_SURFER_READ_ENABLED=false
ANALYTICS_READ_TOKEN=dev
ANALYTICS_WRITE_TOKEN=dev
ANALYTICS_COORD_CARD=config/analytics/coord_card.example.yaml
ANALYTICS_REFERENCE_DIR=fixtures/dev/reference
LOG_FILE=logs/analytics.log
```

`LOG_FILE=logs/analytics.log` keeps the log in the repository `logs/`
directory. Leave it unset only inside Docker, where the default
`/app/logs/analytics.log` matches the Compose mount. An empty
`LOG_FILE=` keeps stdout only. `CHAT_SURFER_API_KEY=dev` satisfies the
required variable; reads stay off, so the key is not sent.

`CHAT_SURFER_ENCRYPTION_REQUIRED=false` and `CHAT_SURFER_READ_ENABLED=false`
let the process start without a client certificate and without calling
ChatSurfer. A configured `read_rooms` list does not by itself open a
client. Live ingest needs `CHAT_SURFER_READ_ENABLED=true`. Turning reads
or event publish on again requires the certificate paths in the analytics
YAML to exist. Analytics must use a nickname other than the worker's.
`CHAT_SURFER_NICKNAME` is the worker only. Analytics uses
`ANALYTICS_CHAT_SURFER_NICKNAME` when that is set, otherwise the nickname
in `config/analytics/<APP_ENV>.yaml` (`navtracker-analytics-dev` in
development). A shared `.env` that sets only `CHAT_SURFER_NICKNAME` used
to make them equal, and analytics then skipped the worker's messages.
Empty API tokens fail closed: replay and the dashboard need `dev`.

Port 8080 is this API. The test viewer in the next section is port 8081.
TransloadOracle's map is that program's port 3000. Health fields and the
PowerShell commands are under Debug / test command line.

Start analytics:

```text
python scripts/run_analytics.py
```

`scripts/run_analytics.py` puts the repo and `packages/navtracker_common`
on `sys.path`, then loads `.env` and serves `http://127.0.0.1:8080`.
`GET /health` answers before any external system is contacted:

```text
python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/health').read().decode())"
```

The payload has no TransloadOracle status. NavTracker does not know
whether that program is running.

Docker on Windows is the same `.env` with one difference: do not set
`ANALYTICS_REFERENCE_DIR` in `.env` if you use Compose, because the
analytics service already mounts `./reference` at `/data/reference`.
Copy the fixture files into `reference/` first:

```text
mkdir reference
copy fixtures\dev\reference\sites.csv reference\
copy fixtures\dev\reference\msr_burgundy.kml reference\
docker compose up --build analytics
```

Compose sets `ANALYTICS_HTTP_HOST=0.0.0.0` and publishes port 8080.
Inside the container the coord card path is
`config/analytics/coord_card.example.yaml` (the image contains `config/`).

## 2. Replay TACREP

With the server running, from a second terminal at the repository root:

```text
python scripts/replay_tacrep.py --file fixtures/dev/tacrep_track.txt --token dev
```

The script POSTs the file to `/v1/events/tacrep`, then POSTs
`/v1/dev/analyze` so stops and sites update immediately. Outside
`APP_ENV=development` that analyze route is not found and the script
exits non-zero. `--no-analyze` skips it; the analysis loop still runs
every `analytics.analysis_interval_seconds` (30 in development).

JSON and CSV work the same way:

```text
python scripts/replay_tacrep.py --file fixtures/dev/tacrep_track.json --token dev
```

A CSV file uses a `tacrep` column when that header is present, and the
first column otherwise.

Check the track:

```text
python -c "import urllib.request; print(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8080/tracks', headers={'Authorization': 'Bearer dev'})).read().decode())"
```

You should see `link16:01000` and `link16:01001`. Correlations:

```text
python -c "import urllib.request; print(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8080/v1/events/correlations', headers={'Authorization': 'Bearer dev'})).read().decode())"
```

Areas:

```text
python -c "import urllib.request; print(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8080/aois', headers={'Authorization': 'Bearer dev'})).read().decode())"
```

The halt cluster matches site `10105` and MSR `MSR BURGUNDY`, and the
area type includes `transload`.

## 3. Replay Navixy JSON

There is no live Navixy socket in this path. `POST /v1/dev/fixes`
accepts a Navixy `state_batch`, a `tracker/get_state` body, or
`{"fixes": [...]}`. It exists only when `APP_ENV=development`. Any
other environment returns 404. Navixy `gps.speed` is kilometers per
hour. Live ingest and this replay convert it to meters per second
(`36` km/h becomes 10 m/s) for stored fixes and analytics tracks.
Objects that already contain `speed_mps` stay meters per second.
`ANALYTICS_CHAT_SPEED_UNIT` defaults to `kmh`: that is the unit of the
`speed` field published to ChatSurfer and the unit analytics uses when
it reads that field. `mps` switches both sides to meters per second.
Set it in `.env` so the ingest process and analytics use the same value.

```text
python scripts/replay_navixy.py --file fixtures/dev/navixy_halt.json --token dev
```

The sample is tracker `21` stopped, then moving at 36 km/h. Both points
use vehicle id `21`.

A captured `get_state` body (`{"success": true, "state": {...}}`) can
be passed to the same script. The worker's live websocket and poll
loops are unchanged; this route does not open Navixy.

## 4. Dashboard

In a third terminal:

```text
python -m http.server 8081 --directory analytics/frontend
```

Open either of these. `localhost` and `127.0.0.1` are different origins,
and both are listed for development:

```text
http://localhost:8081/?token=dev&api=http://localhost:8080
http://127.0.0.1:8081/?token=dev&api=http://127.0.0.1:8080&ws=ws://127.0.0.1:8080/ws
```

The Token box is filled from `?token=` when that is present, and otherwise
from the value saved in this browser. Editing the box and leaving the
field stores it again. Estimate sends `Authorization: Bearer` with that
value. A 401 is shown as `Unauthorized: check token matches
ANALYTICS_READ_TOKEN`. The write token also grants read, so `dev` works
for both when the server was started with that token.

Click Connect. The status line under the button says `connecting`, then
`open`, or `closed` with the close code, or `error`. The token is added
to the WebSocket URL as `token=` when that query parameter is not already
there, including when the box still says `ws://localhost:8080/ws` and
`?ws=` was not used. The page lists sites and track points from the
snapshot.

`config/analytics/development.yaml` allows the browser origins
`http://127.0.0.1:8081` and `http://localhost:8081`. A browser on another
origin is rejected until `ANALYTICS_WS_ORIGINS` lists it
(comma-separated). That variable replaces the YAML list when it is set.
Staging and production leave the list empty, so a browser `Origin`
header is rejected there. An allowed origin receives
`Access-Control-Allow-Origin` on the response and on the `OPTIONS`
preflight, including `Access-Control-Allow-Headers: Authorization`.
That is what the Estimate button needs when the page is on port 8081
and the API is on port 8080. Other origins do not.

With Docker the same page is:

```text
docker compose --profile frontend up analytics-frontend
```

That container serves the dashboard on port 8081.

## 5. TransloadOracle as a consumer

TransloadOracle is a separate application. NavTracker does not import
it, configure it, or send it anything. Hide, launch, and transload
rules, the H3 grid, and routing are NavTracker behavior. They run
whether or not TransloadOracle is installed.

When you want that screen against this API, it pulls:

- `GET /api/sites`, `GET /cells`, `GET /msrs`, `GET /events`
- `GET /api/tracks` and the OGC tracks collection
- `GET /v1/activities`, `GET /v1/events/correlations`
- `GET /geojson`, `GET /ogc`
- the `/ws` snapshot, using the read token (the write token also grants read)

It has no inbound endpoint for NavTracker to call.

In the TransloadOracle repo, standalone development is:

```text
npm run dev:standalone
```

To point it at this process:

```text
DATA_SOURCE=navtracker
```

with `NAVTRACKER_API_URL`, `NAVTRACKER_WS_URL`, and the read and write
tokens set to this analytics server (for the steps above,
`http://127.0.0.1:8080`, `ws://127.0.0.1:8080/ws`, and token `dev`).
Set those in that program's environment. They are not NavTracker
settings.

To exercise a transload on this side without that program, replay
`fixtures/dev/tacrep_track.txt` against `fixtures/dev/reference/` as in
section 2. Two movers halt on MSR BURGUNDY next to site 10105.

## Debug / test command line

PowerShell first. The bash line is the same command when it differs only
by how the environment is set. Run these from the repository root.
`python -m analytics.main` needs the repo root and
`packages/navtracker_common` on `PYTHONPATH`. `python scripts/run_analytics.py`
adds both.

### Health

```powershell
curl.exe http://localhost:8080/health
```

```bash
curl -sS http://localhost:8080/health
```

`fixes` is how many GPS fixes are in memory after retention and the
per-vehicle cap. It is not a page size. A value that stays at 100 means
ingest stopped after one ChatSurfer page; the startup log
`Analytics limits` shows the limits that were actually loaded.
`ingest.chat.mode` is `disabled` when `CHAT_SURFER_READ_ENABLED` is not
true, `websocket` while the ChatSurfer socket is the source, and `poll`
after failover or when `CHAT_SURFER_INGEST_MODE=poll`. `ingest.chat.rooms`
maps each room to `pending` (no completed read yet), `ok`,
`empty_or_missing` (HTTP 404), `disabled`, or `error:<status>`.

`CHAT_SURFER_BACKFILL_MINUTES` is the search lookback (`0` skips search;
`57600` is 40 days). `ANALYTICS_FIX_RETENTION_SECONDS` drops fixes older
than that many seconds before each vehicle's newest fix (`0` keeps every
timestamp; `3024000` is 35 days). `ANALYTICS_MAX_FIXES_PER_VEHICLE` then
keeps that many newest fixes for each vehicle (`0` keeps every fix that
survived retention; the default `100` is per vehicle, so twelve vehicles
can hold 1200). `CHAT_SURFER_READ_PAGE_SIZE` is only how many messages
one search or `numAfter` request asks for (1..1000, default 100). Room
list and data-spill `size` stay at most 100 and keep requesting the next
page. Environment overrides YAML, then the default. `python -m analytics.main` loads `.env` from the working directory and from the repository root. A variable already set in that window is kept.

```powershell
$env:CHAT_SURFER_BACKFILL_MINUTES="57600"
$env:ANALYTICS_FIX_RETENTION_SECONDS="3024000"
$env:ANALYTICS_MAX_FIXES_PER_VEHICLE="5000"
python -m analytics.main
```

```bash
export CHAT_SURFER_BACKFILL_MINUTES=57600
export ANALYTICS_FIX_RETENTION_SECONDS=3024000
export ANALYTICS_MAX_FIXES_PER_VEHICLE=5000
python -m analytics.main
```

### Tracks

Use the `ANALYTICS_READ_TOKEN` value. `dev` matches the sample `.env`.

```powershell
curl.exe -H "Authorization: Bearer dev" http://localhost:8080/api/tracks
```

```bash
curl -sS -H "Authorization: Bearer dev" http://localhost:8080/api/tracks
```

### Env, without printing secrets

```powershell
Select-String -Path .env -Pattern "^(CHAT_SURFER_READ_ENABLED|CHAT_SURFER_NICKNAME|CHAT_SURFER_ENCRYPTION_REQUIRED|CHAT_SURFER_ROOM_NAME|CHAT_SURFER_BACKFILL_MINUTES|CHAT_SURFER_READ_PAGE_SIZE|ANALYTICS_FIX_RETENTION_SECONDS|ANALYTICS_MAX_FIXES_PER_VEHICLE|ANALYTICS_READ_TOKEN|ANALYTICS_CHAT_SURFER_NICKNAME)="
```

```bash
grep -E '^(CHAT_SURFER_READ_ENABLED|CHAT_SURFER_NICKNAME|CHAT_SURFER_ENCRYPTION_REQUIRED|CHAT_SURFER_ROOM_NAME|CHAT_SURFER_BACKFILL_MINUTES|CHAT_SURFER_READ_PAGE_SIZE|ANALYTICS_FIX_RETENTION_SECONDS|ANALYTICS_MAX_FIXES_PER_VEHICLE|ANALYTICS_READ_TOKEN|ANALYTICS_CHAT_SURFER_NICKNAME)=' .env
```

### One window for analytics, another for the worker

Variables set this way apply only to that window. They override `.env`
because a variable already in the environment is kept.

```powershell
$env:CHAT_SURFER_READ_ENABLED="true"
$env:ANALYTICS_CHAT_SURFER_NICKNAME="navtracker-analytics-dev"
python -m analytics.main
```

Worker, in the other window. Do not set `ANALYTICS_CHAT_SURFER_NICKNAME`
there. `CHAT_SURFER_NICKNAME` in `.env` is the worker nickname.

```powershell
.venv\Scripts\python.exe -m app.main
```

```bash
export CHAT_SURFER_READ_ENABLED=true
export ANALYTICS_CHAT_SURFER_NICKNAME=navtracker-analytics-dev
python -m analytics.main
```

```bash
.venv/bin/python -m app.main
```

### Docker

```powershell
docker compose up -d --build analytics
docker compose logs analytics --tail 200
docker compose logs navtracker --tail 80
docker compose --profile frontend up -d analytics-frontend
```

Those four commands are the same in bash.

### Which process owns a port

`:8080` is the analytics API. `:3000` is the TransloadOracle map when that
program is running. `:8081` is the test viewer.

```powershell
netstat -ano | findstr :8080
netstat -ano | findstr :3000
Get-CimInstance Win32_Process -Filter "ProcessId=<pid>" | Select-Object CommandLine
```

Replace `<pid>` with the number from `netstat`. Do not use `wmic`.

```bash
ss -ltnp | grep -E ':8080|:3000'
```

### Test viewer

`http://localhost:8081/?token=dev`

That page talks to port 8080. It is not the TransloadOracle map.

### Log lines

| Line | Meaning |
| --- | --- |
| `ChatSurfer ingest starting mode=websocket` or `mode=poll` | Reads are on and that transport is starting. |
| `ChatSurfer ingest disabled` | `CHAT_SURFER_READ_ENABLED` is not true. Nothing is read from ChatSurfer. |
| `ChatSurfer websocket open` then `ChatSurfer STOMP connected` | The socket finished the handshake and the STOMP `CONNECTED` frame. |
| `ChatSurfer websocket failure attempt=N reason=...` | The socket failed. `reason` is the exception type, message, and close code and reason when the peer sent them. |
| `Ingestion mode switch: websocket -> poll` | Five failures (or `CHAT_SURFER_FAILOVER_MAX_ATTEMPTS`) and REST polling has taken over. A later `poll -> websocket` means a probe stayed up. |
| `Analytics limits backfill_minutes=... fix_retention_seconds=... max_fixes_per_vehicle=... chat_page_size=...` | The limits this process loaded. Environment wins over YAML. |
| `ChatSurfer backfill room=... pages=... messages=...` | Search pages fetched for the lookback, and how many messages those pages contained. |
| `ChatSurfer room read room=... pages=... messages=...` | Room list, or a forward poll that took more than one page. |
| `ChatSurfer scrub page=... ids=... retracted=...` | One data-spill page. `retracted` is how many of those ids were in memory. |
| `scrubbed <id>` at DEBUG | That id was retracted, or it was on a spill page and was not stored. |
| `ChatSurfer backfill failed` with `field_errors=` | `POST /api/chatsearch/messages/search` was refused. `field_errors` names the field and the validation message. `rejectedValue` is not logged. `roomFilter.domains` NotEmpty means the domains map was missing. |
| `ChatSurfer STOMP heart-beat while waiting for CONNECTED` | The WebSocket is open and `CONNECTED` has not arrived yet. The client sends a newline and keeps waiting, up to 30 seconds. |
| `ChatSurfer STOMP connected elapsed=` | The STOMP handshake finished. The startup search has already run. |
| `navtracker.positions` `decision=publish` | The worker accepted a fix and is publishing it. `duplicate` and `drop` are the other decisions. |

### Map refresh

The TransloadOracle map is port 3000. After analytics gains fixes, hard
refresh that page (Ctrl+Shift+R). The API on port 8080 does not push to it.

## Tests

```text
python -m ruff check .
python -m mypy
python -m pytest
```

Focused cases:

```text
python -m pytest tests/test_chat_paging.py tests/test_envfile.py tests/test_tacrep_mvr.py tests/test_dev_replay.py tests/test_navixy_parse.py
```

## Not in this pass

- A fake ChatSurfer websocket that replays a room. Development leaves
  `CHAT_SURFER_READ_ENABLED` false and the replay scripts POST the HTTP
  API instead.
- A live Navixy websocket simulator. The development route accepts a
  saved `state_batch` or `get_state` body.
- A copy of TransloadOracle. It consumes the API above. This repo does
  not start it.
- The private companion generator is not vendored. New TACREP text from
  it should be dropped in as another `--file`. If a future export uses
  a different serial than `TACREP <n>` or a different field order than
  the MTI card, the parser will need that layout added beside the
  current one.
