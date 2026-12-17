"""独立工具配置与可选的失败回放服务。"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, cast

from auto_mas_core import (
    ConfigGroup,
    TagItem,
    ToolDecl,
    ToolEntry,
    ToolPlugin,
    Trigger,
    UiVisibility,
    Virtual,
    config_manager,
    encrypted,
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.config_errors import ReportableError
from auto_mas_core.host.utils import (
    ProcessRunner,
    get_logger,
    is_remote_request,
    process_platform,
)
from pydantic import Field, PrivateAttr

from .client import (
    ObsReplayError,
    ObsReplayOptions,
    ObsReplayService,
    ReplayMessage,
    local_video_path,
)

logger = get_logger("OBS回放")


@dataclass(frozen=True)
class ReplayResult:
    path: Path
    archive_mode: Literal["copy", "move"]


def _select_in_explorer(path: Path) -> None:
    # 传递完整的 Shell 项标识，避免命令行对空格、逗号等字符的解析。
    import pythoncom
    from win32com.shell import shell

    pythoncom.CoInitialize()
    try:
        item, _ = shell.SHParseDisplayName(str(path), 0)
        shell.SHOpenFolderAndSelectItems(item, [], 0)
    finally:
        pythoncom.CoUninitialize()


async def _reveal(path: Path) -> None:
    if sys.platform == "win32":
        await asyncio.to_thread(_select_in_explorer, path)
        return
    if sys.platform == "darwin":
        result = await ProcessRunner.run_process("/usr/bin/open", "-R", str(path))
        if result.returncode:
            raise OSError("Finder 无法定位回放")
        return
    # 支持 FileManager1 的 Linux 桌面可直接定位文件，其余环境打开所在目录。
    if sys.platform == "linux" and Path("/usr/bin/gdbus").is_file():
        result = await ProcessRunner.run_process(
            "/usr/bin/gdbus",
            "call",
            "--session",
            "--dest",
            "org.freedesktop.FileManager1",
            "--object-path",
            "/org/freedesktop/FileManager1",
            "--method",
            "org.freedesktop.FileManager1.ShowItems",
            f"['{path.as_uri()}']",
            "",
            timeout=5,
        )
        if result.returncode == 0:
            return
    await process_platform.platform_process.open_protocol(str(path.parent))


class ObsReplayTool(ToolEntry):
    class Settings(ConfigGroup):
        enabled: bool = Field(default=False, description="启用失败回放")
        port: int = Field(
            default=4455, ge=1, le=65535, description="OBS WebSocket 端口"
        )
        password: Annotated[str, encrypted(), ui(span=9)] = Field(
            default="", repr=False, description="OBS WebSocket 密码"
        )
        keep_original: Annotated[bool, ui(span=7)] = Field(
            default=True, description="保留 OBS 原始视频"
        )
        check: Trigger = Field(default=None, description="检查连接")
        test_save: Trigger = Field(default=None, description="测试保存回放")
        diagnostic: Virtual[str] = Field(default=None, description="最近一次检测结果")
        failed: Virtual[bool] = Field(default=None, description="检测失败")
        location: Virtual[str] = Field(default=None, description="最近回放文件")
        open_location: Trigger = Field(default=None, description="打开文件位置")

    replay: Settings = Field(default_factory=Settings, description="OBS 回放缓冲")
    _client: ObsReplayService = PrivateAttr(default_factory=ObsReplayService)
    _checked: ObsReplayOptions | None = PrivateAttr(default=None)
    _error: bool = PrivateAttr(default=False)
    _last_path: Path | None = PrivateAttr(default=None)
    _message: ReplayMessage | None = PrivateAttr(default=None)

    def _options(self) -> ObsReplayOptions:
        return ObsReplayOptions(port=self.replay.port, password=self.replay.password)

    @ui_visibility("replay.password")
    def password_visibility(self) -> UiVisibility:
        return UiVisibility.MASKED if self.replay.password else UiVisibility.SHOW

    @virtual_field("replay.diagnostic")
    def diagnostic(self) -> str:
        return (
            str(self._message)
            if self._message and self._checked == self._options()
            else ""
        )

    @virtual_field("replay.failed")
    def failed(self) -> bool:
        return self._error and self._checked == self._options()

    @ui_visibility("replay.location")
    def location_visibility(self) -> UiVisibility:
        return (
            UiVisibility.HIDE
            if is_worker() or is_remote_request()
            else UiVisibility.SHOW
        )

    @virtual_field("replay.location")
    def location(self) -> str:
        if (
            self.location_visibility() == UiVisibility.HIDE
            or self._checked != self._options()
        ):
            return ""
        return str(self._last_path) if self._last_path else ""

    @ui_visibility("replay.open_location")
    def open_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.location() else UiVisibility.HIDE

    @trigger_field("replay.open_location")
    async def open_location(self) -> None:
        # 仅允许定位当前连接的缓存结果，不接受前端传入的路径。
        location = self.location()
        if not location:
            raise ReportableError(str(ReplayMessage("testFirst")))
        try:
            path = local_video_path(location)
            if path != self._last_path or not path.is_file():
                raise ObsReplayError("moved")
        except (OSError, ValueError, RuntimeError) as exc:
            self._last_path = None
            self._message = ReplayMessage("moved")
            self._error = True
            config_manager.runtime_committed(self)
            raise ReportableError(self.diagnostic()) from exc
        try:
            await _reveal(path)
        except Exception as exc:
            raise ReportableError(str(ReplayMessage("revealFailed"))) from exc

    @virtual_field("ui.tag")
    def compute_tag(self) -> TagItem:
        if not self.replay.enabled:
            return TagItem(text=str(ReplayMessage("status.off")), color="default")
        if not self.diagnostic():
            return TagItem(text=str(ReplayMessage("status.on")), color="blue")
        if self._error:
            return TagItem(text=str(ReplayMessage("status.error")), color="red")
        return TagItem(text=str(ReplayMessage("status.ready")), color="green")

    async def run(self, *, save: bool, retain_location: bool = True) -> Path | None:
        if is_worker():
            return None
        options = self._options()
        path = None
        try:
            if save:
                path = await self._client.capture(options)
                message = ReplayMessage("saved")
            else:
                version, path = await self._client.check(options)
                message = ReplayMessage("connected", version)
            failed = False
        except ObsReplayError as exc:
            message = exc.message
            failed = True
        except Exception as exc:
            message = ReplayMessage("operation", type(exc).__name__)
            failed = True
        if failed:
            logger.warning(str(message))
        self._last_path = path if retain_location else None
        self._checked, self._error, self._message = options, failed, message
        config_manager.runtime_committed(self)
        return path if save else None

    @trigger_field("replay.check")
    async def check_connection(self) -> None:
        await self.run(save=False)
        if self.failed():
            raise ReportableError(self.diagnostic())

    @trigger_field("replay.test_save")
    async def test_save(self) -> None:
        await self.run(save=True)
        if self.failed():
            raise ReportableError(self.diagnostic())


class ObsReplayPlugin(ToolPlugin):
    tool_type_key = "obs_replay"
    decl = ToolDecl(tool_class=ObsReplayTool)
    provides_services = {"obs.save_replay": "save_replay"}

    async def save_replay(self) -> ReplayResult | None:
        if is_worker():
            return None
        entry = cast(ObsReplayTool | None, next(iter(self.instances()), None))
        if entry is None or not entry.replay.enabled:
            return None
        keep = entry.replay.keep_original
        path = await entry.run(save=True, retain_location=keep)
        return ReplayResult(path, "copy" if keep else "move") if path else None


PLUGIN = ObsReplayPlugin
