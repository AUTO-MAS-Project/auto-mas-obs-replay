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


_LEGACY_FIELDS = ("Enabled", "Port", "Password")


class ObsReplayPlugin(ExtensionPlugin):
    """Own OBS configuration and expose the host history provider contract."""

    config_class = ObsReplayConfig
    provides_services: ClassVar[Mapping[str, str]] = {
        "history.failure_video.enabled": "failure_video_enabled",
        "history.failure_video.capture": "capture_failure_video",
        "history.failure_video.discard": "discard_failure_video",
    }

    async def on_enable(self) -> None:
        # 宿主旧 Replay 设置有非默认值就搬进插件，然后清回默认值，只交接一次。
        legacy = Config.setting.Replay
        defaults = type(legacy)()
        if all(getattr(legacy, f) == getattr(defaults, f) for f in _LEGACY_FIELDS):
            return
        # 落盘口径导出的是密文，搬进插件的加密字段时原样保留、不解密。
        values = legacy.model_dump(context={"audience": "persist"})
        config = cast(ObsReplayConfig, self.config)
        for field in _LEGACY_FIELDS:
            setattr(config.Replay, field, values[field])
        await config.commit()
        for field in _LEGACY_FIELDS:
            setattr(legacy, field, getattr(defaults, field))
        await Config.setting.commit()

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
