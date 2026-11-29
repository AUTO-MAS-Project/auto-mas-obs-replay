<!-- auto-mas:i18n
{
  "display_name_i18n": {
    "zh_CN": "失败回放",
    "en": "Failure Replay"
  },
  "description_i18n": {
    "zh_CN": "通过 OBS 回放缓冲为失败任务保存诊断视频。",
    "en": "Save diagnostic videos for failed tasks through the OBS replay buffer."
  },
  "tags_i18n": {
    "zh_CN": ["OBS", "回放"],
    "en": ["OBS", "replay"]
  }
}
-->

# auto-mas-obs-replay

AUTO-MAS 的 OBS 失败回放扩展插件。插件通过 `auto_mas_core.host.obs_replay`
使用宿主的 OBS WebSocket 和临时文件安全实现，向宿主提供失败视频服务。

## 开发

```powershell
uv sync
uv run pytest
uv build
```

插件 ID 是 `obs_replay`，HTTP 路由挂在 `/api/plugin/obs_replay/` 下。
