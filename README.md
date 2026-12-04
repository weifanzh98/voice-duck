# voice-duck

**Turns down your other apps while you dictate in the Claude desktop app on Windows, and turns them back up when you stop**, so video or music doesn't leak into your dictation.

> Unofficial community tool. Not affiliated with or endorsed by Anthropic.

[中文说明见下方](#中文说明)

## Requirements

- Windows 10 or 11
- The Claude desktop app (dictation via its microphone button)
- Python 3.10 or newer, with `python` on your PATH (the python.org installer's "Add python.exe to PATH" option)

## Install

```powershell
git clone https://github.com/weifanzh98/voice-duck.git
cd voice-duck
python -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File install-autostart.ps1
```

`install-autostart.ps1` starts the tool right away and adds a `voice-duck` shortcut to your Startup folder so it runs at every logon. Run it from a normal PowerShell window: inside sandboxed or packaged apps, writes to AppData may be redirected and the shortcut won't take effect.

To run it once without autostart: `pythonw voice_duck.py` (no console window). Only one copy runs at a time; starting a second one does nothing.

## Uninstall

1. Right-click the tray icon and choose **退出** (Quit). This restores any lowered volume before exiting.
2. Run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File uninstall-autostart.ps1
   ```

   It stops any remaining voice-duck process and sends the Startup shortcut to the Recycle Bin.
3. Delete the folder if you like. Apart from the Python packages in `requirements.txt`, nothing else was installed: no registry entries, no service.

## How it works

- **Detection**: the tool reads the name of the dictation button in Claude's window through Windows UI Automation. When idle the button is named `Press and hold to record` (Code tab) or `Dictate` (Chat tab). While recording it becomes `Stop dictation` (press and hold) or `Cancel dictation` / `Finish dictation` (click mode). In Split View every pane has its own button; all of them are tracked, and any one of them recording counts.
- **Instant trigger**: while Claude is the foreground window, a low-level mouse hook ducks the moment you press the dictation button, before the button's name changes. If recording hasn't started within 1.5 s, volume is restored.
- **When Claude isn't in front** (say a game has focus on another monitor), the tool still reads the cached button name once a second, so dictation is caught within about 1 s. For the first 2 s after Claude comes to the front it checks every 50 ms, which covers the click that brought Claude forward.
- **Ducking**: per-app volume (Core Audio `ISimpleAudioVolume`). Every app's audio session, including Claude's own playback (its built-in browser, sounds), is multiplied by `duck_ratio` (default 0.1, i.e. 10%). This is proportional, not a fixed level. While you dictate, sessions are rechecked every 0.5 s: an app that starts playing mid-dictation is lowered too, and an app that resets its own volume is lowered again.
- **Safe restore**: original volumes are written to `state.json` before anything is changed, so if the tool crashes or is killed mid-dictation, the next start restores them.
- **Why not "is the microphone in use?"** Claude keeps its microphone stream open after the first dictation, so that signal can't tell when you're actually dictating.
- **Claude in Chrome**: the dictation button in the Claude extension's side panel in Google Chrome works too (same button names). Only that side panel is searched, not your other tabs; while Chrome has focus with the side panel open, the mouse hook is on as well.
- Only Claude's dictation button triggers it. Game voice chat, Discord, calls, Google Meet and so on don't.

## Tray icon

| Color | Meaning |
|---|---|
| Green | Idle, waiting for dictation |
| Red | Dictating; other apps are lowered |
| Grey | Paused |
| Yellow | Claude's dictation button wasn't found (Claude closed, no chat or session open, or the button was renamed; see FAQ) |

Left-click toggles enable/pause. The right-click menu (labels are in Chinese) has: 启用 (enable), 录音时其他声音降到 (duck level, 5–50%), 打开日志 (open log), 打开设置文件 (open config), 退出 (quit; restores volume first).

## Config

`config.json` is created next to `voice_duck.py` on first run. Restart the tool after editing it (tray → 退出, then `pythonw voice_duck.py`).

| Key | Default | Meaning |
|---|---|---|
| `duck_ratio` | `0.1` | Other apps' volume while dictating = original × this |
| `poll_ms` | `50` | How often the button is checked while dictating |
| `exclude` | `[]` | Process names never lowered, e.g. `["claude.exe"]` to leave Claude's own sounds alone. Dictation only uses the microphone, so lowering Claude's playback doesn't affect it. |
| `chrome_side_panel` | `true` | Also watch the Claude extension's side panel in Chrome |
| `foreground_like_claude` | ASUS ScreenXpert processes | Apps that count as "Claude in front" when they have focus (mouse hook on, faster checks). ScreenXpert's floating widgets on ASUS dual-screen laptops often steal focus right after you click Claude. |
| `idle_names` | `["Press and hold to record", "Dictate"]` | Button names meaning "not recording" |
| `recording_names` | `["Stop dictation", "Cancel dictation", "Finish dictation"]` | Button names meaning "recording" |

For the three lists, your entries are added to the built-in defaults rather than replacing them.

## FAQ / troubleshooting

The log is `voice_duck.log` in the tool's folder (tray → 打开日志). It rotates at 256 KB and keeps one old file. Log messages are in Chinese.

**The icon is green but other apps weren't lowered.**
- Open the log. Each dictation lists every audio session with its process, volume before → after, and peak level (how loud it was at that moment). The one you heard should show a non-zero peak and be lowered.
- Check the process isn't listed in `exclude`.
- Make sure you're using the dictation button inside the Claude desktop app. Voice mode and other apps don't count.
- The instant trigger needs a mouse press on the button. If dictation starts any other way, ducking begins at the next check, up to about half a second later.

**Volume stayed low after dictation.**
- Normally it's restored within about 0.1 s of the button returning to its idle name. If the button disappears mid-dictation (for example you switched tabs), volume is restored after 8 s.
- Quit from the tray (退出); quitting always restores. If the tool was killed, start it again: it restores from `state.json`.
- If a monitor or speaker was unplugged while dictating, apps on it are restored when it comes back (checked every 5 s while the app is still running).
- As a last resort, open Windows' Volume mixer (Settings → System → Sound → Volume mixer) and raise the app manually.
- If you change an app's volume while dictating, it's set back to its pre-dictation level when you stop.

**The icon is yellow / nothing happens after a Claude update.**
Claude may have renamed the button. Find the new name and add it to `config.json`:

1. Open Claude and show the dictation button. To find the recording name, start dictating first.
2. Either use **Inspect.exe** from the Windows SDK (hover the button and read its `Name`), or run this with the tool's Python environment:

   ```python
   import psutil, uiautomation as auto
   pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "claude.exe"}
   for w in auto.GetRootControl().GetChildren():
       if w.ProcessId in pids:
           for c, _ in auto.WalkControl(w, maxDepth=50):
               if c.ControlTypeName == "ButtonControl" and c.Name:
                   print(ascii(c.Name))
   ```

   Look for names like dictate, record or microphone. Also, when the button vanishes mid-dictation, the log records the Claude button names it could see at that moment.
3. Add the idle name to `idle_names` and the recording name to `recording_names`, for example:

   ```json
   { "idle_names": ["New idle name"], "recording_names": ["New recording name"] }
   ```

4. Restart the tool. Feel free to open an issue with the new names.

## Privacy

- It reads only the accessible names and positions of buttons in Claude's window (UI Automation) and changes per-app volume. It doesn't read message text, never records or touches microphone audio, and makes no network connections.
- If the dictation button disappears mid-dictation, it writes the Claude button names it can see (filtered by keywords such as "dictate" or "send") to the local log for diagnosis. Button names can occasionally include a session title.
- The mouse hook is installed only while Claude is the foreground window. It looks only at left-button presses and checks whether they land on the dictation button. Mouse positions are never logged or stored.
- Everything it writes (`config.json`, `state.json`, `voice_duck.log`) stays in its own folder.

## Overhead

Measured on a 16-thread laptop (share of one CPU core):

| State | CPU |
|---|---|
| Another app in front (gaming, video) | about 0–0.1% (reads one cached button name per second; no mouse hook) |
| Claude in front, mouse still | about 0.4% |
| Claude in front, mouse moving | about 0.8% (the low-level mouse hook runs on every mouse event) |
| Dictating | about 1.5–2% (checks every 50 ms, only while recording) |

RAM is about 30 MB. Foreground changes arrive through a WinEvent hook, so detecting them doesn't poll.

## Limitations

- Windows only. Supported: the Claude desktop app and the Claude in Chrome side panel. claude.ai in a browser tab, other browsers and the mobile apps aren't.
- Depends on the button's accessible names in the current Claude app. A rename needs a config change (see FAQ).
- An app that starts playing mid-dictation is lowered within about 0.5 s, so its first moment may still be heard.
- The tray menu and log are in Chinese.

## License

MIT

---

## 中文说明

**在 Windows 上用 Claude 桌面版听写时，自动把其他程序的音量压低，录完再恢复**，视频、音乐的声音就不会被录进去。

> 非官方的社区工具，与 Anthropic 无关，也没有得到 Anthropic 认可。

### 系统要求

- Windows 10 或 11
- Claude 桌面版（用它的话筒按钮听写）
- Python 3.10 或更新版本，并且 `python` 在 PATH 里（python.org 安装程序里勾选 “Add python.exe to PATH”）

### 安装

```powershell
git clone https://github.com/weifanzh98/voice-duck.git
cd voice-duck
python -m pip install -r requirements.txt
powershell -ExecutionPolicy Bypass -File install-autostart.ps1
```

`install-autostart.ps1` 会马上启动工具，并在「启动」文件夹里放一个 `voice-duck` 快捷方式，以后每次登录都会自动运行。请在普通的 PowerShell 窗口里运行它；在沙盒或打包应用里运行时，对 AppData 的写入可能被重定向，快捷方式不会生效。

不想开机自启，只运行一次：`pythonw voice_duck.py`（不弹控制台窗口）。同一时间只会运行一份，再启动一份会直接退出。

### 卸载

1. 右键托盘图标，点「退出」。退出前会先恢复被压低的音量。
2. 运行：

   ```powershell
   powershell -ExecutionPolicy Bypass -File uninstall-autostart.ps1
   ```

   它会结束残留的 voice-duck 进程，并把「启动」里的快捷方式放进回收站。
3. 文件夹可以直接删掉。除了 `requirements.txt` 里的 Python 包，工具没往别处装任何东西：不写注册表，也不装服务。

### 原理

- **检测**：通过 Windows UI Automation 读 Claude 窗口里语音按钮的名字。空闲时，Code 页叫 `Press and hold to record`，Chat 页叫 `Dictate`；录音时变成 `Stop dictation`（按住说话），或者 `Cancel dictation` / `Finish dictation`（点击模式）。开着 Split View 时每个窗格各有一个按钮，全部跟踪，任何一个在录音都算。
- **即时触发**：Claude 在前台时，低级鼠标钩子在你按下语音按钮的瞬间就先压低，不等按钮名字变化。如果 1.5 秒内没有进入录音，就恢复音量。
- **Claude 不在前台时**（比如另一块屏上的游戏占着焦点），每秒仍读一次缓存的按钮名字，最多晚约 1 秒发现。Claude 刚切到前台的 2 秒内每 50 毫秒查一次，补上把 Claude 点到前台的那一下。
- **压低**：按程序分别调音量（Core Audio `ISimpleAudioVolume`），每个程序（包括 Claude 自己放的声音，比如自带浏览器、提示音）的音量 × `duck_ratio`（默认 0.1，也就是 10%）。是按比例压低，不是压到固定值。听写期间每 0.5 秒复查一次：中途才开始播放的程序也会被压低，自己把音量改回去的程序会被重新压低。
- **安全恢复**：改音量前先把原音量写进 `state.json`。如果录音中途工具崩溃或被结束，下次启动时会先恢复。
- **为什么不看「麦克风是否在用」**：Claude 第一次听写后会一直开着麦克风，靠这个判断不出你是不是正在听写。
- **Claude in Chrome**：Chrome 里 Claude 扩展侧边栏的语音按钮也支持（按钮名字一样）。只搜这个侧边栏，不碰你的其他标签页；Chrome 在前台并且开着侧边栏时，也会挂鼠标钩子。
- 只有 Claude 的语音按钮会触发它，游戏语音、Discord、通话、Google Meet 等都不会。

### 托盘图标

| 颜色 | 含义 |
|---|---|
| 绿色 | 待命，等你开始听写 |
| 红色 | 正在听写，其他程序已压低 |
| 灰色 | 已暂停 |
| 黄色 | 找不到 Claude 的语音按钮（Claude 没开、没打开对话或会话，或者按钮改名了，见常见问题） |

左键单击切换启用和暂停。右键菜单：启用、录音时其他声音降到（5–50%）、打开日志、打开设置文件、退出（先恢复音量）。

### 设置

第一次运行时会在 `voice_duck.py` 旁边生成 `config.json`。改完要重启工具才生效（托盘点「退出」，再运行 `pythonw voice_duck.py`）。

| 键 | 默认值 | 含义 |
|---|---|---|
| `duck_ratio` | `0.1` | 听写时其他程序的音量 = 原音量 × 这个比例 |
| `poll_ms` | `50` | 听写时多久检查一次按钮 |
| `exclude` | `[]` | 不压低的进程名。比如想保留 Claude 自己的声音，就写 `["claude.exe"]`。听写只用麦克风，压低 Claude 的播放声音不影响录音。 |
| `chrome_side_panel` | `true` | 也检测 Chrome 里 Claude 扩展侧边栏的语音按钮 |
| `foreground_like_claude` | 华硕 ScreenXpert 的几个进程 | 这些程序在前台时也当作 Claude 在前台（挂鼠标钩子、检查更频繁）。华硕双屏本上 ScreenXpert 的置顶浮窗经常在你点 Claude 之后马上抢走焦点。 |
| `idle_names` | `["Press and hold to record", "Dictate"]` | 表示「没在录」的按钮名字 |
| `recording_names` | `["Stop dictation", "Cancel dictation", "Finish dictation"]` | 表示「正在录」的按钮名字 |

后三个列表里你写的名字会追加到内置默认值上，不会把默认值替换掉。

### 常见问题

日志是工具文件夹里的 `voice_duck.log`（托盘 →「打开日志」）。超过 256 KB 会轮换，只保留一个旧文件。

**图标是绿的，但其他程序没被压低。**
- 打开日志。每次听写都会列出所有音频会话：进程名、压之前 → 之后的音量、峰值（当时有多响）。你听到的那个应该峰值不为 0，并且被压低了。
- 看看这个程序是不是写在 `exclude` 里。
- 确认用的是 Claude 桌面版里的语音按钮；语音模式（voice mode）和别的程序都不算。
- 即时触发要靠鼠标按在按钮上。用其他方式开始听写时，要等下一次检查才压低，最多晚半秒左右。

**录完了音量没恢复。**
- 正常情况下，按钮回到空闲名字后约 0.1 秒内就会恢复。如果录音中途按钮消失了（比如切了页面），8 秒后恢复。
- 从托盘点「退出」，退出时一定会恢复。如果工具是被强制结束的，再启动一次，它会按 `state.json` 恢复。
- 如果听写时拔掉了屏幕或音箱，上面那些程序会在设备插回来后恢复（程序还开着的话，每 5 秒查一次）。
- 实在不行，打开 Windows 的音量合成器（设置 → 系统 → 声音 → 音量合成器）手动调回去。
- 听写期间你手动改过某个程序的音量，录完会被改回听写前的音量。

**图标变黄，或者 Claude 更新后没反应了。**
可能是 Claude 改了按钮名字。查到新名字后加进 `config.json`：

1. 打开 Claude，让语音按钮显示出来；要查录音时的名字，先开始听写。
2. 用 Windows SDK 里的 **Inspect.exe**（鼠标悬停在按钮上，看 `Name`），或者用工具所在的 Python 环境运行上面英文部分的那段 Python 代码。在输出里找含 dictate、record、microphone 之类字样的名字。另外，录音中途找不到按钮时，日志里会记下当时能看到的 Claude 按钮名字。
3. 把空闲时的名字加进 `idle_names`，录音时的名字加进 `recording_names`，例如：

   ```json
   { "idle_names": ["新的空闲名字"], "recording_names": ["新的录音名字"] }
   ```

4. 重启工具。欢迎开 issue 告诉我们新名字。

### 隐私

- 只通过 UI Automation 读 Claude 窗口里按钮的无障碍名字和位置，并调整各程序的音量。不读消息正文，不录音，不碰麦克风的声音，不联网。
- 录音中途找不到语音按钮时，会把当时能看到的 Claude 按钮名字（按 dictate、send 等关键词筛过）写进本地日志，方便排查；按钮名字偶尔会带上会话标题。
- 鼠标钩子只在 Claude 处于前台时挂上，只看左键按下的位置是不是落在语音按钮上，从不记录或保存鼠标位置。
- 它写的文件（`config.json`、`state.json`、`voice_duck.log`）都在自己的文件夹里。

### 开销

在一台 16 线程笔记本上实测（占单核的比例）：

| 状态 | CPU |
|---|---|
| 其他程序在前台（打游戏、看视频） | 约 0–0.1%（每秒读一次缓存的按钮名字，不挂鼠标钩子） |
| Claude 在前台，鼠标不动 | 约 0.4% |
| Claude 在前台，鼠标在动 | 约 0.8%（低级鼠标钩子每个鼠标事件都要过一遍） |
| 正在听写 | 约 1.5–2%（每 50 毫秒查一次，只在录音时） |

内存约 30 MB。前台切换靠 WinEvent 事件通知，不需要轮询。

### 局限

- 只支持 Windows。支持 Claude 桌面版和 Chrome 里的 Claude 侧边栏；浏览器标签页里的 claude.ai、其他浏览器和手机版不支持。
- 依赖当前 Claude 版本里按钮的无障碍名字，按钮改名后要改设置（见常见问题）。
- 听写中途才开始播放的程序，约 0.5 秒内会被压低，最开始的一小段可能还是听得到。

### 许可证

MIT
