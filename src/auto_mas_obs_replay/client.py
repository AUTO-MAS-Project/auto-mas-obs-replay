#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2024-2026 AUTO-MAS Team

"""Local OBS WebSocket v5 client. Each operation owns and closes its socket."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from auto_mas_core.host import core
from auto_mas_core.host.utils import get_logger
from auto_mas_core.local_socket import ClientConnection, ConnectionClosed, connect_local

logger = get_logger("OBS回放")

_OBS_RPC_VERSION = 1
_OUTPUTS_SUBSCRIPTION = 1 << 6
_CONNECT_TIMEOUT = 3.0
_REQUEST_TIMEOUT = 5.0
_SAVE_EVENT_TIMEOUT = 30.0
_QUEUE_TIMEOUT = 60.0


@dataclass(frozen=True)
class ReplayMessage:
    """缓存诊断类型和脱敏参数，展示时才按请求语言取词。"""

    key: str
    detail: str = ""

    def __str__(self) -> str:
        return core.I18n.plugin_text("obs_replay", f"panel.{self.key}").replace(
            "{detail}", self.detail
        )


class ObsReplayError(RuntimeError):
    def __init__(self, key: str, detail: str = "") -> None:
        self.message = ReplayMessage(key, detail)
        super().__init__(self.message)


@dataclass(frozen=True)
class ObsReplayOptions:
    """Connection and retention settings for one replay operation."""

    port: int = 4455
    password: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise ValueError("OBS端口必须是整数")
        if not 1 <= self.port <= 65535:
            raise ValueError("OBS端口范围无效")


def local_video_path(candidate: str) -> Path:
    """只接收 OBS 的本地绝对视频路径，文件落盘及打开时分别检查。"""

    source = Path(candidate)
    if (
        not source.is_absolute()
        or candidate.startswith(("//", "\\\\"))
        or source.is_symlink()
        or source.suffix.lower()
        not in {".mp4", ".mkv", ".mov", ".flv", ".ts", ".m4v", ".avi", ".webm"}
    ):
        raise ObsReplayError("invalidVideo")
    return source.resolve(strict=False)


def _normal_path(path: str | Path) -> str:
    """Return a case-insensitive path key without following missing targets."""

    raw = os.path.expanduser(str(path))
    try:
        normalized = os.path.abspath(os.path.normpath(raw))
    except (OSError, ValueError):
        normalized = raw
    return normalized.replace("\\", "/").casefold()


def _auth_response(password: str, salt: str, challenge: str) -> str:
    secret = base64.b64encode(
        hashlib.sha256((password + salt).encode("utf-8")).digest()
    ).decode("ascii")
    return base64.b64encode(
        hashlib.sha256((secret + challenge).encode("utf-8")).digest()
    ).decode("ascii")


class _ObsProtocolError(ObsReplayError):
    pass


class _ObsClient:
    """Small single-flight OBS WebSocket v5 client.

    One client is used by one service operation at a time.  Unmatched events
    are retained so an event delivered before its request response is not lost.
    """

    def __init__(self, port: int, password: str):
        self.port = port
        self.password = password
        self.websocket: ClientConnection | None = None
        self._events: deque[dict[str, Any]] = deque(maxlen=64)
        self._request_number = 0

    async def connect(self) -> None:
        try:
            self.websocket = await asyncio.wait_for(
                connect_local(self.port, timeout=_CONNECT_TIMEOUT),
                timeout=_CONNECT_TIMEOUT,
            )
            hello = await self._recv_json(_CONNECT_TIMEOUT)
            if hello.get("op") != 0:
                raise _ObsProtocolError("handshake")
            data = hello.get("d") or {}
            auth = data.get("authentication") or {}
            identify_data: dict[str, Any] = {
                "rpcVersion": _OBS_RPC_VERSION,
                "eventSubscriptions": _OUTPUTS_SUBSCRIPTION,
            }
            if auth:
                challenge = auth.get("challenge")
                salt = auth.get("salt")
                if not isinstance(challenge, str) or not isinstance(salt, str):
                    raise _ObsProtocolError("invalidAuth")
                identify_data["authentication"] = _auth_response(
                    self.password, salt, challenge
                )
            await self._send_json({"op": 1, "d": identify_data}, _REQUEST_TIMEOUT)
            deadline = asyncio.get_running_loop().time() + _REQUEST_TIMEOUT
            while True:
                message = await self._recv_json(max(0.01, deadline - time.monotonic()))
                if message.get("op") == 2:
                    return
                self._remember_event(message)
                if time.monotonic() >= deadline:
                    raise _ObsProtocolError("identifyTimeout")
        except ObsReplayError:
            raise
        except Exception as exc:
            raise ObsReplayError("connect", type(exc).__name__) from exc

    async def close(self) -> None:
        websocket = self.websocket
        self.websocket = None
        if websocket is not None:
            try:
                await websocket.close()
            except Exception:
                logger.debug("OBS连接关闭失败")

    async def _recv_json(self, timeout: float) -> dict[str, Any]:
        if self.websocket is None:
            raise _ObsProtocolError("notConnected")
        try:
            raw = await asyncio.wait_for(self.websocket.recv(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise _ObsProtocolError("timeout") from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, ConnectionClosed) and exc.rcvd and exc.rcvd.code == 4009:
                raise ObsReplayError("auth") from exc
            raise ObsReplayError("communication", type(exc).__name__) from exc
        try:
            message = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise _ObsProtocolError("invalidResponse") from exc
        if not isinstance(message, dict):
            raise _ObsProtocolError("invalidResponse")
        return message

    async def _send_json(self, message: dict[str, Any], timeout: float) -> None:
        if self.websocket is None:
            raise _ObsProtocolError("notConnected")
        try:
            await asyncio.wait_for(
                self.websocket.send(json.dumps(message, ensure_ascii=False)),
                timeout=timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ObsReplayError("communication", type(exc).__name__) from exc

    def _remember_event(self, message: dict[str, Any]) -> None:
        if message.get("op") == 5 and isinstance(message.get("d"), dict):
            self._events.append(message)

    async def request(
        self,
        request_type: str,
        request_data: dict[str, Any] | None = None,
        *,
        raise_for_status: bool = True,
    ) -> dict[str, Any]:
        self._request_number += 1
        request_id = f"auto-mas-{self._request_number}-{uuid.uuid4().hex}"
        data: dict[str, Any] = {"requestType": request_type, "requestId": request_id}
        if request_data is not None:
            data["requestData"] = request_data
        await self._send_json({"op": 6, "d": data}, _REQUEST_TIMEOUT)
        deadline = time.monotonic() + _REQUEST_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _ObsProtocolError("timeout")
            message = await self._recv_json(remaining)
            if message.get("op") == 5:
                self._remember_event(message)
                continue
            if message.get("op") != 7:
                continue
            response = message.get("d")
            if (
                not isinstance(response, dict)
                or response.get("requestId") != request_id
            ):
                continue
            status = response.get("requestStatus")
            if not isinstance(status, dict):
                status = {}
            if raise_for_status and status.get("result") is not True:
                code = status.get("code")
                detail = (
                    f"{request_type} ({code})" if type(code) is int else request_type
                )
                raise _ObsProtocolError("request", detail)
            result = response.get("responseData")
            return result if isinstance(result, dict) else {}

    def _clear_events(self, event_type: str) -> None:
        self._events = deque(
            (
                event
                for event in self._events
                if event.get("d", {}).get("eventType") != event_type
            ),
            maxlen=64,
        )

    async def wait_event(self, event_type: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            for index, message in enumerate(self._events):
                data = message.get("d") or {}
                if data.get("eventType") == event_type:
                    del self._events[index]
                    event_data = data.get("eventData")
                    return event_data if isinstance(event_data, dict) else {}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ObsReplayError("saveTimeout")
            message = await self._recv_json(remaining)
            self._remember_event(message)

    async def last_replay_path(self) -> str | None:
        result = await self.request("GetLastReplayBufferReplay", raise_for_status=False)
        value = result.get("savedReplayPath")
        return value if isinstance(value, str) and value else None

    async def replay_status(self) -> tuple[bool, str]:
        result = await self.request("GetReplayBufferStatus")
        active = bool(result.get("outputActive", False))
        return active, str(result.get("outputState", ""))

    async def version(self) -> str:
        result = await self.request("GetVersion")
        return str(result.get("obsVersion", ""))

    async def save_replay(self) -> dict[str, Any]:
        self._clear_events("ReplayBufferSaved")
        await self.request("SaveReplayBuffer")
        return await self.wait_event("ReplayBufferSaved", _SAVE_EVENT_TIMEOUT)


class ObsReplayService:
    """串行保存直到确认新路径，避免相邻账号取到同一文件。"""

    def __init__(self) -> None:
        self._obs_lock = asyncio.Lock()

    @asynccontextmanager
    async def _client(self, options: ObsReplayOptions) -> AsyncIterator[_ObsClient]:
        client = _ObsClient(options.port, options.password)
        try:
            await client.connect()
            active, _ = await client.replay_status()
            if not active:
                raise ObsReplayError("bufferOff")
            yield client
        finally:
            await client.close()

    async def check(self, options: ObsReplayOptions) -> tuple[str, Path | None]:
        async with self._client(options) as client:
            version = await client.version()
            # 检查连接不触发保存。OBS 可能尚未生成回放，或原文件已归档。
            try:
                last = await client.last_replay_path()
                path = local_video_path(last) if last else None
                if path and path.is_file():
                    return version, path
            except (ObsReplayError, OSError, ValueError, RuntimeError):
                pass
            return version, None

    async def capture(self, options: ObsReplayOptions) -> Path:
        async with self._queued_lock(self._obs_lock, _QUEUE_TIMEOUT):
            async with self._client(options) as client:
                old_path = await client.last_replay_path()
                old_key = (
                    _normal_path(Path(old_path).resolve(strict=False))
                    if old_path
                    else None
                )
                return await self._resolve_saved_source(
                    client, await client.save_replay(), old_key=old_key
                )

    @staticmethod
    @asynccontextmanager
    async def _queued_lock(lock: asyncio.Lock, timeout: float) -> AsyncIterator[None]:
        try:
            await asyncio.wait_for(lock.acquire(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise ObsReplayError("queueTimeout") from exc
        try:
            yield
        finally:
            lock.release()

    async def _resolve_saved_source(
        self,
        client: _ObsClient,
        event_data: dict[str, Any],
        *,
        old_key: str | None,
    ) -> Path:
        deadline = time.monotonic() + _SAVE_EVENT_TIMEOUT
        while True:
            candidate = self._event_path(event_data)
            if candidate is None:
                candidate = await client.last_replay_path()
            if candidate is None:
                raise ObsReplayError("noPath")
            source = local_video_path(candidate)
            if old_key is not None and _normal_path(source) == old_key:
                # OBS normally creates a timestamped path.  Ignore an event
                # that repeats the path observed before SaveReplayBuffer.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ObsReplayError("unchanged")
                event_data = await client.wait_event("ReplayBufferSaved", remaining)
                continue
            if source.is_file() and not source.is_symlink():
                return source
            if time.monotonic() >= deadline:
                raise ObsReplayError("missing")
            await asyncio.sleep(0.1)

    @staticmethod
    def _event_path(event_data: dict[str, Any]) -> str | None:
        value = event_data.get("savedReplayPath")
        return value if isinstance(value, str) and value else None
