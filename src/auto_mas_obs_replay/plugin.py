"""OBS failure replay ExtensionPlugin implementation."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, ClassVar, cast

from auto_mas_core import (
    Config,
    ConfigGroup,
    ExtensionPlugin,
    PluginConfig,
    encrypted,
    plugin_route,
)
from auto_mas_core.host import obs_replay
from pydantic import Field


class ObsReplayConfig(PluginConfig):
    """Plugin-owned replacement for the host Replay group."""

    class ReplayFields(ConfigGroup):
        Enabled: bool = Field(
            default=False,
            description="自动代理失败时是否保存 OBS 回放。",
        )
        Password: Annotated[str, encrypted()] = Field(
            default="", description="OBS WebSocket 密码。"
        )
        Port: int = Field(
            default=4455,
            ge=1,
            le=65535,
            description="OBS WebSocket 端口。",
        )

    Replay: ReplayFields = Field(default_factory=ReplayFields)


def _legacy_replay() -> object:
    return getattr(Config.setting, "Replay", None)


def _legacy_values() -> tuple[bool, int, str]:
    legacy = _legacy_replay()
    stored_password = getattr(legacy, "__dict__", {}).get("Password")
    password = (
        stored_password.ciphertext()
        if callable(getattr(stored_password, "ciphertext", None))
        else str(getattr(legacy, "Password", ""))
    )
    return (
        bool(getattr(legacy, "Enabled", False)),
        int(getattr(legacy, "Port", 4455)),
        password,
    )


class ObsReplayPlugin(ExtensionPlugin):
    """Own OBS configuration and expose the host history provider contract."""

    config_class = ObsReplayConfig
    provides_services: ClassVar[Mapping[str, str]] = {
        "history.failure_video.enabled": "failure_video_enabled",
        "history.failure_video.capture": "capture_failure_video",
        "history.failure_video.discard": "discard_failure_video",
    }

    async def on_enable(self) -> None:
        config = cast(ObsReplayConfig, self.config)
        enabled, port, password = _legacy_values()
        target = config.Replay
        if (
            target.Enabled is False
            and target.Port == 4455
            and target.Password == ""
            and (enabled or port != 4455 or password)
        ):
            target.Enabled = enabled
            target.Port = port
            target.Password = password
            await config.commit()

    def failure_video_enabled(self) -> bool:
        config = cast(ObsReplayConfig, self.config)
        return bool(config.Replay.Enabled)

    async def capture_failure_video(self, *, temporary_copy: bool = True) -> Path:
        config = cast(ObsReplayConfig, self.config)
        return await obs_replay.capture(
            port=config.Replay.Port,
            password=config.Replay.Password,
            temporary_copy=temporary_copy,
        )

    async def discard_failure_video(self, path: Path) -> bool:
        return await obs_replay.discard(path)

    async def on_teardown(self) -> None:
        await obs_replay.stop()

    @plugin_route("/check", methods=("POST",))
    async def check(self):
        config = cast(ObsReplayConfig, self.config)
        return await obs_replay.check(
            port=config.Replay.Port,
            password=config.Replay.Password,
        )

    @plugin_route("/save", methods=("POST",))
    async def save(self):
        config = cast(ObsReplayConfig, self.config)
        path = await obs_replay.capture(
            port=config.Replay.Port,
            password=config.Replay.Password,
            temporary_copy=False,
        )
        return {"code": 200, "status": "ok", "capture_path": str(path)}


PLUGIN = ObsReplayPlugin
