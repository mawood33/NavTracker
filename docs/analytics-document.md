# Analytics document (`navtracker.analytics` version 2)

Version 1 used `status` for the confidence band (`possible`, `probable`,
`confirmed`). Version 2 uses `status` for operational activity. Clients
that read version 1 `status` as a band must read `assessment` instead.
`confidence_band` still carries the version 1 value for this version and
will leave in a later version.

Schema 2 is unreleased, so `assessment` stays on this version.
`verified` is accepted on input, including a site status and
`POST /api/sites/{id}/verify`, and is written as `confirmed`.

## Site fields

These fields are the same on `GET /api/sites`, `GET /sites`, the WebSocket
snapshot and diff items, OGC Features (`/ogc/collections/sites/items`), and
`GET /geojson`.

| Field | Version 1 | Version 2 |
| --- | --- | --- |
| `status` | `possible`, `probable`, `confirmed` | `unknown`, `active`, `inactive` (from activity) |
| `assessment` | absent | `possible`, `probable`, `confirmed` |
| `confidence` | number | number (unchanged) |
| `types` | site types | site types (unchanged) |
| `confidence_band` | absent | deprecated copy of version 1 `status` (`possible`, `probable`, `confirmed`) |

`assessment` and `confidence_band` are the same three words.
`confidence_band` is the deprecated bridge for a version 1 client.

## Reported level and assessed level

A chat line or TACREP can state its own level (`POSS LOW`, `POSS HIGH`,
`PROB` / `PROBABLE`, `CONFIRMED`). `CERTAIN` and `VERIFIED` are synonyms
of `CONFIRMED`. NavTracker keeps that stated level and also records the
level it assessed after correlation.

These fields are on each site (`GET /api/sites`, `GET /sites`, the
WebSocket snapshot and site diff item), each correlation
(`GET /v1/events/correlations`), and each evidence row in the snapshot
and on `GET /sites`:

| Field | Meaning |
| --- | --- |
| `reported_level` | `possible`, `probable`, or `confirmed` parsed from that item's own text, or empty |
| `reported_phrase` | Operator phrase from that text (`POSS LOW`, `POSS HIGH`, `PROB`, `CONFIRMED`), or empty |
| `assessed_level` | `possible`, `probable`, or `confirmed` after correlation. On a site this matches `assessment` |
| `assessed_phrase` | Operator phrase for the assessed level |
| `assessed_confidence` | Numeric weight of the assessed level |
| `basis` | `single_source` or `correlated` |
| `contributor_ids` | Serials that support the assessment. A correction such as `I-103A` is the id that remains |
| `disagreement` | True when more than one report contributes, one of them stated `confirmed`, and the assessed level is not `confirmed` |

`basis` is `single_source` when the assessed phrase is the report's own
stated phrase, including a lone `CONFIRMED`. It is `correlated` when
other reports raised the level, or when a stated `CONFIRMED` is kept
beside a lower assessed level. The reported level is not replaced.

The phrase table is `confidence_terms` on the coord card. Defaults:
POSS LOW 0.25, POSS HIGH 0.45, PROB 0.70, CONFIRMED 1.0. A numeric
confidence maps the same way: at or above `confirmed_at` is CONFIRMED,
at or above `probable_at` is PROB, at or above the POSS HIGH weight is
POSS HIGH, and anything lower is POSS LOW. A card that lists its own
terms replaces those phrases everywhere a remark is written.

Room routing uses the assessed phrase and the CAT. A higher assessed
level is published again. The new remark names the previous phrase and
the new one.

## Published location

ChatSurfer plots a point from MGRS and from decimal degrees. The stored
message and its evidence keep the text as received. Only the published
copy changes. The default is 1 m MGRS with no spaces.

The received point `N6919 W11919` (69°19' N, 119°19' W) publishes as:

```text
HAWK // G-501 // POSS LOW TEL // 11WMS0869991399 // TAI // 1919Z // CAT IV SINGLE SOURCE POSS LOW
```

The same message with `latlon`, five decimals, a space, and hemisphere
suffix letters:

```text
HAWK // G-501 // POSS LOW TEL // 69.31667N 119.31667W // TAI // 1919Z // CAT IV SINGLE SOURCE POSS LOW
```

`69.31667N,119.31667W` is the comma separator. Signed decimals look like
`69.31667 -119.31667`. Spaced 1 m MGRS is `11W MS 08699 91399`. Input
still accepts hemisphere `DDMM.MM`, decimal degrees, and MGRS. `ddmm`
is written only when a card, environment, or analyst selects it, and
that choice logs a warning because ChatSurfer does not map it.

Precedence is the analyst override, then `output` on the coord card
(a `types` entry such as `SITREP` or `ADHOC`; `TACREP` also covers MTI,
IMINT, ELINT, and FUSED), then the environment, then `mgrs`.

| Key | Default |
| --- | --- |
| `ANALYTICS_OUTPUT_COORD_FORMAT` / `output.coordinate_format` | `mgrs` (`latlon`, `ddmm`) |
| `ANALYTICS_OUTPUT_MGRS_PRECISION_M` / `output.mgrs_precision_m` | `1` (also `10`, `100`) |
| `ANALYTICS_OUTPUT_MGRS_SPACES` / `output.mgrs_spaces` | `false` |
| `ANALYTICS_OUTPUT_LATLON_DECIMALS` / `output.latlon_decimals` | `5` (0–8) |
| `ANALYTICS_OUTPUT_LATLON_SEPARATOR` / `output.latlon_separator` | `space` (`comma`) |
| `ANALYTICS_OUTPUT_LATLON_HEMISPHERE` / `output.latlon_hemisphere` | `suffix` (`signed`) |

`GET /v1/settings/output-coordinates` returns `effective`, `override`,
`coord_card`, and `env`. `GET /health` includes the effective object as
`output_coordinates`. The WebSocket snapshot carries the full document,
and a diff includes `output_coordinates` when it changes.

`PUT` or `POST /v1/settings/output-coordinates` needs the write token.
The body uses the same keys as the card (`coordinate_format`,
`mgrs_precision_m`, `mgrs_spaces`, `latlon_decimals`, `latlon_separator`,
`latlon_hemisphere`, and optional `types`). `{"use_coord_card": true}`
clears the override. The file is `output-coordinates.json` in the
reference directory and is loaded again on startup.

An external client can read `effective.format` and `effective.source` to show
the analyst toggle, and sends the PUT to change or revert it. A failed
MGRS conversion, including a polar point the library cannot encode,
publishes decimal lat/lon and logs a warning. UPS strings are used when
encoding succeeds.

## Published ChatSurfer remarks

The original TACREP, SITREP, or FUSED line is kept. The location token
is replaced first. The remark is then appended to the last `//` field,
or after a comma when the line has no `//`. The remark itself never
contains `//`.

Wording comes from `assessment_text` on the coord card. The default
templates are:

```yaml
assessment_text:
  single: "SINGLE SOURCE {phrase}"
  correlated: "ASSESSED {phrase} (FROM {reported} {ids})"
  disagreement: "REPORTED {reported} ASSESSED {phrase} (FROM {ids})"
  republish: "WAS {previous} NOW {text}"
```

Placeholders are `phrase`, `reported`, `ids`, `count`, `previous`, and
`text`. `ids` is the contributor serials joined with ` + `.

Examples, using the default templates:

```text
HAWK // G-501 // POSS LOW TEL // 11WMS0869991399 // TAI // 1919Z // CAT IV SINGLE SOURCE POSS LOW
```

```text
HAWK // G-501 // POSS LOW TEL // 11WMS0869991399 // TAI // 1919Z // CAT IV ASSESSED PROB (FROM POSS LOW G-501 + J-401 + I-103A)
```

```text
HAWK // G-501 // CONFIRMED TEL // 11WMS0869991399 // TAI // 1919Z // CAT IV REPORTED CONFIRMED ASSESSED PROB (FROM G-501 + J-401)
```

```text
HAWK // G-501 // POSS LOW TEL // 11WMS0869991399 // TAI // 1919Z // CAT IV WAS POSS LOW NOW ASSESSED PROB (FROM POSS LOW G-501 + J-401 + I-103A)
```

A SITREP with no `//` gains the same remark after a comma.

`GET /sites` and the snapshot also include evidence, origin, and location
detail. `GET /api/sites` is the shorter list and adds nothing that
contradicts those fields.

## Tracks

The snapshot field is `tracks`. Each fix is:

| Field | Meaning |
| --- | --- |
| `vehicle_id` | Vehicle identifier |
| `lat`, `lon` | Decimal degrees |
| `timestamp` | UTC `YYYY-MM-DDTHH:MM:SSZ` |
| `speed` | Meters per second, or null |
| `heading` | Degrees, or null |
| `origin_id` | Chat message id when the fix came from chat |

`GET /tracks` and `GET /api/tracks` return `{"tracks": [...]}`. OGC
collection `tracks` is a FeatureCollection of points (GeoJSON coordinates
are longitude, latitude). All three require the read token when one is
configured. The write token also grants read.

`GET /health` `fixes` is how many of these are still in memory. Nothing
else slices that list to 100.

`ANALYTICS_FIX_RETENTION_SECONDS` (default 86400, `0` disables the window)
drops fixes older than that many seconds before each vehicle's newest fix.
`ANALYTICS_MAX_FIXES_PER_VEHICLE` (default 100, `0` disables the cap) then
keeps the newest remaining fixes for that vehicle. The default 100 is per
vehicle. `CHAT_SURFER_READ_PAGE_SIZE` (default 100) is the search and
`numAfter` page size, not this cap.

## Diffs and retract

A diff is `type: update` with `changes`. Each change has `op` `upsert` or
`remove` and `kind` `site`, `cell`, `route`, or `track`. `upsert` includes
`item`. `remove` names the key (`name`, `cell_id`, or `vehicle_id` plus
`timestamp`). Removing an id the client does not have is a no-op.

Cells include `boundary` and routes include `points`, each a list of
`[latitude, longitude]`. A dropped cell or route is a `remove`, not an
omission the client has to guess.

`type: retract` carries `message_id` and `tracks` (the fixes just removed).
Drop every track whose `origin_id` equals `message_id`, and every track
listed in `tracks`. The stored snapshot used for a new WebSocket client
drops those fixes immediately. A data-spill id that is not in memory is
not retracted. The id is logged at DEBUG. The INFO line is one per spill
page and reports how many ids came back and how many were retracted.

## Consumers

A program such as TransloadOracle reads these documents from the HTTP API
and the NavTracker analytics `/ws` stream. NavTracker does not push them.
This API listens on port 8080. The checked-in test page is `analytics/frontend` on port 8081.
TransloadOracle's map, when that program is running, is its own process
on port 3000 and is not started here. A browser that already has the map
open needs a hard refresh (Ctrl+Shift+R) after analytics gains fixes.

## Snapshot collections

A snapshot on the NavTracker analytics `/ws` stream (`type` `snapshot`,
`schema` `navtracker.analytics`, `schema_version` 2) has `as_of`
(`YYYY-MM-DDTHH:MM:SSZ`), `basemap`, `routing`, `sites`, `cells`,
`routes`, `tracks`, `evidence`, `suggested_fused`, and
`output_coordinates`. Site fields, tracks, output coordinates, and
diffs are above. `basemap` is the tile choice in the README Basemap
section. `routing` is `engine`, `base_url`, `fallback` (`msr`), and
`profiles`. The line and ETA are `GET /routing` and
`POST /api/routes`, not this object. `routes` are imported MSRs:
`name`, `points` (latitude, longitude pairs), and `reports`.
`GET /msrs` is the shorter list (`name`, `length`, `points`) and has
no reports.

`evidence` is one row per site evidence item: `site`, `kind`,
`source`, `layer`, `message_id`, `detail`, `tacrep_type`, `block`,
`warning`, `linked_ids`, and the reported versus assessed fields.
A diff has no `evidence` kind. A site `upsert` carries that site's
evidence. `suggested_fused` is the same list as on
`GET /v1/events/correlations`. A diff includes `suggested_fused` only
when that list changes. Itineraries are an OGC collection
(`/ogc/collections/itineraries/items`), not a snapshot key. `events`
and `areas` are also not snapshot keys.

`GET /ogc/conformance` names the OGC API - Features core and GeoJSON
classes. `GET /ogc/collections` lists sites, cells, routes, tracks,
evidence, and itineraries. `GET /ogc/collections/{name}/items` accepts
`bbox` (`west,south,east,north`) and `datetime`.

## Cells

`cells` are H3 hexes. Resolution 9 (about a 174 m edge) is the default
(`analytics.grid.resolution` or `ANALYTICS_GRID_RESOLUTION`, an integer
from 0 through 15). A cell is kept when it has a stop or a report
inside `analytics.grid.window_seconds` (default 86400). `decay_half_life_seconds` 0,
the default, counts each stop in that window in full. A positive
half-life halves a stop's contribution once it is that old. The window
still drops anything older. Only the per-stop terms use that factor.

Each stop adds `stop_weight` (1). Dwell adds `min(dwell_cap,
dwell_minutes * dwell_weight_per_minute)` (cap 2, 0.2 per minute).
Each vehicle after the first adds `extra_vehicle_weight` (0.5). A mill
in the cell adds `mill_weight` (0.75). A cell on an MSR corridor that
still has stops adds `msr_weight` (0.5). `hotspot` is true at or above
`hotspot_score` (1.5). Those weights are `analytics.grid` or
`ANALYTICS_GRID_<NAME>`.

On the snapshot a cell is `cell_id`, `score`, `hotspot`, `on_msr`,
`latitude`, `longitude`, `boundary` (latitude, longitude pairs), and
`reports`. `GET /cells` adds `stops`, `dwell_seconds`, `vehicles`,
`revisits`, and `milling`, and omits `reports`. `GET /heatmap` is
`max_score` plus `cells`, each with `cell_id`, `latitude`, `longitude`,
`score`, `weight` (`score / max_score`, or 0 when nothing scored),
`hotspot`, and `on_msr`. `GET /geojson` and `GET /kml` draw the hex
ring together with sites and MSR corridors. OGC cell items use the
snapshot cell fields. GeoJSON rings are longitude, latitude.

## Behavior events and areas of interest

`GET /events` is GPS behavior detected from fixes. It is not the TACREP
`HALT`, `MILLING`, or `MOVER` evidence described in the README. The
body is `{"events": [...]}`. Each event has `kind`:

| `kind` | Fields |
| --- | --- |
| `slowdown` | `vehicle_id`, `timestamp`, `latitude`, `longitude`, `previous_speed_mps`, `speed_mps` |
| `stop` | `vehicle_id`, `start`, `end`, `dwell_seconds`, `latitude`, `longitude` |
| `mill` | `vehicle_ids`, `start`, `end`, `dwell_seconds`, `latitude`, `longitude` |

Timestamps are `YYYY-MM-DDTHH:MM:SSZ`. A slowdown is a previous speed
above `ANALYTICS_SLOW_SPEED_MPS` (default 5 m/s) whose next speed is at
most `ANALYTICS_SLOWDOWN_RATIO` (default 0.5) times that previous
speed. A stop is speed at or below `ANALYTICS_STOP_SPEED_MPS` (default
1 m/s) held for `ANALYTICS_MIN_DWELL_SECONDS` (default 120 seconds). A
mill is at least `ANALYTICS_MILL_MIN_VEHICLES` (default 2) vehicles
whose stops lie within `ANALYTICS_MILL_RADIUS_METERS` (default 150 m)
and overlap by `ANALYTICS_MILL_MIN_OVERLAP_SECONDS` (default 180
seconds).

`GET /aois` returns `{"areas": [...]}`. Stops within
`ANALYTICS_AOI_RADIUS_METERS` (default 250 m) form one area.
`classification` is the sorted types joined with commas, or `unknown`.
`supported_types` is that set. A known site's types are kept
(`matched_site`, `matched_site_types`) when the cluster is within
`ANALYTICS_SITE_MATCH_METERS` (default 100 m). Transload is added when at
least `ANALYTICS_TRANSLOAD_MIN_VEHICLES` (default 2) vehicles have a
total dwell of at least `ANALYTICS_TRANSLOAD_MIN_DWELL_SECONDS`
(default 300 seconds) on an MSR. Hide is added when the cluster has at
most `ANALYTICS_HIDE_MAX_VEHICLES` (default 2) vehicles, the longest
dwell is at least `ANALYTICS_HIDE_MIN_DWELL_SECONDS` (default 1800
seconds), and the cluster is off the MSR network. Launch is added
when `visit_count` is at least `ANALYTICS_LAUNCH_MIN_VISITS` (default
3) and `median_dwell_seconds` is between
`ANALYTICS_LAUNCH_MIN_DWELL_SECONDS` (default 60 seconds) and
`ANALYTICS_LAUNCH_MAX_DWELL_SECONDS` (default 600 seconds). The area also has
`latitude`, `longitude`, `vehicle_ids`, `total_dwell_seconds`,
`matched_msr`, and `reasons`. The same names are keys on `analytics`
in the YAML. The analytics `/ws` snapshot does not carry `events` or
`areas`.

## Activities and routing

Activities are not a snapshot collection. `GET /v1/activities`, and the
one server-sent event from `GET /v1/activities/stream`, return `id`,
`state`, `cell_id`, `bmoa`, `latitude`, `longitude`, `acceptance`,
`updated_at` (`YYYY-MM-DDTHH:MM:SSZ`), `site_type`, and `source_ids`.
`acceptance` is 1.0 or 0.0.
States run `pre_launch_hide`, `launch`, `hide_after_launch`,
`transload`, and `hide_after_transload`, in that order.
`POST /v1/activities/{id}/advance` moves one activity one state. The
README Analytics backend section is that same state machine.

A group on `GET /v1/events/correlations` has `cell_id`, `window_start`,
`label`, `best_score`, `source_ids`, `site_types`, `activity_id`,
`tacrep_type`, `block`, `warning`, `superseded`, `linked_ids`,
`suggested_fused`, and the reported versus assessed fields above.

Routing engines, vehicle profiles, `GET /routing`, and `POST /api/routes`
are in the README. `GET /ogc/collections/itineraries/items` is that
route as one feature when `from_site` and `to_site` are set, and an
empty feature collection when they are omitted. NavTracker does not
push the route. A subscriber pulls it.
