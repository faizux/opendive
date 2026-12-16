"""On-screen transcript: a small dark card at the bottom-centre of the screen, plus a tray icon.

The card never takes focus and lets clicks pass through it (so the agent and you can click whatever
is under it), and it is hidden from screenshots so the model never sees it. All controls live in the
tray icon menu. Tk must own the main thread; other threads call post(), which is thread-safe.
"""
import ctypes
import ctypes.wintypes
import os
import queue
import time
import tkinter as tk
import tkinter.font as tkfont

TITLE = "opendive-overlay"
BG, FG, DIM, ACCENT, KEY = "#16181d", "#f2f3f5", "#9aa0aa", "#7cc4ff", "#010203"
STATE_COLORS = {"listening": "#3ecf6e", "muted": "#6b7078", "thinking": "#f2b84b",
                "acting": "#f2b84b", "speaking": "#7cc4ff", "loading": "#6b7078"}
STATE_LABELS = {"listening": "Listening", "muted": "Mic muted", "thinking": "Thinking",
                "acting": "Working", "speaking": "Speaking", "loading": "Starting"}
IDLE_S = 6.0

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = (
    0x80000, 0x20, 0x80, 0x08000000, 0x8)
WDA_EXCLUDEFROMCAPTURE = 0x11


class Overlay:
    def __init__(self, on_quit, on_toggle_mic=None, log_path=None):
        self.q = queue.Queue()
        self.on_quit, self.on_toggle_mic, self.log_path = on_quit, on_toggle_mic, log_path
        self.state, self.heard, self.step, self.reply = "loading", "", "", ""
        self.last_activity = time.time()
        self.visible = True
        self.compact = False

        self.root = tk.Tk()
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
        self._make_ghost()
        self.root.after(40, self._pump)
        self.tray = _Tray(self)

    # ---- thread-safe API -------------------------------------------------------------------
    def post(self, kind, text=""):
        """kind: state | heard | step | reply | toggle | quit"""
        self.q.put((kind, text))

    def run(self):
        self.tray.start()
        self.root.mainloop()

    # ---- internals ------------------------------------------------------------------------
    def _make_ghost(self):
        """No focus, click-through, not in alt-tab, invisible to screen capture."""
        hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        u32 = ctypes.windll.user32
        style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
                           | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        try:
            u32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
        self.hwnd = hwnd

    def _pump(self):
        changed = False
        try:
            while True:
                kind, text = self.q.get_nowait()
                if kind == "quit":
                    self.tray.stop()
                    self.root.destroy()
                    return
                if kind == "toggle":
                    self.visible = not self.visible
                    (self.root.deiconify if self.visible else self.root.withdraw)()
                    if self.visible:
                        self._make_ghost()
                    continue
                if kind == "state":
                    self.state = text
                elif kind == "heard":
                    self.heard, self.step, self.reply = text, "", ""
                elif kind == "step":
                    self.step = text
                elif kind == "reply":
                    self.reply, self.step = text, ""
                self.last_activity = time.time()
                changed = True
        except queue.Empty:
            pass
        idle = (time.time() - self.last_activity > IDLE_S and self.state in ("listening", "muted"))
        if changed or idle != self.compact:
            self.compact = idle
            self._draw()
        self.root.after(40, self._pump)

    def _draw(self):
        c, s = self.canvas, self.s
        c.delete("all")
        pad = int(16 * s)
        color = STATE_COLORS.get(self.state, DIM)
        label = STATE_LABELS.get(self.state, self.state)
        if self.compact:   # small pill when idle
            w, h = int(150 * s), int(34 * s)
            _round_rect(c, 0, 0, w, h, h // 2, BG)
            r = int(5 * s)
            c.create_oval(pad - r, h // 2 - r, pad + r, h // 2 + r, fill=color, outline="")
            c.create_text(pad + int(14 * s), h // 2, text="opendive  " + label.lower(), anchor="w",
                          fill=DIM, font=self.f_state)
            self._place(w, h)
            return
        w = self.width
        inner = w - 2 * pad
        y = pad
        items = []
        r = int(5 * s)
        items.append(c.create_oval(pad, y + int(3 * s), pad + 2 * r, y + int(3 * s) + 2 * r, fill=color, outline=""))
        items.append(c.create_text(pad + 2 * r + int(8 * s), y, text=("OPENDIVE  Â·  " + label.upper()),
                                   anchor="nw", fill=DIM, font=self.f_state))
        y += int(24 * s)
        if self.heard:
            t = c.create_text(pad, y, text="You:  " + self.heard, anchor="nw", fill=FG, font=self.f_heard, width=inner)
            y = c.bbox(t)[3] + int(8 * s)
        elif not self.reply:
            t = c.create_text(pad, y, text="Say what you want doneâ€¦", anchor="nw", fill=DIM, font=self.f_heard)
            y = c.bbox(t)[3] + int(8 * s)
        if self.step:
            t = c.create_text(pad, y, text="â€º  " + self.step, anchor="nw", fill=DIM, font=self.f_step, width=inner)
            y = c.bbox(t)[3] + int(8 * s)
        if self.reply:
            t = c.create_text(pad, y, text=self.reply, anchor="nw", fill=ACCENT, font=self.f_reply, width=inner)
            y = c.bbox(t)[3] + int(8 * s)
        h = y + pad - int(8 * s)
        bg = _round_rect(c, 0, 0, w, h, int(14 * s), BG)
        c.tag_lower(bg)
        self._place(w, h)

    def _place(self, w, h):
        sw = self.root.winfo_screenwidth()
        # bottom-centre, above the taskbar (work area)
        bottom = self.root.winfo_screenheight() - int(48 * self.s)
        try:
            rect = ctypes.wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
            bottom = rect.bottom
        except Exception:
            pass
        x, y = (sw - w) // 2, bottom - h - int(14 * self.s)
        self.canvas.configure(width=w, height=h)
        self.root.geometry(f"{w}x{h}+{x}+{y}")


def _round_rect(c, x1, y1, x2, y2, r, fill):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
           x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, fill=fill, outline="")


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
