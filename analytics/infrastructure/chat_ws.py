"""STOMP 1.2 over the ChatSurfer native websocket.

The handshake sends the ``Api-Key`` header (not a query parameter) and the
NPE client certificate, and offers STOMP subprotocols ``v12.stomp``,
``v11.stomp``, and ``v10.stomp``. Frames are WebSocket text messages.
A binary frame is not a STOMP command. Topics follow ChatSurfer REST API
4.24.0. SockJS is not required.
"""

import asyncio
import json
import logging
import ssl
from collections import deque
from collections.abc import Callable
from urllib.parse import quote, urlparse

import websockets
from websockets.typing import Subprotocol

from analytics.application.ports import ChatConnectionError
from navtracker_common.chatsurfer import ChatRoomMessage, ChatSurferApiClient
from navtracker_common.stomp import StompFrame, connect_frame, decode_frames, subscribe_frame

logger = logging.getLogger(__name__)

HEARTBEAT = "\n"
# ChatSurfer closes a client that does not heart-beat within 15 seconds.
# Send sooner than that so a slow loop still meets the limit.
HEARTBEAT_INTERVAL_SECONDS = 10.0
# The socket can negotiate v12.stomp and still answer CONNECTED after the
# first 15 seconds. Wait long enough for that, and send a heart-beat so a
# silent client is not closed while it waits.
CONNECT_TIMEOUT_SECONDS = 30.0
STOMP_SUBPROTOCOLS = (
    Subprotocol("v12.stomp"),
    Subprotocol("v11.stomp"),
    Subprotocol("v10.stomp"),
)


def describe_socket_failure(exc: BaseException, *, secret: str = "") -> str:
    """Exception type, message, and close code/reason. Secrets are redacted."""

    text = f"{type(exc).__name__}: {exc}"
    received = getattr(exc, "rcvd", None)
    if received is not None:
        code = getattr(received, "code", None)
        reason = getattr(received, "reason", None)
        if code is not None:
            text += f" close_code={code}"
        if isinstance(reason, str) and reason:
            text += f" close_reason={reason}"
    text = " ".join(text.split())
    if secret and secret in text:
        text = text.replace(secret, "[redacted]")
    if len(text) > 500:
        return text[:500]
    return text


class ChatStompSubscription:
    """One connected STOMP session."""

    def __init__(
        self,
        socket: websockets.ClientConnection,
        decode: Callable[[object, str], ChatRoomMessage],
    ) -> None:
        self._socket = socket
        self._decode = decode
        self._buffer = bytearray()
        self._frames: deque[StompFrame] = deque()

    async def receive(self) -> tuple[str, object] | None:
        """Return ``("message", ChatRoomMessage)``, ``("scrub", id)``, or None."""

        while True:
            event = self._next_event()
            if event is not None:
                return event
            if self._frames and self._frames[0].command == "":
                self._frames.popleft()
                return None
            try:
                raw = await _recv(self._socket)
            except ChatConnectionError:
                raise
            except Exception as exc:
                detail = describe_socket_failure(exc)
                raise ChatConnectionError(f"ChatSurfer websocket closed ({detail})") from exc
            if raw is None:
                try:
                    await self._socket.send(HEARTBEAT)
                except Exception as exc:
                    detail = describe_socket_failure(exc)
                    raise ChatConnectionError(
                        f"ChatSurfer heartbeat failed ({detail})"
                    ) from exc
                return None
            _extend(self._buffer, raw)
            self._frames.extend(decode_frames(self._buffer))

    def _next_event(self) -> tuple[str, object] | None:
        while self._frames:
            frame = self._frames[0]
            if frame.command == "":
                return None
            self._frames.popleft()
            event = _event_from(frame, self._decode)
            if event is not None:
                return event
        return None

    async def close(self) -> None:
        await self._socket.close()


class ChatStompStream:
    """Connect and subscribe to each room plus the scrub topic."""

    def __init__(
        self,
        client: ChatSurferApiClient,
        rooms: tuple[str, ...],
        *,
        api_key: str,
        client_cert: str = "",
        client_key: str = "",
    ) -> None:
        self._client = client
        self._rooms = rooms
        self._api_key = api_key
        self._cert = client_cert
        self._key = client_key

    async def connect(self) -> ChatStompSubscription:
        parsed = urlparse(self._client.base_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        host = parsed.netloc
        url = f"{scheme}://{host}/ws/connect"
        ssl_context = _ssl_context(self._cert, self._key) if scheme == "wss" else None
        logger.info("Connecting ChatSurfer websocket url=%s", _public_url(url))
        try:
            socket = await websockets.connect(
                url,
                additional_headers={"Api-Key": self._api_key},
                subprotocols=STOMP_SUBPROTOCOLS,
                ssl=ssl_context,
                open_timeout=CONNECT_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            detail = describe_socket_failure(exc, secret=self._api_key)
            logger.warning(
                "ChatSurfer websocket connect failed url=%s reason=%s",
                _public_url(url),
                detail,
            )
            raise ChatConnectionError(f"ChatSurfer websocket connect failed ({detail})") from exc
        logger.info(
            "ChatSurfer websocket open url=%s subprotocol=%s",
            _public_url(url),
            socket.subprotocol or "",
        )
        try:
            await _send_frame(socket, connect_frame(host, heartbeat_ms=10_000))
            await _expect_connected(socket, secret=self._api_key)
            await _subscribe(socket, self._client.domain_id, self._rooms)
        except ChatConnectionError as exc:
            await _close_quietly(socket)
            logger.warning("ChatSurfer websocket setup failed reason=%s", exc)
            raise
        except Exception as exc:
            await _close_quietly(socket)
            detail = describe_socket_failure(exc, secret=self._api_key)
            logger.warning("ChatSurfer STOMP subscribe failed reason=%s", detail)
            raise ChatConnectionError(f"ChatSurfer STOMP subscribe failed ({detail})") from exc
        spec = self._client.read_spec

        def decode(payload: object, room: str) -> ChatRoomMessage:
            return self._client._decode_room_message(payload, room, spec)

        return ChatStompSubscription(socket, decode)


def topics_for(domain_id: str, rooms: tuple[str, ...]) -> tuple[str, ...]:
    """Destinations the stream subscribes to."""

    found: list[str] = []
    domain = quote(domain_id, safe="")
    for room in rooms:
        encoded = quote(room, safe="")
        found.append(f"/topic/chat-messages-room/{domain}/{encoded}")
        found.append(f"/topic/chat-messages-geotagged-room/{domain}/{encoded}")
    found.append("/topic/chat-messages-scrubbed")
    return tuple(found)


def _event_from(
    frame: StompFrame,
    decode: Callable[[object, str], ChatRoomMessage],
) -> tuple[str, object] | None:
    if frame.command != "MESSAGE" or not frame.body:
        return None
    try:
        payload = json.loads(frame.body)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    if "messageId" in payload and "scrubDate" in payload:
        return ("scrub", str(payload.get("messageId", "")))
    if "id" in payload and ("text" in payload or "message" in payload):
        room = payload.get("roomName", "")
        return ("message", decode(payload, room if isinstance(room, str) else ""))
    return None


async def _subscribe(
    socket: websockets.ClientConnection,
    domain_id: str,
    rooms: tuple[str, ...],
) -> None:
    for index, topic in enumerate(topics_for(domain_id, rooms)):
        await _send_frame(socket, subscribe_frame(topic, f"sub-{index}"))


async def _send_frame(socket: websockets.ClientConnection, frame: bytes) -> None:
    """STOMP over WebSocket uses a text message. Bytes would be a binary frame."""

    await socket.send(frame.decode("utf-8"))


async def _expect_connected(
    socket: websockets.ClientConnection,
    *,
    secret: str,
) -> None:
    buffer = bytearray()
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + CONNECT_TIMEOUT_SECONDS
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            waited = int(CONNECT_TIMEOUT_SECONDS)
            raise ChatConnectionError(
                f"ChatSurfer STOMP CONNECT was not answered (waited {waited}s)"
            )
        try:
            raw = await asyncio.wait_for(
                socket.recv(),
                timeout=min(remaining, HEARTBEAT_INTERVAL_SECONDS),
            )
        except TimeoutError:
            try:
                await socket.send(HEARTBEAT)
            except Exception as exc:
                detail = describe_socket_failure(exc, secret=secret)
                raise ChatConnectionError(
                    f"ChatSurfer STOMP CONNECT was not answered ({detail})"
                ) from exc
            logger.info(
                "ChatSurfer STOMP heart-beat while waiting for CONNECTED elapsed=%ss",
                int(loop.time() - started),
            )
            continue
        except Exception as exc:
            detail = describe_socket_failure(exc, secret=secret)
            raise ChatConnectionError(
                f"ChatSurfer STOMP CONNECT was not answered ({detail})"
            ) from exc
        _extend(buffer, raw)
        for frame in decode_frames(buffer):
            if frame.command == "":
                continue
            if frame.command == "CONNECTED":
                logger.info(
                    "ChatSurfer STOMP connected elapsed=%ss",
                    int(loop.time() - started),
                )
                return
            body = " ".join(frame.body.split())[:200]
            message = (
                "ChatSurfer STOMP CONNECT was rejected "
                f"command={frame.command} body={body}"
            )
            if secret and secret in message:
                message = message.replace(secret, "[redacted]")
            raise ChatConnectionError(message)


async def _recv(socket: websockets.ClientConnection) -> bytes | str | None:
    try:
        return await asyncio.wait_for(socket.recv(), timeout=HEARTBEAT_INTERVAL_SECONDS)
    except TimeoutError:
        return None


async def _close_quietly(socket: websockets.ClientConnection) -> None:
    try:
        await socket.close()
    except Exception:
        logger.debug("ChatSurfer websocket close failed", exc_info=True)


def _extend(buffer: bytearray, raw: bytes | str) -> None:
    if isinstance(raw, str):
        buffer.extend(raw.encode("utf-8"))
    else:
        buffer.extend(raw)


def _public_url(url: str) -> str:
    parsed = urlparse(url)
    return parsed._replace(query="", fragment="", params="").geturl()


def _ssl_context(cert: str, key: str) -> ssl.SSLContext:
    context = ssl.create_default_context()
    if cert and key:
        context.load_cert_chain(cert, key)
    return context
