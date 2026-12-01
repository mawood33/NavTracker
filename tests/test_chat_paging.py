"""Search and room reads walk every page. A full page of 100 is not the history."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from tests.test_analytics_reports import _settings
from tests.test_chatsurfer_contract import _client, _Http, _Response

from analytics.application.room_memory import RoomMemory
from analytics.composition import wire_service as AnalyticsService
from analytics.domain.tracks import GpsFix
from navtracker_common.chatsurfer import next_search_step, search_page_token, slide_search_window
from navtracker_common.timeutil import format_zulu

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _when(minutes_ago: int) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def _chat_fix(message_id: str, vehicle: str, when: datetime) -> dict[str, object]:
    body = json.dumps(
        {
            "tracker_id": vehicle,
            "latitude": 10.0,
            "longitude": 20.0,
            "timestamp": format_zulu(when),
            "speed": 0,
        }
    )
    return {
        "id": message_id,
        "text": body,
        "sender": "tracker",
        "roomName": "freedom_flag",
        "timestamp": format_zulu(when),
    }


def _service(http: _Http, **overrides: object) -> AnalyticsService:
    values: dict[str, object] = {
        "chatsurfer_room_name": "freedom_flag",
        "chat_backfill_minutes": 60,
        "chat_page_size": 100,
        "max_fixes_per_vehicle": 5000,
        "fix_retention_seconds": 3_024_000,
        "chat_read_enabled": True,
    }
    values.update(overrides)
    return AnalyticsService(_settings(**values), _client(http))


def _step(body: dict[str, object], **overrides: object) -> object:
    values: dict[str, object] = {
        "limit": 2,
        "cursor": "",
        "search_after": None,
        "page": 0,
        "use_page": False,
        "page_ignored": False,
        "window_start": _when(60),
        "window_end": NOW,
        "seen_count": 2,
        "new_count": 2,
        "stamps": [_when(5), _when(10)],
        "seen_tokens": set(),
        "time_filter": None,
    }
    values.update(overrides)
    return next_search_step(body, **values)  # type: ignore[arg-type]


def test_total_equal_to_the_page_size_does_not_end_the_walk() -> None:
    step = _step(
        {"messages": [{}, {}], "total": 2},
        limit=2,
        seen_count=2,
        new_count=2,
    )
    assert step.done is False
    assert step.use_page is True
    assert step.page == 2


def test_cursor_and_search_after_are_followed() -> None:
    cursor = _step({"messages": [{}, {}], "nextCursorMark": "c1"})
    assert cursor.cursor == "c1"
    assert cursor.done is False
    after = _step({"messages": [{}, {}], "searchAfter": ["1700000000000", "m9"]})
    assert after.search_after == ["1700000000000", "m9"]
    assert search_page_token({"nextCursorMark": "*"}) == ("", "")


def test_full_page_slides_the_time_window_when_paging_is_exhausted() -> None:
    slid = slide_search_window(_when(60), NOW, [_when(5), _when(10)])
    assert slid == (_when(60), _when(10))
    forward = slide_search_window(_when(60), NOW, [_when(60), _when(50)])
    assert forward == (_when(50), NOW)
    assert slide_search_window(_when(60), NOW, [NOW]) is None
    step = _step(
        {"messages": [{}, {}]},
        use_page=True,
        page=2,
        new_count=0,
        page_ignored=False,
    )
    assert step.done is False
    assert step.page_ignored is True
    assert step.end == _when(10)


def test_cursor_backfill_passes_one_hundred_messages(
    caplog: pytest.LogCaptureFixture,
) -> None:
    http = _Http()
    messages = [_chat_fix(f"m{index}", "truck", _when(index)) for index in range(101)]
    http.posts = [
        _Response(
            200,
            {"messages": messages[:100], "nextCursorMark": "c1", "total": 100},
        ),
        _Response(200, {"messages": messages[100:], "nextCursorMark": "*", "total": 101}),
    ]
    http.get_result = _Response(200, {"messages": []})
    service = _service(http)

    with caplog.at_level(logging.INFO):
        asyncio.run(service.poll_chat())

    assert len(service._fixes) == 101
    assert service.health()["fixes"] == 101
    bodies = [call[2] for call in http.calls if call[0] == "POST"]
    assert len(bodies) == 2
    assert isinstance(bodies[0], dict)
    assert isinstance(bodies[1], dict)
    assert bodies[0]["limit"] == 100
    assert "cursor" not in bodies[0]
    assert bodies[1]["cursor"] == "c1"
    assert http.post_params[0] is None
    assert "pages=2" in caplog.text
    assert "messages=101" in caplog.text


def test_page_query_walks_until_a_short_page() -> None:
    http = _Http()
    http.posts = [
        _Response(
            200,
            {
                "messages": [
                    _chat_fix("a", "t1", _when(1)),
                    _chat_fix("b", "t2", _when(2)),
                ],
                "total": 5,
            },
        ),
        _Response(
            200,
            {
                "messages": [
                    _chat_fix("c", "t3", _when(3)),
                    _chat_fix("d", "t4", _when(4)),
                ],
                "total": 5,
            },
        ),
        _Response(200, {"messages": [_chat_fix("e", "t5", _when(5))], "total": 5}),
    ]
    http.get_result = _Response(200, {"messages": []})
    service = _service(http, chat_page_size=2)

    asyncio.run(service.poll_chat())

    assert sorted(fix.origin_id for fix in service._fixes) == ["a", "b", "c", "d", "e"]
    assert service.health()["fixes"] == 5
    assert http.post_params[0] is None
    assert http.post_params[1] == {"page": "2", "size": "2"}
    assert http.post_params[2] == {"page": "3", "size": "2"}


def test_rejected_page_query_walks_the_time_window(
    caplog: pytest.LogCaptureFixture,
) -> None:
    moment = datetime.now(UTC).replace(microsecond=0)

    def ago(minutes: int) -> datetime:
        return moment - timedelta(minutes=minutes)

    http = _Http()
    http.posts = [
        _Response(
            200,
            {"messages": [_chat_fix("a", "t1", ago(5)), _chat_fix("b", "t2", ago(10))]},
        ),
        _Response(400, {"code": 400, "message": "page", "fieldErrors": []}),
        _Response(
            200,
            {"messages": [_chat_fix("b", "t2", ago(10)), _chat_fix("c", "t3", ago(20))]},
        ),
        _Response(200, {"messages": [_chat_fix("d", "t4", ago(30))]}),
    ]
    http.get_result = _Response(200, {"messages": []})
    service = _service(http, chat_page_size=2)

    with caplog.at_level(logging.INFO):
        asyncio.run(service.poll_chat())

    assert sorted(fix.origin_id for fix in service._fixes) == ["a", "b", "c", "d"]
    assert service.health()["fixes"] == 4
    ends = []
    for call in http.calls:
        if call[0] != "POST":
            continue
        body = call[2]
        assert isinstance(body, dict)
        window = body["timeFilter"]
        assert isinstance(window, dict)
        ends.append(window["endDateTime"])
    assert ends[0] > ends[2] > ends[3]
    assert "pages=3" in caplog.text
    assert "messages=5" in caplog.text


def test_room_list_pages_with_page_and_size() -> None:
    http = _Http()
    http.gets = [
        _Response(
            200,
            {
                "messages": [
                    _chat_fix("a", "t1", _when(1)),
                    _chat_fix("b", "t2", _when(2)),
                ]
            },
        ),
        _Response(200, {"messages": [_chat_fix("c", "t3", _when(3))]}),
        _Response(200, {"messages": []}),
    ]
    service = _service(http, chat_backfill_minutes=0, chat_page_size=2)

    asyncio.run(service.poll_chat())

    assert sorted(fix.origin_id for fix in service._fixes) == ["a", "b", "c"]
    assert service.health()["fixes"] == 3
    params = [call[2] for call in http.calls if call[0] == "GET"]
    assert params[0] == {"page": "1", "size": "2"}
    assert params[1] == {"page": "2", "size": "2"}
    assert params[2] == {"numAfter": "0", "numBefore": "2"}


def test_room_page_query_falls_back_when_rejected() -> None:
    http = _Http()
    http.gets = [
        _Response(400, {"code": 400, "message": "page", "fieldErrors": []}),
        _Response(200, {"messages": [_chat_fix("a", "t", _when(1))]}),
        _Response(200, {"messages": []}),
    ]
    service = _service(http, chat_backfill_minutes=0, chat_page_size=2)

    asyncio.run(service.poll_chat())

    assert [fix.origin_id for fix in service._fixes] == ["a"]
    assert http.calls[0][2] == {"page": "1", "size": "2"}
    assert http.calls[1][2] is None


def test_short_room_page_reads_older_messages() -> None:
    http = _Http()
    http.gets = [
        _Response(
            200,
            {
                "messages": [
                    _chat_fix("new", "t1", _when(1)),
                    _chat_fix("mid", "t2", _when(2)),
                ]
            },
        ),
        _Response(200, {"messages": [_chat_fix("old", "t3", _when(30))]}),
    ]
    service = _service(http, chat_backfill_minutes=0, chat_page_size=100)

    asyncio.run(service.poll_chat())

    assert sorted(fix.origin_id for fix in service._fixes) == ["mid", "new", "old"]
    assert http.calls[0][2] == {"page": "1", "size": "100"}
    assert http.calls[1][2] == {"numAfter": "0", "numBefore": "100"}
    assert str(http.calls[1][1]).endswith("/api/chat/messages/mid")


def test_search_puts_the_configured_room_under_domains() -> None:
    http = _Http()
    http.post_result = _Response(200, {"messages": [], "nextCursorMark": "*", "total": 0})
    service = _service(http, chat_backfill_minutes=60)

    asyncio.run(service._ingest.backfill_configured())

    body = http.calls[0][2]
    assert isinstance(body, dict)
    assert body["roomFilter"] == {"domains": {"chatsurferxmppunclass": ["freedom_flag"]}}
    window = body["timeFilter"]
    assert isinstance(window, dict)
    assert str(window["startDateTime"]).endswith("Z")
    assert str(window["endDateTime"]).endswith("Z")


def test_repeated_room_page_walks_older_ids() -> None:
    http = _Http()
    first = [
        _chat_fix("new", "t1", _when(1)),
        _chat_fix("mid", "t2", _when(2)),
    ]
    http.gets = [
        _Response(200, {"messages": first}),
        _Response(200, {"messages": first}),
        _Response(200, {"messages": [_chat_fix("old", "t3", _when(40))]}),
    ]
    service = _service(http, chat_backfill_minutes=0, chat_page_size=2)

    asyncio.run(service.poll_chat())

    assert sorted(fix.origin_id for fix in service._fixes) == ["mid", "new", "old"]
    older = [call[2] for call in http.calls if call[0] == "GET"][-1]
    assert older == {"numAfter": "0", "numBefore": "2"}


def test_poll_pages_forward_with_num_after() -> None:
    http = _Http()
    http.gets = [
        _Response(
            200,
            {
                "messages": [
                    _chat_fix("a", "t1", _when(3)),
                    _chat_fix("b", "t2", _when(2)),
                ]
            },
        ),
        _Response(200, {"messages": [_chat_fix("c", "t3", _when(1))]}),
    ]
    service = _service(http, chat_backfill_minutes=0, chat_page_size=2)
    service._room_memory["freedom_flag"] = RoomMemory(last_id="m0", backfilled=True)

    asyncio.run(service.poll_chat())

    assert sorted(fix.origin_id for fix in service._fixes) == ["a", "b", "c"]
    params = [call[2] for call in http.calls if call[0] == "GET"]
    assert params[0] == {"numAfter": "2", "numBefore": "0"}
    assert params[1]["numBefore"] == "0"
    assert params[1]["numAfter"] == "2"
    assert str(http.calls[1][1]).endswith("/api/chat/messages/b")


def test_scrub_retracts_only_ids_in_the_store(caplog: pytest.LogCaptureFixture) -> None:
    http = _Http()
    http.get_result = _Response(
        200,
        {
            "scrubbedMessages": [
                {"messageId": "other"},
                {"messageId": "keep"},
            ]
        },
    )
    service = _service(http, chat_backfill_minutes=0)
    moment = _when(1)
    service.add_fixes(
        [
            GpsFix("truck", 10.0, 20.0, moment, origin_id="keep"),
            GpsFix("other-truck", 11.0, 21.0, _when(2), origin_id="stay"),
        ]
    )

    with caplog.at_level(logging.DEBUG):
        asyncio.run(service._ingest.poll_scrubbed())

    assert [fix.origin_id for fix in service._fixes] == ["stay"]
    assert service.health()["fixes"] == 1
    info = [record.message for record in caplog.records if record.levelname == "INFO"]
    debug = [record.message for record in caplog.records if record.levelname == "DEBUG"]
    assert any(
        "page=1" in message and "ids=2" in message and "retracted=1" in message
        for message in info
    )
    assert all("scrubbed keep" not in message for message in info)
    assert "scrubbed keep" in debug
    assert "scrubbed other" in debug
