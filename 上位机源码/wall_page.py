"""壁纸页：管板子不投屏时显示的那张图，以及图上叠的时间与日期。

之前屏保是在「TF 卡」页里顺手设的，设完就看不见了 —— 这页专门做这件事：
  · 左边一眼看到板子此刻的壁纸（从卡上 /theme/screensaver.jpg 取回来显示）
  · 从电脑选图 → 自动转成 320×240 的 JPEG → 传到卡上 → 立刻显示
  · 时间日期叠层的开关（板子没 RTC，时间靠 NTP 同步，命令来自固件 3.8.0 的 /wall）
  · 卡上已有的图片列表，双击就换成壁纸

规矩（和 TF 卡页一样）：
  · 网络操作全在后台线程，界面更新一律走 app._ui_call()，tkinter 不是线程安全的
  · 传文件/读图期间暂停投屏（stream_pause），否则两个流抢带宽会互相拖死
  · 真要让静态图留在屏上，必须停掉投屏 —— 板子收到任何一帧都会把壁纸顶掉
"""

import io as _io
import os
import tempfile
import threading
import urllib.parse
import tkinter as tk
import tkinter.font as _tkfont
from tkinter import filedialog, messagebox

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk   # noqa: F401
except Exception:                                          # 缺 PIL 时页面仍要能打开
    Image = ImageDraw = ImageFont = ImageTk = None

import ui_kit

import protocol
from sd_page import SCREEN_W, SCREEN_H, _to_screen_jpeg

WIDTH = 1030

C = {}

WALL_PATH = "/theme/screensaver.jpg"

# ---------------------------------------------------------------
# 预览用的时间叠字：位置、字号、颜色都照固件 sdWallClockOverlay() 来，
# 这样「实时画面」和壁纸页看到的就是板子上真正显示的样子。
# 固件那边是 Font6（约 36px）右下角 + efontCN_16 左下角，都带黑色描边。
# ---------------------------------------------------------------
_TIME_FONT = (r"C:\Windows\Fonts\consolab.ttf",
              r"C:\Windows\Fonts\arialbd.ttf",
              r"C:\Windows\Fonts\msyhbd.ttc")
_DATE_FONT = (r"C:\Windows\Fonts\msyh.ttc",
              r"C:\Windows\Fonts\simhei.ttf")


def _load_font(cands, size):
    from PIL import ImageFont
    for cand in cands:
        try:
            return ImageFont.truetype(cand, size)
        except Exception:
            continue
    return ImageFont.load_default()


def cover_to(img, w, h):
    """等比放大到铺满 w×h 再中心裁掉多余部分（缩略图不许拉扁）。"""
    w, h = int(w), int(h)
    if img.width == 0 or img.height == 0 or w <= 0 or h <= 0:
        return img
    r = max(w / float(img.width), h / float(img.height))
    nw, nh = max(w, int(round(img.width * r))), max(h, int(round(img.height * r)))
    im = img.resize((nw, nh), Image.LANCZOS)
    return im.crop(((nw - w) // 2, (nh - h) // 2, (nw - w) // 2 + w, (nh - h) // 2 + h))


def cover_320(img):
    """按「填满」的方式缩放到 320x240：短边顶满、长边居中裁掉。"""
    from PIL import Image
    im = img.convert("RGB")
    if im.size == (SCREEN_W, SCREEN_H):
        return im
    w, h = im.size
    if w <= 0 or h <= 0:
        return Image.new("RGB", (SCREEN_W, SCREEN_H), (0, 0, 0))
    ratio = max(SCREEN_W / float(w), SCREEN_H / float(h))
    im = im.resize((max(1, int(round(w * ratio))), max(1, int(round(h * ratio)))), Image.LANCZOS)
    left = (im.width - SCREEN_W) // 2
    top = (im.height - SCREEN_H) // 2
    return im.crop((left, top, left + SCREEN_W, top + SCREEN_H))


CLOCK_STYLES = [
    (0, "居中", "时间居中，日期在下方"),
    (1, "左上", "时间贴左上角，日期在其下"),
    (2, "左下", "时间贴左下角，日期在其下"),
    (3, "右下", "时间贴右下角，日期在其下"),
    (4, "顶部", "时间贴顶部居中，日期在其下"),
    (5, "只时间", "只显示大号时间，不显示日期"),
]
STYLE_NAMES = [n for _, n, _ in CLOCK_STYLES]


def compose_clock(img, hhmm=None, date_line=None, bat_pct=None, rssi=None, style=0):
    """按固件 4.1 的版式叠字：6 种时钟样式，坐标与 sd_card.h 一一对应。"""
    import datetime
    from PIL import ImageDraw
    im = cover_320(img)
    now = datetime.datetime.now()
    if not hhmm:
        hhmm = now.strftime("%H:%M")
    if not date_line:
        wd = "周" + "一二三四五六日"[now.weekday()]
        date_line = "%d月%d日 %s" % (now.month, now.day, wd)
    d = ImageDraw.Draw(im)
    try:
        st = int(style)
    except Exception:
        st = 0
    if st < 0 or st > 5:
        st = 0

    def put(txt, font, x, cy, anchor):
        bb = d.textbbox((0, 0), txt, font=font)
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        if anchor == "center":
            px = x - w / 2 - bb[0]
        elif anchor == "right":
            px = x - w - bb[0]
        else:
            px = x - bb[0]
        d.text((px, cy - h / 2 - bb[1]), txt, font=font, fill=(255, 255, 255),
               stroke_width=2, stroke_fill=(0, 0, 0))

    W, H = SCREEN_W, SCREEN_H
    tx, ty, tanch = W / 2, H / 2 - 8, "center"
    dx, dy, danch = W / 2, H / 2 + 32, "center"
    show_date = True
    if st == 1:
        tx, ty, tanch = 14, 34, "left";   dx, dy, danch = 14, 80, "left"
    elif st == 2:
        tx, ty, tanch = 14, H - 58, "left"; dx, dy, danch = 14, H - 22, "left"
    elif st == 3:
        tx, ty, tanch = W - 14, H - 58, "right"; dx, dy, danch = W - 14, H - 22, "right"
    elif st == 4:
        tx, ty, tanch = W / 2, 42, "center"; dx, dy, danch = W / 2, 92, "center"
    elif st == 5:
        show_date = False

    put(hhmm, _load_font(_TIME_FONT, 44), tx, ty, tanch)
    if show_date:
        put(date_line, _load_font(_DATE_FONT, 15), dx, dy, danch)

    # 右上：电量
    if bat_pct is not None:
        put("%d%%" % int(bat_pct), _load_font(_TIME_FONT, 14), W - 8, 13, "right")

    # WiFi 四格：底部版式挪右上，其余左下（与固件一致）
    if rssi is not None:
        try:
            rv = int(rssi)
        except Exception:
            rv = -100
        bars = 4 if rv >= -55 else 3 if rv >= -65 else 2 if rv >= -75 else 1
        bottom = st in (2, 3)
        bx = (W - 10 - 32) if bottom else 10
        by = 34 if bottom else H - 30
        for i in range(4):
            bh = 5 + i * 4
            x = bx + i * 8
            y = by + 16 - bh
            col = (255, 255, 255) if i < bars else (60, 60, 60)
            d.rectangle([x, y, x + 4, y + bh], fill=col, outline=(0, 0, 0))
    return im


def fetch_wall_preview(ip, hhmm=None, path=WALL_PATH, bat_pct=None, rssi=None, style=0):
    """从板子取回当前壁纸并按板子上的样子叠好时钟，返回 320x240 的 PIL 图。"""
    import urllib.request
    url = protocol.board_url(ip) + "/sd/download?path=" + urllib.parse.quote(path, safe="/")
    with urllib.request.urlopen(urllib.request.Request(url), timeout=10) as r:
        data = r.read()
    if not data:
        raise IOError("板子上这张壁纸是空的")
    from PIL import Image
    im = Image.open(_io.BytesIO(data))
    return compose_clock(im, hhmm, bat_pct=bat_pct, rssi=rssi, style=style)




def set_palette(col):
    global C
    C = dict(col)


def _c(key, default):
    return C.get(key, default)


_FK = {17: "hero", 15: "h1", 12: "h2", 11: "h1", 10: "body", 9: "small", 8: "tiny"}


def _font(size, bold=False):
    k = _FK.get(int(size), "body")
    f = ui_kit.FONTS.get(k, ui_kit.FONTS["body"])
    if bold and (len(f) < 3 or f[2] != "bold"):
        return (f[0], f[1], "bold")
    return f


def _wrap(text, px, font):
    f = _tkfont.Font(font=font)
    out, cur = [], ""
    for ch in text:
        if cur and f.measure(cur + ch) > px:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return ui_kit.fix_punct("\n".join(out))


_IMG_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".webp")


class WallPage(tk.Frame):
    def __init__(self, master, app=None):
        bg = _c("win", "#0a0e15")
        super().__init__(master, bg=bg)
        self.configure(bg=bg)
        self.app = app
        self.busy = False
        self._photo = None        # 必须留引用，否则图片被 GC 掉显示空白
        self._state = None        # 板子回的壁纸状态 dict
        self._album_files = []    # 卡上可选作壁纸的图片（/theme + /album）
        self._tiles = []          # 底部缩略图格子（Card 实例）
        self._page = 0            # 缩略图翻到第几页
        self._thumbs = {}         # path -> (PIL 原图 bytes)
        self._photos = {}         # path -> ImageTk 引用（防 GC）
        self._build()
        self.after(220, self.refresh)

    # ---------- 小工具 ----------
    def _label(self, parent, text, x, y, w, h=22, size=10, bold=False,
               fg=None, bg=None, anchor="w"):
        lb = tk.Label(parent, text=text, font=_font(size, bold),
                      bg=bg or _c("win", "#0a0e15"),
                      fg=fg or _c("text", "#e6edf3"),
                      anchor=anchor, justify="left")
        lb.place(x=x, y=y, width=w, height=h)
        return lb

    def _button(self, parent, text, x, y, w, h, cmd, primary=False, icon=None):
        b = ui_kit.Btn(parent, text, w=w, h=h, cmd=cmd,
                       variant=("primary" if primary else "secondary"),
                       parent_bg=("win" if parent is self else "card"), icon=icon)
        b.place(x=x, y=y, width=w, height=h)
        return b

    def _board_ip(self):
        try:
            v = (self.app.ip_var.get() or "").strip()
        except Exception:
            v = ""
        if v and v != "自动发现":
            return v
        return getattr(self.app, "board_ip", None)

    def _set_state(self, text, kind="dim"):
        col = _c("dim", "#8b98a9")
        if kind == "ok":
            col = _c("ok", "#3fb950")
        elif kind == "warn":
            col = _c("warn", "#d29922")
        elif kind == "bad":
            col = _c("bad", "#f85149")
        try:
            self.lbl_state.config(text=text, fg=col)
        except Exception:
            pass

    def _ui(self, fn):
        # 不要在这里调 winfo_exists()：那是 Tk 调用，后台线程里会抛异常被吞掉，
        # 表现为界面一直停在"正在读…"。入队后由主线程先判断页面还在不在，
        # 不在就丢掉这批结果（页面已被关掉/换肤重建），否则会往死控件写而报
        # TclError: invalid command name，整段 _apply 就废了。
        def guarded():
            try:
                if not self.winfo_exists():
                    return
            except Exception:
                return
            try:
                fn()
            except tk.TclError:
                pass

        if self.app is not None and hasattr(self.app, "_ui_call"):
            self.app._ui_call(guarded)
        else:
            guarded()

    def _pause_stream(self, on):
        fn = getattr(getattr(self, "app", None), "stream_pause", None)
        if callable(fn):
            try:
                fn(on)
            except Exception:
                pass

    def _streaming_now(self):
        return bool(getattr(getattr(self, "app", None), "streamer", None))

    def _stop_stream_for_wall(self):
        """板子收到任何一帧都会把壁纸顶掉，所以上壁纸前必须真停投屏。"""
        if not self._streaming_now():
            return False
        try:
            self.app.on_stop()
        except Exception:
            return False
        return True

    # ---------- 页面 ----------
    def _build(self):
        self._label(self, "壁纸与时钟", 24, 16, w=340, h=44, size=17, bold=True,
                    fg=_c("title", "#f2f6fb"))
        self._label(self,
                    "板子不投屏时显示的那张图，可以叠上时间和日期，像锁屏一样。时钟有 6 种版式可选。",
                    26, 64, w=960, h=24, size=10, fg=_c("dim", "#8b98a9"))

        # ===== 左：当前壁纸预览 =====
        prev = ui_kit.Card(self, 470, 372, radius=12, fill="card", border="line",
                           parent_bg="win")
        prev.place(x=24, y=104, width=470, height=372)
        self.card_prev = prev
        tk.Frame(prev, bg=_c("accent", "#2d7ff9")).place(x=0, y=18, width=3, height=20)
        self._label(prev, "板子上此刻的壁纸", 16, 10, w=300, h=24, size=10, bold=True,
                    bg=_c("card", "#141b26"))
        self.lbl_prev_size = self._label(prev, "", 300, 10, w=154, h=24, size=9,
                                         fg=_c("dim", "#8b98a9"),
                                         bg=_c("card", "#141b26"), anchor="e")
        self.lbl_prev = tk.Label(prev, text="还没有取到壁纸", font=_font(9),
                                 bg=_c("input", "#070b11"),
                                 fg=_c("dim", "#8b98a9"))
        self.lbl_prev.place(x=16, y=42, width=438, height=284)
        self.lbl_prev_hint = self._label(prev, "屏保文件：/theme/screensaver.jpg",
                                         16, 336, w=438, h=22, size=9,
                                         fg=_c("dim", "#8b98a9"),
                                         bg=_c("card", "#141b26"))

        # ===== 右：状态与按钮 =====
        info = ui_kit.Card(self, 496, 372, radius=12, fill="card", border="line",
                           parent_bg="win")
        info.place(x=510, y=104, width=496, height=372)
        self.card_info = info
        self._label(info, "板子这边", 16, 10, w=300, h=24, size=10, bold=True,
                    bg=_c("card", "#141b26"))
        self.lbl_mode = self._label(info, "壁纸模式：—", 16, 44, w=300, h=24, size=10,
                                    bg=_c("card", "#141b26"))
        self.lbl_clock = self._label(info, "时间日期：—", 16, 72, w=300, h=24, size=10,
                                     bg=_c("card", "#141b26"))
        self.lbl_now = self._label(info, "板子时间：—", 16, 100, w=460, h=24, size=10,
                                   fg=_c("dim", "#8b98a9"), bg=_c("card", "#141b26"))
        ui_kit.hline(info, 16, 480, 138, _c("line", "#26313f"))

        self.btn_pick = self._button(info, "从电脑选图…", 16, 150, 196, 40,
                                     self._pick_image, primary=True, icon="upload")
        self.btn_show = self._button(info, "立即显示", 220, 150, 132, 40,
                                     self._show_now, icon="display")
        self.var_clock = tk.BooleanVar(value=True)
        self.cb_clock = ui_kit.Check(info, "显示时间与日期", self.var_clock, w=260, h=34,
                                     parent_bg="card", cmd=self._toggle_clock)
        # 时钟版式：一排小按钮直接点，不用下拉菜单（菜单在有些机器上会弹到窗口后面，
        # 而且要多点一次；这里一按即切，当前用的那种高亮）。
        self._style = 0
        self.style_chips = []
        _cx = 16
        for _i, _n, _d in CLOCK_STYLES:
            _w = 74 if _i == 5 else 56
            b = ui_kit.Btn(info, _n, w=_w, h=32, cmd=lambda i=_i: self._pick_style(i),
                           variant="secondary", parent_bg="card", font="small", pad=6)
            b.place(x=_cx, y=190, width=_w, height=32)
            self.style_chips.append(b)
            _cx += _w + 6

        self.cb_clock.place(x=16, y=228, width=260, height=34)
        self.btn_clear = self._button(info, "退出壁纸模式", 16, 270, 156, 38,
                                      self._clear_wall, icon="trash")
        self.btn_refresh = self._button(info, "刷新", 180, 270, 104, 38,
                                        self.refresh, icon="refresh")

        tip = _wrap("时间靠联网同步（时区 +8），刚上电半分钟显示「时间同步中」。"
                    "设了壁纸会停掉投屏，否则每帧都把它盖掉。", 452, _font(9))
        self.lbl_info_tip = self._label(info, tip, 16, 316, w=460,
                                        h=(tip.count("\n") + 1) * ui_kit.line_h("small"),
                                        size=9, fg=_c("dim", "#8b98a9"),
                                        bg=_c("card", "#141b26"), anchor="nw")

        # ===== 下：卡上的图片 =====
        box = ui_kit.Card(self, 982, 220, radius=12, fill="card", border="line",
                          parent_bg="win")
        box.place(x=24, y=492, width=982, height=200)
        self.card_box = box
        self._label(box, "卡上的图片", 16, 10, w=190, h=24, size=10, bold=True,
                    bg=_c("card", "#141b26"))
        # 一眼看到卡上有些什么：总数 + 屏保 / 相册 各几张
        self.lbl_box_count = self._label(box, "还没读到", 214, 10, w=420, h=24,
                                         size=9, fg=_c("dim", "#8b98a9"),
                                         bg=_c("card", "#141b26"))
        self.btn_pprev = self._button(box, "◀", 700, 8, 32, 28, self._page_prev)
        self.lbl_page = self._label(box, "1 / 1", 740, 8, w=70, h=28, size=9,
                                    fg=_c("dim", "#8b98a9"),
                                    bg=_c("card", "#141b26"), anchor="center")
        self.btn_pnext = self._button(box, "▶", 818, 8, 32, 28, self._page_next)
        self.lbl_box_pick = self._label(box, "点一张就换上去", 544, 10, w=260, h=24,
                                        size=9, fg=_c("dim", "#8b98a9"),
                                        bg=_c("card", "#141b26"), anchor="e")

        # ===== 状态行 =====
        self.lbl_state = self._label(self, "", 24, 704, w=982, h=24, size=10,
                                     fg=_c("dim", "#8b98a9"))
        self.on_resize(max(1030, self.winfo_width()), max(820, self.winfo_height()))

    # ---------- 跟随窗口拉伸 ----------
    def on_resize(self, w, h):
        try:
            cw = max(680, w - 48)
            prev_w = 470
            info_x = 24 + prev_w + 16
            info_w = max(320, cw - prev_w - 16)

            self.card_prev.place(x=24, y=104, width=prev_w, height=372)
            self.lbl_prev.place(x=16, y=42, width=prev_w - 32, height=284)
            self.lbl_prev_size.place(x=prev_w - 16 - 154, y=10, width=154, height=24)
            self.lbl_prev_hint.place(x=16, y=336, width=prev_w - 32, height=22)

            self.card_info.place(x=info_x, y=104, width=info_w, height=372)
            ui_kit.hline(self.card_info, 16, info_w - 16, 138, _c("line", "#26313f"))
            self.lbl_info_tip.place(x=16, y=316, width=info_w - 32,
                                    height=self.lbl_info_tip.winfo_reqheight() or 46)

            bh = max(200, h - 492 - 136)
            self.card_box.place(x=24, y=492, width=cw, height=bh)
            # 表头：标题 / 统计 / 翻页（都从右边反算，窗口拉宽不会挤在一起）
            x_next = cw - 16 - 32
            x_page = x_next - 8 - 70
            x_prev = x_page - 8 - 32
            self.btn_pnext.place(x=x_next, y=8, width=32, height=28)
            self.lbl_page.place(x=x_page, y=8, width=70, height=28)
            self.btn_pprev.place(x=x_prev, y=8, width=32, height=28)
            x_pick = x_prev - 12
            self.lbl_box_pick.place(x=max(360, x_pick - 260), y=10, width=260, height=24)
            self.lbl_box_count.place(x=214, y=10,
                                     width=max(140, x_pick - 260 - 20 - 214), height=24)
            self._grid_area = (16, 44, cw - 32, bh - 44 - 12)
            self._render_tiles()
            self.lbl_state.place(x=24, y=492 + bh + 12, width=cw, height=24)
        except Exception:
            pass

    # ---------- 卡上图片：缩略图网格 ----------
    def _grid_geom(self):
        """算网格能放几列几行（都在卡片内，不会溢出，audit 才过）。"""
        gx, gy, gw, gh = getattr(self, "_grid_area", (16, 44, 900, 180))
        tw, th, gap = 176, 132, 10
        cols = max(1, (gw + gap) // (tw + gap))
        rows = max(1, (gh + gap) // (th + gap))
        return gx, gy, gw, gh, tw, th, gap, cols, rows

    def _badge_of(self, path):
        return ("屏保", "accent") if path.startswith("/theme/") else ("相册", "warn")

    def _render_tiles(self):
        for t in self._tiles:
            try:
                t.destroy()
            except Exception:
                pass
        self._tiles = []
        gx, gy, gw, gh, tw, th, gap, cols, rows = self._grid_geom()
        files = self._album_files
        per = cols * rows
        pages = max(1, (len(files) + per - 1) // per)
        if self._page >= pages:
            self._page = pages - 1
        if self._page < 0:
            self._page = 0
        try:
            self.lbl_page.config(text="%d / %d" % (self._page + 1, pages))
        except Exception:
            pass
        n_sc = sum(1 for f in files if f.startswith("/theme/"))
        n_al = len(files) - n_sc
        try:
            self.lbl_box_count.config(
                text=("共 %d 张 · 屏保 %d · 相册 %d" % (len(files), n_sc, n_al))
                if files else "卡上还没有图片")
        except Exception:
            pass
        try:
            self.btn_pprev.config(state=("normal" if self._page > 0 else "disabled"))
            self.btn_pnext.config(state=("normal" if self._page < pages - 1 else "disabled"))
        except Exception:
            pass
        if not files:
            # 空态放正中，别贴在左上角（一张大空卡上一行小字很难看）
            lb = self._label(self.card_box,
                             "还没有图片。\n用上面的「从电脑选图…」，或者「加入相册」一次加好几张。",
                             gx, gy + max(0, gh // 2 - 34), w=max(300, gw), h=68, size=10,
                             fg=_c("dim", "#8b98a9"), bg=_c("card", "#141b26"),
                             anchor="center")
            self._tiles.append(lb)
            return
        start = self._page * per
        for i, path in enumerate(files[start:start + per]):
            r, c = divmod(i, cols)
            x = gx + c * (tw + gap)
            y = gy + r * (th + gap)
            tile = ui_kit.Card(self.card_box, tw, th, radius=10, fill="input",
                               border="line", parent_bg="card")
            tile.place(x=x, y=y, width=tw, height=th)
            badge, bkey = self._badge_of(path)
            tk.Label(tile, text=badge, font=_font(8, True), bg=_c("input", "#070b11"),
                     fg=_c(bkey, "#3fb950"), anchor="e").place(
                x=tw - 8 - 56, y=6, width=56, height=18)
            img_lb = tk.Label(tile, text="…", font=_font(8), bg=_c("input", "#070b11"),
                              fg=_c("dim", "#8b98a9"))
            img_lb.place(x=8, y=24, width=tw - 16, height=th - 24 - 30)
            name = os.path.basename(path)
            if len(name) > 22:
                name = name[:20] + "…"
            name_lb = tk.Label(tile, text=name, font=_font(8), bg=_c("input", "#070b11"),
                               fg=_c("text", "#e6edf3"), anchor="w")
            name_lb.place(x=8, y=th - 28, width=tw - 16, height=20)
            for w in (tile, img_lb, name_lb):
                w.configure(cursor="hand2")
                w.bind("<Button-1>", lambda e, p=path: self._pick_tile(p))
            tile._img_lb = img_lb
            tile._path = path
            self._tiles.append(tile)
            ph = self._photos.get(path)
            if ph is not None:
                img_lb.config(image=ph, text="")
        self._load_thumbs()

    def _page_prev(self):
        if self._page > 0:
            self._page -= 1
            self._render_tiles()

    def _page_next(self):
        self._page += 1
        self._render_tiles()

    def _load_thumbs(self):
        """把还没取过的图上取回来做缩略图（后台，一张一张回填）。"""
        ip = self._board_ip()
        busy = getattr(self, "_loading", None)
        if busy is None:
            busy = self._loading = set()
        lack = [p for p in self._album_files
                if p not in self._thumbs and p not in busy]
        if not ip or not lack:
            return
        busy.update(lack)

        def work():
            sd = protocol.SdCard(ip)
            for p in lack:
                tmp = os.path.join(tempfile.gettempdir(),
                                   "wallthumb_%d.jpg" % (abs(hash(p)) % 99999))
                try:
                    sd.download(p, tmp)
                    with open(tmp, "rb") as fh:
                        data = fh.read()
                except Exception:
                    data = None
                if data:
                    self._thumbs[p] = data
                    self._ui(lambda pp=p, dd=data: self._set_thumb(pp, dd))

        threading.Thread(target=work, daemon=True).start()

    def _set_thumb(self, path, data):
        gx, gy, gw, gh, tw, th, gap, cols, rows = self._grid_geom()
        try:
            from PIL import Image, ImageTk
            im = Image.open(_io.BytesIO(data)).convert("RGB")
            im = cover_to(im, tw - 16, th - 24 - 30)
            ph = ImageTk.PhotoImage(im, master=self)
            self._photos[path] = ph
        except Exception:
            return
        for t in self._tiles:
            if getattr(t, "_path", None) == path:
                try:
                    t._img_lb.config(image=ph, text="")
                except Exception:
                    pass

    def _pick_tile(self, path):
        self._set_state("正在把 %s 换上去…" % os.path.basename(path), "dim")
        self._wall_apply(path)

    # ---------- 读状态 + 取预览图 ----------
    def refresh(self):
        if self.busy:
            return
        ip = self._board_ip()
        if not ip:
            self._set_state("还没找到板子 —— 先在左边「连接与投屏」里点「查找板子」", "warn")
            return
        self.busy = True
        self._set_state("正在读板子的壁纸状态…", "dim")

        def work():
            sd = protocol.SdCard(ip)
            st, files, img, err = None, [], None, None
            try:
                st = sd.wall_state()
            except Exception as exc:
                err = "%s: %s" % (type(exc).__name__, exc)
            # 卡上图片：/theme 与 /album 里能当壁纸的
            for d in ("/theme", "/album"):
                try:
                    data = sd.listdir(d)
                except Exception:
                    continue
                for f in (data or {}).get("files") or []:
                    nm = f.get("name") or ""
                    if not f.get("dir") and nm.lower().endswith(_IMG_EXT):
                        files.append(d.rstrip("/") + "/" + nm)
            # 预览图：先按固件记住的路径取，取不到再退回默认屏保
            cand = []
            if st and st.get("path"):
                cand.append(st["path"])
            if WALL_PATH not in cand:
                cand.append(WALL_PATH)
            for p in cand:
                tmp = os.path.join(tempfile.gettempdir(), "wall_prev.jpg")
                try:
                    sd.download(p, tmp)
                    with open(tmp, "rb") as fh:
                        img = fh.read()
                    break
                except Exception:
                    img = None
            self._ui(lambda: self._apply(st, files, img, err))

        threading.Thread(target=work, daemon=True).start()

    def _apply(self, st, files, img, err):
        try:
            self._apply1(st, files, img, err)
        except tk.TclError:
            pass

    def _apply1(self, st, files, img, err):
        self.busy = False
        # 预览要跟板子一致：壁纸模式开着且时钟开着时，叠上时间日期
        self._clk_on = bool((st or {}).get("clock")) if st else False
        self._clk_now = (st or {}).get("now") if st else None
        st_style = (st or {}).get("style") if st else None
        if st_style is not None:
            self._style = max(0, min(5, int(st_style)))
        self._paint_style_chips()
        self._bat_pct = ((st or {}).get("batPct") if (st or {}).get("bat") else None)
        self._rssi = (st or {}).get("rssi")
        if err and not st:
            self._set_state("板子连不上（%s）" % err, "bad")
        elif st is None:
            self._set_state("这版固件还没有壁纸接口（刷到 3.8.0 就有了）", "warn")
        else:
            on = "开着" if st.get("on") else "没开"
            self.lbl_mode.config(text="壁纸模式：" + on,
                                 fg=_c("ok", "#3fb950") if st.get("on") else _c("dim", "#8b98a9"))
            clk = "开" if st.get("clock") else "关"
            self.lbl_clock.config(text="时间日期：" + clk)
            if st.get("synced"):
                self.lbl_now.config(text="板子时间：%s（已同步）" % (st.get("now") or "—"),
                                    fg=_c("text", "#e6edf3"))
            else:
                self.lbl_now.config(text="板子时间：还没同步上（刚上电要等半分钟）",
                                    fg=_c("warn", "#d29922"))
            try:
                self.var_clock.set(bool(st.get("clock")))
            except Exception:
                pass
            self._set_state("就绪：卡上有 %d 张图可以当壁纸" % len(files), "ok")

        self._album_files = list(files or [])
        self._page = 0
        self._render_tiles()
        self._show_image(img)

    def _show_image(self, data):
        if not data:
            self.lbl_prev.config(image="", text="卡上还没有壁纸\n可以点右边「从电脑选图…」",
                                 fg=_c("dim", "#8b98a9"))
            self._photo = None
            self.lbl_prev_size.config(text="")
            return
        try:
            from PIL import Image, ImageTk
            im = Image.open(_io.BytesIO(data))
            im = im.convert("RGB")
            raw_size = "%d × %d" % (im.width, im.height)
            if getattr(self, "_clk_on", False):
                # 板子上是「铺满 + 右下角时间 + 左下角日期」，预览也照这个合成
                im = compose_clock(im, getattr(self, "_clk_now", None),
                                   bat_pct=getattr(self, "_bat_pct", None),
                                   rssi=getattr(self, "_rssi", None),
                                   style=getattr(self, "_style", 0))
                self.lbl_prev_size.config(
                    text="屏上 320 × 240" if raw_size == "320 × 240"
                    else "屏上 320 × 240，原图 %s" % raw_size)
            else:
                self.lbl_prev_size.config(text=raw_size)
            w = max(160, self.lbl_prev.winfo_width() or 438)
            hh = max(120, self.lbl_prev.winfo_height() or 314)
            im.thumbnail((w, hh), Image.LANCZOS)
            self._photo = ImageTk.PhotoImage(im, master=self)
            self.lbl_prev.config(image=self._photo, text="")
        except Exception as exc:
            self.lbl_prev.config(image="", text="预览打不开：%s" % exc,
                                 fg=_c("bad", "#f85149"))
            self._photo = None

    # ---------- 动作 ----------
    def _pick_image(self):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子再换壁纸", "warn")
            return
        p = filedialog.askopenfilename(
            parent=self, title="选一张图当壁纸",
            filetypes=[("图片", "*.jpg *.jpeg *.png *.bmp *.webp"), ("所有文件", "*.*")])
        if not p:
            return
        was_stream = self._stop_stream_for_wall()
        self._set_state("正在转码并上传…", "dim")
        self.btn_pick.config(state="disabled")

        def work():
            tmp = os.path.join(tempfile.gettempdir(), "wall_new.jpg")
            err = None
            try:
                _to_screen_jpeg(p, tmp)
            except Exception as exc:
                err = "这张图打不开：%s" % exc
            if not err:
                self._pause_stream(True)
                try:
                    sd = protocol.SdCard(ip)
                    sd.upload(tmp, WALL_PATH)
                    r = sd.wall(show=True)
                    ok = bool(r.get("ok"))
                except Exception as exc:
                    ok, err = False, "%s: %s" % (type(exc).__name__, exc)
                finally:
                    self._pause_stream(False)
            else:
                ok = False
            self._ui(lambda: self._after_pick(ok, err, was_stream))

        threading.Thread(target=work, daemon=True).start()

    def _after_pick(self, ok, err, was_stream):
        self.btn_pick.config(state="normal")
        if ok:
            self._set_state("换好了" + ("（投屏已停，想恢复就点「开始投屏」）" if was_stream else ""), "ok")
            self.after(150, self.refresh)
        else:
            self._set_state("没换成：%s" % (err or "板子没受理"), "bad")

    def _show_now(self):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        was_stream = self._stop_stream_for_wall()
        path = (self._state or {}).get("path") if self._state else None
        self._set_state("正在让板子显示壁纸…", "dim")

        def work():
            self._pause_stream(True)
            try:
                r = protocol.SdCard(ip).wall(show=True)
                ok, msg = bool(r.get("ok")), r.get("error")
            except Exception as exc:
                ok, msg = False, "%s: %s" % (type(exc).__name__, exc)
            finally:
                self._pause_stream(False)
            self._ui(lambda: self._after_show(ok, msg, was_stream))

        threading.Thread(target=work, daemon=True).start()

    def _after_show(self, ok, msg, was_stream):
        if ok:
            self._set_state("壁纸已上屏" + ("（投屏已停）" if was_stream else ""), "ok")
            self.after(150, self.refresh)
        else:
            self._set_state("没显示出来：%s" % (msg or "板子没受理"), "bad")

    def _toggle_clock(self):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        want = bool(self.var_clock.get())
        self._set_state("正在%s时间日期…" % ("打开" if want else "关掉"), "dim")

        def work():
            try:
                r = protocol.SdCard(ip).wall(clock=want, show=(True if want else None))
                ok, msg = bool(r.get("ok")), r.get("error")
            except Exception as exc:
                ok, msg = False, "%s: %s" % (type(exc).__name__, exc)
            self._ui(lambda: self._after_clock(ok, msg, want))

        threading.Thread(target=work, daemon=True).start()

    # ---------- 时钟样式 ----------
    def _paint_style_chips(self):
        """当前用的那种版式高亮成主色，其余回到普通样式。"""
        for i, b in enumerate(getattr(self, "style_chips", [])):
            try:
                if i == self._style:
                    b.config(bg=_c("accent", "#2d7ff9"), fg="#ffffff")
                else:
                    b.config(bg=_c("card", "#141b26"), fg=_c("text", "#e6edf3"))
            except Exception:
                pass

    def _pick_style(self, idx):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        self._set_state("正在切换时钟样式：%s…" % STYLE_NAMES[idx], "dim")

        def work():
            try:
                r = protocol.SdCard(ip).wall(style=idx, show=True)
                ok, msg = bool(r.get("ok")), r.get("error")
            except Exception as exc:
                ok, msg = False, "%s: %s" % (type(exc).__name__, exc)
            self._ui(lambda: self._after_style(ok, msg, idx))

        threading.Thread(target=work, daemon=True).start()

    def _after_style(self, ok, msg, idx):
        if ok:
            self._style = idx
            self._paint_style_chips()
            self._set_state("时钟样式换成「%s」了" % STYLE_NAMES[idx], "ok")
            self.after(200, self.refresh)
        else:
            self._set_state("没切成：%s" % (msg or "板子没受理"), "bad")

    def _after_clock(self, ok, msg, want):
        if ok:
            self._set_state(("时间日期叠层已打开" if want else "时间日期叠层已关闭"), "ok")
            self.after(200, self.refresh)
        else:
            self.var_clock.set(not want)
            self._set_state("没切成：%s" % (msg or "板子没受理"), "bad")

    def _clear_wall(self):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        if not messagebox.askyesno(
                "退出壁纸模式",
                "板子会退出壁纸、不再显示这张图（卡上的文件不删）。\n\n继续？",
                parent=self):
            return
        self._set_state("正在退出壁纸模式…", "dim")

        def work():
            self._pause_stream(True)
            try:
                r = protocol.SdCard(ip).wall(show=False)
                ok, msg = bool(r.get("ok")), r.get("error")
            except Exception as exc:
                ok, msg = False, "%s: %s" % (type(exc).__name__, exc)
            finally:
                self._pause_stream(False)
            self._ui(lambda: self._after_clear(ok, msg))

        threading.Thread(target=work, daemon=True).start()

    def _after_clear(self, ok, msg):
        if ok:
            self._set_state("已退出壁纸模式（卡上的图还在）", "ok")
            self.after(150, self.refresh)
        else:
            self._set_state("没退出来：%s" % (msg or "板子没受理"), "bad")

    def _wall_apply(self, path):
        """把卡上的某张图立刻当壁纸上屏（板子直接从卡上读，不用上传）。"""
        ip = self._board_ip()
        if not ip:
            self._set_state("还没找到板子", "warn")
            return
        was_stream = self._stop_stream_for_wall()

        def work():
            self._pause_stream(True)
            try:
                r = protocol.SdCard(ip).wall(show=True, path=path)
                ok, msg = bool(r.get("ok")), r.get("error")
            except Exception as exc:
                ok, msg = False, "%s: %s" % (type(exc).__name__, exc)
            finally:
                self._pause_stream(False)
            self._ui(lambda: self._after_card_pick(ok, msg, path, was_stream))

        threading.Thread(target=work, daemon=True).start()

    def _after_card_pick(self, ok, msg, path, was_stream):
        if ok:
            self._state = dict(self._state or {}, path=path)
            self._set_state("已换成 %s%s" % (os.path.basename(path),
                                            "（投屏已停）" if was_stream else ""), "ok")
            self.after(150, self.refresh)
        else:
            self._set_state("没换成功：%s" % (msg or "这张图打不开"), "bad")


__all__ = ["WallPage", "set_palette", "WIDTH", "SCREEN_W", "SCREEN_H"]