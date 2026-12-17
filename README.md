<!-- auto-mas:i18n
{
  "display_name_i18n": {
    "zh_CN": "OBS 失败回放",
    "en": "OBS Failure Replay",
    "zh-TW": "OBS 失敗重播",
    "ja": "OBS 失敗時のリプレイ",
    "de-DE": "OBS-Wiederholung bei Fehlern",
    "sv-SE": "OBS-repris vid fel"
  },
  "description_i18n": {
    "zh_CN": "通过 OBS 回放缓冲为失败任务保存诊断视频。",
    "en": "Save diagnostic videos for failed tasks through the OBS replay buffer.",
    "zh-TW": "透過 OBS 重播緩衝區為失敗的任務儲存診斷影片。",
    "ja": "OBS のリプレイバッファを使って、タスク失敗時の動画を保存します。",
    "de-DE": "Speichert bei fehlgeschlagenen Aufgaben ein Video aus dem OBS-Wiedergabepuffer.",
    "sv-SE": "Sparar en video från OBS replaybuffert när en uppgift misslyckas."
  },
  "tags_i18n": {
    "zh_CN": [
      "OBS",
      "回放"
    ],
    "en": [
      "OBS",
      "replay"
    ],
    "zh-TW": [
      "OBS",
      "重播"
    ],
    "ja": [
      "OBS",
      "リプレイ"
    ],
    "de-DE": [
      "OBS",
      "Wiederholung"
    ],
    "sv-SE": [
      "OBS",
      "repris"
    ]
  }
}
-->

# OBS 失败回放

**升级后请重新配置。** 新工具首次启用时不读取宿主旧设置或旧插件配置。历史视频容量由宿主保留，默认 1024 MiB。

1. 在本机启动 OBS，启用 WebSocket 服务和回放缓冲。
2. 安装并启用插件，在工具箱的「OBS 失败回放」中填写端口（默认 4455）及密码（默认空，加密保存）。修改后移开焦点即可保存。点击「检查连接」可查看诊断结果及 OBS 返回的最近回放，不会触发录制。
3. 「测试保存回放」会在 OBS 输出目录生成视频。可在「最近一次检测结果」中复制路径，或在本机点击「打开文件位置」在 Windows 资源管理器中选中视频。确认后开启「启用失败回放」。首次默认关闭，工具页标签只显示缓存状态。
4. 使用 MAA 时，还需在对应托管的「运行配置」中打开「OBS 失败回放」并保存。每个托管默认关闭。
5. 默认保留原件。关闭「保留 OBS 原始视频」后，历史归档成功会尝试移除原件。测试保存的文件由用户管理。历史视频容量在宿主功能设置中调整。

## 服务

插件 `obs_replay` 通过 `ToolDecl` 注册独立的 `ObsReplayTool`，提供 `obs.save_replay`。专项声明 `wants = ("obs.save_replay",)`，在最终失败、停止进程前请求，在写入历史前等待。成功返回不可变的 `ReplayResult(path: Path, archive_mode: Literal["copy", "move"])`。关闭、分身、认证失败、缓冲未开启及超时返回 `None`。任务取消正常传播。

仅连接本机 OBS WebSocket v5。每个操作独占连接，串行确认保存的文件路径。服务不创建历史记录，不传递密码或临时文件。支持本地绝对路径的 MP4、MKV、MOV、FLV、TS、M4V、AVI 和 WebM 文件。

## 开发

配套 SDK 为 `auto_mas_core==5.10.0b2.dev5`。使用对应宿主测试环境，把宿主根目录、`plugins/auto_mas_core/src` 和本仓库 `src` 加入 `PYTHONPATH`，运行 `python -m pytest tests`。协议测试在回环地址模拟 OBS，无需启动真实录制。使用 `uv build --wheel` 构建。

## 图标来源

插件图标取自 [OBS Studio](https://github.com/obsproject/obs-studio) Windows 客户端的应用图标。OBS Studio 标识归 OBS Project 所有。本插件由 AUTO-MAS 社区维护。
