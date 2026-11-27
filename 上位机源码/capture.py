"""Windows 屏幕抓取（纯 ctypes 调 GDI，不依赖第三方库）。

用法：
    cap = ScreenCapture()
    img = cap.grab()          # 返回 PIL.Image（RGB），失败返回 None
    cap.close()
"""

import ctypes
from ctypes import wintypes

from PIL import Image

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class ScreenCapture:
    """复用同一套 GDI 资源，反复抓屏。用完记得 close()。"""

    def __init__(self):
        self.screen = user32.GetDC(0)
        self.memdc = gdi32.CreateCompatibleDC(self.screen)
        self.bitmap = None
        self.old_obj = None
        self.width = 0
        self.height = 0
        self._buf = None
        self._bmi = None

    def _ensure(self, w, h):
        if self.bitmap and self.width == w and self.height == h:
            return
        self._release_bitmap()
        self.width, self.height = w, h
        self.bitmap = gdi32.CreateCompatibleBitmap(self.screen, w, h)
        self.old_obj = gdi32.SelectObject(self.memdc, self.bitmap)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h          # 负数 = 自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        self._bmi = bmi
        self._buf = ctypes.create_string_buffer(w * h * 4)

    def _release_bitmap(self):
        if self.bitmap:
            gdi32.SelectObject(self.memdc, self.old_obj)
            gdi32.DeleteObject(self.bitmap)
            self.bitmap = None
            self.old_obj = None
        self._buf = None
        self._bmi = None
        self.width = self.height = 0

    def grab(self, box=None):
        """抓整屏或指定区域 (left, top, right, bottom)，返回 RGB 的 PIL.Image。"""
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        if box:
            left, top, right, bottom = box
            w, h = right - left, bottom - top
        else:
            left = top = 0
            w, h = sw, sh
        if w <= 0 or h <= 0:
            return None

        self._ensure(w, h)
        ok = gdi32.BitBlt(self.memdc, 0, 0, w, h, self.screen, left, top, SRCCOPY)
        if not ok:
            return None
        got = gdi32.GetDIBits(
            self.memdc, self.bitmap, 0, h, self._buf,
            ctypes.byref(self._bmi), DIB_RGB_COLORS,
        )
        if not got:
            return None
        # GDI 给的是 BGRA，PIL 直接从 raw 建图再换通道，比逐像素快得多
        img = Image.frombuffer("RGB", (w, h), self._buf, "raw", "BGRX", 0, 1)
        return img.copy()

    def close(self):
        self._release_bitmap()
        if self.memdc:
            gdi32.DeleteDC(self.memdc)
            self.memdc = None
        if self.screen:
            user32.ReleaseDC(0, self.screen)
            self.screen = None