# voice-duck

Automatically lowers ("ducks") other apps' volume while you dictate with the voice button in the **Claude desktop app on Windows**, and restores it when you stop. No more video audio leaking into your dictation.

> Unofficial community tool. Not affiliated with or endorsed by Anthropic.

[中文说明见下方](#中文说明)

## How it works

- **Detection**: reads the dictation button in the Claude window through Windows UI Automation. When idle the button is named `Press and hold to record` (Code tab) or `Dictate` (Chat tab); while recording it becomes `Stop dictation` (press-and-hold) or `Cancel dictation` / `Finish dictation` (click mode).
- **Instant trigger**: a low-level mouse hook (installed only while Claude is the foreground window) ducks the moment you press on the dictation button, before the UI even changes. If recording doesn't start within 1.5 s, volume is restored.
- **Ducking**: uses per-app volume (Core Audio `ISimpleAudioVolume`). Every audio session except Claude is multiplied by `duck_ratio` (default 0.1, i.e. 10%), proportional rather than fixed.
- **Safe restore**: original volumes are written to `state.json` before being changed, so a crash or kill is recovered on the next start.
- Why not "is the microphone in use"? Claude keeps its microphone stream open after the first dictation, so that signal can't tell when you're actually dictating.
- Only Claude's dictation triggers it. Game voice chat, Discord, calls, etc. do not.

## Install

Requires Windows 10/11 and Python 3.10+.

```powershell
git clone https://github.com/weifanzh98/voice-duck.git
cd voice-duck
python -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File install-autostart.ps1   # start now + run at logon
```

Uninstall: `powershell -ExecutionPolicy Bypass -File uninstall-autostart.ps1`

## Tray icon

Microphone icon: green = idle, red = ducking, grey = paused, yellow = Claude's dictation button not found. Left-click toggles enable/pause. Right-click menu: enable, duck level (5–50%), open log, open config, quit (restores volume first).

## Config (`config.json`, created on first run)

| key | default | meaning |
|---|---|---|
| `duck_ratio` | `0.1` | other apps' volume = original × this while dictating |
| `poll_ms` | `50` | how often to check the button state |
| `exclude` | `["claude.exe"]` | process names never ducked |
| `recording_names` / `idle_names` | see above | button names; update these if a Claude update renames the button |

Restart the tool after editing. Log: `voice_duck.log` (rotates at 256 KB).

## Overhead

Measured on a 16-thread laptop: ~0.3% of one CPU core while Claude is the foreground window, ~30 MB RAM. When another app is in the foreground (gaming, watching video) it doesn't poll at all and the mouse hook is removed. Foreground changes arrive via a WinEvent hook, so nothing is polled.

## Limitations

- Relies on the button's accessible names in the current Claude desktop app; an update that renames the button needs a config change.
- Ducking applies to apps on all output devices that already have an audio session when dictation starts.

## License

MIT

---

## 中文说明

在 Windows 上用 Claude 桌面版的语音按钮听写时，自动把其他程序（视频、音乐、游戏）的音量压低，录完自动恢复，视频声音就不会被录进去。

- **检测**：通过 UI Automation 读 Claude 窗口里语音按钮的名字。按下按钮的瞬间，低级鼠标钩子就会先压低，所以基本没有延迟。
- **压低**：按程序分别调音量，除 Claude 外每个程序的音量 × `duck_ratio`（默认 10%），是按比例压低，不是压到固定值。
- **安全**：改音量前先把原音量存进 `state.json`，就算程序崩溃，下次启动也会先恢复。
- 只有 Claude 的语音按钮会触发它，游戏语音、Discord、通话都不会。
- 托盘图标：绿色表示待命，红色表示正在压低，灰色表示已暂停，黄色表示找不到按钮。左键单击切换启用和暂停；右键菜单可以调压低比例、看日志、退出。

安装方法见上面的 Install。非官方工具，与 Anthropic 无关。
