"""Fixes, TACREP, ADHOC, and SITREP commands, plus room reads."""

import json
import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from analytics.application.dispatch import (
    ingest_room_list,
    truth_read_rooms,
)
from analytics.application.hub import OutputHub
from analytics.application.room_memory import RoomMemory, note_message
from analytics.application.state import AnalyticsState
from analytics.domain.chat_text import (
    apply_geotag,
    prepare_body,
    skip_message,
    tag_attributes,
)
from analytics.domain.correlation import (
    TacrepMessage,
    dedupe_messages,
    message_from_event,
)
from analytics.domain.outputs import SCHEMA_NAME, SCHEMA_VERSION, track_document
from analytics.domain.reference import (
    match_bmoa,
    match_msr,
    named_bmoa,
    named_msr,
)
from analytics.domain.reports import (
    Report,
    dedupe_reports,
    parse_tacrep,
)
from analytics.domain.tacrep_parse import parse_exercise_text
from analytics.domain.templates import Tasking, link_responses
from analytics.domain.timeutil import ensure_utc, valid_position
from analytics.domain.tracks import GpsFix, fix_from_mapping, link16_vehicle_id
from navtracker_common.chatsurfer import (
    ChatReadError,
    ChatRoomMessage,
    ChatSurferApiClient,
    backfill_window,
    next_search_step,
    search_message_entries,
    slide_search_window,
)
from navtracker_common.timeutil import format_zulu

_MAX_SEARCH_PAGES = 10_000
_MAX_ROOM_PAGES = 1_000
_RATE_RETRIES = 5
_SPILL_PAGE_SIZE = 100

logger = logging.getLogger(__name__)


class IngestService:
    def __init__(self, state: AnalyticsState) -> None:
        self._state = state

    def add_fixes(self, fixes: list[GpsFix]) -> None:
        state = self._state
        if not fixes:
            return
        kept: list[GpsFix] = []
        for fix in fixes:
            if not valid_position(fix.latitude, fix.longitude):
                continue
            kept.append(replace(fix, timestamp=ensure_utc(fix.timestamp)))
        state._fixes.extend(kept)
        state._fixes = _limit_fixes(
            state._fixes,
            state.settings.fix_retention_seconds,
            state.settings.max_fixes_per_vehicle,
        )

    def add_reports(self, reports: list[Report]) -> None:
        state = self._state
        if not reports:
            return
        normalized = [
            replace(report, observed_at=ensure_utc(report.observed_at)) for report in reports
        ]
        combined = dedupe_reports((*state._reports, *normalized))
        state._reports = combined[-2000:]

    def add_messages(self, messages: list[TacrepMessage]) -> None:
        state = self._state
        if not messages:
            return
        stamped: list[TacrepMessage] = []
        for message in messages:
            if not valid_position(message.latitude, message.longitude):
                continue
            cell_id = state._index.cell_id(message.latitude, message.longitude)
            bmoa = named_bmoa(message.bmoa, state._bmoas) if message.bmoa else ""
            if message.bmoa and bmoa not in {area.name for area in state._bmoas}:
                for site in state._sites:
                    if site.name.strip().upper() == message.bmoa.strip().upper():
                        bmoa = site.name
                        break
            if not bmoa:
                area = match_bmoa(message.latitude, message.longitude, state._bmoas)
                if area is not None:
                    bmoa = area.name
            msr_name = named_msr(message.msr, state._msrs) if message.msr else ""
            if not msr_name:
                route = match_msr(
                    message.latitude,
                    message.longitude,
                    state._msrs,
                    state.settings.thresholds.msr_corridor_meters,
                )
                if route is not None:
                    msr_name = route.name
            stamped.append(
                replace(
                    message,
                    observed_at=ensure_utc(message.observed_at),
                    cell_id=cell_id,
                    bmoa=bmoa,
                    msr=msr_name,
                    vacant_weight=state.settings.vacant_evidence_weight,
                )
            )
        combined = dedupe_messages((*state._messages, *stamped))[-2000:]
        state._messages = link_responses(
            combined,
            state._taskings,
            match_meters=state._coord_card.mismatch_meters,
        )
        state._refresh_correlations()
        track_fixes = [fix for item in stamped if (fix := _track_fix(item)) is not None]
        self.add_fixes(track_fixes)

    def ingest_event(
        self,
        payload: Mapping[str, object],
        source_id: str = "",
    ) -> dict[str, object]:
        messages = self._messages_from_payload(payload, source_id)
        if not messages:
            raise ValueError("unreadable event")
        self.add_messages(messages)
        return {"accepted": len(messages)}

    def ingest_tacrep_body(self, body: str, source_id: str) -> dict[str, object]:
        messages, taskings = self._read_text(body, source_id, None)
        if not messages and not taskings:
            raise ValueError("unreadable tacrep")
        if messages:
            self.add_messages(messages)
        return {"accepted": len(messages), "taskings": len(taskings)}

    def ingest_batch(
        self,
        payload: Mapping[str, object],
        source_id: str = "",
    ) -> dict[str, object]:
        raw = payload.get("events", payload.get("messages", []))
        if not isinstance(raw, list):
            raise ValueError("events must be a list")
        batch_source = str(payload.get("source_id") or source_id)
        found: list[TacrepMessage] = []
        for item in raw:
            if isinstance(item, str):
                messages, _taskings = self._read_text(item, batch_source, None)
                found.extend(messages)
            elif isinstance(item, dict):
                found.extend(self._messages_from_payload(item, batch_source))
        if found:
            self.add_messages(found)
        return {"accepted": len(found)}

    async def backfill_configured(self) -> None:
        """Search the GPS truth room once, before websocket or poll.

        The socket does not replay history. A CONNECTED frame that arrives
        after failover must not be the only read, or the lookback never runs.
        """

        state = self._state
        if state.chat is None or not state.settings.chat_read_enabled:
            return
        if state.settings.chat_backfill_minutes <= 0:
            return
        for room in truth_read_rooms(state.settings):
            memory = state._room_memory.setdefault(room, RoomMemory())
            if memory.backfilled:
                continue
            await self._backfill(room, memory)

    async def poll_chat(self) -> list[GpsFix]:
        state = self._state
        if state.chat is None or not state.settings.chat_read_enabled:
            return []
        found: list[GpsFix] = []
        for room in truth_read_rooms(state.settings):
            fixes, _reports = await self._pull_room(room, state._cursors)
            found.extend(fixes)
        return found

    async def poll_tacrep(self) -> list[Report]:
        state = self._state
        rooms = ingest_room_list(state._coord_card, state.settings)
        if state.chat is None or not state.settings.chat_read_enabled or not rooms:
            return []
        found: list[Report] = []
        for room in rooms:
            _fixes, reports = await self._pull_room(room, state._report_cursors)
            found.extend(reports)
        return found

    async def poll_scrubbed(self) -> None:
        state = self._state
        client = state.chat
        if client is None or not state.settings.chat_read_enabled:
            return
        page = 1
        while page <= _MAX_ROOM_PAGES:
            await _honor_rate(client)
            try:
                ids = await client.scrubbed_page(page, _SPILL_PAGE_SIZE)
            except ChatReadError as exc:
                if exc.kind != "rate":
                    logger.warning(
                        "ChatSurfer scrub poll failed status=%s path=%s",
                        exc.status_code,
                        exc.path,
                    )
                return
            fresh = [item for item in ids if item not in state._scrubbed_ids]
            retracted = 0
            for message_id in fresh:
                state._scrubbed_ids.add(message_id)
                if not self._holds_message(message_id):
                    logger.debug("scrubbed %s", message_id)
                    continue
                self.retract(message_id)
                retracted += 1
            logger.info(
                "ChatSurfer scrub page=%s ids=%s retracted=%s",
                page,
                len(ids),
                retracted,
            )
            if len(ids) < _SPILL_PAGE_SIZE:
                return
            page += 1

    def retract(self, message_id: str) -> None:
        """Drop one chat message and the evidence derived from it.

        Chat text is not written to disk. The in-memory catalog, the live
        snapshot inputs, and a retract event are the stores that change.
        The log line is the id only.
        """

        if not message_id:
            return
        state = self._state
        kept: list[TacrepMessage] = []
        for item in state._messages:
            revised = _without_chat(item, message_id)
            if revised is not None:
                kept.append(revised)
        state._messages = tuple(kept)
        state._reports = tuple(
            report
            for report in state._reports
            if report.message_id != message_id and report.chat_message_id != message_id
        )
        removed = [fix for fix in state._fixes if fix.origin_id == message_id]
        state._fixes = [fix for fix in state._fixes if fix.origin_id != message_id]
        _drop_retracted_tracks(state.hub, message_id)
        state._taskings = tuple(
            task for task in state._taskings if task.chat_message_id != message_id
        )
        state._refresh_correlations()
        state.hub.broadcast(
            {
                "schema": SCHEMA_NAME,
                "schema_version": SCHEMA_VERSION,
                "type": "retract",
                "message_id": message_id,
                "tracks": [track_document(fix) for fix in removed],
            }
        )
        logger.debug("scrubbed %s", message_id)

    async def poll_report_layers(self) -> list[Report]:
        state = self._state
        source = state.report_source
        if source is None:
            return []
        return await source.poll()

    async def _pull_room(
        self,
        room: str,
        cursors: dict[str, str],
    ) -> tuple[list[GpsFix], list[Report]]:
        state = self._state
        client = state.chat
        memory = state._room_memory.setdefault(room, RoomMemory())
        if client is None or not state._chat_reads.allow(room):
            return [], []
        try:
            if not memory.backfilled:
                await self._backfill(room, memory)
            since = memory.last_id or cursors.get(room) or None
            messages = await self._read_room_messages(client, room, since)
        except ChatReadError as exc:
            if exc.kind == "empty":
                state._chat_reads.record_empty(room)
                return [], []
            if exc.kind == "rate":
                return [], []
            state._chat_reads.record_error(
                room,
                status_code=exc.status_code,
                path=exc.path or client.read_spec.path,
                kind=exc.kind,
                initial=state.settings.chat_poll_seconds,
            )
            return [], []
        state._chat_reads.record_ok(room)
        fixes, reports = self.consume_messages(room, messages)
        if memory.last_id:
            cursors[room] = memory.last_id
        return fixes, reports

    def _holds_message(self, message_id: str) -> bool:
        """True when this process stored anything derived from ``message_id``.

        The data-spill list is every scrubbed id, not only this room. An id
        that is not here is left alone so a spill page cannot drop fixes.
        """

        if not message_id:
            return False
        state = self._state
        if any(fix.origin_id == message_id for fix in state._fixes):
            return True
        if any(
            message.chat_message_id == message_id or message.source_message_id == message_id
            for message in state._messages
        ):
            return True
        if any(
            report.message_id == message_id or report.chat_message_id == message_id
            for report in state._reports
        ):
            return True
        if any(task.chat_message_id == message_id for task in state._taskings):
            return True
        for memory in state._room_memory.values():
            if message_id in memory.revisions:
                return True
        snapshot = state.hub.latest_snapshot()
        if snapshot is None:
            return False
        tracks = snapshot.get("tracks")
        if not isinstance(tracks, list):
            return False
        return any(
            isinstance(item, dict) and item.get("origin_id") == message_id for item in tracks
        )

    async def _read_room_messages(
        self,
        client: ChatSurferApiClient,
        room: str,
        since: str | None,
    ) -> list[ChatRoomMessage]:
        if not getattr(client, "supports_room_paging", False):
            return await client.read_room(room, since=since)
        if since:
            return await self._page_forward(client, room, since)
        return await self._page_room(client, room)

    async def _page_room(
        self,
        client: ChatSurferApiClient,
        room: str,
    ) -> list[ChatRoomMessage]:
        """Walk ``page``/``size``, then older ids with ``numBefore``."""

        configured = _bounded_page(self._state.settings.chat_page_size, 1000)
        list_size = min(configured, _SPILL_PAGE_SIZE)
        found: list[ChatRoomMessage] = []
        seen: set[str] = set()
        pages = 0
        page = 1
        bare = False
        rate_retries = 0
        while page <= _MAX_ROOM_PAGES:
            await _honor_rate(client)
            try:
                if bare:
                    batch = await client.read_room(room, limit=list_size)
                else:
                    batch = await client.read_room(room, limit=list_size, page=page)
            except ChatReadError as exc:
                if exc.kind == "rate" and rate_retries < _RATE_RETRIES:
                    rate_retries += 1
                    continue
                if exc.status_code == 400 and page == 1 and not bare:
                    bare = True
                    continue
                if exc.kind == "empty" and pages == 0:
                    raise
                if exc.kind == "empty":
                    break
                raise
            rate_retries = 0
            pages += 1
            fresh = _unseen(batch, seen)
            found.extend(fresh)
            if bare or not batch or not fresh:
                break
            if len(batch) < list_size:
                # page/size is not a documented parameter on the room list.
                # A short page (50 messages when size was 100) is the recent
                # slice, not proof that older messages do not exist.
                break
            page += 1
        if found:
            pages += await self._page_before(client, room, found, seen, configured)
        logger.info(
            "ChatSurfer room read room=%s pages=%s messages=%s",
            room,
            pages,
            len(found),
        )
        return found

    async def _page_before(
        self,
        client: ChatSurferApiClient,
        room: str,
        found: list[ChatRoomMessage],
        seen: set[str],
        size: int,
    ) -> int:
        pages = 0
        anchors: set[str] = set()
        window_start = _backfill_start(self._state.settings.chat_backfill_minutes)
        rate_retries = 0
        while pages < _MAX_ROOM_PAGES:
            oldest = _oldest_message(found)
            if oldest is None or not oldest.message_id or oldest.message_id in anchors:
                return pages
            if _at_or_before(oldest, window_start):
                return pages
            anchors.add(oldest.message_id)
            await _honor_rate(client)
            try:
                batch = await client.read_room(
                    room,
                    since=oldest.message_id,
                    limit=size,
                    num_before=size,
                )
            except ChatReadError as exc:
                if exc.kind == "rate" and rate_retries < _RATE_RETRIES:
                    rate_retries += 1
                    anchors.discard(oldest.message_id)
                    continue
                if exc.kind == "empty":
                    return pages
                raise
            rate_retries = 0
            pages += 1
            fresh = [
                message
                for message in _unseen(batch, seen)
                if message.message_id != oldest.message_id
            ]
            if not fresh or _none_older(fresh, oldest):
                return pages
            found.extend(fresh)
            if not _page_full(len(batch), size):
                return pages
        return pages

    async def _page_forward(
        self,
        client: ChatSurferApiClient,
        room: str,
        since: str,
    ) -> list[ChatRoomMessage]:
        size = _bounded_page(self._state.settings.chat_page_size, 1000)
        found: list[ChatRoomMessage] = []
        seen: set[str] = set()
        cursor = since
        seen_cursors: set[str] = set()
        pages = 0
        rate_retries = 0
        while cursor and cursor not in seen_cursors and pages < _MAX_ROOM_PAGES:
            seen_cursors.add(cursor)
            await _honor_rate(client)
            try:
                batch = await client.read_room(room, since=cursor, limit=size)
            except ChatReadError as exc:
                if exc.kind == "rate" and rate_retries < _RATE_RETRIES:
                    rate_retries += 1
                    seen_cursors.discard(cursor)
                    continue
                raise
            rate_retries = 0
            pages += 1
            fresh = _unseen(batch, seen)
            found.extend(fresh)
            if not _page_full(len(batch), size) or not fresh:
                break
            newest = _newest_message(fresh) or _newest_message(batch)
            if newest is None or not newest.message_id or newest.message_id == cursor:
                break
            cursor = newest.message_id
        if pages > 1:
            logger.info(
                "ChatSurfer room read room=%s pages=%s messages=%s",
                room,
                pages,
                len(found),
            )
        return found

    async def _backfill(self, room: str, memory: RoomMemory) -> None:
        state = self._state
        client = state.chat
        memory.backfilled = True
        if (
            client is None
            or state.settings.chat_backfill_minutes <= 0
            or not hasattr(client, "search_messages")
        ):
            return
        start, end = backfill_window(state.settings.chat_backfill_minutes, datetime.now(UTC))
        limit = _bounded_page(state.settings.chat_page_size, 1000)
        logger.info(
            "ChatSurfer backfill starting room=%s window=%s..%s",
            room,
            format_zulu(start),
            format_zulu(end),
        )
        pages, messages = await self._search_window(client, room, start, end, limit)
        logger.info(
            "ChatSurfer backfill room=%s pages=%s messages=%s",
            room,
            pages,
            messages,
        )

    async def _search_window(
        self,
        client: ChatSurferApiClient,
        room: str,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> tuple[int, int]:
        cursor = ""
        search_after: object = None
        page = 0
        use_page = False
        page_ignored = False
        window_start = start
        window_end = end
        time_filter: dict[str, object] | None = None
        seen_ids: set[str] = set()
        seen_tokens: set[str] = set()
        last_stamps: list[datetime] = []
        pages = 0
        total_messages = 0
        rate_retries = 0
        stalls = 0
        while pages < _MAX_SEARCH_PAGES:
            await _honor_rate(client)
            request_limit = min(limit, _SPILL_PAGE_SIZE) if use_page else limit
            try:
                body = await client.search_messages(
                    room_name=room,
                    start=window_start,
                    end=window_end,
                    limit=request_limit,
                    cursor=cursor,
                    search_after=search_after,
                    page=page if use_page else 0,
                    time_filter=time_filter,
                )
            except ChatReadError as exc:
                if exc.kind == "rate" and rate_retries < _RATE_RETRIES:
                    rate_retries += 1
                    continue
                if exc.status_code == 400 and (use_page or _search_after_set(search_after)):
                    logger.warning(
                        "ChatSurfer backfill page rejected status=400 room=%s field_errors=%s",
                        room,
                        exc.field_errors,
                    )
                    use_page = False
                    page_ignored = True
                    search_after = None
                    cursor = ""
                    page = 0
                    slid = slide_search_window(window_start, window_end, last_stamps)
                    if slid is None:
                        break
                    window_start, window_end = slid
                    time_filter = _window_filter(time_filter, window_start, window_end)
                    continue
                logger.warning(
                    "ChatSurfer backfill failed status=%s path=%s room=%s field_errors=%s",
                    exc.status_code,
                    exc.path,
                    room,
                    exc.field_errors,
                )
                break
            rate_retries = 0
            pages += 1
            decoded = _decode_search(client, room, body)
            fresh = _unseen(decoded, seen_ids)
            if fresh:
                self.consume_messages(room, fresh)
                stalls = 0
            else:
                stalls += 1
            if stalls >= 2:
                break
            received = len(search_message_entries(body))
            total_messages += received
            last_stamps = [
                message.timestamp for message in decoded if message.timestamp is not None
            ]
            # A server that caps a page at 100 still fills that page when the
            # caller asked for more. Treat 100 as a full page in that case.
            step_limit = request_limit
            if request_limit > _SPILL_PAGE_SIZE and received == _SPILL_PAGE_SIZE:
                step_limit = _SPILL_PAGE_SIZE
            step = next_search_step(
                body,
                limit=step_limit,
                cursor=cursor,
                search_after=search_after,
                page=page,
                use_page=use_page,
                page_ignored=page_ignored,
                window_start=window_start,
                window_end=window_end,
                seen_count=len(seen_ids),
                new_count=len(fresh),
                stamps=last_stamps,
                seen_tokens=seen_tokens,
                time_filter=time_filter,
            )
            if step.done:
                break
            cursor = step.cursor
            search_after = step.search_after
            page = step.page
            use_page = step.use_page
            page_ignored = step.page_ignored
            if step.time_filter is not None:
                time_filter = step.time_filter
            if step.start is not None and step.end is not None:
                window_start = step.start
                window_end = step.end
        else:
            logger.warning(
                "ChatSurfer backfill stopped at page cap room=%s pages=%s",
                room,
                pages,
            )
        return pages, total_messages

    def consume_messages(
        self,
        room: str,
        messages: list[ChatRoomMessage],
    ) -> tuple[list[GpsFix], list[Report]]:
        state = self._state
        memory = state._room_memory.setdefault(room, RoomMemory())
        fixes: list[GpsFix] = []
        reports: list[Report] = []
        pending: list[TacrepMessage] = []
        for message in messages:
            decision = note_message(memory, message, state.settings.chat_seen_limit)
            if decision == "duplicate":
                continue
            if skip_message(
                message,
                nickname=state.settings.chatsurfer_nickname,
                skip_bots=state.settings.chat_skip_bots,
                exercise_only=state.settings.chat_exercise_only,
            ):
                continue
            if decision == "edit":
                self.retract(message.message_id)
            body = prepare_body(message)
            payload = _json_object(body)
            if payload is not None:
                if not _float_present(payload) and message.geo_points:
                    latitude, longitude = message.geo_points[0]
                    payload = {**payload, "latitude": latitude, "longitude": longitude}
                fix = fix_from_mapping(
                    payload,
                    source=f"chatsurfer:{room}",
                    speed_unit=state.settings.chat_speed_unit,
                )
                if fix is not None:
                    fixes.append(replace(fix, origin_id=message.message_id))
            parsed, taskings = self._read_text(body, room, message.timestamp)
            if taskings:
                stamped_tasks = tuple(
                    replace(task, chat_message_id=message.message_id) for task in taskings
                )
                state._taskings = (*state._taskings[: -len(taskings)], *stamped_tasks)
            stamped = [
                tag_attributes(
                    apply_geotag(
                        replace(item, chat_message_id=message.message_id),
                        message.geo_points,
                        state._coord_card.mismatch_meters,
                    ),
                    message.tags,
                )
                for item in parsed
            ]
            if stamped:
                pending.extend(stamped)
                continue
            report = parse_tacrep(
                body,
                layer=room,
                message_id=message.message_id,
                received_at=message.timestamp,
                policy=state.settings.report_policy,
            )
            if report is not None:
                reports.append(replace(report, chat_message_id=message.message_id))
        if pending:
            self.add_messages(pending)
        if reports:
            self.add_reports(reports)
        if fixes:
            self.add_fixes(fixes)
        return fixes, reports

    def _messages_from_payload(
        self,
        payload: Mapping[str, object],
        source_id: str,
    ) -> list[TacrepMessage]:
        state = self._state
        source = str(payload.get("source_id") or source_id)
        wrapped = payload.get("tacrep", payload.get("message", payload.get("body")))
        if isinstance(wrapped, str):
            messages, taskings = self._read_text(wrapped, source, None)
            if messages or taskings:
                return messages
        message = message_from_event(payload, source_id=source, policy=state._policy())
        if message is None:
            return []
        return [message]

    def _read_text(
        self,
        body: str,
        source_id: str,
        observed_at: datetime | None,
    ) -> tuple[list[TacrepMessage], tuple[Tasking, ...]]:
        state = self._state
        messages, taskings = parse_exercise_text(
            body,
            source_id=source_id,
            observed_at=observed_at,
            card=state._coord_card,
            grid=state._mgrs,
            policy=state._policy(),
        )
        if taskings:
            state._taskings = (*state._taskings, *taskings)
            if state._messages:
                state._messages = link_responses(
                    state._messages,
                    state._taskings,
                    match_meters=state._coord_card.mismatch_meters,
                )
                state._refresh_correlations()
        return list(messages), taskings


def _limit_fixes(fixes: list[GpsFix], seconds: float, per_vehicle: int) -> list[GpsFix]:
    """Apply retention, then keep the newest ``per_vehicle`` fixes.

    ``seconds`` of 0 keeps every timestamp. ``per_vehicle`` of 0 keeps
    every fix that survived retention.
    """

    retained = _retain_fixes(fixes, seconds)
    return _cap_fixes(retained, per_vehicle)


def _retain_fixes(fixes: list[GpsFix], seconds: float) -> list[GpsFix]:
    """Drop fixes older than ``seconds`` before each vehicle's newest fix."""

    if seconds <= 0 or not fixes:
        return fixes
    newest: dict[str, datetime] = {}
    for fix in fixes:
        current = newest.get(fix.vehicle_id)
        if current is None or fix.timestamp > current:
            newest[fix.vehicle_id] = fix.timestamp
    kept: list[GpsFix] = []
    for fix in fixes:
        cutoff = newest[fix.vehicle_id] - timedelta(seconds=seconds)
        if fix.timestamp >= cutoff:
            kept.append(fix)
    return kept


def _cap_fixes(fixes: list[GpsFix], per_vehicle: int) -> list[GpsFix]:
    if per_vehicle <= 0 or not fixes:
        return fixes
    grouped: dict[str, list[GpsFix]] = {}
    for fix in fixes:
        grouped.setdefault(fix.vehicle_id, []).append(fix)
    allowed: set[int] = set()
    for group in grouped.values():
        ordered = sorted(group, key=lambda item: item.timestamp)
        for fix in ordered[-per_vehicle:]:
            allowed.add(id(fix))
    return [fix for fix in fixes if id(fix) in allowed]


def _drop_retracted_tracks(hub: OutputHub, message_id: str) -> None:
    """A reconnect must not receive a fix that a retract already removed."""

    snapshot = hub.latest_snapshot()
    if snapshot is None or not message_id:
        return
    tracks = snapshot.get("tracks")
    if not isinstance(tracks, list):
        return
    kept = [
        item
        for item in tracks
        if not (isinstance(item, dict) and item.get("origin_id") == message_id)
    ]
    if len(kept) == len(tracks):
        return
    patched = dict(snapshot)
    patched["tracks"] = kept
    hub.set_snapshot(patched)

def _float_present(payload: Mapping[str, object]) -> bool:
    for key in ("latitude", "lat", "longitude", "lon", "lng"):
        if payload.get(key) is not None:
            return True
    return False


def _without_chat(message: TacrepMessage, chat_id: str) -> TacrepMessage | None:
    if message.chat_message_id == chat_id:
        return None
    history = tuple(item for item in message.history if item.chat_message_id != chat_id)
    if history == message.history:
        return message
    return replace(message, history=history)


def _track_fix(message: TacrepMessage) -> GpsFix | None:
    """One track point. The LINK-16 number is the vehicle id.

    A halt with no reported speed is stopped. Reports without a track
    number stay messages and do not become GPS fixes.
    """

    vehicle = link16_vehicle_id(message.attributes)
    # J-### reports keep their previous track behavior. Only the companion
    # ``TACREP <n>`` series becomes a GPS fix from a LINK-16 number.
    if not vehicle or not message.serial_base.startswith("TACREP-"):
        return None
    speed = message.speed_mps
    if speed is None and "halt" in message.events:
        speed = 0.0
    return GpsFix(
        vehicle_id=vehicle,
        latitude=message.latitude,
        longitude=message.longitude,
        timestamp=message.observed_at,
        speed_mps=speed,
        heading=message.heading,
        source=message.source_id or "tacrep",
        origin_id=message.serial_full or message.source_message_id,
    )


def _json_object(body: str) -> dict[str, object] | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if isinstance(payload, dict):
        return payload
    return None


def _bounded_page(value: int, cap: int) -> int:
    if value < 1:
        return 1
    if value > cap:
        return cap
    return value


def _page_full(count: int, requested: int) -> bool:
    """True when the server returned a full page.

    ``requested`` may be up to 1000. A response of exactly 100 is also full
    when a larger page was requested, because room and spill reads cap
    ``size`` at 100.
    """

    if requested > 0 and count >= requested:
        return True
    return requested > _SPILL_PAGE_SIZE and count >= _SPILL_PAGE_SIZE


async def _honor_rate(client: ChatSurferApiClient) -> None:
    """Wait out a spent token bucket before the next ChatSurfer call.

    ``rate_remaining`` is the last ``X-RateLimit-UserRemaining``. Zero defers
    until ``X-RateLimit-UserReset``. The limiter also spaces calls and honors
    a 429.
    """

    remaining = client.rate_remaining
    if remaining is None or remaining > 0:
        return
    reset = client.rate_reset_seconds
    seconds = 1.0 if reset is None else max(reset, 0.0)
    client.rate_limiter.defer(seconds)


def _unseen(batch: list[ChatRoomMessage], seen: set[str]) -> list[ChatRoomMessage]:
    fresh: list[ChatRoomMessage] = []
    for message in batch:
        if message.message_id and message.message_id in seen:
            continue
        if message.message_id:
            seen.add(message.message_id)
        fresh.append(message)
    return fresh


def _oldest_message(messages: list[ChatRoomMessage]) -> ChatRoomMessage | None:
    stamped = [message for message in messages if message.timestamp is not None]
    if stamped:
        return min(stamped, key=lambda message: ensure_utc(message.timestamp or _EPOCH))
    if messages:
        return messages[0]
    return None


def _newest_message(messages: list[ChatRoomMessage]) -> ChatRoomMessage | None:
    stamped = [message for message in messages if message.timestamp is not None]
    if stamped:
        return max(stamped, key=lambda message: ensure_utc(message.timestamp or _EPOCH))
    if messages:
        return messages[-1]
    return None


def _at_or_before(message: ChatRoomMessage, start: datetime | None) -> bool:
    if start is None or message.timestamp is None:
        return False
    return ensure_utc(message.timestamp) <= ensure_utc(start)


def _none_older(messages: list[ChatRoomMessage], anchor: ChatRoomMessage) -> bool:
    """True when every message is at or after ``anchor`` (not a backward page)."""

    if anchor.timestamp is None:
        return False
    anchor_at = ensure_utc(anchor.timestamp)
    for message in messages:
        if message.timestamp is None or ensure_utc(message.timestamp) < anchor_at:
            return False
    return True


def _backfill_start(minutes: float) -> datetime | None:
    if minutes <= 0:
        return None
    start, _end = backfill_window(minutes, datetime.now(UTC))
    return start


def _search_after_set(value: object) -> bool:
    return value not in (None, "", [])


def _decode_search(
    client: ChatSurferApiClient,
    room: str,
    body: object,
) -> list[ChatRoomMessage]:
    decoded: list[ChatRoomMessage] = []
    for item in search_message_entries(body):
        if isinstance(item, dict):
            decoded.append(client._decode_room_message(item, room, client.read_spec))
    return decoded


def _window_filter(
    current: dict[str, object] | None,
    start: datetime,
    end: datetime,
) -> dict[str, object]:
    merged: dict[str, object] = dict(current or {})
    merged["startDateTime"] = format_zulu(start)
    merged["endDateTime"] = format_zulu(end)
    return merged


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

