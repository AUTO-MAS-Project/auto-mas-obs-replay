"""本地协议模拟，不需要 OBS、游戏或真实凭据。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from auto_mas_core.host.core import Config, I18n
from websockets.asyncio.server import serve

from auto_mas_obs_replay import client as obs_replay
from auto_mas_obs_replay import plugin


@pytest_asyncio.fixture(autouse=True)
async def plugin_catalog(monkeypatch):
    manager = type(I18n)(Config.resource_path / "i18n")
    manager.set_package_roots({"obs_replay": Path(plugin.__file__).parent})
    await manager.get_locales()
    monkeypatch.setattr(obs_replay.core, "I18n", manager)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_type", "code"),
    [
        ("GetReplayBufferStatus", 604),
        ("SaveReplayBuffer", 501),
        ("SaveReplayBuffer", None),
    ],
)
async def test_obs_request_failure_reports_operation_and_numeric_status(
    monkeypatch, request_type, code
):
    client = obs_replay._ObsClient(port=4455, password="")
    send = AsyncMock()
    monkeypatch.setattr(client, "_send_json", send)

    async def receive(_timeout):
        payload, _ = send.await_args.args
        return {
            "op": 7,
            "d": {
                "requestId": payload["d"]["requestId"],
                "requestStatus": {
                    "result": False,
                    "code": code,
                    "comment": "private OBS details",
                },
            },
        }

    monkeypatch.setattr(client, "_recv_json", receive)
    with pytest.raises(obs_replay.ObsReplayError) as error:
        await client.request(request_type)
    assert request_type in str(error.value)
    assert "private OBS details" not in str(error.value)
    if code is not None:
        assert str(code) in str(error.value)


@pytest.mark.asyncio
async def test_real_socket_and_service(monkeypatch, tmp_path):
    paths = []
    requests = []
    active = True

    async def handle(ws):
        await ws.send(
            json.dumps(
                {
                    "op": 0,
                    "d": {"authentication": {"salt": "salt", "challenge": "test"}},
                }
            )
        )
        answer = json.loads(await ws.recv())
        if answer["d"]["authentication"] != obs_replay._auth_response(
            "example-fake-password", "salt", "test"
        ):
            await ws.close(code=4009)
            return
        await ws.send(json.dumps({"op": 2, "d": {}}))
        async for payload in ws:
            request = json.loads(payload)["d"]
            method = request["requestType"]
            requests.append(method)
            result = {}
            if method == "GetReplayBufferStatus":
                result = {"outputActive": active}
            if method == "GetVersion":
                result = {"obsVersion": "31"}
            if method == "GetLastReplayBufferReplay" and paths:
                result = {"savedReplayPath": str(paths[-1])}
            if method == "SaveReplayBuffer":
                path = tmp_path / f"{len(paths)}.mp4"
                path.write_bytes(b"video")
                paths.append(path)
                await ws.send(
                    json.dumps(
                        {
                            "op": 5,
                            "d": {
                                "eventType": "ReplayBufferSaved",
                                "eventData": {"savedReplayPath": str(path)},
                            },
                        }
                    )
                )
            await ws.send(
                json.dumps(
                    {
                        "op": 7,
                        "d": {
                            "requestId": request["requestId"],
                            "requestStatus": {"result": True},
                            "responseData": result,
                        },
                    }
                )
            )

    async with serve(handle, "127.0.0.1", 0) as server:
        item = plugin.ObsReplayTool.build()
        await item.activate()
        provider = plugin.ObsReplayPlugin()
        monkeypatch.setattr(provider, "instances", lambda: [item])
        assert (
            not item.replay.enabled
            and item.replay.port == 4455
            and item.replay.password == ""
            and item.replay.keep_original
        )
        assert await provider.save_replay() is None
        item.replay.port = server.sockets[0].getsockname()[1]
        item.replay.enabled = True
        await item.commit()
        assert item.ui.tag.text == "已开启" and not requests
        assert await provider.save_replay() is None
        assert "认证失败" in item.replay.diagnostic
        assert item.replay.failed and not item.replay.location
        item.replay.password = "example-fake-password"
        await item.commit()
        assert item.ui.tag.text == "已开启"
        await item.check_connection()
        assert item.ui.tag.text == "可用" and not paths
        assert not item.replay.location and not item.replay.failed
        await item.test_save()
        assert item.replay.location == str(paths[0])
        await item.check_connection()
        assert item.replay.location == str(paths[0])
        assert len(paths) == 1 and paths[0].exists()
        results = await asyncio.gather(provider.save_replay(), provider.save_replay())
        assert [r.path for r in results] == paths[1:] and all(
            r.archive_mode == "copy" for r in results
        )
        item.replay.keep_original = False
        await item.commit()
        assert (await provider.save_replay()).archive_mode == "move"
        assert not item.replay.location
        active = False
        assert await provider.save_replay() is None
        with pytest.raises(plugin.ReportableError, match="缓冲"):
            await item.check_connection()
        assert "缓冲" in item.replay.diagnostic and item.ui.tag.text == "异常"
        assert "example-fake-password" not in json.dumps(
            item.model_dump(mode="json", context={"audience": "api"})
        )
        assert "example-fake-password" not in json.dumps(
            item.model_dump(mode="json", context={"audience": "persist"})
        )


@pytest.mark.asyncio
async def test_worker_skips_and_cancellation_propagates(monkeypatch):
    provider = plugin.ObsReplayPlugin()
    monkeypatch.setattr(plugin, "is_worker", lambda: True)
    assert await provider.save_replay() is None
    monkeypatch.setattr(plugin, "is_worker", lambda: False)
    item = plugin.ObsReplayTool.build(payload={"replay": {"enabled": True}})
    await item.activate()
    monkeypatch.setattr(provider, "instances", lambda: [item])
    monkeypatch.setattr(
        item._client,
        "capture",
        AsyncMock(side_effect=[TimeoutError(), asyncio.CancelledError()]),
    )
    assert await provider.save_replay() is None
    with pytest.raises(asyncio.CancelledError):
        await provider.save_replay()


@pytest.mark.asyncio
async def test_stale_event_is_ignored(tmp_path):
    stale = tmp_path / "old.mp4"
    new = tmp_path / "new.mp4"
    stale.touch()
    new.touch()
    client = obs_replay._ObsClient(4455, "")
    client.wait_event = AsyncMock(return_value={"savedReplayPath": str(new)})
    service = obs_replay.ObsReplayService()
    assert (
        await service._resolve_saved_source(
            client,
            {"savedReplayPath": str(stale)},
            old_key=obs_replay._normal_path(stale),
        )
        == new
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["relative.mp4", "secrets.yaml"])
async def test_non_video_or_relative_path_is_not_transferred(tmp_path, path):
    candidate = tmp_path / path if path.endswith(".yaml") else Path(path)
    with pytest.raises(obs_replay.ObsReplayError):
        await obs_replay.ObsReplayService()._resolve_saved_source(
            None, {"savedReplayPath": str(candidate)}, old_key=None
        )


@pytest.mark.asyncio
async def test_reveal_only_latest_local_replay(monkeypatch, tmp_path):
    path = tmp_path / "测试 回放,1.mkv"
    path.touch()
    entry = plugin.ObsReplayTool.build()
    await entry.activate()
    reveal = AsyncMock()
    monkeypatch.setattr(plugin, "_reveal", reveal)
    monkeypatch.setattr(entry._client, "capture", AsyncMock(return_value=path))
    await entry.test_save()
    assert entry.open_visibility() == plugin.UiVisibility.SHOW
    await entry.open_location()
    reveal.assert_awaited_once_with(path)
    with monkeypatch.context() as remote:
        remote.setattr(plugin, "is_remote_request", lambda: True)
        assert not entry.location()
        assert not entry.model_dump(mode="json", context={"audience": "api"})[
            "replay"
        ].get("location")
        assert entry.open_visibility() == plugin.UiVisibility.HIDE
        with pytest.raises(plugin.ReportableError):
            await entry.open_location()
    entry.replay.port += 1
    await entry.commit()
    assert not entry.replay.location and not entry.replay.diagnostic
    with pytest.raises(plugin.ReportableError):
        await entry.open_location()
    await entry.test_save()
    path.unlink()
    with pytest.raises(plugin.ReportableError, match="已移动"):
        await entry.open_location()
    assert not entry.replay.location and entry.replay.failed
    reveal.assert_awaited_once()
