"""Fast screen understanding through Windows UI Automation (the accessibility tree).

Instead of making the model guess pixel positions from a screenshot, we list the real buttons,
fields, links and menu items of the active window with numeric ids. The model says "click 14"
and we invoke that element directly. This is much faster and more accurate than pure vision.

The whole list comes from ONE cross-process UIA call (FindAll with a cache request), which takes
10-50 ms for a normal window and ~0.4 s for a long web page. Walking the tree node by node instead
costs a round trip per property and can't get past a browser's toolbar within a sub-second budget.
"""
import time

import uiautomation as auto
from uiautomation import uiautomation as _uia

INTERACTIVE = {
    "ButtonControl", "EditControl", "HyperlinkControl", "MenuItemControl", "ListItemControl",
    "TabItemControl", "CheckBoxControl", "RadioButtonControl", "ComboBoxControl", "TreeItemControl",
    "SplitButtonControl", "DataItemControl", "DocumentControl", "SliderControl",
    "SpinnerControl", "HeaderItemControl",
}
SHORT = {k: k.replace("Control", "").lower() for k in INTERACTIVE}
BROWSERS = {"msedge.exe", "chrome.exe", "brave.exe", "opera.exe", "vivaldi.exe", "firefox.exe"}
P = auto.PropertyId


class Element:
    __slots__ = ("id", "_el", "_ctrl", "kind", "name", "value", "rect")

    def __init__(self, id, el, kind, name, value, rect, ctrl=None):
        self.id, self._el, self._ctrl = id, el, ctrl
        self.kind, self.name, self.value, self.rect = kind, name, value, rect

    @property
    def ctrl(self):
        """uiautomation Control for this element, made only when an action needs it."""
        if self._ctrl is None:
            self._ctrl = auto.Control.CreateControlFromElement(self._el)
        return self._ctrl

    @property
    def center(self):
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2

    def line(self):
        s = f"[{self.id}] {self.kind} \"{self.name[:60]}\""
        if self.value:
            s += f" value=\"{self.value[:40]}\""
        return s


class Observation:
    def __init__(self, window_title, app, elements, windows, ms):
        self.window_title, self.app, self.elements, self.windows, self.ms = window_title, app, elements, windows, ms
        self.by_id = {e.id: e for e in elements}

    def to_text(self, max_elements):
        lines = [f"Active window: \"{self.window_title}\" ({self.app})",
                 "Other windows: " + "; ".join(f"\"{w}\"" for w in self.windows[:12]),
                 f"Elements ({len(self.elements)}):"]
        lines += [e.line() for e in self.elements[:max_elements]]
        if len(self.elements) > max_elements:
            lines.append(f"... {len(self.elements) - max_elements} more not shown (scroll, or use look)")
        return "\n".join(lines)


def _rect(c):
    r = c.BoundingRectangle
    return (r.left, r.top, r.right, r.bottom)


def _clean(s):
    return s.replace("\u200b", "").replace("\u200e", "").replace("\u200f", "")


def _name(c):
    try:
        return _clean(c.Name or "")
    except Exception:  # windows that are closing raise COMError
        return ""


_u32 = __import__("ctypes").windll.user32
_dwm = __import__("ctypes").windll.dwmapi
_MY_PID = __import__("os").getpid()


def win_title(hwnd):
    """Window title without sending the window a message (a window whose thread is busy, e.g. the
    speech engine's while it talks, would otherwise block us for 10 s)."""
    import ctypes
    buf = ctypes.create_unicode_buffer(512)
    _u32.InternalGetWindowText(hwnd, buf, 512)
    return _clean(buf.value)


def win_pid(hwnd):
    import ctypes
    pid = ctypes.c_ulong()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def foreground_hwnd():
    """Top-level window in front, skipping opendive's own windows."""
    h = _u32.GetForegroundWindow()
    if h:
        h = _u32.GetAncestor(h, 2) or h   # GA_ROOT
    if h and win_pid(h) == _MY_PID:
        h = _u32.GetWindow(h, 2)   # GW_HWNDNEXT: the window under ours
        while h and (not _u32.IsWindowVisible(h) or win_pid(h) == _MY_PID or not win_title(h)):
            h = _u32.GetWindow(h, 2)
    return h or None


def _cloaked(hwnd):
    import ctypes
    v = ctypes.c_int(0)
    try:
        _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), ctypes.sizeof(v))  # DWMWA_CLOAKED
    except Exception:
        return False
    return v.value != 0


def list_windows():
    """Titles of the visible app windows (Win32 only, no UI Automation calls)."""
    import ctypes
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if (_u32.IsWindowVisible(hwnd) and not _u32.GetWindow(hwnd, 4)   # GW_OWNER: skip owned popups
                and not (_u32.GetWindowLongW(hwnd, -20) & 0x80)          # WS_EX_TOOLWINDOW
                and win_pid(hwnd) != _MY_PID and not _cloaked(hwnd)):
            t = win_title(hwnd)
            if t and t != "Program Manager":
                out.append(t)
        return True

    _u32.EnumWindows(cb, 0)
    return out


_query = None


def _make_query():
    # Our own CUIAutomation8 client, so we can cap how long one call may wait. The default is 20 s:
    # a page that is still loading in Chrome/Edge used to freeze a round for 10 s.
    import comtypes.client
    core = _uia._AutomationClient.instance().UIAutomationCore
    try:
        iuia = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=core.IUIAutomation2)
        iuia.TransactionTimeout = 1500
        iuia.ConnectionTimeout = 1000
    except Exception:
        iuia = _uia._AutomationClient.instance().IUIAutomation
    types = [iuia.CreatePropertyCondition(P.ControlTypeProperty, getattr(auto.ControlType, n)) for n in INTERACTIVE]
    cond = iuia.CreateAndCondition(iuia.CreateOrConditionFromArray(types),
                                   iuia.CreatePropertyCondition(P.IsOffscreenProperty, False))
    cache = iuia.CreateCacheRequest()
    for p in (P.NameProperty, P.ControlTypeProperty, P.BoundingRectangleProperty, P.IsEnabledProperty,
              P.AutomationIdProperty, P.ValueValueProperty):
        cache.AddProperty(p)
    return iuia, cond, cache


def _collect_fast(top, win_rect):
    global _query
    if _query is None:
        _query = _make_query()
    iuia, cond, cache = _query
    root = iuia.ElementFromHandle(top.NativeWindowHandle)
    try:
        arr = root.FindAllBuildCache(4, cond, cache)  # 4 = TreeScope_Descendants
    except Exception:  # timed out (app busy, page loading): give it a moment and try once more
        time.sleep(0.3)
        arr = root.FindAllBuildCache(4, cond, cache)
    out = []
    for i in range(arr.Length):
        e = arr.GetElement(i)
        try:
            if not e.CachedIsEnabled:
                continue
            r = e.CachedBoundingRectangle
            rect = (r.left, r.top, r.right, r.bottom)
            kind_full = auto.ControlTypeNames.get(e.CachedControlType, "")
            name = e.CachedName or e.CachedAutomationId or ""
            value = ""
            if kind_full in ("EditControl", "ComboBoxControl", "DocumentControl"):
                value = e.GetCachedPropertyValue(P.ValueValueProperty) or ""
        except Exception:
            continue
        out.append((e, None, kind_full, name, value if isinstance(value, str) else "", rect))
    return out


def _collect_walk(top, win_rect, t0, time_budget, max_depth, max_nodes):
    """Slow fallback: walk the tree node by node."""
    out, nodes = [], 0
    for c, depth in auto.WalkControl(top, includeTop=False, maxDepth=max_depth):
        nodes += 1
        if nodes > max_nodes or time.time() - t0 > time_budget:
            break
        kind_full = c.ControlTypeName
        if kind_full not in INTERACTIVE:
            continue
        try:
            if c.IsOffscreen or not c.IsEnabled:
                continue
            rect = _rect(c)
            value = ""
            if kind_full in ("EditControl", "ComboBoxControl", "DocumentControl"):
                p = c.GetValuePattern()
                value = (p.Value or "") if p else ""
        except Exception:
            continue
        out.append((c.Element, c, kind_full, c.Name or c.AutomationId or "", value, rect))
    return out


def observe(max_depth=30, max_nodes=2500, time_budget=0.8):
    """List the interactive elements of the foreground window."""
    t0 = time.time()
    hwnd = foreground_hwnd()
    top = auto.ControlFromHandle(hwnd) if hwnd else None
    title = win_title(hwnd) if hwnd else ""
    try:
        app = __import__("psutil").Process(win_pid(hwnd)).name() if hwnd else "?"
    except Exception:
        app = "?"

    raw = []
    if top:
        try:
            import ctypes.wintypes
            r = ctypes.wintypes.RECT()
            _u32.GetWindowRect(hwnd, ctypes.byref(r))
            win_rect = (r.left, r.top, r.right, r.bottom)
        except Exception:
            win_rect = (-10 ** 6, -10 ** 6, 10 ** 6, 10 ** 6)
        try:
            raw = _collect_fast(top, win_rect)
            # Chromium browsers only build the web page's accessibility tree once a UIA client asks for it,
            # so the first look at a fresh browser window shows the toolbar but no page: ask again shortly.
            if app.lower() in BROWSERS and not any(r[2] in ("HyperlinkControl", "DocumentControl") for r in raw):
                time.sleep(0.5)
                raw = _collect_fast(top, win_rect)
        except Exception:
            # app still not answering after two tries: walking it node by node would hang too, so report
            # nothing and let the agent fall back to a screenshot this round
            raw = []

    elements, seen = [], set()
    for el, ctrl, kind_full, name, value, rect in raw:
        if kind_full not in INTERACTIVE:
            continue
        l, t, r, b = rect
        if r - l < 3 or b - t < 3:
            continue
        # skip things outside the window (collapsed menus etc.)
        if r < win_rect[0] or l > win_rect[2] or b < win_rect[1] or t > win_rect[3]:
            continue
        kind = SHORT[kind_full]
        name = _clean(name).strip().replace("\n", " ")
        if not name and kind not in ("edit", "document", "combobox"):
            continue
        key = (kind, name, rect)
        if key in seen:
            continue
        seen.add(key)
        elements.append(Element(len(elements) + 1, el, kind, name, value.replace("\n", " "), rect, ctrl))

    return Observation(title, app, elements, [w for w in list_windows() if w != title],
                       int((time.time() - t0) * 1000))
