# -*- coding: utf-8 -*-
"""ui_kit —— 自绘控件库（圆角、矢量图标、四态）

tkinter 原生控件在 Windows 上是直角 + 系统默认外观，做不出「商业软件」的质感。
这里用 PIL 超采样（4 倍绘制再 LANCZOS 缩回）生成圆角底图，配合 Canvas 自绘
控件，达到平滑圆角、统一描边、hover/press/disabled 四态的效果。

约定：
- 所有颜色只在 _P 里取，键名与 main.COL 一致；切深浅外观时调用
  set_palette(COL) + repaint_all()，控件自己按新色板重画。
- 所有控件都是 tk.Canvas / tk.Frame 的子类，仍然用 place() 布局，
  audit_ui.py 的遮挡/出界检查照常生效。
- 文字统一 Microsoft YaHei UI，字号只用 8/9/10/11/12/15/20 这几档。
"""

import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageTk

# ---------------------------------------------------------------- 色板 / 字体
_P = {}
_FONT = "Microsoft YaHei UI"
FONTS = {
    "hero": (_FONT, 20, "bold"),
    "h1": (_FONT, 15, "bold"),
    "h2": (_FONT, 12, "bold"),
    "body": (_FONT, 10),
    "body_b": (_FONT, 10, "bold"),
    "btn": (_FONT, 10, "bold"),
    "small": (_FONT, 9),
    "tiny": (_FONT, 8),
    "num": (_FONT, 20, "bold"),
    "mono": ("Consolas", 9),
}

_SS = 4                      # 超采样倍数

# 每种字号一行文字需要多高（按 tk 缩放算，1.0 时 10pt≈17px）
_LINE_H = {"hero": 40, "h1": 32, "h2": 26, "body": 24, "body_b": 24, "btn": 24,
           "small": 22, "tiny": 20, "num": 40, "mono": 22}


def line_h(font="body"):
    """一行文字的推荐高度，用来给 Label 定 place(height=...)。"""
    k = 1.25 if tk._default_root is not None else 1.0
    try:
        k = max(1.0, float(tk._default_root.tk.call("tk", "scaling")) / 1.6)
    except Exception:
        pass
    return int(_LINE_H.get(font, 24) * k)
_cache = {}                  # (w,h,r,fill,outline,width) -> Image
_registry = []               # 需要随色板重画的控件


def set_palette(col):
    _P.clear()
    _P.update(col)
    _cache.clear()


def c(key, default="#000000"):
    """取色：key 可以是色板键名，也可以直接是 #rrggbb。"""
    if key is None:
        return default
    if isinstance(key, str) and key.startswith("#"):
        return key
    return _P.get(key, default)


def register(w):
    _registry.append(w)


def repaint_all():
    alive = []
    for w in _registry:
        try:
            if not w.winfo_exists():
                continue
            w.repaint()
            alive.append(w)
        except Exception:
            pass
    _registry[:] = alive


# ---------------------------------------------------------------- 圆角底图
def _rr_image(w, h, r, fill, outline=None, width=1):
    key = (w, h, r, fill, outline, width)
    img = _cache.get(key)
    if img is not None:
        return img
    w = max(1, int(w))
    h = max(1, int(h))
    r = max(0, min(int(r), min(w, h) // 2))
    big = Image.new("RGBA", (w * _SS, h * _SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    box = [0, 0, w * _SS - 1, h * _SS - 1]
    if outline:
        d.rounded_rectangle(box, radius=r * _SS, fill=fill, outline=outline,
                            width=max(1, int(width * _SS)))
    else:
        d.rounded_rectangle(box, radius=r * _SS, fill=fill)
    img = big.resize((w, h), Image.LANCZOS)
    _cache[key] = img
    return img


def _photo(w, h, r, fill, outline=None, width=1):
    return ImageTk.PhotoImage(_rr_image(w, h, r, fill, outline, width))


# ---------------------------------------------------------------- 矢量图标
def draw_icon(cv, name, cx, cy, color, size=16, wd=1.6, tags=None):
    """在 canvas 上以 (cx,cy) 为中心画一个线性图标。

    返回画出来的 item id 列表，调用方把它们收进自己的 _parts，
    重绘时才能把旧图标删干净（否则 hover 一次就堆一层）。
    """
    _before = set(cv.find_all())
    s = size / 16.0
    h = size / 2.0
    X = lambda v: cx + (v - 8) * s
    Y = lambda v: cy + (v - 8) * s
    line = lambda pts, w=wd: cv.create_line(
        *[q for p in pts for q in (X(p[0]), Y(p[1]))],
        fill=color, width=w * s, capstyle="round", joinstyle="round", tags=tags)
    box = lambda a, b, r=3, w=wd: cv.create_arc(
        X(a[0]), Y(a[1]), X(b[0]), Y(b[1]), start=0, extent=359.9,
        style="arc", outline=color, width=w * s, tags=tags)

    if name == "display":                      # 一块屏 + 底座
        box((1.5, 2.5), (14.5, 11), r=2)
        line([(5.5, 14), (10.5, 14)])
        line([(8, 11), (8, 14)])
    elif name == "palette":                    # 调色板
        box((1.5, 1.5), (14.5, 14.5), r=6)
        for px, py in ((6, 5.5), (10, 6.5), (5.5, 10)):
            cv.create_oval(X(px) - 1.1 * s, Y(py) - 1.1 * s, X(px) + 1.1 * s, Y(py) + 1.1 * s,
                           fill=color, outline="", tags=tags)
    elif name == "chip":                       # 芯片（固件）
        box((4, 4), (12, 12), r=1.5)
        for v in (2, 8, 14):
            line([(v, 1.5), (v, 4)]); line([(v, 12), (v, 14.5)])
            line([(1.5, v), (4, v)]); line([(12, v), (14.5, v)])
    elif name == "sd":                         # 存储卡
        line([(3, 2), (11, 2), (13.5, 4.5), (13.5, 14), (3, 14), (3, 2)])
        line([(6, 5), (6, 8.5)]); line([(8.4, 5), (8.4, 8.5)])
    elif name == "touch":                      # 手指 + 触点
        line([(8, 14), (8, 7.5)])
        line([(8, 7.5), (8.5, 5.5), (10.5, 5.5), (11.5, 8), (12.5, 11), (10.5, 13.5), (8.5, 13.5)])
        line([(3, 3), (5.5, 3)]); line([(4.2, 1.8), (4.2, 4.2)])
    elif name == "help":                       # 问号
        box((1.5, 1.5), (14.5, 14.5), r=6.5)
        cv.create_arc(X(5.4), Y(4.2), X(10.6), Y(9.2), start=20, extent=290,
                      style="arc", outline=color, width=wd * s, tags=tags)
        line([(8, 9.2), (8, 10.4)])
        cv.create_oval(X(8) - 0.9 * s, Y(12.1) - 0.9 * s, X(8) + 0.9 * s, Y(12.1) + 0.9 * s,
                       fill=color, outline="", tags=tags)
    elif name == "sun":
        box((5, 5), (11, 11), r=3)
        for a in range(0, 360, 45):
            import math
            r1, r2 = 4.2, 6.6
            dx1 = 8 + r1 * math.cos(math.radians(a)); dy1 = 8 + r1 * math.sin(math.radians(a))
            dx2 = 8 + r2 * math.cos(math.radians(a)); dy2 = 8 + r2 * math.sin(math.radians(a))
            line([(dx1, dy1), (dx2, dy2)])
    elif name == "moon":
        cv.create_arc(X(3), Y(2), X(13.5), Y(14), start=40, extent=280,
                      style="arc", outline=color, width=wd * s, tags=tags)
        line([(5.6, 3.4), (6.4, 9.6), (9.8, 13.2)])
    elif name == "download":                   # 入库/下载
        line([(8, 2.5), (8, 10)])
        line([(4.6, 7), (8, 10.4), (11.4, 7)])
        line([(3.2, 13.5), (12.8, 13.5)])
    elif name == "upload":
        line([(8, 13), (8, 5.5)])
        line([(4.6, 9), (8, 5.6), (11.4, 9)])
        line([(3.2, 2.5), (12.8, 2.5)])
    elif name == "refresh":
        cv.create_arc(X(2.4), Y(2.4), X(13.6), Y(13.6), start=35, extent=290,
                      style="arc", outline=color, width=wd * s, tags=tags)
        line([(11.2, 1.8), (12.4, 5.4), (8.8, 5.2)])
    elif name == "folder":
        line([(2, 4.4), (6.4, 4.4), (7.6, 6.2), (14, 6.2), (14, 12.6), (2, 12.6), (2, 4.4)])
    elif name == "file":
        line([(4, 2), (9.5, 2), (12, 4.6), (12, 14), (4, 14), (4, 2)])
        line([(9.4, 2.2), (9.4, 5), (11.8, 5)])
    elif name == "image":
        box((2, 3), (14, 13), r=1.5)
        cv.create_oval(X(5) - 1.1 * s, Y(6.2) - 1.1 * s, X(5) + 1.1 * s, Y(6.2) + 1.1 * s,
                       fill=color, outline="", tags=tags)
        line([(2.6, 12.4), (6.6, 8.4), (9.4, 11), (11, 9.6), (13.6, 12.2)])
    elif name == "trash":
        line([(2.6, 4.4), (13.4, 4.4)])
        line([(6, 4.4), (6, 2.4), (10, 2.4), (10, 4.4)])
        line([(4.2, 4.4), (5, 13.6), (11, 13.6), (11.8, 4.4)])
        line([(7, 7), (7, 11.4)]); line([(9, 7), (9, 11.4)])
    elif name == "up":
        line([(8, 12.6), (8, 3.6)]); line([(4.4, 7.2), (8, 3.4), (11.6, 7.2)])
    elif name == "down":
        line([(8, 3.4), (8, 12.4)]); line([(4.4, 8.8), (8, 12.6), (11.6, 8.8)])
    elif name == "play":
        cv.create_polygon(X(4.6), Y(3.2), X(13), Y(8), X(4.6), Y(12.8),
                          fill=color, outline="", tags=tags)
    elif name == "stop":
        cv.create_rectangle(X(4.4), Y(4.4), X(11.6), Y(11.6), fill=color, outline="", tags=tags)
    elif name == "rotate":                     # 旋转：圆箭头（与 refresh 同一套画法）
        cv.create_arc(X(2.6), Y(2.6), X(13.4), Y(13.4), start=35, extent=290,
                      style="arc", outline=color, width=wd * s, tags=tags)
        line([(11.4, 1.9), (12.6, 5.5), (9.0, 5.3)])
    elif name == "sleep":                      # 关屏：月牙
        cv.create_arc(X(3), Y(2), X(13.5), Y(14), start=40, extent=280,
                      style="arc", outline=color, width=wd * s, tags=tags)
        line([(5.6, 3.4), (6.4, 9.6), (9.8, 13.2)])
    elif name == "wifi":                       # 扇形同心弧 + 圆点（同心才像 WiFi）
        cxw, cyw = 8.0, 13.2
        for r in (3.0, 5.4, 7.8):
            cv.create_arc(X(cxw - r), Y(cyw - r), X(cxw + r), Y(cyw + r),
                          start=40, extent=100, style="arc", outline=color,
                          width=wd * s, tags=tags)
        cv.create_oval(X(cxw) - 1.0 * s, Y(cyw) - 1.0 * s,
                       X(cxw) + 1.0 * s, Y(cyw) + 1.0 * s,
                       fill=color, outline="", tags=tags)
    elif name == "search":
        box((2.4, 2.4), (10.6, 10.6), r=4)
        line([(9.8, 9.8), (13.4, 13.4)])
    elif name == "log":
        line([(3, 2.6), (12.4, 2.6), (12.4, 13.4), (3, 13.4), (3, 2.6)])
        line([(5.4, 6), (10, 6)]); line([(5.4, 8.6), (10, 8.6)]); line([(5.4, 11.2), (8, 11.2)])
    elif name == "chevron":
        line([(6.4, 3.6), (10.8, 8), (6.4, 12.4)])
    elif name == "human":
        box((5.2, 2.4), (10.8, 8), r=2.8)
        line([(2.8, 13.6), (4.6, 9.6), (8, 9.4), (11.4, 9.6), (13.2, 13.6)])
    elif name == "check":
        line([(3.2, 8.4), (6.6, 11.8), (12.8, 4.6)])

    return [it for it in cv.find_all() if it not in _before]


# ---------------------------------------------------------------- 基础卡片
class Card(tk.Canvas):
    """圆角卡片：自身是 Canvas，子控件照常用 place 摆上去。"""

    def __init__(self, master, w, h, radius=12, fill="card", border="line",
                 parent_bg="win", border_width=1):
        super().__init__(master, width=w, height=h, bd=0, highlightthickness=0,
                         bg=c(parent_bg))
        self._cw, self._ch, self._r = w, h, radius
        self._fill, self._border, self._bw = fill, border, border_width
        self._bg = parent_bg
        self._img = None
        self._im_item = self.create_image(0, 0, anchor="nw")
        self.repaint()
        self.bind("<Configure>", self._on_cfg)
        register(self)

    def _on_cfg(self, e):
        # 卡片被 place 拉伸时，圆角底图要跟着重画，否则右边会露出方块边
        if e.width > 8 and e.height > 8 and (e.width, e.height) != (self._cw, self._ch):
            self._cw, self._ch = e.width, e.height
            self.repaint()

    def repaint(self):
        tk.Canvas.configure(self, bg=c(self._bg))
        self._img = _photo(self._cw, self._ch, self._r, c(self._fill, "#ffffff"),
                           c(self._border) if self._border else None, self._bw)
        self.itemconfigure(self._im_item, image=self._img)


# ---------------------------------------------------------------- 按钮
_VARIANTS = ("primary", "secondary", "ghost", "soft", "danger", "seg")


class Btn(tk.Canvas):
    """圆角按钮，四态：normal / hover / press / disabled，另有 selected。

    兼容老代码的 .config(text=..., bg=..., fg=..., state=...) 调用方式：
    bg 命中色板里 accent / card / ok_bg / bad_bg / nav 时自动切到对应样式。
    """

    def __init__(self, master, text="", w=110, h=36, cmd=None, variant="secondary",
                 parent_bg="card", radius=8, font="btn", icon=None, align="center",
                 pad=14, text_color=None, isize=18):
        bg_hex = c(parent_bg)
        super().__init__(master, width=w, height=h, bd=0, highlightthickness=0, bg=bg_hex)
        self._cw, self._ch, self._r = w, h, radius
        self._bg_key = parent_bg
        self._variant = variant
        self._font = FONTS.get(font, font) if isinstance(font, str) else font
        self._icon = icon
        self._isize = isize
        self._align = align
        self._pad = pad
        self._text = text
        self._text_color = text_color
        self._cmd = cmd
        self._state = "normal"          # normal | disabled
        self._selected = False
        self._chover = False
        self._press = False
        self._img = None
        self._im = self.create_image(0, 0, anchor="nw")
        self._parts = []
        self._render()
        tk.Canvas.configure(self, cursor="hand2")
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", self._on_cfg)
        register(self)

    def _on_cfg(self, e):
        # place 把它拉宽/拉高之后，圆角底图和文字要按新尺寸重画。
        # 不做这一步：按钮只在左边一小块是圆角，右边是空的（1500 宽时非常明显）。
        if e.width > 8 and e.height > 8 and (e.width, e.height) != (self._cw, self._ch):
            self._cw, self._ch = e.width, e.height
            self._render()

    # --- 样式 -------------------------------------------------------
    def _tcol(self, default_key):
        """文字色：可以是 #rrggbb，也可以是色板键名（换肤时跟着走）。"""
        t = self._text_color
        if not t:
            return c(default_key)
        return t if str(t).startswith("#") else c(t, default_key)

    def _palette(self):
        v = self._variant
        if v == "primary":
            fill = c("accent_hi") if (self._chover or self._press) else c("accent")
            return fill, None, c("sel_fg", "#ffffff")
        if v == "soft":
            fill = c("ok_bg")
            return fill, None, c("ok")
        if v == "danger":
            fill = c("bad_bg")
            return fill, None, c("bad")
        if v == "ghost":
            hk = "nav_hi" if self._bg_key == "panel" else "card_hi"
            fill = c(hk) if (self._chover or self._press) else c(self._bg_key)
            return fill, None, self._tcol("dim")
        if v == "seg":                      # 分段控件
            if self._selected:
                return c("accent"), None, c("sel_fg", "#ffffff")
            fill = c("card_hi") if (self._chover or self._press) else c("input")
            return fill, c("line_hi", c("line")), self._tcol("text")
        fill = c("card_hi") if (self._chover or self._press) else c("card")
        return fill, c("line_hi", c("line")), self._tcol("text")

    def _render(self):
        fill, border, fg = self._palette()
        if self._state == "disabled":
            fg = c("dim")
            fill = c("card_hi") if self._variant in ("secondary", "seg") else fill
        self._img = _photo(self._cw, self._ch, self._r, fill, border, 1)
        self.itemconfigure(self._im, image=self._img)
        for p in self._parts:
            self.delete(p)
        self._parts = []
        tx = self._cw // 2
        anchor = "center"
        if self._align == "left":
            tx = self._pad
            anchor = "w"
        if self._icon:
            iw = self._isize
            if self._align == "left":
                ix = self._pad + iw // 2
                tx = self._pad + iw + 8
            else:
                # 图标 + 文字当一个整体居中，否则两者会重叠
                tw = self._measure()
                start = max(6, (self._cw - (iw + 8 + tw)) // 2)
                ix = start + iw // 2
                tx = start + iw + 8
                anchor = "w"
            self._parts.extend(draw_icon(self, self._icon, ix, self._ch // 2, fg,
                                         self._isize, 1.7))
        if self._text:
            self._parts.append(self.create_text(
                tx, self._ch // 2, text=self._text, fill=fg, font=self._font,
                anchor=anchor))
        if self._state == "disabled":
            tk.Canvas.configure(self, cursor="arrow")
        else:
            tk.Canvas.configure(self, cursor="hand2")

    def _measure(self):
        f = tkfont.Font(font=self._font)
        try:
            return f.measure(self._text) if f else len(self._text) * 11
        except Exception:
            return len(self._text) * 11

    # --- 交互 -------------------------------------------------------
    def _on_enter(self, _e=None):
        if self._state == "disabled":
            return
        self._chover = True
        self._render()

    def _on_leave(self, _e=None):
        self._chover = self._press = False
        self._render()

    def _on_press(self, _e=None):
        if self._state == "disabled":
            return
        self._press = True
        self._render()

    def _on_release(self, e=None):
        if self._state == "disabled":
            return
        was = self._press
        self._press = False
        self._render()
        inside = (e is None or (0 <= e.x <= self._cw and 0 <= e.y <= self._ch))
        if was and inside and self._cmd:
            self._cmd()

    # --- 对外 -------------------------------------------------------
    def config(self, **kw):
        redraw = False
        # 老代码会顺手传 activebackground/activeforeground（tk.Button 的习惯），
        # 这里一律丢掉：它们只代表"按下态"的旧配色，拿来判断变体会把按钮染色出错。
        kw = {k: v for k, v in kw.items()
              if k not in ("activebackground", "activeforeground",
                           "highlightbackground", "highlightcolor",
                           "relief", "bd", "borderwidth")}
        for k, v in kw.items():
            if k == "bg":
                v = str(v)
                if v == c("accent") or v == c("accent_hi"):
                    self._variant = "primary"
                elif v == c("ok_bg"):
                    self._variant, self._text_color = "soft", None
                elif v == c("bad_bg"):
                    self._variant, self._text_color = "danger", None
                elif v == c("nav"):
                    self._selected = True
                elif v == c("card") or v == c("card_hi"):
                    self._variant = "secondary"
                    self._selected = False
                redraw = True
            elif k == "fg":
                self._text_color = str(v)
                redraw = True
            elif k == "text":
                self._text = (v or "").replace("  ", " ").strip()
                redraw = True
            elif k == "state":
                self._state = "disabled" if str(v) == "disabled" else "normal"
                redraw = True
            elif k == "command":
                self._cmd = v
        if redraw:
            self._render()
        return None

    configure = config

    def repaint(self):
        tk.Canvas.configure(self, bg=c(self._bg_key))
        self._render()

    def set_selected(self, on):
        self._selected = bool(on)
        self._render()

    def set_text(self, text):
        self._text = text or ""
        self._render()


# ---------------------------------------------------------------- 导航项
class Nav(tk.Canvas):
    def __init__(self, master, text, icon, w=166, h=38, cmd=None, parent_bg="panel"):
        super().__init__(master, width=w, height=h, bd=0, highlightthickness=0,
                         bg=c(parent_bg))
        self._cw, self._ch = w, h
        self._text, self._icon, self._cmd = text, icon, cmd
        self._bg_key = parent_bg
        self._chover = False
        self._sel = False
        self._disabled = False
        self._fg_override = None
        self._img = None
        self._im = self.create_image(0, 0, anchor="nw")
        self._parts = []
        self._render()
        self.bind("<Enter>", lambda e: self._h_set(True))
        self.bind("<Leave>", lambda e: self._h_set(False))
        self.bind("<ButtonRelease-1>", lambda e: (self._cmd and not self._disabled and self._cmd()))
        register(self)

    def _h_set(self, on):
        if self._disabled:
            return
        self._chover = on
        tk.Canvas.configure(self, cursor="hand2" if on else "arrow")
        self._render()

    def _render(self):
        tk.Canvas.configure(self, bg=c(self._bg_key))
        if self._sel:
            fill, border, fg = c("nav_sel"), None, c("sel_fg", "#ffffff")
        elif self._chover:
            fill, border = c("nav_hi"), None
            fg = c(self._fg_override) if self._fg_override else c("side_text")
        else:
            fill, border = c(self._bg_key), None
            fg = c(self._fg_override) if self._fg_override else (
                c("side_dim") if self._disabled else c("side_text"))
        self._img = _photo(self._cw, self._ch, 8, fill, border, 1)
        self.itemconfigure(self._im, image=self._img)
        for p in self._parts:
            self.delete(p)
        self._parts = []
        if self._sel:
            self._parts.append(self.create_rectangle(0, 9, 3, self._ch - 9,
                                                     fill=c("accent"), outline=""))
        self._parts.extend(draw_icon(self, self._icon, 28, self._ch // 2, fg, 18, 1.7))
        self._parts.append(self.create_text(46, self._ch // 2, text=self._text, fill=fg,
                                            font=FONTS["btn"], anchor="w"))

    def config(self, **kw):
        """兼容老代码：config(bg=..., fg=..., text=...)"""
        for k, v in kw.items():
            if k == "bg":
                self._sel = (str(v) == c("nav"))
                if str(v) in (c("nav"),):
                    self._disabled = False
            elif k == "text":
                self._text = v
            elif k == "state":
                self._disabled = (str(v) == "disabled")
        self._render()

    configure = config

    def repaint(self):
        self._render()

    def set_selected(self, on):
        self._sel = bool(on)
        self._render()

    def set_disabled(self, on, text=None):
        self._disabled = bool(on)
        if text is not None:
            self._text = text
        self._render()

    def set_fg(self, key):
        """让导航文字带状态色（触摸板 开/关/失败）。"""
        self._fg_override = key
        self._render()


# ---------------------------------------------------------------- 输入框
class Field(tk.Canvas):
    def __init__(self, master, var=None, w=200, h=36, radius=8, parent_bg="card",
                 mono=True, justify="left", align="left"):
        super().__init__(master, width=w, height=h, bd=0, highlightthickness=0,
                         bg=c(parent_bg))
        self._cw, self._ch, self._r = w, h, radius
        self._bg_key = parent_bg
        self._img = None
        self._im = self.create_image(0, 0, anchor="nw")
        self._focus = False
        self.var = var if var is not None else tk.StringVar()
        self.entry = tk.Entry(self, textvariable=self.var, relief="flat", bd=0,
                              font=FONTS["mono"] if mono else FONTS["body"],
                              justify=justify, highlightthickness=0)
        self._padx = 12 if align == "left" else 8
        padx = self._padx
        self.entry.place(x=padx, y=8, width=w - padx * 2, height=h - 16)
        self.entry.bind("<FocusIn>", lambda e: self._set_focus(True))
        self.entry.bind("<FocusOut>", lambda e: self._set_focus(False))
        self._render()
        self.bind("<Configure>", self._on_cfg)
        register(self)

    def _on_cfg(self, e):
        if e.width > 8 and e.height > 8 and (e.width, e.height) != (self._cw, self._ch):
            self._cw, self._ch = e.width, e.height
            self.entry.place(x=self._padx, y=8,
                             width=max(20, self._cw - self._padx * 2),
                             height=max(12, self._ch - 16))
            self._render()

    def _set_focus(self, on):
        self._focus = on
        self._render()

    def _render(self):
        tk.Canvas.configure(self, bg=c(self._bg_key))
        border = c("accent") if self._focus else c("line")
        self._img = _photo(self._cw, self._ch, self._r, c("input", "#ffffff"), border, 1)
        self.itemconfigure(self._im, image=self._img)
        self.entry.configure(bg=c("input", "#ffffff"), fg=c("text"),
                             insertbackground=c("text"),
                             selectbackground=c("accent"), selectforeground=c("sel_fg"))

    def repaint(self):
        self._render()

    def get(self):
        return self.var.get()

    def set(self, v):
        self.var.set(v)


# ---------------------------------------------------------------- 复选框
class Check(tk.Canvas):
    def __init__(self, master, text, var, w=None, h=26, parent_bg="card", cmd=None):
        tw = len(text) * 13 + 46 if w is None else w
        super().__init__(master, width=tw, height=h, bd=0, highlightthickness=0,
                         bg=c(parent_bg))
        self._cw, self._ch = tw, h
        self._text, self._var, self._cmd = text, var, cmd
        self._bg_key = parent_bg
        self._chover = False
        self._parts = []
        self._var.trace_add("write", lambda *_: self._render())
        self.bind("<Enter>", lambda e: self._h_set(True))
        self.bind("<Leave>", lambda e: self._h_set(False))
        self.bind("<ButtonRelease-1>", self._toggle)
        tk.Canvas.configure(self, cursor="hand2")
        self._render()
        self.bind("<Configure>", self._on_cfg)
        register(self)

    def _on_cfg(self, e):
        if e.width > 8 and e.height > 8 and (e.width, e.height) != (self._cw, self._ch):
            self._cw, self._ch = e.width, e.height
            self._render()

    def _h_set(self, on):
        self._chover = on
        self._render()

    def _toggle(self, _e=None):
        self._var.set(not bool(self._var.get()))
        if self._cmd:
            self._cmd(bool(self._var.get()))

    def _render(self):
        tk.Canvas.configure(self, bg=c(self._bg_key))
        for p in self._parts:
            self.delete(p)
        self._parts = []
        on = bool(self._var.get())
        x0, y0 = 1, (self._ch - 18) // 2
        if on:
            fill, border = c("accent"), None
        else:
            fill = c("input", "#ffffff")
            border = c("accent") if self._chover else c("line")
        img = _photo(18, 18, 5, fill, border, 1)
        self._cbimg = img
        self._parts.append(self.create_image(x0, y0, anchor="nw", image=img))
        if on:
            self._parts.extend(draw_icon(self, "check", x0 + 9, y0 + 9,
                                         c("sel_fg", "#ffffff"), 16, 1.8))
        self._parts.append(self.create_text(
            x0 + 26, self._ch // 2, text=self._text, fill=c("text"),
            font=FONTS["body"], anchor="w"))

    def repaint(self):
        self._render()

    def config(self, **kw):
        if "text" in kw:
            self._text = kw["text"]
        if "state" in kw:
            st = str(kw["state"])
            tk.Canvas.configure(self, cursor="arrow" if st == "disabled" else "hand2")
            self._disabled = (st == "disabled")
        self._render()

    configure = config


# ---------------------------------------------------------------- 进度条
class Bar(tk.Canvas):
    def __init__(self, master, w, h=8, parent_bg="card", radius=4):
        super().__init__(master, width=w, height=h, bd=0, highlightthickness=0,
                         bg=c(parent_bg))
        self._cw, self._ch, self._r = w, h, radius
        self._bg_key = parent_bg
        self._ratio = 0.0
        self._track = None
        self._fill_item = None
        self._fill_img = None
        self._imgs = []
        self.repaint()
        self.bind("<Configure>", self._on_cfg)
        register(self)

    def _on_cfg(self, e):
        if e.width > 8 and e.height > 4 and (e.width, e.height) != (self._cw, self._ch):
            self._cw, self._ch = e.width, e.height
            self.repaint()

    def set(self, ratio):
        self._ratio = max(0.0, min(1.0, float(ratio)))
        self.repaint()

    def repaint(self):
        tk.Canvas.configure(self, bg=c(self._bg_key))
        self.delete("all")
        self._imgs = []
        track = _photo(self._cw, self._ch, self._r, c("line"))
        self._imgs.append(track)
        self.create_image(0, 0, anchor="nw", image=track)
        w = int(self._cw * self._ratio)
        if w >= 2:
            fill = _photo(max(w, self._ch), self._ch, self._r, c("accent"))
            self._imgs.append(fill)
            self.create_image(0, 0, anchor="nw", image=fill)


# ---------------------------------------------------------------- 小工具


def dot(cv, x, y, r, color, tags=None):
    return cv.create_oval(x - r, y - r, x + r, y + r, fill=color, outline="", tags=tags)


def hline(cv, x0, x1, y, color):
    return cv.create_line(x0, y, x1, y, fill=color)


def pill(master, text, fg_key="ok", bg_key="ok_bg", parent_bg="card", w=76, h=24):
    """小圆角标签（状态胶囊）。返回 (canvas, setter)。"""
    cv = tk.Canvas(master, width=w, height=h, bd=0, highlightthickness=0, bg=c(parent_bg))
    state = {"img": None, "text": text}

    def render():
        img = _photo(w, h, h // 2, c(bg_key), None, 1)
        cv._img = img
        cv.delete("all")
        cv.create_image(0, 0, anchor="nw", image=img)
        cv.create_text(w // 2, h // 2, text=state["text"], fill=c(fg_key),
                       font=FONTS["tiny"])
    render()
    return cv, render

class VBar(tk.Canvas):
    """细滚动条：Windows 原生 Scrollbar 不跟主题（深色下是白条），这里自绘。"""

    def __init__(self, master, target, w=6, parent_bg="card", radius=3):
        super().__init__(master, width=w, height=100, bd=0, highlightthickness=0,
                         bg=c(parent_bg))
        self._cw = w
        self._target = target
        self._radius = radius
        self._bg_key = parent_bg
        self._first, self._last = 0.0, 1.0
        self._drag = None
        self._parts = []
        self.bind("<Configure>", lambda e: self._render())
        self.bind("<Button-1>", self._down)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag", None))
        self.bind("<MouseWheel>", self._wheel)
        try:
            target.configure(yscrollcommand=self._on_scroll)
        except Exception:
            pass
        register(self)

    def _on_scroll(self, first, last):
        self._first, self._last = float(first), float(last)
        self._render()

    def _wheel(self, e):
        self._target.yview_scroll(-1 if e.delta > 0 else 1, "units")
        return "break"

    def _render(self):
        tk.Canvas.configure(self, bg=c(self._bg_key))
        for p in self._parts:
            self.delete(p)
        self._parts = []
        h = max(1, self.winfo_height())
        w = self._cw
        span = max(0.06, self._last - self._first)
        if self._last - self._first >= 0.999:
            return
        ty = int((h - 4) * self._first)
        th = max(24, int((h - 4) * span))
        if ty + th > h - 2:
            ty = h - 2 - th
        img = _photo(w, th, self._radius, c("line_hi", c("line")))
        self._thumb_img = img
        self._parts.append(self.create_image(0, max(0, ty), anchor="nw", image=img))

    def _down(self, e):
        h = max(1, self.winfo_height())
        self._drag = e.y

    def _move(self, e):
        if self._drag is None:
            return
        h = max(1, self.winfo_height())
        self._target.yview_moveto(max(0.0, min(1.0, (e.y - 12) / float(h))))


def fix_punct(text):
    """把行首的标点拉回上一行末尾，避免「、主题」这种孤字开头。"""
    BAD = "、，。；：）」』】！？…·"
    lines = text.split("\n")
    out = [lines[0]] if lines else [""]
    for ln in lines[1:]:
        while ln and ln[0] in BAD and out:
            out[-1] += ln[0]
            ln = ln[1:]
        out.append(ln)
    return "\n".join(out)
