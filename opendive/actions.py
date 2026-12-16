"""Executes actions. Element actions go through UI Automation directly (no mouse travel, near-instant);
coordinate actions use the real mouse for apps with no readable UI tree."""
import os
import time
import webbrowser

import pyautogui
import pyperclip
import uiautomation as auto

from .observe import BROWSERS, foreground_hwnd, win_pid, win_title

pyautogui.FAILSAFE = True   # slam the mouse into a screen corner to abort
pyautogui.PAUSE = 0.03


class ActionError(Exception):
    pass


def _paste(text):
    old = None
    try:
        old = pyperclip.paste()
    except Exception:
        pass
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.25)  # browsers read the clipboard asynchronously; restoring too soon pastes the old text
    if old is not None:
        try:
            pyperclip.copy(old)
        except Exception:
            pass


# How actions use the mouse and keyboard. The agent sets these from config.json "visual".
MOUSE = {
    "real": False,         # True: glide the real pointer to each element and really click/type there
    "ms": 180,             # glide duration
    "live_type_max": 40,   # text up to this many characters is typed key by key (visible); longer is pasted
    "type_interval": 0.012,
    "on_click": None,      # callback(point) just before a click, for the ripple effect
}


def _screen_ok(x, y):
    w, h = pyautogui.size()
    return 0 < x < w - 1 and 0 < y < h - 1   # never glide into a corner (that is the fail-safe)


def _glide(x, y):
    pyautogui.moveTo(x, y, duration=MOUSE["ms"] / 1000, tween=pyautogui.easeOutQuad)


def _click_point(x, y, button="left", clicks=1):
    if MOUSE["real"]:
        _glide(x, y)
    if MOUSE["on_click"]:
        MOUSE["on_click"]((x, y))
    pyautogui.click(x, y, clicks=clicks, button=button, duration=0)


def _real_target(el):
    """Center of the element if the real pointer can reach it, else None (use UI Automation instead)."""
    l, t, r, b = el.rect
    x, y = el.center
    if r - l < 2 or b - t < 2 or not _screen_ok(x, y):
        return None
    return x, y


def _type_text(text):
    if MOUSE["real"] and len(text) <= MOUSE["live_type_max"] and text.isascii() and "\n" not in text:
        pyautogui.write(text, interval=MOUSE["type_interval"])   # visible, key by key
    else:
        _paste(text)


_APP_ALIASES = {"edge": "msedge", "microsoft edge": "msedge", "chrome": "chrome", "google chrome": "chrome",
                "file explorer": "explorer", "files": "explorer", "calculator": "calc", "word": "winword",
                "terminal": "wt", "settings": "ms-settings:", "command prompt": "cmd"}


def _fg_handle():
    return foreground_hwnd()


def _fg_app():
    try:
        import psutil
        return psutil.Process(win_pid(foreground_hwnd())).name().lower()
    except Exception:
        return ""


def _wait_page(url=None, timeout=5.0, before=None):
    """Wait for the browser tab title to change (the new page has loaded its title)."""
    if before is None:
        before = _fg_title()
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.2)
        if _fg_title() != before:
            break
    time.sleep(0.4)


def _fg_title():
    h = foreground_hwnd()
    return win_title(h) if h else ""


def _wait_new_foreground(before, timeout=4.0):
    """Wait until a different window is in front (the app we just launched), then a little for it to draw."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        h = _fg_handle()
        if h and h != before:
            time.sleep(0.4)
            return _fg_title()
        time.sleep(0.1)
    return _fg_title()


def _element(obs, a):
    try:
        el = obs.by_id[int(a["id"])]
    except (KeyError, ValueError, TypeError):
        raise ActionError(f"no element with id {a.get('id')} on screen")
    return el


def _invoke(el):
    """Try the fast accessibility pattern first, then fall back to a real click."""
    c = el.ctrl
    for getter in ("GetInvokePattern", "GetSelectionItemPattern", "GetTogglePattern", "GetExpandCollapsePattern"):
        try:
            p = getattr(c, getter)()
            if not p:
                continue
            if getter == "GetInvokePattern":
                p.Invoke()
            elif getter == "GetSelectionItemPattern":
                p.Select()
            elif getter == "GetTogglePattern":
                p.Toggle()
            else:
                p.Expand()
            return "invoked"
        except Exception:
            continue
    _click_point(*el.center)
    return "clicked"


def execute(a, obs, to_screen):
    """Run one action. Returns a short result string for the history."""
    do = a.get("do")
    do = {"press": "key", "hotkey": "key", "keypress": "key", "write": "type", "launch": "open",
          "start": "open", "goto": "open", "navigate": "open"}.get(do, do)   # names small models invent

    if do == "click":
        if "id" in a:
            el = _element(obs, a)
            pt = _real_target(el) if MOUSE["real"] else None
            if pt:
                _click_point(*pt)
                how = "clicked"
            elif el.kind not in ("edit", "document", "combobox"):
                how = _invoke(el)
            else:
                _click_point(*el.center)
                how = "clicked"
            return f"{how} [{el.id}] {el.kind} '{el.name[:40]}'"
        x, y = to_screen(float(a["x"]), float(a["y"]))
        _click_point(x, y)
        return f"clicked ({x},{y})"

    if do in ("double_click", "right_click"):
        if "id" in a:
            x, y = _element(obs, a).center
        else:
            x, y = to_screen(float(a["x"]), float(a["y"]))
        if do == "double_click":
            _click_point(x, y, clicks=2)
        else:
            _click_point(x, y, button="right")
        return f"{do} ({x},{y})"

    if do == "type":
        text = str(a.get("text", ""))
        if not text and not a.get("enter"):
            raise ActionError("type needs non-empty text")
        if not text:
            pyautogui.press("enter")
            return "pressed Enter"
        if "id" in a:
            el = _element(obs, a)
            set_ok = False
            if el.kind == "edit" and not a.get("append") and not (MOUSE["real"] and _real_target(el)):
                try:
                    el.ctrl.GetValuePattern().SetValue(text)
                    set_ok = True
                except Exception:
                    pass
            if not set_ok:
                _click_point(*el.center)
                time.sleep(0.05)
                if el.kind == "document":
                    # a document is a whole file or page: never select-all and overwrite it, add at the end
                    pyautogui.hotkey("ctrl", "end")
                elif not a.get("append"):
                    pyautogui.hotkey("ctrl", "a")
                _type_text(text)
            else:
                try:
                    el.ctrl.SetFocus()
                except Exception:
                    pass
        else:
            _type_text(text)
        if a.get("enter"):
            before = _fg_title()
            pyautogui.press("enter")
            if _fg_app() in BROWSERS:
                _wait_page(before=before, timeout=3.0)  # let the page load before the next look
        return f"typed '{text[:60]}'" + (" + Enter" if a.get("enter") else "")

    if do == "key":
        keys = a.get("keys") or a.get("key")
        if isinstance(keys, str):
            keys = keys.replace(" ", "").split("+")
        keys = [k.lower() for k in keys]
        pyautogui.hotkey(*keys) if len(keys) > 1 else pyautogui.press(keys[0])
        return f"key {'+'.join(keys)}"

    if do == "scroll":
        if "id" in a:
            x, y = _element(obs, a).center
            _glide(x, y) if MOUSE["real"] else pyautogui.moveTo(x, y)
        amount = int(a.get("amount", 5))
        pyautogui.scroll(amount * 120 if a.get("direction", "down") == "up" else -amount * 120)
        return f"scrolled {a.get('direction', 'down')}"

    if do == "open":
        target = str(a["target"])
        if target.startswith(("http://", "https://")) or ("." in target and " " not in target and "\\" not in target
                                                          and not target.lower().endswith(".exe")):
            url = target if "://" in target else "https://" + target
            if _fg_app() in BROWSERS:
                # use the browser window that's in front instead of the system default browser
                before = _fg_title()
                pyautogui.hotkey("ctrl", "l")
                time.sleep(0.1)
                _paste(url)
                pyautogui.press("enter")
                _wait_page(before=before)
                return f"went to {url} in the current browser"
            webbrowser.open(url)
            time.sleep(1.0)
            return f"opened URL {url} in the default browser"
        before = _fg_handle()
        try:
            os.startfile(_APP_ALIASES.get(target.lower(), target))  # files, folders, registered apps
        except OSError:
            # fall back to the Start menu search
            pyautogui.press("win")
            time.sleep(0.4)
            _paste(target)
            time.sleep(0.6)
            pyautogui.press("enter")
        title = _wait_new_foreground(before)
        if target.lower() in ("notepad", "notepad.exe") and "notepad" in title.lower():
            # Windows 11 Notepad reopens the user's previous tabs; start a blank one so we never type into them
            pyautogui.hotkey("ctrl", "n")
            time.sleep(0.3)
            title = _fg_title()
        return f"opened {target}" + (f", now in window '{title}'" if title else "")

    if do == "focus":
        import ctypes
        want = str(a["window"]).lower()
        found = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(hwnd, _):
            t = win_title(hwnd)
            if t and want in t.lower() and ctypes.windll.user32.IsWindowVisible(hwnd):
                found.append((hwnd, t))
            return True

        ctypes.windll.user32.EnumWindows(cb, 0)
        if not found:
            raise ActionError(f"no window matching '{a['window']}'")
        hwnd, name = found[0]
        try:
            w = auto.ControlFromHandle(hwnd)
            w.SetActive()
            w.SetFocus()
        except Exception:
            pass
        time.sleep(0.2)
        return f"focused '{name}'"

    if do == "wait":
        time.sleep(min(float(a.get("seconds", 1)), 10))
        return f"waited {a.get('seconds', 1)}s"

    raise ActionError(f"unknown action '{do}'")

