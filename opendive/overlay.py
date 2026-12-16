"""What you see while opendive works.

1. Transcript card (bottom-centre): status, what it heard, a running list of steps, and its answer.
2. Effects layer (full screen): an "agent cursor" that glides to each target before the action fires,
   a highlight around the element, a click ripple, a typing bubble, keycap chips for shortcuts,
   toasts for opening apps/URLs, and a faint scan of the elements it just read.

Both windows never take focus, let clicks pass through, and (by default) are hidden from screenshots,
so the agent and you can click whatever is under them. Controls live in the tray icon menu.
Tk must own the main thread; other threads call post(), which is thread-safe.
"""
import ctypes
import ctypes.wintypes
import os
import queue
import time
import tkinter as tk
import tkinter.font as tkfont

TITLE = "opendive-overlay"
BG, FG, DIM, ACCENT, KEY = "#16181d", "#f2f3f5", "#9aa0aa", "#4da3ff", "#010203"
OK = "#3ecf6e"
STATE_COLORS = {"listening": "#3ecf6e", "muted": "#6b7078", "thinking": "#f2b84b",
                "acting": "#f2b84b", "speaking": "#4da3ff", "loading": "#6b7078"}
STATE_LABELS = {"listening": "Listening", "muted": "Mic muted", "thinking": "Thinking",
                "acting": "Working", "speaking": "Speaking", "loading": "Starting"}
IDLE_S = 6.0
MAX_STEPS = 5

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = (
    0x80000, 0x20, 0x80, 0x08000000, 0x8)
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11


def _ghost(widget, hide_from_capture=True):
    """No focus, click-through, not in alt-tab, optionally invisible to screen capture."""
    u32 = ctypes.windll.user32
    hwnd = u32.GetParent(widget.winfo_id()) or widget.winfo_id()
    style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
                       | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
    try:
        u32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if hide_from_capture else WDA_NONE)
    except Exception:
        pass
    return hwnd


def _show_noactivate(hwnd):
    ctypes.windll.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE


def _round_rect(c, x1, y1, x2, y2, r, fill="", outline="", width=1):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
           x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=width)


def _ease_out(t):
    return 1 - (1 - t) ** 3


class Overlay:
    def __init__(self, on_quit, on_toggle_mic=None, log_path=None, visual=None):
        self.q = queue.Queue()
        self.on_quit, self.on_toggle_mic, self.log_path = on_quit, on_toggle_mic, log_path
        self.vcfg = visual or {}
        self.hide_from_capture = self.vcfg.get("hide_from_capture", True)
        self.state, self.heard, self.note, self.reply = "loading", "", "", ""
        self.steps = []
        self.last_activity = time.time()
        self.visible = True
        self.compact = False

        u32 = ctypes.windll.user32
        prev_fg = u32.GetForegroundWindow()
        self.root = tk.Tk()
        self.root.withdraw()   # style it before it is ever shown, so it never becomes the active window
        self.root.title(TITLE)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.97)
        self.root.configure(bg=KEY)
        self.root.attributes("-transparentcolor", KEY)
        self.s = self.root.winfo_fpixels("1i") / 96.0   # DPI scale
        self.width = int(560 * self.s)
        self.f_state = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self.f_heard = tkfont.Font(family="Segoe UI", size=12)
        self.f_step = tkfont.Font(family="Segoe UI", size=10)
        self.f_reply = tkfont.Font(family="Segoe UI Semibold", size=11)
        self.canvas = tk.Canvas(self.root, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self._draw()
        self.root.update_idletasks()
        self.hwnd = _ghost(self.root, self.hide_from_capture)
        _show_noactivate(self.hwnd)
        self.fx = Effects(self.root, self.s, self.vcfg) if self.vcfg.get("enabled", True) else None
        self.root.update()
        if prev_fg and u32.GetForegroundWindow() != prev_fg:
            u32.SetForegroundWindow(prev_fg)   # give focus back to whatever you were using
        self.root.after(30, self._pump)
        self.tray = _Tray(self)

    # ---- thread-safe API -------------------------------------------------------------------
    def post(self, kind, data=""):
        """kind: state | heard | note | step | reply | fx | toggle | quit"""
        self.q.put((kind, data))

    def run(self):
        self.tray.start()
        self.root.mainloop()

    # ---- internals ------------------------------------------------------------------------
    def _pump(self):
        changed = False
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "quit":
                    self.tray.stop()
                    self.root.destroy()
                    return
                if kind == "fx":
                    if self.fx:
                        self.fx.handle(data)
                    continue
                if kind == "toggle":
                    self.visible = not self.visible
                    if self.visible:
                        self.hwnd = _ghost(self.root, self.hide_from_capture)
                        _show_noactivate(self.hwnd)
                    else:
                        self.root.withdraw()
                    continue
                if kind == "state":
                    self.state = data
                elif kind == "heard":
                    self.heard, self.note, self.reply, self.steps = data, "", "", []
                elif kind == "note":
                    self.note = data
                elif kind == "step":
                    self.steps = (self.steps + [data])[-MAX_STEPS:]
                    self.note = ""
                elif kind == "reply":
                    self.reply, self.note = data, ""
                self.last_activity = time.time()
                changed = True
        except queue.Empty:
            pass
        idle = (time.time() - self.last_activity > IDLE_S and self.state in ("listening", "muted"))
        if changed or idle != self.compact:
            self.compact = idle
            self._draw()
        self.root.after(30, self._pump)

    def _draw(self):
        c, s = self.canvas, self.s
        c.delete("all")
        pad = int(16 * s)
        color = STATE_COLORS.get(self.state, DIM)
        label = STATE_LABELS.get(self.state, self.state)
        if self.compact:   # small pill when idle
            w, h = int(150 * s), int(34 * s)
            _round_rect(c, 0, 0, w, h, h // 2, fill=BG)
            r = int(5 * s)
            c.create_oval(pad - r, h // 2 - r, pad + r, h // 2 + r, fill=color, outline="")
            c.create_text(pad + int(14 * s), h // 2, text="opendive  " + label.lower(), anchor="w",
                          fill=DIM, font=self.f_state)
            self._place(w, h)
            return
        w = self.width
        inner = w - 2 * pad
        y = pad
        r = int(5 * s)
        c.create_oval(pad, y + int(3 * s), pad + 2 * r, y + int(3 * s) + 2 * r, fill=color, outline="")
        c.create_text(pad + 2 * r + int(8 * s), y, text="OPENDIVE  ·  " + label.upper(),
                      anchor="nw", fill=DIM, font=self.f_state)
        y += int(24 * s)

        def line(text, fill, font, indent=0):
            nonlocal y
            t = c.create_text(pad + indent, y, text=text, anchor="nw", fill=fill, font=font, width=inner - indent)
            y = c.bbox(t)[3] + int(6 * s)
            return t

        if self.heard:
            line("You:  " + self.heard, FG, self.f_heard)
            y += int(2 * s)
        elif not self.reply and not self.note:
            line("Say what you want done…", DIM, self.f_heard)
        working = self.state in ("thinking", "acting")
        for i, st in enumerate(self.steps):
            current = working and i == len(self.steps) - 1
            line(("●  " if current else "✓  ") + st, FG if current else DIM, self.f_step, int(4 * s))
        if self.note:
            line("…  " + self.note, DIM, self.f_step, int(4 * s))
        if self.reply:
            y += int(2 * s)
            line(self.reply, ACCENT, self.f_reply)
        h = y + pad - int(6 * s)
        bg = _round_rect(c, 0, 0, w, h, int(14 * s), fill=BG)
        c.tag_lower(bg)
        self._place(w, h)

    def _place(self, w, h):
        sw = self.root.winfo_screenwidth()
        bottom = self.root.winfo_screenheight() - int(48 * self.s)
        try:
            rect = ctypes.wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
            bottom = rect.bottom
        except Exception:
            pass
        x, y = (sw - w) // 2, bottom - h - int(14 * self.s)
        self.card_top = y
        self.canvas.configure(width=w, height=h)
        self.root.geometry(f"{w}x{h}+{x}+{y}")


class Effects:
    """Full-screen, click-through canvas for the agent cursor and action effects."""

    def __init__(self, root, scale, cfg):
        self.s, self.cfg = scale, cfg
        self.top = tk.Toplevel(root)
        self.top.withdraw()
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg=KEY)
        self.top.attributes("-transparentcolor", KEY)
        self.sw, self.sh = root.winfo_screenwidth(), root.winfo_screenheight()
        self.top.geometry(f"{self.sw}x{self.sh}+0+0")
        self.c = tk.Canvas(self.top, bg=KEY, highlightthickness=0, bd=0, width=self.sw, height=self.sh)
        self.c.pack(fill="both", expand=True)
        self.top.update_idletasks()
        _show_noactivate(_ghost(self.top, cfg.get("hide_from_capture", True)))
        self.f_label = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self.f_bubble = tkfont.Font(family="Segoe UI", size=11)
        self.f_key = tkfont.Font(family="Segoe UI Semibold", size=12)
        self.f_toast = tkfont.Font(family="Segoe UI Semibold", size=12)
        self.cx, self.cy = self.sw // 2, self.sh // 2
        self.cursor_items = []
        self.cursor_shown = False
        self.anim = None
        self.cursor_ms = int(cfg.get("cursor_ms", 200))
        self.hide_job = None

    # -- dispatcher ------------------------------------------------------------------------
    def handle(self, d):
        kind = d.get("kind")
        try:
            if kind == "target":
                if d.get("cursor", True):
                    self._glide(*d["point"])
                if d.get("rect"):
                    self._highlight(d["rect"], d.get("label", ""))
            elif kind == "click":
                self._ripple(*d["point"])
            elif kind == "type":
                self._bubble(d.get("rect"), d.get("text", ""))
            elif kind == "keys":
                self._keycaps(d.get("keys", []))
            elif kind == "toast":
                self._toast(d.get("text", ""))
            elif kind == "scroll":
                self._scroll(d.get("direction", "down"))
            elif kind == "scan" and self.cfg.get("scan", True):
                self._scan(d.get("rects", []))
            elif kind == "done":
                self._schedule_hide(1200)
        except Exception:
            pass

    # -- agent cursor ------------------------------------------------------------------------
    def _draw_cursor(self):
        c, s = self.c, self.s
        for i in self.cursor_items:
            c.delete(i)
        x, y = self.cx, self.cy
        r1, r2 = int(18 * s), int(8 * s)
        glow = c.create_oval(x - r1, y - r1, x + r1, y + r1, outline=ACCENT, width=max(1, int(2 * s)),
                             dash=(2, 3))
        dot = c.create_oval(x - r2, y - r2, x + r2, y + r2, fill=ACCENT, outline="white", width=max(1, int(2 * s)))
        lx, ly = x + int(14 * s), y + int(14 * s)
        t = c.create_text(lx + int(7 * s), ly + int(4 * s), text="opendive", anchor="nw", fill="white",
                          font=self.f_label)
        b = c.bbox(t)
        pill = _round_rect(c, b[0] - int(7 * s), b[1] - int(3 * s), b[2] + int(7 * s), b[3] + int(3 * s),
                           int(9 * s), fill=ACCENT)
        c.tag_raise(t, pill)
        self.cursor_items = [glow, dot, pill, t]
        self.cursor_shown = True

    def _glide(self, x, y):
        if self.anim:
            self.c.after_cancel(self.anim)
        if self.hide_job:
            self.c.after_cancel(self.hide_job)
            self.hide_job = None
        if not self.cursor_shown:   # first appearance: start from near the target, not mid-screen
            self.cx, self.cy = x - int(60 * self.s), y + int(40 * self.s)
        x0, y0, t0 = self.cx, self.cy, time.time()
        dur = max(self.cursor_ms, 1) / 1000

        def step():
            k = min(1.0, (time.time() - t0) / dur)
            e = _ease_out(k)
            self.cx, self.cy = int(x0 + (x - x0) * e), int(y0 + (y - y0) * e)
            self._draw_cursor()
            self.anim = self.c.after(12, step) if k < 1 else None

        step()

    def _schedule_hide(self, ms):
        def hide():
            for i in self.cursor_items:
                self.c.delete(i)
            self.cursor_items, self.cursor_shown = [], False
        if self.hide_job:
            self.c.after_cancel(self.hide_job)
        self.hide_job = self.c.after(ms, hide)

    # -- effects ---------------------------------------------------------------------------
    def _fade_delete(self, items, ms):
        self.c.after(ms, lambda: [self.c.delete(i) for i in items])

    def _highlight(self, rect, label):
        c, s = self.c, self.s
        l, t, r, b = rect
        p = int(4 * s)
        box = _round_rect(c, l - p, t - p, r + p, b + p, int(8 * s), outline=ACCENT, width=max(2, int(4 * s)))
        items = [box]
        if label:
            tx = c.create_text(l - p + int(8 * s), t - p - int(6 * s), text=label, anchor="sw", fill="white",
                               font=self.f_label)
            bb = c.bbox(tx)
            pill = _round_rect(c, bb[0] - int(6 * s), bb[1] - int(3 * s), bb[2] + int(6 * s), bb[3] + int(3 * s),
                               int(8 * s), fill=ACCENT)
            c.tag_raise(tx, pill)
            items += [pill, tx]
        # pulse: thick outline that settles to a thin one
        c.after(140, lambda: c.itemconfigure(box, width=max(2, int(2 * s))))
        for i in self.cursor_items:
            c.tag_raise(i)
        self._fade_delete(items, 1100)

    def _ripple(self, x, y):
        c, s = self.c, self.s
        ring = c.create_oval(x, y, x, y, outline=ACCENT, width=max(2, int(3 * s)))
        t0, dur, rmax = time.time(), 0.35, int(30 * s)

        def step():
            k = min(1.0, (time.time() - t0) / dur)
            r = int(rmax * _ease_out(k))
            c.coords(ring, x - r, y - r, x + r, y + r)
            c.itemconfigure(ring, width=max(1, int(3 * s * (1 - k)) + 1))
            if k < 1:
                c.after(12, step)
            else:
                c.delete(ring)
        step()

    def _bubble(self, rect, text):
        c, s = self.c, self.s
        if rect:
            l, t, r, b = rect
            x, y = l, b + int(10 * s)
            if y > self.sh - int(140 * s):
                y = t - int(44 * s)
        else:
            x, y = self.cx + int(20 * s), self.cy + int(24 * s)
        shown = text if len(text) <= 80 else text[:77] + "…"
        tx = c.create_text(x + int(12 * s), y + int(8 * s), text="⌨  ", anchor="nw", fill="white",
                           font=self.f_bubble)
        bb = c.bbox(c.create_text(x + int(12 * s), y + int(8 * s), text="⌨  " + shown + "|", anchor="nw",
                                  font=self.f_bubble, fill=KEY, tags="measure"))
        c.delete("measure")
        pill = _round_rect(c, bb[0] - int(10 * s), bb[1] - int(6 * s), bb[2] + int(10 * s), bb[3] + int(6 * s),
                           int(10 * s), fill=BG, outline=ACCENT, width=max(1, int(2 * s)))
        c.tag_raise(tx, pill)
        n = len(shown)
        total = min(0.45, 0.02 * n)   # whole bubble types itself in at most 0.45 s
        t0 = time.time()

        def step():
            k = 1.0 if total == 0 else min(1.0, (time.time() - t0) / total)
            i = int(n * k)
            caret = "|" if (k < 1 or int(time.time() * 3) % 2 == 0) else " "
            c.itemconfigure(tx, text="⌨  " + shown[:i] + caret)
            if time.time() - t0 < total + 1.0:
                c.after(30, step)
            else:
                c.delete(tx)
                c.delete(pill)
        step()

    def _keycaps(self, keys):
        c, s = self.c, self.s
        names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win", "enter": "Enter", "esc": "Esc",
                 "tab": "Tab", "backspace": "⌫", "delete": "Del", "up": "↑", "down": "↓",
                 "left": "←", "right": "→", "space": "Space"}
        labels = [names.get(k.lower(), k.upper() if len(k) == 1 else k.capitalize()) for k in keys]
        items, x = [], 0
        y = self.sh - int(230 * s)
        widths = []
        for lab in labels:   # measure
            t = c.create_text(0, 0, text=lab, font=self.f_key)
            bb = c.bbox(t)
            widths.append(bb[2] - bb[0] + int(24 * s))
            c.delete(t)
        plus = int(26 * s)
        total = sum(widths) + plus * (len(widths) - 1)
        x = (self.sw - total) // 2
        h = int(40 * s)
        for i, (lab, w) in enumerate(zip(labels, widths)):
            items.append(_round_rect(c, x, y, x + w, y + h, int(8 * s), fill=BG, outline=ACCENT,
                                     width=max(1, int(2 * s))))
            items.append(c.create_text(x + w // 2, y + h // 2, text=lab, fill="white", font=self.f_key))
            x += w
            if i < len(labels) - 1:
                items.append(c.create_text(x + plus // 2, y + h // 2, text="+", fill=FG, font=self.f_key))
                x += plus
        self._fade_delete(items, 1100)

    def _toast(self, text):
        c, s = self.c, self.s
        t = c.create_text(self.sw // 2, int(80 * s), text=text, fill="white", font=self.f_toast)
        bb = c.bbox(t)
        pill = _round_rect(c, bb[0] - int(18 * s), bb[1] - int(10 * s), bb[2] + int(18 * s), bb[3] + int(10 * s),
                           int(16 * s), fill=BG, outline=ACCENT, width=max(1, int(2 * s)))
        c.tag_raise(t, pill)
        self._fade_delete([pill, t], 1500)

    def _scroll(self, direction):
        c, s = self.c, self.s
        arrow = {"down": "↓", "up": "↑", "left": "←", "right": "→"}.get(direction, "↓")
        t = c.create_text(self.cx + int(30 * s), self.cy, text=arrow, fill=ACCENT,
                          font=tkfont.Font(family="Segoe UI", size=26, weight="bold"))
        self._fade_delete([t], 700)

    def _scan(self, rects):
        c, s = self.c, self.s
        items = []
        for (l, t, r, b) in rects[:200]:
            items.append(c.create_rectangle(l, t, r, b, outline="#2f6fb3", width=1))
        self._fade_delete(items, 320)


class _Tray:
    def __init__(self, ov):
        self.ov = ov
        self.icon = None

    def _image(self, color):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([4, 4, 60, 60], fill=(22, 24, 29, 255))
        d.ellipse([20, 20, 44, 44], fill=color)
        return img

    def start(self):
        try:
            import pystray
        except ImportError:
            return
        ov = self.ov
        M = pystray.MenuItem
        menu = pystray.Menu(
            M(lambda i: "Unmute mic" if ov.state == "muted" else "Mute mic",
              lambda: ov.on_toggle_mic and ov.on_toggle_mic(), enabled=lambda i: ov.on_toggle_mic is not None),
            M(lambda i: "Hide transcript" if ov.visible else "Show transcript", lambda: ov.post("toggle")),
            M("Open log", lambda: ov.log_path and os.path.exists(ov.log_path) and os.startfile(ov.log_path)),
            pystray.Menu.SEPARATOR,
            M("Quit opendive", lambda: ov.on_quit()),
        )
        self.icon = pystray.Icon("opendive", self._image((62, 207, 110, 255)), "opendive", menu)
        self.icon.run_detached()

    def stop(self):
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
