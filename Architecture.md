# NavTracker architecture

Two processes share `packages/navtracker_common`. The worker reads Navixy
and publishes tracker fixes to a ChatSurfer room. Analytics reads that room
(and other configured rooms) and serves an HTTP API. Subscribers pull the
API. NavTracker does not call them.

```mermaid
flowchart LR
  navixy[Navixy REST and websocket]
  worker["Worker app/"]
  room[ChatSurfer truth room]
  ingest[Analytics ingest]
  api["HTTP API and WebSocket :8080"]
  subscribers[TransloadOracle and other subscribers]
  navixy --> worker --> room --> ingest --> api
  subscribers -->|pull| api
```

Port 8080 is the analytics API only. The checked-in test page is
`analytics/frontend/index.html` on port 8081. TransloadOracle's map, when
that program is running, is its own process on port 3000. A hard refresh
is required after the API gains fixes. Clairvoyant, when enabled, is
another analytics input and is not on this path.

## Worker (`app/`)

`python -m app.main` loads `.env`, then `app/main.py` builds the process
in `app/composition.py` and runs `IngestionSupervisor`.

| Path | Role |
| --- | --- |
| `app/main.py` | Process entry. |
| `app/composition.py` | Wires settings, Navixy, and ChatSurfer. |
| `app/config_validation.py` | Startup check for `config/<APP_ENV>.yaml`. |
| `app/application/supervisor.py` | Poll and websocket loops, tracker discovery, one-shot seed of current state (`_seed_current`), dedupe by tracker id and timestamp (`_publish_deduped`), and websocket-to-poll failover. |
| `app/application/discovery.py` | Backoff while `tracker/list` is empty or failing. |
| `app/application/mode.py` | `websocket` or `poll`, and the failover delays. |
| `app/application/messages.py` | `TrackerPosition` to the published document. |
| `app/application/publication.py` | Retries the newest unpublished fix. A ChatSurfer error is not a Navixy socket failure. |
| `app/application/position_log.py` | `navtracker.positions` line (`decision=publish`, `duplicate`, or `drop`). |
| `app/domain/entities.py` | `TrackerPosition`. |
| `app/domain/ports.py` | `PositionReader`, `PositionStream`, `TrackerCatalog`, `MessagePublisher`. |
| `app/domain/errors.py` | `SourceConnectionError`, `TrackerDiscoveryError`. |
| `app/domain/publication.py` | Re-exports `OutboundMessage` from the shared package. |
| `app/infrastructure/navixy_ws.py` | Atmosphere websocket client. |
| `app/infrastructure/navixy_parse.py` | Navixy JSON to `TrackerPosition`. Speed is stored in meters per second. |
| `app/infrastructure/navixy_api.py` | `tracker/list`, `tracker/get_state`, `user/get_info`. |
| `app/infrastructure/config.py` | Worker settings from `config/<APP_ENV>.yaml` and the environment. |
| `app/infrastructure/chatsurfer.py` | Re-exports the shared ChatSurfer client. |
| `app/infrastructure/crypto.py` | Re-exports the shared crypto helper. |
| `app/infrastructure/limiter.py` | Re-exports the shared rate limiter. |

`NAVIXY_MODE=websocket` (the YAML default) streams, then polls after
repeated socket failures and probes back. `poll` never opens the socket.
An empty `TRACKER_IDS` list discovers ids. It does not subscribe to every
tracker.

## Analytics (`analytics/`)

`python -m analytics.main` loads `.env`, then `analytics/main.py` builds
the process in `analytics/composition.py`, binds the HTTP server, and runs
the source loops. `analytics/application/service.py` is the facade those
handlers call. `wire_service` in `analytics/composition.py` constructs the
focused services.

| Path | Role |
| --- | --- |
| `analytics/main.py` | Process entry. |
| `analytics/composition.py` | Settings, ChatSurfer, Clairvoyant, and `wire_service`. |
| `analytics/config_validation.py` | Startup check for `config/analytics/<APP_ENV>.yaml`. |
| `analytics/application/loop.py` | Chat, analysis, and report loops. Logs `ChatSurfer ingest disabled` or `ChatSurfer ingest starting mode=`. |
| `analytics/application/ingest.py` | Room reads, search backfill, scrubs, and in-memory fixes and reports. |
| `analytics/application/dispatch.py` | Which rooms are read or published. |
| `analytics/application/chat_failover.py` | Websocket attempts, then REST poll, then a probe. Logs the socket failure reason. |
| `analytics/application/chat_read.py` | Per-room health: `pending`, `ok`, `empty_or_missing`, `disabled`, `error:<status>`. |
| `analytics/application/query.py` | `GET /health` and the other read models. |
| `analytics/domain/outputs.py` | Snapshot, diffs, OGC, and track rows. |
| `analytics/infrastructure/http_api.py` | Route table. No socket is opened here. |
| `analytics/infrastructure/http_server.py` | Binds `:8080` and the `/ws` upgrade. |
| `analytics/infrastructure/websocket.py` | Snapshot and diff frames for subscribers. |
| `analytics/infrastructure/chat_ws.py` | STOMP 1.2 client for `wss://<host>/ws/connect`. |
| `analytics/infrastructure/config.py` | Loads analytics YAML and delegates to `config_*.py`. |
| `analytics/frontend/index.html` | Test viewer. Served on port 8081, not by the API. |

Other application modules: `analysis.py`, `catalog.py`, `coordinates.py`,
`events.py`, `failover.py` (Clairvoyant), `hub.py`, `ports.py`,
`publishing.py`, `room_memory.py`, `routing.py`, `settings.py`, `state.py`.

Other domain modules under `analytics/domain/`: areas, assessment,
correlation, coord card (`coordcard.py`, `schemas/coord_card.schema.json`),
reports, tracks, routing, and the TACREP parser. None of them import
`analytics.application` or `analytics.infrastructure`.

Other infrastructure modules: `clairvoyant.py`, `h3_index.py`,
`mgrs_grid.py`, `reference_parse.py`, `replay_files.py`, `replay_http.py`,
`room_publish.py`, `routing_engines.py`.

`CHAT_SURFER_READ_ENABLED=true` is required before analytics calls
ChatSurfer. `ingest.chat.mode` is `disabled`, `websocket`, or `poll`.
Analytics drops messages whose sender equals its nickname
(`ANALYTICS_CHAT_SURFER_NICKNAME`, or `chatsurfer.nickname` in the
analytics YAML). `CHAT_SURFER_NICKNAME` is the worker only.

## Shared package (`packages/navtracker_common/`)

Imported by both processes. It does not import `app` or `analytics`.

| Path | Role |
| --- | --- |
| `navtracker_common/chatsurfer.py` | REST client: publish, room read, message search, scrub poll, domains, room search. |
| `navtracker_common/stomp.py` | STOMP 1.2 frames for the analytics websocket. |
| `navtracker_common/publication.py` | `OutboundMessage` written to ChatSurfer. |
| `navtracker_common/crypto.py` | `pem`, `ssh`, and `fernet`. |
| `navtracker_common/settings.py` | Environment-over-YAML helpers. |
| `navtracker_common/timeutil.py` | UTC `YYYY-MM-DDTHH:MM:SSZ`. |
| `navtracker_common/limiter.py` | Shared ChatSurfer rate limit. |
| `navtracker_common/units.py` | `kmh` or `mps` on the ChatSurfer speed field. |
| `navtracker_common/envfile.py` | Loads `.env` without overriding variables already set. |
| `navtracker_common/logging_setup.py` | Stdout and rotating file. |
| `navtracker_common/errors.py` | `PublicationError`. |

## Scripts, config, and the test page

| Path | Role |
| --- | --- |
| `scripts/run_analytics.py` | Starts analytics with the repo on `sys.path`. |
| `scripts/replay_tacrep.py` | POSTs a TACREP file to the development API. |
| `scripts/replay_navixy.py` | POSTs a saved Navixy body to the development API. |
| `scripts/validate_config.py` | Loads each environment and constructs both processes. No network. |
| `config/development.yaml`, `config/staging.yaml`, `config/production.yaml` | Worker settings. |
| `config/analytics/` | Analytics settings, including the coord-card examples. |
| `analytics/frontend/index.html` | Test viewer on port 8081 (`http://localhost:8081/?token=dev`). |

Docker Compose runs `navtracker` and `analytics`. `analytics-frontend` is
the `frontend` profile and only serves the test page. Nothing in this
repository starts TransloadOracle or pushes to it.
