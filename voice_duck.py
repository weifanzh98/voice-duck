"""voice_duck: Claude 桌面版语音听写时，自动压低其他程序的音量，结束后恢复。

检测方式：用 UI Automation 读 Claude 窗口里语音按钮的名字。
  空闲时叫 "Press and hold to record"，录音时变成 "Stop dictation"。
压低方式：对每个播放设备上除 Claude 以外的程序会话，把音量乘以 DUCK_RATIO；
  录音期间新出现的会话也压低。每个会话压之前/之后的音量都写进日志。
原音量存进 state.json，程序崩溃或被杀后下次启动会先恢复。
"""
import json, os, sys, time, logging, ctypes, threading
import comtypes, psutil
import uiautomation as auto
from comtypes import CLSCTX_ALL
from pycaw.pycaw import IAudioSessionManager2, IAudioSessionControl2, ISimpleAudioVolume, IAudioMeterInformation
from pycaw.constants import CLSID_MMDeviceEnumerator
from pycaw.api.mmdeviceapi import IMMDeviceEnumerator

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(HERE, "config.json")
STATE_PATH = os.path.join(HERE, "state.json")
LOG_PATH = os.path.join(HERE, "voice_duck.log")

DEFAULT_CFG = {
    "duck_ratio": 0.1,          # 录音时其他程序音量 = 原音量 x 这个比例
    "poll_ms": 50,              # 检查按钮的间隔（读缓存，几乎零开销）
    "exclude": [],              # 不压低的程序（进程名，如 "claude.exe"）
    "recording_names": ["Stop dictation", "Cancel dictation", "Finish dictation"],
    "idle_names": ["Press and hold to record", "Dictate"],  # Code 页 / Chat 页的空闲按钮
    # 这些程序在前台时也当作 Claude 在前台（挂鼠标钩子、快速轮询）。华硕双屏本的 ScreenXpert
    # 有置顶小浮窗，点 Claude 时常常把前台抢走，导致按下语音键时钩子没挂着。
    "foreground_like_claude": ["asusscreenxpertreunion.exe", "asusscreenxpertvirtualinput.exe", "asusscreenxpertui.exe"],
    "chrome_side_panel": True,  # 也检测 Chrome 里 Claude 扩展（Claude for Chrome）侧边栏的语音按钮
    "config_version": 2,
}

from logging.handlers import RotatingFileHandler
# 日志上限：单个 256 KB，保留 1 个旧文件（voice_duck.log.1），总共不超过约 512 KB
_h = RotatingFileHandler(LOG_PATH, maxBytes=256 * 1024, backupCount=1, encoding="utf-8")
_h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[_h])
log = logging.info


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    if os.path.exists(CFG_PATH):
        try:
            user = json.load(open(CFG_PATH, encoding="utf-8-sig"))
            if user.get("config_version", 1) < 2:
                # 版本 1 默认排除 claude.exe，而且名单取并集，用户删不掉它。
                # 版本 2 起 Claude 自己的声音（自带浏览器的视频、提示音）也压低：迁移时去掉它，想排除可以再加回去。
                user["exclude"] = [x for x in user.get("exclude", []) if x.lower() != "claude.exe"]
                user["config_version"] = 2
                json.dump(user, open(CFG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                log("config.json 迁移到版本 2：claude.exe 不再默认排除")
            for k in ("recording_names", "idle_names", "exclude"):   # 名单取并集，新版本加的名字不会被旧配置盖掉
                if k in user:
                    user[k] = list(dict.fromkeys(DEFAULT_CFG[k] + user[k]))
            cfg.update(user)
        except Exception as e:
            log(f"config.json 读取失败，用默认值: {e}")
    else:
        json.dump(DEFAULT_CFG, open(CFG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return cfg


# ---------- 音量 ----------
def render_sessions():
    """遍历所有播放设备上的会话，产出 (key, pid, 进程名, ISimpleAudioVolume, 会话)。
    读不到进程名（进程已退出或无权访问）时进程名为 None，照样压低；系统声音会话跳过。"""
    enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
    coll = enum.EnumAudioEndpoints(0, 1)  # eRender, ACTIVE
    for i in range(coll.GetCount()):
        dev = coll.Item(i)
        devid = dev.GetId()
        mgr = dev.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
        se = mgr.GetSessionEnumerator()
        for j in range(se.GetCount()):
            s = se.GetSession(j)
            c = s.QueryInterface(IAudioSessionControl2)
            pid = c.GetProcessId()
            if not pid or c.IsSystemSoundsSession() == 0:   # 系统声音会话（S_OK=是），和以前一样不动
                continue
            try:
                name = psutil.Process(pid).name()
            except Exception:
                name = None
            key = f"{devid}|{c.GetSessionInstanceIdentifier()}"
            yield key, pid, name, s.QueryInterface(ISimpleAudioVolume), s


def tag(key, pid, name):
    """日志里标识一个会话：进程名、pid、设备 id 末尾、会话标识末尾。"""
    dev, _, inst = key.partition("|")
    return f"{name or '?'} pid={pid} dev=…{dev.rstrip('}')[-6:]} id=…{inst.rsplit('|', 1)[-1]}"


def peak(s):
    """会话当前的音量峰值（0~1），用来判断压的是不是正在出声的那个。"""
    try:
        return s.QueryInterface(IAudioMeterInformation).GetPeakValue()
    except Exception:
        return -1


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    json.dump(state, open(tmp, "w", encoding="utf-8"))
    os.replace(tmp, STATE_PATH)


class Ducker:
    """压低 / 恢复。self.saved = {会话 key: 原音量}，同时写进 state.json。
    录音期间每 0.5 s 调一次 check()：新出现的会话也压低；被别的程序改回去的会话重新压低。
    self.pending = 恢复时找不到的会话（比如所在的屏幕/音箱被拔掉了），留在 state.json 里，
    待命时每 5 s 重试一次，下次压低时也一并接管。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.saved = None
        self.pending = {}
        self.seen = set()
        self.next_check = 0
        self.next_retry = 0

    def duck(self):
        self.saved, self.seen = dict(self.pending), set()   # 上次没恢复的会话：照原音量算目标
        if self.pending:
            log(f"  上次没恢复的会话 {len(self.pending)} 个，这次一并接管")
        self.pending = {}
        self.next_check = time.time() + 0.5
        self._scan(initial=True)
        log(f"压低 {len(self.saved)} 个会话")

    def check(self):
        if self.saved is None or time.time() < self.next_check:
            return
        self.next_check = time.time() + 0.5
        self._scan(initial=False)

    def _scan(self, initial):
        excl = {x.lower() for x in self.cfg["exclude"]}
        ratio = self.cfg["duck_ratio"]
        pre = "  " if initial else "  录音中新出现："
        for key, pid, name, vol, s in render_sessions():
            try:
                if key in self.saved:
                    target = self.saved[key] * ratio
                    cur = vol.GetMasterVolume()
                    if abs(cur - target) > 0.005:
                        log(f"  音量被改成了 {cur:.2f}，重新压到 {target:.2f}：{tag(key, pid, name)}")
                        vol.SetMasterVolume(target, None)
                    continue
                if key in self.seen:
                    continue
                self.seen.add(key)
                v = vol.GetMasterVolume()
                if name and name.lower() in excl:
                    log(f"{pre}跳过（在排除名单里）{tag(key, pid, name)} 音量 {v:.2f} 峰值 {peak(s):.2f}")
                    continue
                self.saved[key] = v
                save_state(self.saved)          # 先存后改，崩溃也能恢复
                vol.SetMasterVolume(v * ratio, None)
                log(f"{pre}压低 {tag(key, pid, name)} 音量 {v:.2f}→{vol.GetMasterVolume():.2f} 峰值 {peak(s):.2f}")
            except Exception as e:              # 一个会话出错不影响其他会话
                log(f"  会话出错 {tag(key, pid, name)}: {e!r}")

    def restore(self):
        if self.saved is not None:
            self.pending = restore(self.saved)
        self.saved = None

    def retry_pending(self):
        """待命时调用：有没恢复的会话就每 5 s 重试一次（没有时什么都不做）。"""
        if self.pending and self.saved is None and time.time() >= self.next_retry:
            self.next_retry = time.time() + 5
            self.pending = restore(self.pending, quiet=True)


def key_pid(key):
    """会话标识末尾是 "%b<pid>"；取不到时返回 None。"""
    tail = key.rsplit("%b", 1)[-1]
    return int(tail) if tail.isdigit() else None


def restore(saved, quiet=False):
    """把 saved 里的会话恢复到原音量，返回还没恢复的那些（同时留在 state.json 里）。
    会话暂时找不到（设备被拔掉）就留着等下次；进程已经退出的，会话不可能再回来，放弃。
    quiet=True 用于定时重试：什么都没变时不写日志。"""
    if not saved:
        return {}
    left, n, dropped = dict(saved), 0, 0
    for key, pid, name, vol, s in render_sessions():
        if key in left:
            try:
                cur = vol.GetMasterVolume()
                vol.SetMasterVolume(left[key], None)
                log(f"  恢复 {tag(key, pid, name)} 音量 {cur:.2f}→{vol.GetMasterVolume():.2f}")
                del left[key]
                n += 1
            except Exception as e:
                log(f"  恢复出错，留到下次：{tag(key, pid, name)}: {e!r}")
    for key in list(left):
        p = key_pid(key)
        if p is None or not psutil.pid_exists(p):
            log(f"  进程已退出，不再恢复：{tag(key, p, None)}")
            del left[key]
            dropped += 1
        elif not quiet:
            log(f"  会话暂时不在（所在设备可能被拔掉了），留到下次恢复：{tag(key, p, None)}")
    if left:
        save_state(left)
    elif os.path.exists(STATE_PATH):
        os.remove(STATE_PATH)
    if not quiet or n or dropped:
        log(f"恢复 {n} 个会话" + (f"，{len(left)} 个留待下次" if left else ""))
    return left


# ---------- 检测 ----------
from uiautomation.uiautomation import _AutomationClient

import ctypes.wintypes as wt

UIA_NamePropertyId, UIA_ControlTypePropertyId, UIA_ButtonControlTypeId = 30005, 30003, 50000
TreeScope_Descendants = 4
ENUMWINDOWSPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
UIA_ClassNamePropertyId, UIA_DocumentControlTypeId, TreeScope_Children = 30012, 50030, 2
# Chrome 窗口里侧边栏的位置（浏览器界面层，按类名一层层往下找，不碰网页内容）
CHROME_SIDEPANEL_PATH = ["BrowserRootView", "NonClientView", "BrowserFrameViewWin", "BrowserView", "SidePanel", "ContentParentView"]


def count_render_hwnds(hwnd):
    """Chrome 窗口里可见的网页内容子窗口数（纯 Win32，约 0.1 ms）；开关侧边栏时会变。"""
    n = [0]
    buf = ctypes.create_unicode_buffer(64)
    def cb(h, _):
        if _user32.IsWindowVisible(h):
            _user32.GetClassNameW(h, buf, 64)
            if buf.value == "Chrome_RenderWidgetHostHWND":
                n[0] += 1
        return True
    _user32.EnumChildWindows(hwnd, ENUMWINDOWSPROC(cb), 0)
    return n[0]
_user32 = ctypes.windll.user32


class Detector:
    """读 Claude 语音按钮的名字。Split View 时每个窗格各有一个按钮，全部跟踪。
    查找用 UIA 原生 FindAll + 名字条件：遍历在 Claude 进程里完成，本进程每次只花约 2 ms
    （以前在 Python 里逐个节点遍历，一次要 0.2~0.3 s，开销主要来自这里）。
    平时只读缓存按钮的名字；定期用 FindAll 核对（录音中 0.5 s，Claude 在前台 2 s，
    Claude 在后台不核对、只读名字）；找不到时按退避间隔重找（0.1 s 起，
    最长 3 s，后台时 10 s）；Claude 没开时什么都不做。Claude 窗口用 EnumWindows 找（约 0.3 ms，UIA 根节点遍历要 26 ms）。"""

    def __init__(self, cfg):
        self.rec = set(cfg["recording_names"])
        self.idle = set(cfg["idle_names"])
        self.btns = []            # 所有语音按钮（原生 IUIAutomationElement）；Split View 时每个窗格一个
        self.rects = []           # 空闲按钮的屏幕坐标 [(l, t, r, b), ...]，给鼠标钩子用
        self.count = 0            # 上次找到几个，变了就写日志
        self.rec_btn = None       # 正在录音的那个按钮；录音中单独盯着它，按钮数来回跳也不会误判结束
        self.windows = []         # Claude 顶层窗口（原生元素）
        self.next_windows = 0
        self.next_scan = 0
        self.next_verify = 0
        self.next_proc = 0
        self.claude_up = False
        self.pids = set()
        self.chrome_pids = set()
        self.chrome = cfg.get("chrome_side_panel", True)
        self.panels = 0           # 找到几个 Chrome 里的 Claude 侧边栏
        self.panel_cache = {}     # Chrome 窗口 hwnd -> (网页子窗口数, 侧边栏文档或 None)；子窗口数没变就不重新找
        self.force = False        # 下次 recording() 强制重新找窗口和按钮（kick()）
        self.backoff = 0.1
        self.ua = _AutomationClient.instance().IUIAutomation
        ua = _AutomationClient.instance().IUIAutomation
        self.chrome_path = [ua.CreatePropertyCondition(UIA_ClassNamePropertyId, c) for c in CHROME_SIDEPANEL_PATH]
        self.doc_cond = ua.CreatePropertyCondition(UIA_ControlTypePropertyId, UIA_DocumentControlTypeId)
        cond = None
        for n in sorted(self.rec | self.idle):
            c = ua.CreatePropertyCondition(UIA_NamePropertyId, n)
            cond = c if cond is None else ua.CreateOrCondition(cond, c)
        self.cond = ua.CreateAndCondition(cond, ua.CreatePropertyCondition(UIA_ControlTypePropertyId, UIA_ButtonControlTypeId))

    def _claude_pids(self):
        return {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == "claude.exe"}

    def _pids(self):
        claude, chrome = set(), set()
        for p in psutil.process_iter(["name"]):
            n = (p.info["name"] or "").lower()
            if n == "claude.exe":
                claude.add(p.pid)
            elif n == "chrome.exe" and self.chrome:
                chrome.add(p.pid)
        return claude, chrome

    def kick(self):
        """下次检测时马上重新找窗口和按钮（前台切到 Chrome、Chrome 开关了侧边栏时调用）。"""
        self.force = True

    def _chrome_panel(self, hwnd):
        """Chrome 窗口里如果开着 Claude 扩展的侧边栏，返回侧边栏的网页文档；否则 None。"""
        try:
            e = self.ua.ElementFromHandle(hwnd)
            for c in self.chrome_path:
                e = e.FindFirst(TreeScope_Children, c)
                if not e:
                    return None
            d = e.FindFirst(TreeScope_Children, self.doc_cond)
            return d if d and (d.CurrentName or "").startswith("Claude") else None
        except Exception:
            return None

    def _refresh_windows(self, now):
        """搜索范围：Claude 桌面版的顶层窗口 + Chrome 里 Claude 侧边栏的文档（只搜这一个文档，不扫整个 Chrome）。"""
        self.next_windows = now + 10
        if not (self.pids or self.chrome_pids):
            self.pids, self.chrome_pids = self._pids()
        pids, chrome = self.pids, self.chrome_pids
        hwnds, chrome_hwnds = [], []
        def cb(h, _):
            if _user32.IsWindowVisible(h):
                d = wt.DWORD()
                _user32.GetWindowThreadProcessId(h, ctypes.byref(d))
                if d.value in pids:
                    hwnds.append(h)
                elif d.value in chrome and _user32.GetWindowTextLengthW(h) > 0:
                    chrome_hwnds.append(h)
            return True
        _user32.EnumWindows(ENUMWINDOWSPROC(cb), 0)
        self.windows = []
        for h in hwnds:
            try:
                self.windows.append(self.ua.ElementFromHandle(h))
            except Exception:
                pass
        cache, panels = {}, []
        for h in chrome_hwnds:
            n = count_render_hwnds(h)
            hit = self.panel_cache.get(h)
            d = hit[1] if hit and hit[0] == n else self._chrome_panel(h)
            if d is not None:
                try:
                    d.CurrentName        # 缓存的文档还活着吗
                except Exception:
                    d = self._chrome_panel(h)
            cache[h] = (n, d)
            if d is not None:
                panels.append(d)
        self.panel_cache = cache
        if len(panels) != self.panels:
            self.panels = len(panels)
            log(f"Chrome 里的 Claude 侧边栏：{len(panels)} 个")
        self.windows += panels

    def _find(self, now):
        """FindAll：一次调用找出所有窗口里的语音按钮（开销和 FindFirst 相当，约 1.5 ms）。"""
        if now >= self.next_windows or not self.windows:
            self._refresh_windows(now)
        found = []
        for w in self.windows:
            try:
                arr = w.FindAll(TreeScope_Descendants, self.cond)
                found += [arr.GetElement(i) for i in range(arr.Length)]
            except Exception:   # 窗口已关闭或界面正在变化（UIA_E_ELEMENTNOTAVAILABLE）
                self.next_windows = 0
        if len(found) != self.count:
            self.count = len(found)
            log(f"找到 {len(found)} 个语音按钮")
        self.rects = []
        return found

    def dump_buttons(self):
        """诊断用：列出所有 Claude 窗口里可能和语音有关的按钮名字（只在异常时调用，约 0.5 s）。"""
        out = []
        try:
            pids = self._claude_pids()
            for w in auto.GetRootControl().GetChildren():
                if w.ProcessId not in pids:
                    continue
                for c, d in auto.WalkControl(w, maxDepth=45):
                    if c.ControlTypeName == "ButtonControl":
                        n = c.Name or ""
                        if n and not n.startswith(("Show message actions", "More options", "Copy", "Fork", "Pin", "Read aloud", "Rewind", "Edit")):
                            out.append(n)
                out.append(f"[window: {w.Name!r}]")
        except Exception as e:
            out.append(f"dump error {e!r}")
        return [n for n in out if n.startswith("[window") or any(k in n.lower() for k in ("dictat", "record", "listen", "transcrib", "voice", "mic", "stop", "cancel", "finish", "send"))]

    def _claude_running(self, now):
        if now >= self.next_proc:
            self.next_proc = now + 3
            self.pids, self.chrome_pids = self._pids()
            self.claude_up = bool(self.pids or self.chrome_pids)
        return self.claude_up

    def _read(self, with_rect=False):
        """看现在界面上所有找到的语音按钮：
        任意一个是录音名字（包括录音中单独盯着的那个，按钮数来回跳时它可能不在列表里）→ True；
        至少读到一个、全都是空闲名字 → False，立刻算结束（Chat 录完会把 Cancel/Finish 整个换成新的 Dictate）；
        出现不认识的名字，或一个都读不到 → None，按"按钮丢失"处理（录音中 8 s 内没回来才恢复）。
        读不到的元素（已从界面上消失）不算数，但会触发 0.5 s 内重新找。坐标只在核对时（或还没有坐标时）更新。"""
        unknown = False
        if self.rec_btn is not None:
            try:
                name = self.rec_btn.CurrentName
                if name in self.rec:
                    return True
                if name in self.idle:
                    self.rec_btn = None
                else:
                    unknown = True
            except Exception:    # 元素已经没了：不再盯它，看现在的按钮
                self.rec_btn = None
        if not self.btns:
            return None
        get_rect = with_rect or len(self.rects) != len(self.btns)
        rects, idle, gone = [], False, False
        for b in self.btns:
            try:
                name = b.CurrentName
            except Exception:
                gone = True
                continue
            if name in self.rec:
                self.rec_btn = b
                return True
            if name in self.idle:
                idle = True
                if get_rect:
                    try:
                        r = b.CurrentBoundingRectangle
                        rects.append((r.left, r.top, r.right, r.bottom))
                    except Exception:
                        pass
            else:
                unknown = True
        if get_rect:
            self.rects = rects
        if gone or unknown:      # 有按钮消失了或名字变了（窗格关了、界面换了）：0.5 s 内重新找
            self.next_verify = min(self.next_verify, time.time() + 0.5)
        if gone and not idle and not unknown:   # 缓存的按钮全没了（Chat 录完换了新元素）：这次就马上重新找
            self.next_scan = 0
        if unknown:
            return None
        return False if idle else None

    def recording(self, ducking=False, background=False):
        """True=在录, False=没在录, None=找不到按钮。background=Claude 不在前台：只读缓存名字，不核对。"""
        now = time.time()
        if not ducking:
            self.rec_btn = None
        if self.force:            # kick()：这次当作前台，马上重新找窗口和按钮
            self.force = False
            background = False
            self.next_windows = self.next_proc = self.next_scan = self.next_verify = 0
        if background and self.btns:   # 后台快路径：按钮读得到就说明 Claude 还开着，不枚举进程
            r = self._read()
            if r is not None:
                return r
        if not self._claude_running(now):
            self.btns, self.rects = [], []
            self.windows = []
            return None
        if self.btns and not background and now >= self.next_verify:   # 防止缓存的节点已被替换却不报错
            self.next_verify = now + (0.5 if ducking else 2.0)
            self.btns = self._find(now)
            fresh = True
        else:
            fresh = False
        r = self._read(with_rect=fresh)
        if r is not None:
            self.backoff = 0.1
            return r
        if now >= self.next_scan:
            self.btns = self._find(now)
            r = self._read(with_rect=True)
            self.backoff = 0.1 if r is not None else min(self.backoff * 2, 10.0 if background else 3.0)
            self.next_scan = now + self.backoff
            self.next_verify = now + (0.5 if ducking else 2.0)
        return r


# ---------- 鼠标钩子：点到语音按钮的瞬间就压低，不等界面变化 ----------

class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)


WINEVENTPROC = ctypes.WINFUNCTYPE(None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD)


WM_REAPPLY = 0x8001   # WM_APP + 1：让钩子线程按当前前台重新决定挂不挂钩子


def start_hooks(get_rect, on_press, on_miss, on_foreground, wants_hook):
    """前台窗口变化用事件通知（不轮询）；只有 wants_hook(前台进程名) 为真时才挂鼠标钩子
    （Claude、ScreenXpert、开着 Claude 侧边栏的 Chrome），打游戏时完全不碰鼠标输入。
    on_foreground(算不算 Claude 在前台, 进程名, hwnd) 在前台切换时调用。
    返回 reapply()：条件变了（比如 Chrome 开关了侧边栏）时调用，按当前前台重新决定。"""
    user32 = ctypes.windll.user32
    user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
    user32.SetWindowsHookExW.restype = wt.HHOOK
    user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
    user32.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE, WINEVENTPROC, wt.DWORD, wt.DWORD, wt.DWORD]
    user32.SetWinEventHook.restype = wt.HANDLE
    user32.GetForegroundWindow.restype = wt.HWND
    state = {"mouse": None, "tid": None}

    def mouse_proc(code, wparam, lparam):
        if code == 0 and wparam == 0x0201:  # WM_LBUTTONDOWN
            rects = get_rect()
            if rects:
                pt = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents.pt
                for i, r in enumerate(rects):
                    if r[0] <= pt.x < r[2] and r[1] <= pt.y < r[3]:
                        on_press((pt.x, pt.y), r, i, len(rects))
                        break
                else:
                    on_miss((pt.x, pt.y), rects)   # 只记下来；之后若靠轮询发现录音，再写进日志对照坐标
        return user32.CallNextHookEx(None, code, wparam, lparam)

    mouse_cb = HOOKPROC(mouse_proc)

    def proc_name(hwnd):
        if not hwnd:
            return ""
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            return psutil.Process(pid.value).name().lower()
        except Exception:
            return "?"

    def apply(hwnd):
        name = proc_name(hwnd)
        fg = wants_hook(name)
        if fg and not state["mouse"]:
            state["mouse"] = user32.SetWindowsHookExW(14, mouse_cb, None, 0)  # WH_MOUSE_LL
        elif not fg and state["mouse"]:
            user32.UnhookWindowsHookEx(state["mouse"])
            state["mouse"] = None
        on_foreground(fg, name, hwnd)

    def win_proc(hook, event, hwnd, obj, child, thread, ms):
        apply(hwnd)

    win_cb = WINEVENTPROC(win_proc)

    def run():
        run.refs = (mouse_cb, win_cb)  # 防止被回收
        state["tid"] = ctypes.windll.kernel32.GetCurrentThreadId()
        # EVENT_SYSTEM_FOREGROUND=3, WINEVENT_OUTOFCONTEXT=0
        if not user32.SetWinEventHook(3, 3, None, win_cb, 0, 0, 0):
            log("前台事件钩子安装失败")
        apply(user32.GetForegroundWindow())
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_REAPPLY:
                apply(user32.GetForegroundWindow())
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def reapply():
        if state["tid"]:
            user32.PostThreadMessageW(state["tid"], WM_REAPPLY, 0, 0)

    threading.Thread(target=run, daemon=True).start()
    return reapply


def single_instance():
    ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\voice_duck_mutex")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        sys.exit(0)


# ---------- 托盘 ----------
import threading
import pystray
from PIL import Image, ImageDraw

COLORS = {"idle": (46, 160, 67), "ducking": (218, 54, 51), "paused": (140, 140, 140), "nobutton": (210, 153, 34)}
TIPS = {"idle": "voice-duck：待命", "ducking": "voice-duck：正在压低音量", "paused": "voice-duck：已暂停",
        "nobutton": "voice-duck：没找到 Claude 语音按钮"}
RATIOS = [0.05, 0.1, 0.2, 0.3, 0.5]


def make_icon(color):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((20, 6, 44, 38), radius=12, fill=color)          # 话筒头
    d.arc((12, 20, 52, 50), start=0, end=180, fill=color, width=5)       # 话筒托
    d.line((32, 50, 32, 58), fill=color, width=5)
    d.line((22, 58, 42, 58), fill=color, width=5)
    return img


class App:
    def __init__(self):
        self.cfg = load_cfg()
        self.enabled = True
        self.stop = threading.Event()
        self.click = threading.Event()
        self.wake = threading.Event()
        self.fg_claude = False
        self.fg_name = ""
        self.fg_hwnd = None
        self.kick_chrome = False
        self.det = None
        self.fg_like = {"claude.exe"} | {x.lower() for x in self.cfg.get("foreground_like_claude", [])}
        self.fast_until = 0
        self.click_info = ""
        self.last_miss = None
        self.saved = None
        self.status = "idle"
        self.icons = {k: make_icon(c) for k, c in COLORS.items()}
        self.tray = pystray.Icon("voice-duck", self.icons["idle"], TIPS["idle"], menu=self.menu())

    def menu(self):
        M = pystray.MenuItem
        ratio_items = [M(f"{int(r * 100)}%", self.set_ratio(r), checked=lambda i, r=r: abs(self.cfg["duck_ratio"] - r) < 1e-6, radio=True)
                       for r in RATIOS]
        return pystray.Menu(
            M(lambda i: TIPS[self.status], None, enabled=False),
            pystray.Menu.SEPARATOR,
            M("启用", self.toggle, checked=lambda i: self.enabled, default=True),
            M("录音时其他声音降到", pystray.Menu(*ratio_items)),
            M("打开日志", lambda: os.startfile(LOG_PATH)),
            M("打开设置文件", lambda: os.startfile(CFG_PATH)),
            pystray.Menu.SEPARATOR,
            M("退出", self.quit),
        )

    def set_ratio(self, r):
        def f():
            self.cfg["duck_ratio"] = r
            json.dump(self.cfg, open(CFG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            log(f"压低比例改为 {r}")
        return f

    def on_press(self, pt, rect, i, n):
        self.click_info = f"第 {i + 1}/{n} 个按钮，点击 {pt}，按钮 {rect}"
        self.click.set()

    def on_miss(self, pt, rect):
        self.last_miss = (time.time(), pt, rect)

    def wants_hook(self, name):
        """这个程序在前台时算不算 Claude 在前台（挂钩子、按前台频率轮询）。"""
        if name in self.fg_like:
            return True
        return name == "chrome.exe" and self.det is not None and self.det.panels > 0

    def on_fg(self, is_claude, name, hwnd=None):
        if name == "chrome.exe" and (name != self.fg_name or hwnd != self.fg_hwnd):
            self.kick_chrome = True     # 切到 Chrome（或另一个 Chrome 窗口）：马上看看有没有 Claude 侧边栏
        self.fg_hwnd = hwnd
        if is_claude != self.fg_claude or (is_claude and name != self.fg_name):
            if not is_claude:
                log(f"前台离开 Claude → {name or '无'}")
            elif name == "claude.exe":
                log("前台切到 Claude")
            else:
                log(f"前台切到 {name}（当作 Claude 在前台）")
            if is_claude and not self.fg_claude:
                self.fast_until = time.time() + 2   # 刚切到前台的 2 s 内快速轮询，补上钩子没赶上的那一下
        self.fg_claude = is_claude
        self.fg_name = name
        self.wake.set()

    def toggle(self):
        self.enabled = not self.enabled
        log("启用" if self.enabled else "暂停")

    def quit(self):
        self.stop.set()
        self.tray.stop()

    def set_status(self, s):
        if s != self.status:
            self.status = s
            self.tray.icon = self.icons[s]
            self.tray.title = TIPS[s]
            self.tray.update_menu()

    def worker(self):
        with auto.UIAutomationInitializerInThread():
            det = Detector(self.cfg)
            self.det = det
            dk = Ducker(self.cfg)
            if os.path.exists(STATE_PATH):  # 上次没恢复就退出了，或者有会话还在等设备回来
                try:
                    dk.pending = restore(json.load(open(STATE_PATH, encoding="utf-8")))
                except Exception as e:
                    log(f"恢复残留状态失败: {e}")
            reapply = start_hooks(lambda: det.rects if self.enabled and self.saved is None else None, self.on_press, self.on_miss,
                                  self.on_fg, self.wants_hook)
            last_panels, last_rwhh, next_rwhh = 0, None, 0
            saved, lost_since, none_since, pending_until = None, None, time.time(), None
            was_fg = False
            try:
                while not self.stop.is_set():
                    try:
                        fg = self.fg_claude
                        if saved is not None:           # 录音中：快速轮询，结束就恢复
                            clicked = self.click.wait(self.cfg["poll_ms"] / 1000)
                        elif fg and time.time() < self.fast_until:   # 刚切到 Claude：快速轮询 2 s
                            clicked = self.click.wait(self.cfg["poll_ms"] / 1000)
                        elif fg:                        # 待命：开始由鼠标钩子即时触发，轮询可以慢一点
                            clicked = self.click.wait(max(self.cfg["poll_ms"], 500) / 1000)
                        else:
                            self.wake.wait(1)           # Claude 不在前台：每 1 s 只读一次缓存按钮的名字
                            self.wake.clear()
                            clicked = self.click.is_set()
                        self.click.clear()
                        now = time.time()
                        if self.fg_claude and not was_fg:   # 刚切到前台：马上核对一次按钮
                            det.next_scan = det.next_verify = 0
                        was_fg = self.fg_claude
                        if self.kick_chrome:
                            self.kick_chrome = False
                            det.kick()
                        if det.chrome and self.fg_name == "chrome.exe" and now >= next_rwhh:
                            next_rwhh = now + 1         # Chrome 在前台：网页子窗口数变了，可能开关了侧边栏
                            n = (self.fg_hwnd, count_render_hwnds(self.fg_hwnd))
                            if n != last_rwhh:
                                last_rwhh = n
                                det.kick()
                        if not self.enabled:
                            if saved is not None:
                                dk.restore(); saved = None
                            self.saved = None
                            self.set_status("paused")
                            continue
                        if clicked and saved is None:
                            log(f"点到语音按钮，立即压低（{self.click_info}）")
                            dk.duck(); saved = dk.saved
                            pending_until = now + 1.5     # 1.5 秒内界面没进入录音就恢复
                        r = det.recording(ducking=saved is not None, background=not self.fg_claude and saved is None)
                        if det.panels != last_panels:   # Chrome 侧边栏开了/关了：重新决定挂不挂钩子
                            last_panels = det.panels
                            reapply()
                        if r:
                            pending_until = None
                            if saved is None:
                                log("开始录音" if self.fg_claude else "开始录音（Claude 不在前台，靠慢速轮询发现）")
                                m = self.last_miss
                                if m and now - m[0] < 3:   # 钩子没命中：对照最近一次点击和按钮坐标
                                    log(f"  钩子没命中：{now - m[0]:.1f} s 前点击 {m[1]}，当时按钮 {m[2]}，现在按钮 {det.rects}")
                                dk.duck(); saved = dk.saved
                        elif r is False and saved is not None:
                            if not (pending_until and now < pending_until):
                                log("点了但没进入录音，恢复" if pending_until else "结束录音")
                                dk.restore(); saved = None; pending_until = None
                        if r is None and saved is not None and not (pending_until and now < pending_until):
                            if not lost_since:
                                lost_since = now  # 录音中按钮找不到了，8 秒后恢复
                                lost_dumped = False
                            if not lost_dumped and now - lost_since > 1:
                                lost_dumped = True
                                log(f"录音中找不到按钮，当前 Claude 按钮: {det.dump_buttons()}")
                            if now - lost_since > 8:
                                log("按钮丢失，恢复音量")
                                dk.restore(); saved = None; pending_until = None
                        else:
                            lost_since = None
                        if saved is not None:
                            dk.check()              # 录音中新出现的会话也压低
                        else:
                            dk.retry_pending()      # 有设备被拔掉时没恢复的会话，等它回来再恢复
                        self.saved = saved
                        none_since = (none_since or now) if r is None else None
                        if saved is not None:
                            self.set_status("ducking")
                        elif none_since and now - none_since > 5:
                            self.set_status("nobutton")
                        else:
                            self.set_status("idle")
                    except Exception as e:
                        log(f"循环出错: {e!r}")
                        time.sleep(0.1)
            finally:
                dk.restore()
                log("退出")

    def run(self):
        threading.Thread(target=self.worker, daemon=False).start()
        self.tray.run()
        self.stop.set()


def main():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # 坐标统一用物理像素
    single_instance()
    log("启动")
    App().run()


if __name__ == "__main__":
    main()
