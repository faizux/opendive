"""Screenshot fallback for apps whose UI tree is empty (games, canvases, some web pages)."""
import base64
import ctypes
import io

import mss
from PIL import Image, ImageDraw


def make_dpi_aware():
    # Without this, Windows display scaling (125%, 150%...) makes clicks land in the wrong place.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class Screen:
    def __init__(self, max_width=1280):
        self.max_width = max_width
        self.sct = None

    def _mon(self):
        if self.sct is None:  # mss must be created on the thread that uses it
            self.sct = mss.mss()
        return self.sct.monitors[1]  # primary monitor

    def capture(self, cursor=None):
        """Returns (image sent to the model, base64 PNG)."""
        mon = self._mon()
        raw = self.sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        if cursor:
            x, y = cursor[0] - mon["left"], cursor[1] - mon["top"]
            ImageDraw.Draw(img).ellipse([x - 8, y - 8, x + 8, y + 8], outline=(255, 0, 0), width=3)
        if img.width > self.max_width:
            img = img.resize((self.max_width, int(img.height * self.max_width / img.width)), Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        return img, base64.b64encode(buf.getvalue()).decode()

    def to_screen(self, x, y, coord_mode, model_img_size):
        mon = self._mon()
        w, h = mon["width"], mon["height"]
        if coord_mode == "rel1000":
            sx, sy = x / 1000 * w, y / 1000 * h
        elif coord_mode == "rel1":
            sx, sy = x * w, y * h
        else:
            mw, mh = model_img_size
            sx, sy = x * w / mw, y * h / mh
        return int(sx + mon["left"]), int(sy + mon["top"])
