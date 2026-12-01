# ChatSurfer REST API 4.24.0

Summary of the UNCLASSIFIED ChatSurfer REST contract this repository
implements. It is not a copy of the vendor document. Base URLs:

| Network | REST | WebSocket |
| --- | --- | --- |
| UNCLASS | `https://chatsurfer.nro.mil` | `wss://chatsurfer.nro.mil/ws/connect` |
| SIPR | `https://chatsurfer.proj.nro.smil.mil` | `wss://chatsurfer.proj.nro.smil.mil/ws/connect` |
| JWICS | `https://chatsurfer.proj.nro.ic.gov` | `wss://chatsurfer.proj.nro.ic.gov/ws/connect` |

SockJS is the same path over HTTPS. This service uses the native websocket.

## Authentication

Every request sends the `Api-Key` header and the NPE PKI client certificate.
UNCLASS and SIPR use a DoD NPE certificate. JWICS uses an IC NPE certificate.
BICES, CX-J, and CX-K are not supported.

## Rate limit

60 requests per minute per user, token bucket. A 429 carries
`X-RateLimit-UserLimit`, `X-RateLimit-UserRemaining`, and
`X-RateLimit-UserReset` (seconds until the remaining count refills). Those
headers are on every response. Reads, publishes, searches, domain checks,
and scrub polls share one limiter. A 429 defers the next call until
`UserReset`. `/health` reports `ingest.chat.rate_remaining`.

## Read

`GET /api/chat/messages/{domainId}/{roomName}`

`roomName` is URL-encoded and may start with `#`. The body is
`{classification, messages:[ChatMessage]}`. **404 means the room does not
exist or has no messages.** That is an empty room (`empty_or_missing` on
`/health`), logged at debug, not an error.

There is no documented `limit` or `since` query on this route. The first
read still sends `page` and `size`, the same pair as data spill (`page`
1..1000, `size` 1..100). Further pages are requested while each page is
full. A page shorter than `size` is not the end of the room: the live
server returned 50 messages for `size=100`, which is the recent slice.
Older messages are then read from the oldest id. A 400 on `page` is
retried once with no query string, and that result is walked the same
way. After a message id is known, the next page is:

`GET /api/chat/messages/{messageId}?numAfter=N&numBefore=0`

`numAfter` and `numBefore` are 0..1000 and follow
`CHAT_SURFER_READ_PAGE_SIZE`. `numBefore` walks older messages
(`numAfter=0`). A full page advances from the newest id (`numAfter`) or
the oldest id (`numBefore`) until a short page. A response of 100 is a
full page when a larger size was requested. A 404 on the by-id route
means the id was not found; the poll treats it as an empty page. The
INFO line for a multi-page read is
`ChatSurfer room read room=<room> pages=<n> messages=<n>`.

`CHAT_SURFER_READ_PATH` overrides the room route. `{domainId}` and
`{roomName}` are substituted when present.

## Search and backfill

`POST /api/chatsearch/messages/search`

```json
{
  "roomFilter": {
    "domains": {"<domainId>": ["<roomName>"]}
  },
  "timeFilter": {
    "startDateTime": "YYYY-MM-DDTHH:MM:SSZ",
    "endDateTime": "YYYY-MM-DDTHH:MM:SSZ"
  },
  "limit": 100,
  "cursor": "<previous nextCursorMark>",
  "includePrivateRooms": true,
  "requestGeoTags": true
}
```

`roomFilter.domains` is required and must not be empty. It maps a domain
id to an array of room names. The domain id and room name are the
configured ChatSurfer values (`CHAT_SURFER_DOMAIN_ID`, and
`CHAT_SURFER_ROOM_NAME` or `CHAT_SURFER_ROOM_NAME_ENCRYPTED`). A body
that puts the map directly on `roomFilter` is HTTP 400
`roomFilter.domains` NotEmpty. A value shaped as `{"properties": ["room"]}`
is a field validation error (HTTP 400, must be an array). `limit` is
1..1000 (default 100)
and is `CHAT_SURFER_READ_PAGE_SIZE`. Times are UTC
`YYYY-MM-DDTHH:MM:SSZ`. The schema type is `date-time`; fractional
seconds are not required. The startup lookback keeps requesting pages
until that window is exhausted. One page of 100 is not the whole window.

Continuation, in order:

1. Pass `nextCursorMark` (or `cursorMark`) back as `cursor`. Stop when it
   repeats or is `*`. Reuse the returned `searchTimeFilter`.
2. Pass `searchAfter` or `nextSearchAfter` back as `searchAfter`. A list
   value is sent as a list.
3. Otherwise a full page is followed with the query `page` and `size`
   (`page` 1..1000, `size` 1..100), the same parameters as data spill.
   Stop when a reported `total` / `totalElements` / `totalHits` /
   `totalCount` is larger than one page and that many messages have been
   collected, when the page is short, or when a page repeats. A `total`
   equal to the page size is not treated as the end of the history.
4. Otherwise the time window slides. A page that sits on the end of the
   window sets the next `endDateTime` to the oldest timestamp in that
   page. A page that sits on the start sets the next `startDateTime` to
   the newest. A 400 on `page` or `searchAfter` drops those fields and
   slides the window instead.

Each request waits when `X-RateLimit-UserRemaining` is 0, using
`X-RateLimit-UserReset`. A 429 is retried after that reset. The INFO
lines are `ChatSurfer backfill starting room=<room> window=<start>..<end>`
and `ChatSurfer backfill room=<room> pages=<n> messages=<n>`.

`CHAT_SURFER_BACKFILL_MINUTES` is the startup lookback. `57600` is 40
days. `0` skips search. The same call is the REST failover path when the
websocket is down.

## ChatMessage

`classification`, `domainId`, `id`, `roomName`, `sender` (not `nickname`),
`text` (not `message`), `timestamp` (ISO, time received), `tags`,
`threadId`, `userId`, `private`, `isEdited`, `revisionId`,
`revisionTimestamp`, `mentions`, `geoTags`, `sconumTags`, `imageTags`.

`geoTags[].location` is a GeoJSON Point whose coordinates are
`[longitude, latitude]`. A missing TACREP or SITREP position uses the first
point. A point that disagrees with the parsed position beyond
`mismatch_meters` adds a warning. The message classification is kept.

`revisionId` equals `id` until the message is edited. `isEdited` with a new
`revisionId` replaces the evidence from the earlier revision.

### Tags

| Tag | Behavior |
| --- | --- |
| `EXERCISE` | Exercise data. Stored as an attribute. `CHAT_SURFER_EXERCISE_ONLY` drops everything else. |
| `SENT_BY_SYSTEM` | Always skipped. |
| `SENT_BY_BOT` | Our `CHAT_SURFER_NICKNAME` is always skipped. `CHAT_SURFER_SKIP_BOTS` names other nicknames to skip. |
| `MARKDOWN_FORMATTED` | Markdown markers are stripped before parsing. |
| anything else | Ignored. |

## WebSocket

STOMP 1.2 on the native websocket `wss://<host>/ws/connect`. The handshake
sends the `Api-Key` header and the NPE client certificate. The key is not
a query parameter. The client offers subprotocols `v12.stomp`, `v11.stomp`,
and `v10.stomp`. STOMP frames are WebSocket text messages. A binary frame
is not a command, and a server that only reads text will accept the socket
and never answer `CONNECT`.

Send a heart-beat at least every 15 seconds and accept server heart-beats.
A heart-beat is a newline. This client sends one after 10 seconds of
silence so it stays inside that limit, including while it is waiting for
`CONNECTED`. The socket can finish the WebSocket handshake and still
answer `CONNECTED` after 15 seconds, so the wait is 30 seconds. A newline
that arrives before `CONNECTED` is a heart-beat, not a rejected `CONNECT`.
A failure is logged at WARNING with the exception type, the message, and
the close code and reason when the peer sends them. Topics:

- `/topic/chat-messages-room/{domainId}/{roomName}`
- `/topic/chat-messages-domain/{domainId}`
- `/topic/chat-messages-geotagged-room/{domainId}/{roomName}`
- `/topic/chat-messages-scrubbed`

`CHAT_SURFER_INGEST_MODE` is `websocket` (default) or `poll`. The startup
search runs before either transport. The socket does not replay history,
so a later `CONNECTED` does not replace the lookback. Websocket failures
back off, then REST polling runs while a probe tries the socket again.
`poll` never opens the socket. The API key and client certificate
are on the websocket handshake. `/health` `ingest.chat.mode` is `disabled`
when reads are off, `websocket` while the socket is the source, and `poll`
after failover or when the mode is `poll`.

## Data spill

Subscribe to `/topic/chat-messages-scrubbed` and poll
`GET /api/dataspill/messages/scrubbed?page=1&size=100` (`page` 1..1000,
`size` 1..100). The body is `{scrubbedMessages:[{messageId, scrubDate}]}`.
Pages continue until a short page. `size` stays at most 100; that is a
page size, not a cap on how many ids are visited.

On a scrub of an id this process has stored, the service deletes that
message's text and the fixes, TACREPs, reports, taskings, and
correlations derived from it, recomputes site confidence, and broadcasts
`{type: "retract", message_id}`. An id that is not in memory is not
retracted and does not remove fixes. OGC and WebSocket snapshots are
rebuilt without a retracted id. Chat text is not stored in files. Each
id is a DEBUG line (`scrubbed <id>`). One INFO line per page reports the
counts: `ChatSurfer scrub page=<n> ids=<n> retracted=<n>`.

## Publish

`POST /api/chatserver/message` with `{classification, domainId, message,
nickname, roomName}` returns **204** and an empty body. `userHighClassification`
is not in the documented schema and is sent only when configured. The API
user must be a member of a private room to send to it.

## Domains and rooms

`GET /api/chatserver/domains` returns `{domains:[{id, name, ...}]}`. Startup
warns if the configured domain id is absent. It does not stop the process.

`POST /api/roomsearch/rooms/search` can check room names. A miss or a
rejected body is a warning only. The request used here is keyword search on
`DISPLAY_NAME` with `pageNumber` 0.

## Errors

Error bodies are `{classification, code, message, fieldErrors[]}`. Each
field error has `fieldName`, `message`, `messageCode`, and `rejectedValue`.
Logs record the status, `code`, `message`, and `fieldName` / `message` /
`messageCode`. They do not record `rejectedValue`, the API key, or the
certificate. A search 400 is also on the backfill line as `field_errors=`.
