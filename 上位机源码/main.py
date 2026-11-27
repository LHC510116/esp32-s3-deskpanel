"""ESP32-S3 无线桌面显示器 · 电脑端（自制版 v2.1）

照原软件界面重画，源码全在自己手里，要改哪儿改哪儿。

这一版补齐的功能：
  · 系统托盘（右键开始/停止/触摸板/显示窗口/退出）
  · 关闭窗口 = 收进托盘，不退出
  · 随 Windows 自启 / 开机隐藏到托盘
  · 硬件监控：CPU / GPU（RTX 独显）/ 内存 / 磁盘 / 温度
  · 自适应画质：网络吃紧自动降 JPEG 质量保帧率
  · 主题：可以换「电脑状态」页的背景图
  · 实时桌面按「完整装进 320x240」缩放，不裁边不变形

运行：pythonw main.py [--auto] [--min]
"""

import ctypes
import ctypes.wintypes as wt
import functools
import io
import json
import os
import socket
import subprocess
import sys
import threading
import queue
import time
import tkinter as tk
import winreg
from tkinter import filedialog, messagebox

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import psutil
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

from capture import ScreenCapture
import protocol
from protocol import HidSwitch, Streamer, discover, discover_from_connections
import theme_render as TR
import theme_editor
import flash_page
import help_page
import sd_page
import wall_page
import ui_kit

if getattr(sys, "frozen", False):
    HERE = os.path.dirname(os.path.abspath(sys.executable))
    RES = getattr(sys, "_MEIPASS", HERE)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    RES = HERE
CONFIG_PATH = os.path.join(HERE, "config.json")
LOG_DIR = os.path.join(HERE, "logs")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ESP32S3Display"

APP_TITLE = "ESP32-S3 副屏 v5.6"

# ---------------------------------------------------------------- 配色
# 深色侧栏 + 亮色内容区（Linear / Slack 那类布局）。所有颜色只在这里定义：
# 换外观 = 换一整张色板，控件按 ui_kit.set_palette 自己重画。
# 每个键的取值在深浅两套里都不重复，apply_look 才能安全地按「旧色→新色」重刷。
THEMES = {
    "dark": dict(
        win="#0c1119", panel="#070b11", card="#141c27", card_hi="#1a2331",
        input="#101822", line="#232f3f", line_hi="#33435c",
        text="#dfe7f2", dim="#94a5ba",
        title="#f3f8ff", accent="#3b78f5", accent_hi="#5b90ff",
        accent_soft="#15233a", nav="#22314a", nav_sel="#2a5fd6",
        nav_hi="#161f2b", stop="#1b2430", stop_hi="#232e3d",
        ok="#3ecf8e", warn="#dda24a", bad="#ff7b72",
        ok_bg="#10281f", bad_bg="#2a1416", canvas="#05080d", sel_fg="#ffffff",
        side_text="#e6edf6", side_dim="#7f8ea3", side_line="#141b26",
    ),
    "light": dict(
        win="#eef1f6", panel="#f7f9fd", card="#ffffff", card_hi="#f4f7fc",
        input="#fbfcfe", line="#dde4ee", line_hi="#c3cfdf",
        text="#1b2432", dim="#5c6b80",
        title="#0d1520", accent="#2f6bf0", accent_hi="#1d55d0",
        accent_soft="#e8efff", nav="#34455f", nav_sel="#2a5fd6",
        nav_hi="#e7edf7", stop="#e9eef4", stop_hi="#dee5ee",
        ok="#0e7a5f", warn="#9a6100", bad="#c0392b",
        ok_bg="#e6f6ef", bad_bg="#fdeceb", canvas="#0b0f16", sel_fg="#ffffff",
        side_text="#33415a", side_dim="#7b8798", side_line="#dfe6f1",
    ),
}

COL = dict(THEMES["dark"])
NO_MAP = ("sel_fg",)      # 选中态恒用白字，不参与颜色映射


def _sync_names():
    """把 COL 同步到 C_XXX 这组老名字（还有几处代码在用）。"""
    g = globals()
    for k in COL:
        g["C_" + k.upper()] = COL[k]


_sync_names()
ui_kit.set_palette(COL)

F_TITLE = ("Microsoft YaHei UI", 19, "bold")
F_H = ("Microsoft YaHei UI", 12, "bold")
F_BODY = ("Microsoft YaHei UI", 10)
F_SMALL = ("Microsoft YaHei UI", 9)
F_TINY = ("Microsoft YaHei UI", 8)
F_MONO = ("Consolas", 9)
F_NUM = ("Microsoft YaHei UI", 19, "bold")

# 顺序就是界面上的从左到右：最常用的放最前（用户 2026-11-27 指定）
MODES = [
    ("wallclock", "壁纸 + 时钟"),
    ("status", "电脑状态"),
    ("overlay", "桌面 + 状态叠加"),
]

DEFAULT_CONFIG = {
    "ip": "",
    "fps": 8,
    "quality": 50,
    "hid_on": False,
    "mode": "overlay",
    "autostart": False,
    "tray": False,
    "autoconnect": True,
    "invert": False,
    "adaptive": True,
    "theme_bg": "",
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------- 系统信息 ----------------
class SysInfo:
    def __init__(self):
        self.gpu = {"name": "—", "temp": None, "util": None, "mem": None, "mem_total": None}
        self.gpu_ts = 0.0
        self.cpu_temp = None
        self.temp_ts = 0.0
        # 采样节流：板子每秒渲染 8~10 帧，如果每帧都问一次 CPU，
        # psutil 每次都只统计「距上次调用」的极短区间，数字会剧烈乱跳。
        # 固定 1 秒真采一次，中间一律返回缓存值 —— 板子和界面读的是同一个数，自然同步。
        self.SAMPLE_MS = 1000
        self._cv = {}          # 缓存值
        self._cts = {}         # 缓存时间
        self._cpu_ema = None   # CPU 平滑值

    def _cached(self, key, fn):
        now = time.time() * 1000.0
        if now - self._cts.get(key, 0.0) < self.SAMPLE_MS and key in self._cv:
            return self._cv[key]
        v = fn()
        self._cv[key] = v
        self._cts[key] = now
        return v

    # --- CPU / 内存 / 磁盘 ---
    def gpu_peek(self):
        """只给最近一次结果，绝不触发取数。
        推流线程每帧都读 GPU 的话，nvidia-smi 会稳定占掉 60~350 毫秒，
        帧率直接腰斩；界面那边每 600 毫秒刷一次，数值一样新。"""
        return self.gpu

    def temp_peek(self):
        return self.cpu_temp

    def cpu(self):
        # 平滑只做在「真采样」那一刻，不是每次读取都做 ——
        # 否则一帧读一次会把 EMA 反复拉向同一个值，数字仍在小幅抖动。
        # 这样每秒最多变一次，和界面上的数字完全同步。
        return self._cached("cpu", self._cpu_sample)

    def _cpu_sample(self):
        raw = float(psutil.cpu_percent(interval=None))
        if self._cpu_ema is None:
            self._cpu_ema = raw
        else:
            self._cpu_ema = 0.6 * raw + 0.4 * self._cpu_ema
        return round(self._cpu_ema, 1)

    def memory(self):
        def _m():
            m = psutil.virtual_memory()
            return m.used / (1024 ** 3), m.total / (1024 ** 3), m.percent
        return self._cached("mem", _m)

    def disk(self):
        # 兼容旧调用：返回所有固定盘合计
        ds = self.disks()
        if not ds:
            return 0.0, 0.0, 0.0
        total = sum(d["total"] for d in ds)
        used = sum(d["used"] for d in ds)
        return (total - used), total, (used / total * 100.0 if total else 0.0)

    def disks(self):
        """自动枚举所有固定硬盘（U 盘/光驱不算）。"""
        return self._cached("disks", self._disks_real)

    def _disks_real(self):
        out = []
        try:
            parts = psutil.disk_partitions(all=False)
        except Exception:
            return out
        for p in parts:
            opts = (p.opts or "").lower()
            if "cdrom" in opts or not p.fstype:
                continue
            try:
                u = psutil.disk_usage(p.mountpoint)
            except Exception:
                continue
            letter = (p.device or "").replace("\\", "").replace(":", "")
            if not letter:
                continue
            out.append({
                "letter": letter.upper(),
                "used": u.used / (1024 ** 3),
                "total": u.total / (1024 ** 3),
                "percent": u.percent,
            })
        out.sort(key=lambda d: d["letter"])
        return out

    # --- GPU（NVIDIA）---
    def gpu_poll(self, force=False):
        if not force and time.time() - self.gpu_ts < 3.0:
            return self.gpu
        self.gpu_ts = time.time()
        try:
            out = subprocess.run(
                ["nvidia-smi",
                 "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2,
                creationflags=0x08000000,
            ).stdout.strip().splitlines()
            if out:
                p = [x.strip() for x in out[0].split(",")]
                self.gpu = {
                    "name": p[0],
                    "temp": int(p[1]) if p[1] not in ("[N/A]", "") else None,
                    "util": int(p[2]) if p[2] not in ("[N/A]", "") else None,
                    "mem": int(p[3]) if p[3] not in ("[N/A]", "") else None,
                    "mem_total": int(p[4]) if p[4] not in ("[N/A]", "") else None,
                }
            else:
                self.gpu = self._gpu_fallback()
        except Exception:
            self.gpu = self._gpu_fallback()
        return self.gpu

    def _gpu_fallback(self):
        """没有 nvidia-smi（AMD/Intel 核显或没装驱动）：只报型号，读数留空。"""
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | "
                 "Where-Object { $_.Name -notmatch 'Basic|Remote' } | Select-Object -First 1).Name"],
                capture_output=True, text=True, timeout=4,
                creationflags=0x08000000,
            ).stdout.strip()
            return {"name": out or "—", "temp": None, "util": None,
                    "mem": None, "mem_total": None}
        except Exception:
            return {"name": "—", "temp": None, "util": None,
                    "mem": None, "mem_total": None}

    # --- CPU 温度（WMI 热量区，不一定准）---
    def cpu_temp_poll(self, force=False):
        if not force and time.time() - self.temp_ts < 20.0:
            return self.cpu_temp
        self.temp_ts = time.time()
        try:
            # 普通权限就能读；MSAcpi_ThermalZoneTemperature 需要管理员，很多人读不到
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "$z = Get-CimInstance -ClassName Win32_PerfFormattedData_Counters_ThermalZoneInformation "
                 "-ErrorAction SilentlyContinue | Where-Object { $_.HighPrecisionTemperature -gt 0 };"
                 "if ($z) { ($z | Select-Object -First 1).HighPrecisionTemperature }"],
                capture_output=True, text=True, timeout=5,
                creationflags=0x08000000,
            ).stdout.strip()
            if out.isdigit():
                t = int(out) / 10.0 - 273.15
                if 0 < t < 120:
                    self.cpu_temp = round(t)
        except Exception:
            pass
        return self.cpu_temp


# ---------------- 画状态页 ----------------
@functools.lru_cache(maxsize=32)
def _font(sz, bold=False):
    # 字体对象必须缓存：ImageFont.truetype 每次都要读 ttc 文件，
    # 投屏时一帧调一次就是白扔十几毫秒，帧率直接掉一半。
    for name in (("msyhbd.ttc" if bold else "msyh.ttc"), "simhei.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, sz)
        except Exception:
            continue
    return ImageFont.load_default()


def render_status_page(w, h, info, extra, bg_path=""):
    base = None
    if bg_path and os.path.exists(bg_path):
        try:
            base = Image.open(bg_path).convert("RGB")
            sw, sh = base.size
            scale = max(w / float(sw), h / float(sh))
            nw, nh = int(sw * scale + 0.5), int(sh * scale + 0.5)
            base = base.resize((nw, nh), Image.LANCZOS).crop(
                ((nw - w) // 2, (nh - h) // 2, (nw - w) // 2 + w, (nh - h) // 2 + h))
            veil = Image.new("RGB", (w, h), (5, 12, 22))
            base = Image.blend(base, veil, 0.72)
        except Exception:
            base = None
    img = base or Image.new("RGB", (w, h), (7, 17, 31))
    d = ImageDraw.Draw(img)

    f_big = _font(17, True)
    f_lbl = _font(11)
    f_val = _font(14, True)
    f_tiny = _font(9)

    d.rectangle([0, 0, w, 30], fill=(11, 24, 42))
    d.text((10, 6), "ESP32-S3 副屏", font=f_big, fill=(230, 237, 243))
    d.text((w - 62, 9), time.strftime("%H:%M:%S"), font=f_tiny, fill=(120, 150, 180))

    rows = [
        ("CPU", "%.0f%%" % info["cpu"], info["cpu"], (63, 185, 80)),
        ("内存", "%.0f%%" % info["mem_pct"], info["mem_pct"], (28, 123, 190)),
        ("显卡", "%.0f%%" % (info.get("gpu_util") or 0), info.get("gpu_util") or 0, (168, 85, 247)),
        ("磁盘", "%.0f%%" % extra["disk_pct"], extra["disk_pct"], (210, 153, 34)),
    ]
    y = 38
    for label, val, pct, color in rows:
        d.text((10, y), label, font=f_lbl, fill=(139, 152, 169))
        d.text((w - 10 - len(val) * 8, y - 2), val, font=f_val, fill=(230, 237, 243))
        d.rectangle([10, y + 17, w - 10, y + 25], fill=(20, 34, 52))
        d.rectangle([10, y + 17, 10 + int((w - 20) * max(0, min(100, pct)) / 100.0), y + 25], fill=color)
        y += 38

    tail = "%.1f/%.1f GB   硬盘 %.0f GB 可用" % (
        info["mem_used"], info["mem_total"], extra["disk_free"])
    d.text((10, y + 2), tail, font=f_tiny, fill=(120, 140, 165))
    gt = info.get("gpu_temp")
    if gt:
        d.text((10, h - 30), "显卡 %d°C  显存 %s MB" % (gt, info.get("gpu_mem") or "—"),
               font=f_tiny, fill=(120, 140, 165))
    d.text((10, h - 16), "%.0f fps · %d KB/帧" % (extra["fps"], extra["kbytes"]),
           font=f_tiny, fill=(90, 110, 135))
    return img


def overlay_status(base, info, extra):
    w, h = base.size
    out = base.copy()
    d = ImageDraw.Draw(out)
    f = _font(11)
    d.rectangle([0, 0, w, 20], fill=(7, 17, 31))
    d.line([0, 20, w, 20], fill=(30, 60, 90))
    txt = "CPU %.0f%%  内存 %.0f%%  %s  %.0ffps" % (
        info["cpu"], info["mem_pct"], time.strftime("%H:%M"), extra["fps"])
    _bp = info.get("bat_pct")
    if _bp is not None:
        txt += "  电池%d%%" % _bp
    d.text((6, 3), txt, font=f, fill=(200, 215, 230))
    return out


# ---------------- 主界面 ----------------
class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.cap = None
        self.streamer = None
        self._theme_win = None
        self._cur_nav = "main"
        self.board_ip = self.cfg.get("ip") or None
        self.running = False
        self.mode = self.cfg.get("mode", "overlay")
        if self.mode not in [k for k, _ in MODES]:
            self.mode = "overlay"
        self.last_fps = 0.0
        self.kbytes = 0
        self.sys = SysInfo()
        self.tray = None
        self._quitting = False
        self._quality = int(self.cfg.get("quality", 50))
        self._base_q = self._quality
        self._send_ms = 0.0
        self._build_ui()
        self._setup_tray()
        self._start_btn_listener()
        self.board_state = {}          # 板子 /status 的快照（显示状态用，不改设置）
        self._wall_img = None          # 板子正在放壁纸时，按屏上样子合成好的预览图
        self._wall_img_at = 0.0        # 上次取壁纸预览的时间（节流用）
        self.pc_wifi = {}
        self._net_win = None
        threading.Thread(target=self._board_state_loop, daemon=True).start()
        threading.Thread(target=self._pc_wifi_loop, daemon=True).start()
        self._apply_autostart(self.cfg.get("autostart", False), silent=True)
        self._refresh()
        self.root.after(400, self._tick_thumb)
        self.root.after(80, self._sync_mode_btn_text)
        self.root.after(60, self._sync_rotate_ui)
        _cli_look = None
        if "--look" in sys.argv:
            _i = sys.argv.index("--look")
            if _i + 1 < len(sys.argv) and sys.argv[_i + 1] in ("dark", "light"):
                _cli_look = sys.argv[_i + 1]
        _want = _cli_look or self.cfg.get("look")
        if _want == "light":
            self.root.after(120, lambda: self.apply_look("light", silent=True))
        if self.cfg.get("autoconnect"):
            self.root.after(700, self.on_find)

    # ---------- 界面 ----------
    def _build_ui(self):
        r = self.root
        r.title(APP_TITLE)
        r.configure(bg=C_WIN)
        r.minsize(1220, 820)
        self._restore_geometry()

        left = tk.Frame(r, bg=C_PANEL, width=190)
        left.place(x=0, y=0, width=190, height=820)
        self.left = left

        tk.Label(left, text="ESP32-S3", bg=C_PANEL, fg=C_SIDE_TEXT,
                 font=("Microsoft YaHei UI", 15, "bold"), anchor="w"
                 ).place(x=20, y=22, width=150, height=30)
        tk.Label(left, text="无线桌面显示器", bg=C_PANEL, fg=C_SIDE_DIM,
                 font=F_TINY, anchor="w").place(x=20, y=54, width=150, height=20)
        tk.Frame(left, bg=C_SIDE_LINE).place(x=16, y=84, width=158, height=1)

        self.nav_btns = {}
        self._nav_mark = None
        # 顺序 = 使用频率（用户 2026-11-27：壁纸调到第二，「乱」的根源是排得没逻辑）
        NAV_ITEMS = [("main", "连接与投屏", "display"), ("wall", "壁纸与时钟", "image"),
                     ("sd", "TF 卡", "sd"), ("theme", "主题工坊", "palette"),
                     ("flash", "固件烧录", "chip"),
                     ("hid", "触摸板", "touch"), ("help", "使用说明", "help")]
        for i, (key, text, icon) in enumerate(NAV_ITEMS):
            b = ui_kit.Nav(left, text, icon, w=166, h=38,
                           cmd=lambda k=key: self.on_nav(k), parent_bg="panel")
            b.place(x=12, y=94 + i * 44, width=166, height=38)
            self.nav_btns[key] = b
        tk.Frame(left, bg=C_SIDE_LINE).place(x=16, y=408, width=158, height=1)

        self.btn_theme_look = ui_kit.Btn(
            left, "切换到浅色", w=166, h=36, cmd=self.toggle_look, variant="ghost",
            parent_bg="panel", icon="moon", align="left", pad=14,
            text_color="side_text")
        self.btn_theme_look.place(x=12, y=418, width=166, height=36)

        self.lbl_prev = tk.Label(left, text="实时画面", bg=C_PANEL, fg=C_SIDE_DIM,
                                 font=F_TINY, anchor="w")
        self.lbl_prev.place(x=20, y=466, width=150, height=18)
        self._thumb_card = ui_kit.Card(left, 162, 104, radius=8, fill="card",
                                       border="side_line", parent_bg="panel")
        self._thumb_card.place(x=14, y=486, width=162, height=104)
        self.thumb_lbl = tk.Label(self._thumb_card, bg=C_CARD, bd=0, cursor="hand2",
                                  text="投屏后这里显示\n板子上的画面", fg=C_SIDE_DIM,
                                  justify="center")
        self.thumb_lbl.place(x=4, y=4, width=154, height=96)
        self.thumb_lbl.bind("<Button-1>", lambda e: self.open_zoom())
        self._zoom_win = None
        self.lbl_prevcap = tk.Label(left, text="板子上此刻的样子", bg=C_PANEL,
                                    fg=C_SIDE_DIM, font=F_TINY, anchor="w")
        self.lbl_prevcap.place(x=20, y=598, width=150, height=18)
        self._thumb_pil = None
        self._thumb_img = None
        self._thumb_shown = None

        self.lbl_foot1 = tk.Label(left, text="DeskPanel 桌面副屏", bg=C_PANEL,
                                  fg=C_SIDE_DIM, font=F_TINY, anchor="w")
        self.lbl_foot1.place(x=20, y=742, width=160, height=20)
        self.lbl_foot2 = tk.Label(left, text="版本 v 5.6", bg=C_PANEL, fg=C_SIDE_DIM,
                                  font=F_TINY, anchor="w")
        self.lbl_foot2.place(x=20, y=762, width=160, height=20)

        R = tk.Frame(r, bg=C_WIN)
        R.place(x=190, y=0, width=1030, height=820)
        self.R = R
        # 主题编辑器内嵌页：默认不建。以前这里预建了一个空 Frame，结果 _relayout()
        # 会把它 place 上来（它的 ismapped 变成 1），启动时就直接盖住主界面，
        # 换肤时又被当成"用户开着主题工坊"而自动重开一次。现在改成用时才建。
        self.page_theme = None
        self.page_flash = None
        self.page_help = None
        self.page_sd = None
        self.page_wall = None
        self._theme_editor = None

        # ---------------- 页头 ----------------
        tk.Label(R, text="连接与投屏", bg=C_WIN, fg=C_TITLE, font=F_TITLE,
                 anchor="w").place(x=28, y=22, width=420, height=36)
        tk.Label(R, text="把电脑画面实时推到这块 2.8 寸屏上", bg=C_WIN, fg=C_DIM,
                 font=F_BODY, anchor="w").place(x=28, y=64, width=520, height=22)

        self._chip = ui_kit.Card(R, 158, 32, radius=16, fill="card_hi",
                                 border="line", parent_bg="win")
        self._chip.place(x=844, y=26, width=158, height=32)
        self.top_state = tk.Label(self._chip, text="板子未连接", bg=C_CARD_HI, fg=C_DIM,
                                  font=F_SMALL, anchor="center")
        self.top_state.place(x=6, y=5, width=146, height=22)

        # 电池小牌子（板子接了电池才显示数字，没接就写「未接电池」）
        self._bat = ui_kit.Card(R, 136, 32, radius=16, fill="card_hi",
                               border="line", parent_bg="win")
        self._bat.place(x=698, y=26, width=136, height=32)
        self.bat_state = tk.Label(self._bat, text="电池 —", bg=C_CARD_HI, fg=C_DIM,
                                  font=F_SMALL, anchor="center")
        self.bat_state.place(x=6, y=5, width=124, height=22)

        # WiFi 小牌子：显示板子连的信号强弱，点一下看两侧网络详情
        self._wifi = ui_kit.Card(R, 140, 32, radius=16, fill="card_hi",
                                border="line", parent_bg="win")
        self._wifi.place(x=548, y=26, width=140, height=32)
        self.wifi_state = tk.Label(self._wifi, text="WiFi —", bg=C_CARD_HI, fg=C_DIM,
                                   font=F_SMALL, anchor="center")
        self.wifi_state.place(x=6, y=5, width=128, height=22)
        for _w in (self._wifi, self.wifi_state):
            _w.configure(cursor="hand2")
            _w.bind("<Button-1>", lambda e: self.open_net_popup())

        # ---------------- 卡片一：板上显示什么（最常用，放最上面） ----------------
        cm = ui_kit.Card(R, 974, 142, radius=12, fill="card", border="line",
                         parent_bg="win")
        cm.place(x=28, y=100, width=974, height=142)
        self._cmode = cm
        tk.Label(cm, text="板上显示什么", bg=C_CARD, fg=C_TITLE, font=F_H,
                 anchor="w").place(x=18, y=8, width=240, height=24)

        # 三个顺手的小工具收到标题行右边，不再单独占一行
        self.btn_rotate = ui_kit.Btn(cm, "旋转 0°", w=122, h=32, cmd=self.on_rotate,
                                     variant="secondary", parent_bg="card", icon="rotate",
                                     align="left", pad=12)
        self.btn_sleep = ui_kit.Btn(cm, "关屏", w=100, h=32, cmd=self.on_toggle_sleep,
                                    variant="secondary", parent_bg="card", icon="sleep",
                                    align="left", pad=12)
        self.btn_reconnect = ui_kit.Btn(cm, "连 WiFi", w=124, h=32, cmd=self.on_reconnect,
                                        variant="secondary", parent_bg="card",
                                        icon="wifi", align="left", pad=12)
        self.btn_rotate.place(x=600, y=6, width=122, height=32)
        self.btn_sleep.place(x=730, y=6, width=100, height=32)
        self.btn_reconnect.place(x=838, y=6, width=124, height=32)

        self.mode_btns = {}
        for i, (key, text) in enumerate(MODES):
            b = ui_kit.Btn(cm, text, w=200, h=46, cmd=lambda k=key: self.on_mode(k),
                           variant="seg", parent_bg="card")
            b.place(x=18, y=42, width=200, height=46)
            self.mode_btns[key] = b

        self.mode_now = tk.Label(cm, text="当前：%s" % dict(MODES)[self.mode], bg=C_CARD,
                                 fg=C_DIM, font=F_SMALL, anchor="w")
        self.mode_now.place(x=18, y=100, width=430, height=22)
        self.rot_lbl = tk.Label(cm, text="输出旋转：0°", bg=C_CARD, fg=C_DIM,
                                font=F_SMALL, anchor="w")
        self.rot_lbl.place(x=456, y=100, width=300, height=22)

        # ---------------- 卡片二：连接 ----------------
        c1 = ui_kit.Card(R, 974, 112, radius=12, fill="card", border="line", parent_bg="win")
        c1.place(x=28, y=254, width=974, height=112)
        self._c1 = c1

        tk.Label(c1, text="板子地址", bg=C_CARD, fg=C_DIM, font=F_TINY,
                 anchor="w").place(x=18, y=12, width=120, height=18)
        self.ip_var = tk.StringVar(value=self.board_ip or "自动发现")
        self.f_ip = ui_kit.Field(c1, self.ip_var, w=300, h=42, parent_bg="card")
        self.f_ip.place(x=18, y=34, width=300, height=42)

        self._lbl_fps = tk.Label(c1, text="帧率", bg=C_CARD, fg=C_DIM, font=F_TINY,
                                 anchor="w")
        self._lbl_fps.place(x=336, y=12, width=70, height=18)
        self.fps_var = tk.StringVar(value=str(self.cfg.get("fps", 8)))
        self.f_fps = ui_kit.Field(c1, self.fps_var, w=74, h=42, parent_bg="card",
                                  justify="center")
        self.f_fps.place(x=336, y=34, width=74, height=42)

        self._lbl_q = tk.Label(c1, text="画质", bg=C_CARD, fg=C_DIM, font=F_TINY,
                               anchor="w")
        self._lbl_q.place(x=424, y=12, width=70, height=18)
        self.q_var = tk.StringVar(value=str(self.cfg.get("quality", 50)))
        self.f_q = ui_kit.Field(c1, self.q_var, w=74, h=42, parent_bg="card",
                                justify="center")
        self.f_q.place(x=424, y=34, width=74, height=42)

        self.btn_start = ui_kit.Btn(c1, "开始投屏", w=138, h=42, cmd=self.on_start,
                                    variant="primary", parent_bg="card", icon="play")
        self.btn_start.place(x=516, y=34, width=138, height=42)

        self.btn_stop = ui_kit.Btn(c1, "停止", w=86, h=42, cmd=self.on_stop,
                                   variant="secondary", parent_bg="card", icon="stop")
        self.btn_stop.place(x=664, y=34, width=86, height=42)

        self.btn_find = ui_kit.Btn(c1, "重新发现", w=120, h=38, cmd=self.on_find,
                                   variant="secondary", parent_bg="card", icon="search",
                                   align="left", pad=12)
        self.btn_find.place(x=758, y=36, width=120, height=38)

        # ---------------- 卡片三：启动与后台（压成一行，省地方） ----------------
        c3 = ui_kit.Card(R, 974, 112, radius=12, fill="card", border="line", parent_bg="win")
        c3.place(x=28, y=378, width=974, height=112)
        self._c3 = c3
        tk.Label(c3, text="启动与后台", bg=C_CARD, fg=C_TITLE, font=F_H,
                 anchor="w").place(x=18, y=10, width=200, height=24)
        self.cb_auto = self._checkbox(c3, "随 Windows 自动启动", 18, 42, "autostart",
                                      self._on_autostart, 232)
        self.cb_tray = self._checkbox(c3, "隐藏到托盘", 262, 42, "tray", None, 132)
        self.cb_conn = self._checkbox(c3, "启动后自动连接并投屏", 406, 42, "autoconnect",
                                      None, 246)
        self.cb_adapt = self._checkbox(c3, "自适应画质（网络差时自动降画质保帧率）",
                                       18, 76, "adaptive", None, 440)
        self.cb_inv = self._checkbox(c3, "PC 端输出反色", 468, 76, "invert", None, 190)

        # ---------------- 卡片四：硬件监控 ----------------
        c4 = ui_kit.Card(R, 974, 136, radius=12, fill="card", border="line", parent_bg="win")
        c4.place(x=28, y=502, width=974, height=136)
        self._c4 = c4
        tk.Label(c4, text="硬件实时监控", bg=C_CARD, fg=C_TITLE, font=F_H,
                 anchor="w").place(x=18, y=6, width=300, height=24)
        self.hw_cards = {}
        self._hw_cols = []
        for i, (k, label) in enumerate([("cpu", "CPU"), ("ram", "内存"),
                                       ("gpu", "显卡"), ("disk", "磁盘")]):
            cx = 18 + i * 236
            tl = tk.Label(c4, text=label, bg=C_CARD, fg=C_DIM, font=F_TINY, anchor="w")
            tl.place(x=cx, y=36, width=228, height=22)
            v = tk.Label(c4, text="—", bg=C_CARD, fg=C_TITLE, font=F_NUM, anchor="w")
            v.place(x=cx, y=58, width=228, height=34)
            sb = tk.Label(c4, text="", bg=C_CARD, fg=C_DIM, font=F_TINY, anchor="w")
            sb.place(x=cx, y=94, width=228, height=26)
            self.hw_cards[k] = (v, sb)
            sep = None
            if i:
                sep = tk.Frame(c4, bg=C_LINE)
                sep.place(x=cx - 10, y=36, width=1, height=80)
            self._hw_cols.append((tl, v, sb, sep))

        # ---------------- 状态行 ----------------
        self._lbl_status = tk.Label(R, text="运行状态", bg=C_WIN, fg=C_TITLE,
                                    font=F_H, anchor="w")
        self._lbl_status.place(x=28, y=676, width=200, height=24)
        self.st1 = tk.Label(R, text="未连接", bg=C_WIN, fg=C_DIM, font=F_MONO, anchor="w")
        self.st1.place(x=28, y=704, width=800, height=20)
        self.st2 = tk.Label(R, text="", bg=C_WIN, fg=C_DIM, font=F_TINY, anchor="w")
        self.st2.place(x=28, y=726, width=800, height=18)

        self.btn_log = ui_kit.Btn(R, "打开日志目录", w=176, h=34, cmd=self.on_open_log,
                                  variant="secondary", parent_bg="win", icon="log")
        self.btn_log.place(x=800, y=672, width=176, height=34)

        self.hint = tk.Label(R, text="", bg=C_WIN, fg=C_DIM, font=F_SMALL, anchor="w")
        self.hint.place(x=28, y=756, width=940, height=22)

        self._paint_states()
        self._last_size = (0, 0)
        self._rl_job = None
        self._geom_job = None
        r.bind("<Configure>", self._on_win_cfg)
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        r.after(0, self._relayout_now)

    # ---------- 窗口缩放：重排（内容跟着窗口走，不留黑边） ----------
    def _restore_geometry(self):
        """恢复上次的窗口大小/位置；自检(--page/--look)时固定 1220x820，截图才稳定。"""
        r = self.root
        if any(a in sys.argv for a in ("--page", "--look", "--min")):
            r.geometry("1220x820")
            return
        w = int(self.cfg.get("win_w") or 1220)
        h = int(self.cfg.get("win_h") or 820)
        w, h = max(1220, w), max(820, h)
        try:
            sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        except Exception:
            sw, sh = 1920, 1080
        w, h = min(w, sw), min(h, sh)
        x, y = self.cfg.get("win_x"), self.cfg.get("win_y")
        if isinstance(x, int) and isinstance(y, int) and 0 <= x <= sw - 200 and 0 <= y <= sh - 200:
            r.geometry("%dx%d+%d+%d" % (w, h, x, y))
        else:
            r.geometry("%dx%d" % (w, h))

    def _geom_note(self):
        if self._geom_job:
            try:
                self.root.after_cancel(self._geom_job)
            except Exception:
                pass
        self._geom_job = self.root.after(900, self._geom_persist)

    def _geom_persist(self):
        self._geom_job = None
        try:
            if self.root.state() != "normal":
                return
            self.cfg["win_w"] = self.root.winfo_width()
            self.cfg["win_h"] = self.root.winfo_height()
            self.cfg["win_x"] = self.root.winfo_x()
            self.cfg["win_y"] = self.root.winfo_y()
            save_config(self.cfg)
        except Exception:
            pass

    def _on_win_cfg(self, e):
        if e.widget is not self.root:
            return
        self._geom_note()
        if (e.width, e.height) == self._last_size:
            return
        self._last_size = (e.width, e.height)
        if self._rl_job:
            try:
                self.root.after_cancel(self._rl_job)
            except Exception:
                pass
        self._rl_job = self.root.after(30, self._relayout_now)

    def _relayout_now(self):
        self._rl_job = None
        try:
            self._relayout(self.root.winfo_width(), self.root.winfo_height())
        except Exception:
            pass

    def _rw(self):
        try:
            return max(1030, self.R.winfo_width() if self.R.winfo_width() > 1 else 1030)
        except Exception:
            return 1030

    def _rh(self):
        try:
            v = self.root.winfo_height()
            return v if v > 300 else 820
        except Exception:
            return 820

    def _fit_page(self, holder):
        """把某个覆盖层里的页面铺满当前 R 尺寸，并让它自己重排。"""
        if holder is None:
            return
        W, H = self._rw(), self._rh()
        try:
            holder.place(x=0, y=0, width=W, height=H)
            for ch in holder.winfo_children():
                try:
                    ch.place_configure(width=W, height=H)
                except Exception:
                    pass
                fn = getattr(ch, "on_resize", None)
                if callable(fn):
                    try:
                        fn(W, H)
                    except Exception:
                        pass
        except Exception:
            pass

    def _relayout(self, w, h):
        if w < 400 or h < 300:
            return
        L = 190
        W = max(1030, w - L)
        self.left.place(x=0, y=0, width=L, height=h)
        if hasattr(self, "lbl_prev"):
            self.lbl_prev.place(x=20, y=h - 354, width=150, height=18)
            self._thumb_card.place(x=14, y=h - 334, width=162, height=104)
            self.lbl_prevcap.place(x=20, y=h - 222, width=150, height=18)
            self.lbl_foot1.place(x=20, y=h - 78, width=160, height=20)
            self.lbl_foot2.place(x=20, y=h - 58, width=160, height=20)
        self.R.place(x=L, y=0, width=W, height=h)
        for p in (self.page_theme, self.page_flash, self.page_help, self.page_sd,
                  self.page_wall):
            if p is None:
                continue
            try:
                p.place(x=0, y=0, width=W, height=h)
                for ch in p.winfo_children():
                    try:
                        ch.place_configure(width=W, height=h)
                    except Exception:
                        pass
                    fn = getattr(ch, "on_resize", None)
                    if callable(fn):
                        fn(W, h)
            except Exception:
                pass
        self._chip.place(x=W - 28 - 158, y=26, width=158, height=32)
        _x = W - 28 - 158 - 10 - 136
        if getattr(self, "_bat", None) is not None:
            self._bat.place(x=_x, y=26, width=136, height=32)
        if getattr(self, "_wifi", None) is not None:
            self._wifi.place(x=_x - 10 - 140, y=26, width=140, height=32)

        cw = W - 56
        # 竖向：窗口变高时把多出来的空间匀到卡片之间的缝里，别让底部空一大块
        sp = 0
        if h > 830:
            sp = min(48, (h - 820) // 4)
        self._cmode.place(x=28, y=100, width=cw, height=142)
        self._c1.place(x=28, y=254 + sp, width=cw, height=112)
        self._c3.place(x=28, y=378 + sp * 2, width=cw, height=112)
        self._c4.place(x=28, y=502 + sp * 3, width=cw, height=136)

        # 四个模式按钮等分铺满整行
        segw = max(150, (cw - 36 - 2 * 10) // 3)
        for i, b in enumerate(self.mode_btns.values()):
            b.place(x=18 + i * (segw + 10), y=42, width=segw, height=46)

        # 三个小工具贴右缘（标题行右侧）
        xr = cw - 18
        x_rc = xr - 124
        x_sl = x_rc - 8 - 100
        x_rt = x_sl - 8 - 122
        self.btn_rotate.place(x=x_rt, y=6, width=122, height=32)
        self.btn_sleep.place(x=x_sl, y=6, width=100, height=32)
        self.btn_reconnect.place(x=x_rc, y=6, width=124, height=32)

        x_find = cw - 18 - 120
        x_stop = x_find - 10 - 86
        x_start = x_stop - 10 - 138
        x_q = x_start - 10 - 74
        x_fps = x_q - 10 - 74
        self.btn_find.place(x=x_find, y=36, width=120, height=38)
        self.btn_stop.place(x=x_stop, y=34, width=86, height=42)
        self.btn_start.place(x=x_start, y=34, width=138, height=42)
        self.f_q.place(x=x_q, y=34, width=74, height=42)
        self._lbl_q.place(x=x_q, y=12, width=70, height=18)
        self.f_fps.place(x=x_fps, y=34, width=74, height=42)
        self._lbl_fps.place(x=x_fps, y=12, width=70, height=18)
        self.f_ip.place(x=18, y=34, width=max(220, min(460, x_fps - 10 - 18)), height=42)

        colw = max(180, (cw - 36) // 4)
        for i, (tl, v, sb, sep) in enumerate(self._hw_cols):
            cx = 18 + i * colw
            tl.place(x=cx, y=36, width=colw - 14, height=22)
            v.place(x=cx, y=58, width=colw - 14, height=34)
            sb.place(x=cx, y=94, width=colw - 14, height=26)
            if sep is not None:
                sep.place(x=cx - 7, y=36, width=1, height=80)

        self._lbl_status.place(x=28, y=h - 144, width=200, height=24)
        self.st1.place(x=28, y=h - 116, width=max(420, W - 28 - 200), height=20)
        self.st2.place(x=28, y=h - 94, width=max(420, W - 28 - 200), height=18)
        self.btn_log.place(x=W - 28 - 176, y=h - 148, width=176, height=34)
        self.hint.place(x=28, y=h - 64, width=cw, height=22)

    def _checkbox(self, parent, text, x, y, key, after=None, w=240):
        var = tk.BooleanVar(value=bool(self.cfg.get(key, False)))
        cb = ui_kit.Check(parent, text, var, w=w, h=26, parent_bg="card")
        cb.place(x=x, y=y, width=w, height=26)
        cb.var = var
        cb.key = key
        cb.after = after
        var.trace_add("write", lambda *_: self._on_cb(cb))
        return cb

    def _on_cb(self, cb):
        self.cfg[cb.key] = bool(cb.var.get())
        save_config(self.cfg)
        if cb.after:
            cb.after(bool(cb.var.get()))
    # ---------- 托盘 ----------
    def _setup_tray(self):
        try:
            import pystray
            img = Image.new("RGB", (64, 64), (12, 18, 28))
            d = ImageDraw.Draw(img)
            d.rectangle([10, 12, 54, 52], outline=(28, 123, 190), width=3)
            d.line([16, 32, 48, 32], fill=(63, 185, 80), width=3)
            d.line([16, 32, 24, 24], fill=(63, 185, 80), width=3)

            menu = pystray.Menu(
                pystray.MenuItem("显示窗口", lambda: self._ui_call(self._show_window), default=True),
                pystray.MenuItem("开始投屏", lambda: self._ui_call(self.on_start)),
                pystray.MenuItem("停止投屏", lambda: self._ui_call(self.on_stop)),
                pystray.MenuItem("触摸板开关", lambda: self._ui_call(self.on_toggle_hid)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出", lambda: self._ui_call(self._quit)),
            )
            self.tray = pystray.Icon("esp32s3", img, APP_TITLE, menu)
            threading.Thread(target=self.tray.run, daemon=True).start()
        except Exception as e:
            self.tray = None
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(os.path.join(LOG_DIR, "tray.log"), "w", encoding="utf-8") as f:
                import traceback
                f.write("tray setup failed: %r\n\n%s" % (e, traceback.format_exc()))

    def _show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _hide_to_tray(self):
        self.root.withdraw()
        if self.tray:
            try:
                self.tray.notify("已收进托盘，投屏继续", APP_TITLE)
            except Exception:
                pass

    def _quit(self):
        self._quitting = True
        self.on_stop()
        try:
            if self.tray:
                self.tray.stop()
        except Exception:
            pass
        self.root.destroy()

    # ---------- 自启动 ----------
    def _on_autostart(self, on):
        self._apply_autostart(on)

    def _apply_autostart(self, on, silent=False):
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
            if on:
                if getattr(sys, "frozen", False):
                    cmd = '"%s"' % sys.executable
                else:
                    cmd = '"%s" "%s"' % (sys.executable, os.path.join(HERE, "main.py"))
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_NAME)
                except FileNotFoundError:
                    pass
            winreg.CloseKey(key)
            if not silent:
                self.hint.config(text="已" + ("加入" if on else "取消") + "开机自启", fg=COL["ok"])
        except Exception as e:
            if not silent:
                self.hint.config(text="设置自启失败：%s" % e, fg=COL["bad"])

    # ---------- 导航 / 模式 ----------
    def _nav_hover(self, key, on):
        b = self.nav_btns.get(key)
        if b is None or key == self._cur_nav:
            return
        try:
            b._h_set(on)
        except Exception:
            pass

    def _paint_hid_btn(self, state=None):
        """按开关状态刷触摸板按钮。state: None=按配置，True/False=明确，err=失败。"""
        b = self.nav_btns.get("hid")
        if b is None:
            return
        try:
            if state == "err":
                b.set_disabled(False, "触摸板：失败")
                b.set_fg("bad")
                return
            on = bool(self.cfg.get("hid_on")) if state is None else bool(state)
            b.set_disabled(False, "触摸板：开" if on else "触摸板：关")
            b.set_fg("ok" if on else None)
        except Exception:
            pass

    def _paint_states(self):
        """把「哪个是当前页 / 当前模式」的选中状态重刷一遍。

        抽出来是因为切深/浅外观后颜色全换了，选中项必须按新皮肤重画。
        """
        try:
            for k, b in self.nav_btns.items():
                if k == "hid":
                    # 触摸板按钮显示的是开关状态（绿=开/灰=关/红=失败），不是「当前在哪页」
                    continue
                b.set_selected(k == getattr(self, "_cur_nav", "main"))
        except Exception:
            pass
        self._paint_hid_btn()
        try:
            for k, b in self.mode_btns.items():
                b.set_selected(k == self.mode)
        except Exception:
            pass


    def on_nav(self, key):
        if key == "hid":
            # 触摸板是主界面上的开关，不是独立页：先把覆盖层收掉再切，
            # 否则点它会留着上一个页面盖住主界面。
            self._hide_theme_page()
            self._close_flash_page()
            self._close_sd_page()
            self._close_wall_page()
            self._close_help_page()
            self.on_toggle_hid()
            return
        self._cur_nav = key
        self._paint_states()
        if key == "theme":
            self._close_flash_page()
            self._close_sd_page()
            self._close_wall_page()
            self._close_help_page()
            self.open_theme_editor()
        elif key == "flash":
            self._hide_theme_page()
            self._close_help_page()
            self._close_sd_page()
            self._close_wall_page()
            self.open_flash_page()
        elif key == "sd":
            self._hide_theme_page()
            self._close_flash_page()
            self._close_help_page()
            self._close_wall_page()
            self.open_sd_page()
        elif key == "wall":
            self._hide_theme_page()
            self._close_flash_page()
            self._close_help_page()
            self._close_sd_page()
            self.open_wall_page()
        elif key == "help":
            self._hide_theme_page()
            self._close_flash_page()
            self._close_sd_page()
            self._close_wall_page()
            self.open_help_page()
        else:
            self._hide_theme_page()
            self._close_flash_page()
            self._close_sd_page()
            self._close_wall_page()
            self._close_help_page()

    def _hide_theme_page(self):
        try:
            self.page_theme.place_forget()
        except Exception:
            pass

    def open_flash_page(self):
        try:
            flash_page.set_palette(COL)
            if self.page_flash is None or not self.page_flash.winfo_exists():
                self.page_flash = tk.Frame(self.R, bg=COL["win"])
                flash_page.FlashPage(self.page_flash, app=self).place(
                    x=0, y=0, width=self._rw(), height=self._rh())
            self._fit_page(self.page_flash)
            self.page_flash.lift()
        except Exception:
            import traceback
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "error.log"), "a",
                      encoding="utf-8") as f:
                f.write("\n[open_flash_page]\n" + traceback.format_exc())

    def open_help_page(self):
        try:
            help_page.set_palette(COL)
            if self.page_help is None or not self.page_help.winfo_exists():
                self.page_help = tk.Frame(self.R, bg=COL["win"])
                help_page.HelpPage(self.page_help, app=self).place(
                    x=0, y=0, width=self._rw(), height=self._rh())
            self._fit_page(self.page_help)
            self.page_help.lift()
        except Exception:
            import traceback
            with open(os.path.join(HERE, "error.log"), "a", encoding="utf-8") as f:
                f.write(traceback.format_exc())

    def _close_help_page(self):
        try:
            if self.page_help is not None and self.page_help.winfo_exists():
                self.page_help.place_forget()
        except Exception:
            pass

    def _close_flash_page(self):
        try:
            if self.page_flash is not None and self.page_flash.winfo_exists():
                self.page_flash.place_forget()
        except Exception:
            pass

    def open_sd_page(self):
        """TF 卡页：列目录 / 上传 / 下载（阶段一）。"""
        try:
            sd_page.set_palette(COL)
            if self.page_sd is None or not self.page_sd.winfo_exists():
                self.page_sd = tk.Frame(self.R, bg=COL["win"])
                sd_page.SdPage(self.page_sd, app=self).place(
                    x=0, y=0, width=self._rw(), height=self._rh())
            self._fit_page(self.page_sd)
            self.page_sd.lift()
        except Exception:
            import traceback
            with open(os.path.join(HERE, "error.log"), "a", encoding="utf-8") as f:
                f.write("\n[open_sd_page]\n" + traceback.format_exc())

    def _close_sd_page(self):
        try:
            if self.page_sd is not None and self.page_sd.winfo_exists():
                self.page_sd.place_forget()
        except Exception:
            pass

    def open_wall_page(self):
        """壁纸页：看板子当前的壁纸、换图、时间日期叠层。"""
        try:
            wall_page.set_palette(COL)
            if self.page_wall is None or not self.page_wall.winfo_exists():
                self.page_wall = tk.Frame(self.R, bg=COL["win"])
                wall_page.WallPage(self.page_wall, app=self).place(
                    x=0, y=0, width=self._rw(), height=self._rh())
            self._fit_page(self.page_wall)
            self.page_wall.lift()
        except Exception:
            import traceback
            with open(os.path.join(HERE, "error.log"), "a", encoding="utf-8") as f:
                f.write("\n[open_wall_page]\n" + traceback.format_exc())

    def _close_wall_page(self):
        try:
            if self.page_wall is not None and self.page_wall.winfo_exists():
                self.page_wall.place_forget()
        except Exception:
            pass

    def open_theme_editor(self):
        """在主窗口右栏里内嵌显示编辑器，不再另开窗口。"""
        if self.page_theme is None or not self.page_theme.winfo_exists():
            self.page_theme = tk.Frame(self.R, bg=COL["win"])
        self._fit_page(self.page_theme)
        self.page_theme.lift()
        ed = self._theme_editor
        if ed is not None and ed.winfo_exists():
            return
        layout = self.cfg.get("theme_layout") or TR.default_theme()
        adir = self.cfg.get("theme_assets") or os.path.join(HERE, "theme_assets") or os.path.join(RES, "theme_assets")
        try:
            ed = theme_editor.ThemeEditor(
                self.page_theme, layout, self._apply_theme, adir, app=self,
                on_close=self._close_theme_page, width=1030)
            ed.place(x=0, y=0, width=self._rw(), height=self._rh())
            self._theme_editor = ed
        except Exception:
            import traceback, io as _io
            with _io.open(os.path.join(HERE, "error.log"), "a", encoding="utf-8") as _f:
                _f.write("\n[open_theme_editor]\n" + traceback.format_exc())
            self._theme_editor = None

    def _close_theme_page(self):
        """编辑器点「返回」：收起内嵌页，回到连接与投屏。"""
        self._theme_editor = None
        try:
            self.page_theme.place_forget()
            for w in list(self.page_theme.winfo_children()):
                w.destroy()
        except Exception:
            pass
        self.on_nav("main")

    # ---------- 板子按键事件（板子广播 ESP32-BUTTON|动作|IP 到 3334） ----------
    def _ui_call(self, fn):
        """后台线程调用：把 fn 交给主线程执行。

        tkinter 不是线程安全的，跨线程直接调 root.after / widget.config
        会抛 RuntimeError: main thread is not in main loop，或者静默丢事件
        （表现就是"点了没反应""找不到板子"）。统一走这个队列。
        """
        if not hasattr(self, "_ui_q"):
            self._ui_q = queue.Queue()
        self._ui_q.put(fn)

    def _poll_ui_queue(self):
        if self._quitting:
            return
        for _ in range(16):
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                import traceback
                try:
                    with open(os.path.join(HERE, "error.log"), "a", encoding="utf-8") as f:
                        f.write("\n--- ui_call ---\n" + traceback.format_exc())
                except Exception:
                    pass
        self.root.after(50, self._poll_ui_queue)

    def _start_btn_listener(self):
        self._last_btn_action = ""
        self._last_btn_time = 0.0
        self._last_cycle_mode = self.mode if self.mode in self.BOARD_CYCLE else "overlay"
        self._wallclock_on = False          # 板子此刻是不是在放「卡上壁纸 + 时钟」
        self._stream_before_wall = False    # 进壁纸时钟之前是不是在投屏
        if not hasattr(self, "_btn_q"):
            self._btn_q = queue.Queue()
        if not hasattr(self, "_ui_q"):
            self._ui_q = queue.Queue()   # 必须先建出来，轮询紧接着就要用
        threading.Thread(target=self._btn_listen_loop, daemon=True).start()
        self.root.after(60, self._poll_btn_queue)
        self.root.after(80, self._poll_ui_queue)

    def _poll_btn_queue(self):
        """主线程定时把按键队列里的动作取出来执行。"""
        if self._quitting:
            return
        if not getattr(self, "_poll_seen", False):
            self._poll_seen = True
            try:
                open("btn_debug.log","a",encoding="utf-8").write("poll started\n")
            except Exception:
                pass
        for _ in range(8):
            try:
                action = self._btn_q.get_nowait()
            except queue.Empty:
                break
            try:
                open("btn_debug.log","a",encoding="utf-8").write("ACTION %s\n" % action)
            except Exception:
                pass
            try:
                self._handle_board_action(action)
            except Exception as _e:
                try:
                    open("btn_debug.log","a",encoding="utf-8").write("ACTION ERR %r\n" % (_e,))
                except Exception:
                    pass
        self.root.after(60, self._poll_btn_queue)

    def _btn_listen_loop(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind(("0.0.0.0", 3334))
        except OSError as _e:
            try:
                open("btn_debug.log","a",encoding="utf-8").write("bind fail: %r\n" % (_e,))
            except Exception:
                pass
            return
        s.settimeout(1.0)
        while not self._quitting:
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            text = data.decode("utf-8", "ignore")
            try:
                open("btn_debug.log","a",encoding="utf-8").write("recv %s: %r\n" % (addr, text[:60]))
            except Exception:
                pass
            if text.startswith("ESP32-BUTTON|"):
                parts = text.split("|")
                action = parts[1] if len(parts) > 1 else ""
                if len(parts) > 2 and parts[2] and not self.board_ip:
                    self.board_ip = parts[2]
                    self.cfg["ip"] = parts[2]
                    save_config(self.cfg)
                # tkinter 不是线程安全的：绝不能在这里直接调 root.after，
                # 否则程序繁忙时会抛 RuntimeError: main thread is not in main loop，
                # 或者静默丢事件（表现就是"板子上按了没反应"）。
                # 只把动作丢进队列，由主线程定时取。
                if action:
                    # 固件一次按键会发两个包（本网段广播 + 255.255.255.255），
                    # 这里收到两份；不去重的话按一下会连跳两步。
                    _now = time.time()
                    if (self._last_btn_action == action
                            and _now - self._last_btn_time < 0.35):
                        continue
                    self._last_btn_action = action
                    self._last_btn_time = _now
                    self._btn_q.put(action)
        try:
            s.close()
        except Exception:
            pass

    # 板子按键循环的模式：故意不含 rotate。
    # rotate 靠 rot_deg 控制，0° 时和桌面画面看起来完全一样，
    # 连续按几下切进去会以为板子没反应。要旋转请在界面上点「旋转屏幕」。
    BOARD_CYCLE = ["status", "overlay", "wallclock"]
    BOARD_CYCLE_KEYS = ("status", "overlay", "wallclock")

    def _handle_board_action(self, action):
        if action in ("MODE_NEXT", "THEME_NEXT"):
            # 当前在「旋转屏幕」这一档时，从最近一次的非旋转模式接着走，
            # 不要硬跳回实时桌面（否则会觉得"按一下就闪回桌面了"）。
            cur = self.mode if self.mode in self.BOARD_CYCLE else self._last_cycle_mode
            if cur not in self.BOARD_CYCLE:
                cur = None
            if cur is None:
                nxt = self.BOARD_CYCLE[0]
            else:
                i = self.BOARD_CYCLE.index(cur)
                nxt = self.BOARD_CYCLE[(i + 1) % len(self.BOARD_CYCLE)]
            self._last_cycle_mode = nxt
            self.on_mode(nxt)
            self.hint.config(text="板子按键切换 → %s（共 %d 种，再按继续）" % (
                dict(MODES)[nxt], len(self.BOARD_CYCLE)), fg=COL["ok"])
        elif action == "PC_SHUTDOWN":
            self.hint.config(text="板子上按了关机确认（本程序没有真关机，要真关机告诉我）", fg=COL["bad"])

    def _apply_theme(self, layout, assets_dir):
        if not assets_dir:
            assets_dir = os.path.join(HERE, "theme_assets")
        if not os.path.isabs(assets_dir):
            assets_dir = os.path.join(HERE, assets_dir)
        self.cfg["theme_layout"] = layout
        self.cfg["theme_assets"] = assets_dir
        save_config(self.cfg)
        self.on_mode("status")
        self.hint.config(text="主题已应用，板子上的「电脑状态」就是你现在画的样子", fg=COL["ok"])

    def _theme_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("主题制作中心")
        dlg.configure(bg=C_WIN)
        dlg.geometry("460x300")
        dlg.transient(self.root)
        dlg.grab_set()

        tk.Label(dlg, text="「电脑状态」页的背景图", bg=C_WIN, fg=C_TEXT,
                 font=F_H).pack(anchor="w", padx=24, pady=(22, 4))
        tk.Label(dlg, text="选一张图当底色，会自动裁成 320x240 并压暗，\n上面的 CPU/内存/显卡/磁盘 数字照常显示。",
                 bg=C_WIN, fg=C_DIM, font=F_BODY, justify="left").pack(anchor="w", padx=24)

        cur = tk.Label(dlg, text=self.cfg.get("theme_bg") or "（默认纯色）",
                       bg=C_INPUT, fg=C_TEXT, font=F_SMALL, anchor="w",
                       wraplength=400, justify="left")
        cur.pack(fill="x", padx=24, pady=12, ipady=6)

        def pick():
            p = filedialog.askopenfilename(
                parent=dlg, title="选背景图",
                filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.webp")])
            if p:
                self.cfg["theme_bg"] = p
                save_config(self.cfg)
                cur.config(text=p)
                self.hint.config(text="主题已换，切到「电脑状态」页看效果", fg=COL["ok"])

        def clear():
            self.cfg["theme_bg"] = ""
            save_config(self.cfg)
            cur.config(text="（默认纯色）")
            self.hint.config(text="主题已恢复默认", fg=COL["dim"])

        row = tk.Frame(dlg, bg=C_WIN)
        row.pack(fill="x", padx=24, pady=8)
        tk.Button(row, text="选图片", command=pick, bg=C_ACCENT, fg="#fff", relief="flat",
                  bd=0, cursor="hand2", font=F_BODY, padx=18, pady=6).pack(side="left")
        tk.Button(row, text="恢复默认", command=clear, bg=C_CARD, fg=C_TEXT, relief="flat",
                  bd=0, cursor="hand2", font=F_BODY, padx=18, pady=6).pack(side="left", padx=10)
        tk.Button(row, text="关闭", command=dlg.destroy, bg=C_CARD, fg=C_TEXT, relief="flat",
                  bd=0, cursor="hand2", font=F_BODY, padx=18, pady=6).pack(side="right")

    def on_mode(self, key):
        if key not in dict(MODES):
            key = "overlay"
        if key in self.BOARD_CYCLE:
            self._last_cycle_mode = key
        was_wall = self._wallclock_on
        self.mode = key
        self.cfg["mode"] = key
        save_config(self.cfg)
        self._paint_states()
        self._paint_mode_now()
        if key == "wallclock":
            self.to_wallclock()
            return
        if was_wall:
            # 从壁纸时钟切回普通模式：先撤掉板子上的壁纸，然后恢复投屏。
            # 三种普通模式都是电脑推画面过去的，所以一律把投屏接上，
            # 不看你进壁纸之前是不是在投屏（否则点了「桌面叠加」还是黑屏，很像坏了）。
            self._wallclock_on = False
            self._stream_before_wall = False
            self._leave_wall()
            self.hint.config(text="正在恢复投屏…", fg=COL["warn"])
            self.root.after(260, self.on_start)
            return
        self._refresh()          # 立刻出一帧，板子上马上能看到变化

    # ---------- 壁纸 + 时钟（第三种模式）----------
    def to_wallclock(self):
        """板子显示卡上的壁纸 + 时间日期。它和投屏是互斥的，所以先停投屏。"""
        ip = (self.ip_var.get() or "").strip()
        if not ip or ip == "自动发现":
            ip = self.board_ip
        if not ip:
            self.hint.config(text="先找到板子再切壁纸时钟", fg=COL["warn"])
            return
        was = bool(self.running)
        self._stream_before_wall = was
        if was:
            self.on_stop()
        self.hint.config(text="正在让板子显示卡上的壁纸 + 时钟…", fg=COL["warn"])

        def work():
            ok, err = False, None
            try:
                sd = protocol.SdCard(ip)
                # 先等板子真的没有帧在路上了：投屏停下的瞬间可能还有最后一帧
                # 在 TCP 缓冲里，那一帧会把刚上屏的壁纸顶掉（wallActive 被清）。
                for _ in range(20):
                    st = sd.wall_state() or {}
                    now = st.get("now")           # 只是为了别的字段，不参与判断
                    try:
                        import json as _j, urllib.request as _u
                        with _u.urlopen(_u.Request(protocol.board_url(ip) + "/status"),
                                        timeout=2.0) as r:
                            d = _j.loads(r.read().decode("utf-8", "replace") or "{}")
                    except Exception:
                        d = {}
                    if not d.get("streaming"):
                        break
                    time.sleep(0.15)
                time.sleep(0.35)                  # 给最后一帧解码留点时间
                # 上壁纸 + 校验；板子要是又被顶掉，就再上（最多 4 次）
                for i in range(4):
                    sd.wall(show=True, clock=True)
                    time.sleep(0.45)
                    st = sd.wall_state() or {}
                    if st.get("on"):
                        ok = True
                        break
                if not ok:
                    err = "板子没把壁纸留住（可能还有别的投屏连着）"
            except Exception as e:
                err = str(e)[:60]
            self._ui_call(lambda: self._wall_entered(ok, err))

        threading.Thread(target=work, daemon=True).start()

    def _wall_entered(self, ok, err):
        self._wallclock_on = bool(ok)
        if ok:
            self.hint.config(text="板子上是卡里的壁纸 + 时钟；点其它模式或「开始投屏」就切回去",
                             fg=COL["accent"])
        else:
            self.hint.config(text="壁纸时钟切不过去：%s" % (err or "板子没回话"), fg=COL["bad"])
        self._paint_mode_now()

    def _leave_wall(self):
        ip = self.board_ip or self.cfg.get("ip") or ""
        if not ip:
            return

        def work():
            try:
                protocol.SdCard(ip).wall(show=False)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _paint_mode_hint(self, st):
        """壁纸/相册在台上时，把"怎么退出"写在下面那行提示里。"""
        try:
            if st.get("wall"):
                self.hint.config(text="板子正在显示壁纸：按板子 BOOT 键，或点「开始投屏」就回到投屏",
                                 fg=COL["accent"])
            elif st.get("album"):
                self.hint.config(text="板子正在自己轮播相册：投一帧或按板子 BOOT 键就停",
                                 fg=COL["accent"])
        except Exception:
            pass

    def _paint_mode_now(self):
        """「连接与投屏」页上那行『当前：…』。

        不只显示电脑这边选了什么模式，还要显示板子此刻到底在放什么 ——
        在板子上按 BOOT 键切换、或者开着壁纸/相册时，这一行都会跟着变。
        """
        st = self.board_state or {}
        if st.get("wall"):
            txt = "当前：壁纸（卡里的图）"
            fg = COL["accent"]
        elif st.get("album"):
            txt = "当前：相册轮播中"
            fg = COL["accent"]
        else:
            txt = "当前：%s" % dict(MODES).get(self.mode, self.mode)
            fg = COL["text"]
        try:
            self.mode_now.config(text=txt, fg=fg)
        except Exception:
            pass

    def _board_state_loop(self):
        """每 2 秒读一次板子 /status，只取显示状态，不改任何设置。"""
        _fails = 0
        _last_find = 0.0
        while not self._quitting:
            ip = self.board_ip or self.cfg.get("ip") or ""
            if ip:
                try:
                    import json as _json
                    import urllib.request as _ur
                    url = protocol.board_url(ip) + "/status"
                    with _ur.urlopen(_ur.Request(url), timeout=2.5) as r:
                        d = _json.loads(r.read().decode("utf-8", "replace") or "{}")
                    if isinstance(d, dict):
                        self.board_state = d
                        _fails = 0
                        self._ui_call(lambda: (self._set_bat(d), self._set_wifi(d)))
                        # 板子正在放壁纸 → 顺手取一张按屏上样式叠好时钟的预览，
                        # 让左侧「实时画面」显示板子真实的样子（8 秒最多一次）。
                        # 固件重启后 wall 会变 false，这时清掉旧图，别一直显示过期的。
                        if d.get("wall"):
                            if time.time() - self._wall_img_at > 8.0:
                                self._wall_img_at = time.time()
                                try:
                                    self._wall_img = wall_page.fetch_wall_preview(
                                        ip, d.get("clockNow"),
                                        bat_pct=(d.get("batPct") if d.get("bat") else None),
                                        rssi=d.get("rssi"),
                                        style=(d.get("wallStyle") or 0))
                                except Exception:
                                    pass
                        elif self._wall_img is not None:
                            self._wall_img = None
                except Exception:
                    _fails += 1
                    # 连续读不到状态 → 板子可能换了 IP，主动重新发现（15 秒最多一次）
                    if _fails >= 3 and time.time() - _last_find > 15.0:
                        _fails = 0
                        _last_find = time.time()
                        self._ui_call(self.on_find)
            for _ in range(20):
                if self._quitting:
                    return
                time.sleep(0.1)

    def _ctl(self):
        """按当前板子 IP 取一个控制对象。"""
        ip = self.cfg.get("ip") or ""
        if not ip:
            self.hint.config(text="还没找到板子，先点「自动发现」", fg=COL["warn"])
            return None
        return protocol.BoardControl(ip)

    def on_toggle_sleep(self):
        def work():
            ctl = protocol.BoardControl(self.cfg.get("ip") or "")
            now_sleeping = ctl.toggle_sleep()
            self._ui_call(lambda: self._sleep_done(now_sleeping))
        threading.Thread(target=work, daemon=True).start()
        self.hint.config(text="正在切换屏幕…", fg=COL["dim"])

    def _sleep_done(self, sleeping):
        if sleeping is None:
            self._paint_sleep_btn(None)
            self.hint.config(text="板子没响应，检查是不是掉线了", fg=COL["bad"])
            return
        self._paint_sleep_btn(bool(sleeping))
        self.hint.config(text="板子屏幕已关闭（点「亮屏」或按住屏幕 3 秒唤醒）"
                              if sleeping else "板子屏幕已点亮", fg=COL["ok"])

    def _sync_sleep_state(self):
        """启动/找到板子时同步一次息屏状态（只读，不切换）。"""
        ip = self.cfg.get("ip") or ""
        if not ip:
            return

        def work():
            got = protocol.BoardControl(ip).sleeping()
            self._ui_call(lambda: self._paint_sleep_btn(got))
        threading.Thread(target=work, daemon=True).start()

    def _paint_sleep_btn(self, sleeping):
        # fg 传色板键名而不是 #rrggbb：换肤只改 COL，按钮自己就知道该用哪个颜色
        self._sleeping = sleeping
        try:
            if sleeping:
                self.btn_sleep.config(text="亮屏", bg=COL["accent"], fg="sel_fg")
            else:
                self.btn_sleep.config(text="关屏", bg=COL["card"], fg="text")
        except Exception:
            pass

    def on_reconnect(self):
        ip = self.cfg.get("ip") or ""
        if not ip:
            self.hint.config(text="还没找到板子，先点「自动发现」", fg=COL["warn"])
            return
        self.hint.config(text="已让板子重连 WiFi，等它自己回来（10 秒左右）…", fg=COL["dim"])

        def work():
            ok = protocol.BoardControl(ip).reconnect()
            def fin():
                if ok:
                    self.hint.config(text="板子正在重连 WiFi，若一直不回来就拔插一次 USB",
                                     fg=COL["ok"])
                else:
                    self.hint.config(text="重连指令没发出去，可能板子已掉线", fg=COL["bad"])
            self._ui_call(fin)
        threading.Thread(target=work, daemon=True).start()

    def on_rotate(self):
        """旋转是旋钮不是模式：点一下当前画面就转 90°，不影响正在看哪一页。"""
        cur = self.cfg.get("rot_deg")
        deg = ((0 if cur is None else int(cur)) + 90) % 360
        self.cfg["rot_deg"] = deg
        save_config(self.cfg)
        self._sync_rotate_ui()
        self.hint.config(text="画面已旋转 %d°（电脑状态、桌面都跟着转）" % deg,
                         fg=COL["dim"])
        self._refresh()

    def _sync_rotate_ui(self):
        """按钮文字和下面那行角度提示，都跟着 rot_deg 走。"""
        deg = int(self.cfg.get("rot_deg") or 0) % 360
        b = getattr(self, "btn_rotate", None)
        if b is not None:
            b.config(text="旋转 %d°" % deg,
                     bg=(COL["accent"] if deg else COL["card"]),
                     fg=("#ffffff" if deg else COL["text"]),
                     activebackground=COL["accent_hi"],
                     activeforeground="#ffffff")
        if getattr(self, "rot_lbl", None) is not None:
            self.rot_lbl.config(
                text="输出旋转：%d°（点一下转 90°）" % deg if deg else "输出旋转：0°（点一下转 90°）")

    # ---------------- 网络（WiFi） ----------------
    _WIFI_GRADE = ((-55, "很强", "ok"), (-65, "强", "ok"),
                   (-75, "一般", "warn"), (-85, "弱", "warn"))

    def _wifi_grade(self, rssi):
        try:
            rssi = int(rssi)
        except Exception:
            return ("—", "dim")
        for lim, name, key in self._WIFI_GRADE:
            if rssi >= lim:
                return (name, key)
        return ("很弱", "bad")

    def _set_wifi(self, st=None):
        """右上 WiFi 牌子：只看板子那边连的信号强弱，详情点开弹窗。"""
        lab = getattr(self, "wifi_state", None)
        if lab is None:
            return
        st = st if isinstance(st, dict) else (self.board_state or {})
        try:
            if not st or not st.get("ssid"):
                lab.config(text="WiFi 未连接", fg=COL["dim"])
                return
            name, key = self._wifi_grade(st.get("rssi"))
            lab.config(text="WiFi %s" % name, fg=COL[key])
        except Exception:
            pass

    def _pc_wifi(self):
        """读电脑自己连的无线网（netsh），失败就返回空。"""
        try:
            out = subprocess.run(["netsh", "wlan", "show", "interfaces"],
                                 capture_output=True, text=True,
                                 timeout=4, errors="ignore",
                                 creationflags=0x08000000).stdout
        except Exception:
            return {}
        d = {}
        for raw in (out or "").splitlines():
            line = raw.strip()
            for tag, key in (("SSID", "ssid"), ("信号", "signal"),
                             ("Signal", "signal"), ("状态", "state"),
                             ("State", "state"), ("接收速率", "rx"),
                             ("Receive rate", "rx")):
                if line.startswith(tag) and ":" in line:
                    val = line.split(":", 1)[1].strip()
                    if key == "ssid" and d.get("ssid"):
                        continue
                    d.setdefault(key, val)
        return d

    def _pc_wifi_loop(self):
        """20 秒读一次电脑的无线状态（netsh 起进程要几十毫秒，别太勤）。"""
        while not self._quitting:
            try:
                self.pc_wifi = self._pc_wifi()
            except Exception:
                pass
            time.sleep(20)

    def open_net_popup(self):
        """网络详情：左边板子、右边电脑。"""
        if getattr(self, "_net_win", None) is not None:
            try:
                self._net_win.lift()
                return
            except Exception:
                self._net_win = None
        st = self.board_state or {}
        pc = getattr(self, "pc_wifi", {}) or {}
        W2, H2 = 620, 380
        win = tk.Toplevel(self.root)
        self._net_win = win
        win.title("网络")
        win.configure(bg=COL["win"])
        win.transient(self.root)
        win.resizable(False, False)
        x = self.root.winfo_rootx() + (self.root.winfo_width() - W2) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - H2) // 3
        win.geometry("%dx%d+%d+%d" % (W2, H2, max(0, x), max(0, y)))

        tk.Label(win, text="网络", bg=C_WIN, fg=C_TITLE, font=F_TITLE,
                 anchor="w").place(x=24, y=18, width=300, height=34)
        tk.Label(win, text="板子走无线，电脑通过热点或路由器连它", bg=C_WIN, fg=C_DIM,
                 font=F_BODY, anchor="w").place(x=24, y=54, width=460, height=22)

        def card(x0, title):
            c = ui_kit.Card(win, 272, 208, radius=12, fill="card", border="line",
                            parent_bg="win")
            c.place(x=x0, y=96, width=272, height=208)
            tk.Label(c, text=title, bg=C_CARD, fg=C_TITLE, font=F_H,
                     anchor="w").place(x=16, y=12, width=240, height=26)
            return c

        def row(c, i, k, v, key="text"):
            tk.Label(c, text=k, bg=C_CARD, fg=C_DIM, font=F_SMALL,
                     anchor="w").place(x=16, y=48 + i * 30, width=80, height=22)
            tk.Label(c, text=v, bg=C_CARD, fg=COL.get(key, C_TEXT), font=F_BODY,
                     anchor="w").place(x=100, y=46 + i * 30, width=160, height=26)

        cb = card(24, "板子这边")
        if st.get("ssid"):
            name, key = self._wifi_grade(st.get("rssi"))
            row(cb, 0, "WiFi 名", str(st.get("ssid")), "text")
            row(cb, 1, "信号", "%s（%s dBm）" % (name, st.get("rssi")), key)
            row(cb, 2, "地址", str(st.get("ip") or self.board_ip or "—"))
            row(cb, 3, "端口", "3333（投屏）")
        else:
            row(cb, 0, "状态", "没连上", "dim")
            row(cb, 1, "提示", "点「连 WiFi」配网络", "dim")

        cp = card(324, "电脑这边")
        if pc.get("ssid"):
            row(cp, 0, "WiFi 名", str(pc.get("ssid")), "text")
            row(cp, 1, "信号", str(pc.get("signal") or "—"), "text")
            row(cp, 2, "接收速率", str(pc.get("rx") or "—"), "text")
            row(cp, 3, "状态", str(pc.get("state") or "—"))
        else:
            row(cp, 0, "状态", "没连无线（或有线）", "dim")
            row(cp, 1, "提示", "板子只能连 2.4G", "dim")

        tk.Label(win, text="板子只支持 2.4GHz，5G 热点它连不上。",
                 bg=C_WIN, fg=C_DIM, font=F_SMALL, anchor="w").place(
            x=24, y=322, width=W2 - 24 - 104 - 24, height=22)
        btn = ui_kit.Btn(win, "知道了", w=104, h=34, variant="secondary",
                         parent_bg="win", cmd=win.destroy)
        btn.place(x=W2 - 24 - 104, y=316, width=104, height=34)
        win.bind("<Escape>", lambda e: win.destroy())
        win.protocol("WM_DELETE_WINDOW", win.destroy)

    def _set_bat(self, st=None):
        """右上角电池牌子：板子接了电池就显示百分比，没接就写「未接电池」。"""
        lab = getattr(self, "bat_state", None)
        if lab is None:
            return
        st = st if isinstance(st, dict) else (self.board_state or {})
        try:
            if not st:
                lab.config(text="电池 —", fg=COL["dim"])
                return
            if not st.get("bat"):
                lab.config(text="未接电池", fg=COL["dim"])
                return
            pct = int(st.get("batPct") or 0)
            key = "ok" if pct >= 60 else ("warn" if pct >= 25 else "bad")
            lab.config(text="电池 %d%%" % pct, fg=COL[key])
            self._bat_mv = int(st.get("batMv") or 0)
        except Exception:
            pass

    def _set_top_state(self, text, key="dim"):
        """右上角那个小圆牌子。"""
        self._top_text, self._top_key = text, key
        lab = getattr(self, "top_state", None)
        if lab is None:
            return
        try:
            lab.config(text=text, fg=COL.get(key, COL["dim"]))
        except Exception:
            pass

    # ---------- 连接 ----------
    def on_find(self):
        self.hint.config(text="正在查找板子…", fg=COL["warn"])
        self.root.update_idletasks()

        def work():
            ip = discover(timeout=1.4) or discover_from_connections()
            self._ui_call(lambda: self._found(ip))

        threading.Thread(target=work, daemon=True).start()

    def _found(self, ip):
        if ip:
            _old = self.board_ip
            self.board_ip = ip
            self.ip_var.set(ip)
            self.cfg["ip"] = ip
            save_config(self.cfg)
            if self.running and _old and ip != _old:
                # 板子换了地址（热点 DHCP 重新分配、板子重启都会变），
                # 光改输入框没用，得把投屏这条连接挪到新地址上
                self.hint.config(text="板子换地址了：%s → %s，正在重连…"
                                      % (_old, ip), fg=COL["warn"])
                self.on_stop()
                self.root.after(200, self.on_start)
                return
            if self.running:
                self.hint.config(text="投屏中 → %s" % ip, fg=COL["ok"])
            elif self.cfg.get("autoconnect"):
                # 勾了「启动后自动连接并投屏」，找到就直接开始
                if self.mode == "wallclock":
                    self.hint.config(text="已找到 %s，切到壁纸 + 时钟…" % ip, fg=COL["ok"])
                    self.root.after(120, self.to_wallclock)
                else:
                    self.hint.config(text="已找到 %s，自动开始投屏…" % ip, fg=COL["ok"])
                    self.root.after(120, self.on_start)
            else:
                self.hint.config(text="找到 %s，点「开始投屏」" % ip, fg=COL["ok"])
            # 把板子上的触摸板状态拉回上次记录值，保证按钮显示与实际一致
            self.root.after(400, self._sync_hid_state)
            # 息屏状态也同步一次，避免按钮显示与实际不一致
            self.root.after(430, self._sync_sleep_state)
        else:
            self.hint.config(text="没找到板子，检查板子是否连着同一个 WiFi", fg=COL["bad"])

    # ---------- 投屏 ----------
    def on_start(self):
        if self.running:
            return
        if self._wallclock_on or self.mode == "wallclock":
            # 手动点「开始投屏」= 不想要壁纸了，回到「桌面 + 状态叠加」
            self._wallclock_on = False
            self._leave_wall()
            self.mode = "overlay"
            self.cfg["mode"] = "overlay"
            save_config(self.cfg)
            self._paint_states()
        ip = (self.ip_var.get() or "").strip()
        if not ip or ip == "自动发现":
            ip = self.board_ip
        if not ip:
            self.on_find()
            self.hint.config(text="先找到板子再投屏", fg=COL["warn"])
            return
        self.board_ip = ip
        try:
            fps = max(1, min(30, int(self.fps_var.get())))
            q = max(20, min(95, int(self.q_var.get())))
        except ValueError:
            fps, q = 8, 50
        self.cfg.update({"ip": ip, "fps": fps, "quality": q})
        save_config(self.cfg)

        if self.cap is None:
            self.cap = ScreenCapture()
        self._quality = q
        self._base_q = q
        self.streamer = Streamer(ip, self._encode_frame, fps_limit=float(fps))
        self.streamer.start()
        self.running = True
        # 投屏中：绿色表示正在跑。字色必须跟着皮肤走，否则浅色下是"浅绿底 + 白字"
        self.btn_start.config(text="投屏中", bg=COL["ok_bg"], fg=COL["ok"],
                              activebackground=COL["ok_bg"], activeforeground=COL["ok"])
        self._set_top_state("正在连接…", "warn")
        self.hint.config(text="正在连接 %s …" % ip, fg=COL["warn"])

    def _encode_frame(self):
        t0 = time.time()
        img = self._build_frame()
        if img is None:
            return None
        buf = io.BytesIO()
        # 只有「电脑状态」是纯静态画面，不吃带宽，用高质量编码让字更清楚。
        # 「桌面 + 状态叠加」底下还是实时桌面，帧大就会把板子压死：
        # q92 一帧 31KB，板子解码不过来，实测只剩 4 fps；按画质档位编就回到 7~8。
        status_only = (self.mode == "status")
        q = 92 if status_only else self._quality
        img.convert("RGB").save(buf, format="JPEG", quality=q, subsampling=0)
        data = buf.getvalue()
        self.kbytes = int(len(data) / 1024)
        self._send_ms = (time.time() - t0) * 1000.0

        # 自适应：只有纯状态页不受帧率约束，其余照样降质保帧率
        if self.cfg.get("adaptive") and not status_only:
            budget = 1000.0 / max(1, int(self.cfg.get("fps", 8))) * 1.15
            if self._send_ms > budget and self._quality > 25:
                self._quality = max(25, self._quality - 3)
            elif self._send_ms < budget * 0.55 and self._quality < self._base_q:
                self._quality = min(self._base_q, self._quality + 2)
        return data

    def _build_frame(self):
        cpu = self.sys.cpu()
        used, total, pct = self.sys.memory()
        free, dtot, dq = self.sys.disk()
        g = self.sys.gpu_peek()          # 不吃 nvidia-smi，界面替它刷
        info = {
            "cpu": cpu, "mem_pct": pct, "mem_used": used, "mem_total": total,
            "gpu_util": g.get("util"), "gpu_temp": g.get("temp"),
            "gpu_mem": g.get("mem"), "cpu_temp": self.sys.temp_peek(),
        }
        # 板子电量：接了电池才有，没接就是 None（叠加页据此决定要不要写）
        _bs = self.board_state or {}
        info["bat_pct"] = int(_bs.get("batPct") or 0) if _bs.get("bat") else None
        extra = {"disk_free": free, "disk_pct": dq, "fps": self.last_fps, "kbytes": self.kbytes}

        w = 320
        if self.mode == "status":
            # 「电脑状态」就是主题页：主题制作中心改的就是这一页
            layout = self.cfg.get("theme_layout") or TR.default_theme()
            adir = self.cfg.get("theme_assets") or os.path.join(HERE, "theme_assets") or os.path.join(RES, "theme_assets")
            if not os.path.isabs(adir):
                adir = os.path.join(HERE, adir)
            ds = self.sys.disks()
            tot_u = sum(x["used"] for x in ds)
            tot_a = sum(x["total"] for x in ds)
            img = TR.render(layout, {
                "cpu_load": cpu, "cpu_temp": self.sys.cpu_temp_poll(),
                "ram_load": pct, "ram_used": used,
                "gpu_load": g.get("util"), "gpu_temp": g.get("temp"),
                "gpu_mem": g.get("mem"),
                "disk_used": dq, "disk_free": free,
                "disk_all": (tot_u / tot_a * 100.0) if tot_a else 0.0,
                "disk_list": "   ".join("%s %d%%" % (x["letter"], round(x["percent"])) for x in ds) or "—",
                "date": time.strftime("%Y/%m/%d"), "time": time.strftime("%H:%M:%S"),
            }, adir, (w, 240))
            shot = img
            self._thumb_pil = img.copy()   # 电脑状态页也要给缩略图供帧，否则左栏空白
        else:
            shot = self.cap.grab()
            if shot is None:
                return None

        # 旋转是「旋钮」，不是模式：不管当前是桌面、电脑状态还是叠加，
        # 都按 rot_deg 把画面整体转过去（90/270 会交换长宽），再统一缩放。
        _c = self.cfg.get("rot_deg")
        deg = (0 if _c is None else int(_c)) % 360
        if deg:
            shot = shot.rotate(-deg, expand=True)
        # 完整装进 320x240：等比缩放 + 补黑边，不裁边不变形
        TW, TH = w, 240
        sw, sh = shot.size
        scale = min(TW / float(sw), TH / float(sh))
        nw, nh = int(sw * scale + 0.5), int(sh * scale + 0.5)
        shot = shot.resize((nw, nh), Image.LANCZOS)
        if (nw, nh) != (TW, TH):
            canvas = Image.new("RGB", (TW, TH), (0, 0, 0))
            canvas.paste(shot, ((TW - nw) // 2, (TH - nh) // 2))
            shot = canvas
        if self.mode == "overlay":
            shot = overlay_status(shot, info, extra)
        if self.cfg.get("invert"):
            shot = ImageOps.invert(shot.convert("RGB"))
        try:
            self._thumb_pil = shot.copy()
        except Exception:
            pass
        return shot

    def stream_pause(self, on=True):
        """TF 卡上传/下载时暂停投屏：板子那边也在传文件时不收帧。"""
        if self.streamer:
            try:
                self.streamer.pause(on)
            except Exception:
                pass

    def on_stop(self):
        self.running = False
        if self.streamer:
            try:
                self.streamer.stop()
            except Exception:
                pass
            self.streamer = None
        self.btn_start.config(text="开始投屏", bg=COL["accent"], fg=COL["sel_fg"],
                              activebackground=COL["accent_hi"],
                              activeforeground=COL["sel_fg"])
        self._set_top_state("已就绪 · 未投屏" if self.board_ip
                            else "板子未连接", "dim")
        self.hint.config(text="已停止", fg=COL["dim"])

    # ---------- 触摸板 ----------
    def on_toggle_hid(self):
        if not self.board_ip:
            self.on_find()
            self.hint.config(text="先找到板子", fg=COL["warn"])
            return

        def work():
            try:
                sw = HidSwitch(self.board_ip)
                cur = sw.read_only()          # 先读板子真实状态，别靠猜
                if cur is None:
                    cur = bool(self.cfg.get("hid_on"))
                state, err = sw.set(not cur), None
            except Exception as e:
                state, err = None, str(e)
            self._ui_call(lambda: self._hid_done(state, err))

        threading.Thread(target=work, daemon=True).start()

    def _sync_hid_state(self):
        """启动/发现板子后调用：按记录值把板子设成一致，并刷新按钮。"""
        ip = self.board_ip
        if not ip:
            return

        def work():
            got = None
            try:
                got = HidSwitch(ip).read_only()   # 只读，绝不乱切
            except Exception:
                got = None
            if got is None:
                self._ui_call(self._paint_hid_btn)
                return
            # 板子真实状态为准；和记录不一致就按板子改记录
            self.cfg["hid_on"] = bool(got)
            save_config(self.cfg)
            self._ui_call(lambda: self._paint_hid_btn(bool(got)))

        threading.Thread(target=work, daemon=True).start()

    def _hid_done(self, state, err):
        b = self.nav_btns["hid"]
        if err:
            b.config(bg=COL["card"], fg=COL["bad"], text="◉  触摸板：失败")
            self.hint.config(text="切换失败：%s" % err[:60], fg=COL["bad"])
        elif state == "开启":
            b.config(bg=COL["ok_bg"], fg=COL["ok"], text="◉  触摸板：开")
            self.hint.config(text="触摸板已开，摸屏能操作电脑", fg=COL["ok"])
            self.cfg["hid_on"] = True
            save_config(self.cfg)
        else:
            b.config(bg=COL["card"], fg=COL["text"], text="◉  触摸板：关")
            self.hint.config(text="触摸板已关", fg=COL["dim"])
            self.cfg["hid_on"] = False
            save_config(self.cfg)

    def _sync_mode_btn_text(self):
        """老名字保留（多处还在调），实际就是刷旋转按钮的文字。"""
        self._sync_rotate_ui()

    # ---------- 外观 ----------
    def toggle_look(self):
        cur = self.cfg.get("look") or "dark"
        self.apply_look("light" if cur == "dark" else "dark")

    def apply_look(self, name, silent=False):
        name = "light" if name == "light" else "dark"
        target = THEMES[name]
        # 旧色 → 新色（按语义键对应，避免维护一张手工颜色映射表）
        m = {}
        for k, v in COL.items():
            if k in NO_MAP:
                continue
            if target.get(k) and target[k] != v:
                m[v] = target[k]
        opts = ("bg", "fg", "activebackground", "activeforeground",
                "highlightbackground", "selectbackground", "selectforeground",
                "insertbackground", "troughcolor", "selectcolor")
        changed = [0]

        def walk(w):
            try:
                kids = w.winfo_children()
            except Exception:
                return
            for c in kids:
                for o in opts:
                    try:
                        cur = str(c.cget(o))
                    except Exception:
                        continue
                    if cur in m:
                        try:
                            c.config(**{o: m[cur]})
                            changed[0] += 1
                        except Exception:
                            pass
                walk(c)
        walk(self.root)
        # 色板跟着换，之后新建的控件也用新颜色
        for k in list(COL.keys()):
            if k in NO_MAP:
                continue
            COL[k] = target.get(k, COL[k])
        _sync_names()
        ui_kit.set_palette(COL)
        # 自绘控件（卡片/按钮/导航/复选框）不走 tk 的 bg/fg，得自己重画
        try:
            ui_kit.repaint_all()
        except Exception:
            pass
        self.cfg["look"] = name
        try:
            theme_editor.set_palette(COL)
            was_open = self.page_theme is not None and self.page_theme.winfo_exists() and self.page_theme.winfo_ismapped()
            if self.page_theme is not None and self.page_theme.winfo_exists():
                self.page_theme.destroy()
            self._theme_win = None
            self._theme_editor = None   # 旧编辑器随 page_theme 一起销毁，引用必须清空
            self.page_theme = None

            was_help = self.page_help is not None and self.page_help.winfo_exists() and self.page_help.winfo_ismapped()
            if self.page_help is not None and self.page_help.winfo_exists():
                self.page_help.destroy()
            self.page_help = None

            was_flash = self.page_flash is not None and self.page_flash.winfo_exists() and self.page_flash.winfo_ismapped()
            if self.page_flash is not None and self.page_flash.winfo_exists():
                self.page_flash.destroy()
            self.page_flash = None

            was_sd = self.page_sd is not None and self.page_sd.winfo_exists() and self.page_sd.winfo_ismapped()
            if self.page_sd is not None and self.page_sd.winfo_exists():
                self.page_sd.destroy()
            self.page_sd = None

            was_wall = self.page_wall is not None and self.page_wall.winfo_exists() and self.page_wall.winfo_ismapped()
            if self.page_wall is not None and self.page_wall.winfo_exists():
                self.page_wall.destroy()
            self.page_wall = None

            if was_open:
                self.root.after(60, self.open_theme_editor)
            if was_help:
                self.root.after(60, self.open_help_page)
            if was_flash:
                self.root.after(60, self.open_flash_page)
            if was_sd:
                self.root.after(60, self.open_sd_page)
            if was_wall:
                self.root.after(60, self.open_wall_page)
        except Exception:
            pass
        save_config(self.cfg)
        self._paint_states()
        # 换肤后重刷"跟着状态变色"的控件：它们记着旧主题的具体色值，
        # 光靠 walk 重映射不够（例如旋转按钮 0° 时的浅色文字会留在白底上）。
        try:
            self._paint_sleep_btn(getattr(self, "_sleeping", None))
        except Exception:
            pass
        for fn in ("_sync_rotate_ui", "_paint_hid_btn", "_sync_mode_ui"):
            try:
                getattr(self, fn)()
            except Exception:
                pass
        try:
            self._set_top_state(getattr(self, "_top_text", ""),
                                getattr(self, "_top_key", "dim"))
        except Exception:
            pass
        self.btn_theme_look.config(text="切换到深色" if name == "light" else "切换到浅色")
        if not silent:
            self.hint.config(text="已切换为%s外观" % ("浅色" if name == "light" else "深色"),
                             fg=COL["ok"])
        return changed[0]

    def open_zoom(self):
        """点缩略图 → 弹一个放大窗口，实时跟着板子画面走。"""
        if self._zoom_win is not None and self._zoom_win.winfo_exists():
            self._zoom_win.deiconify()
            self._zoom_win.lift()
            return
        w = tk.Toplevel(self.root)
        self._zoom_win = w
        w.title("实时画面 · 放大")
        w.configure(bg=COL["win"])
        w.geometry("660x560")
        w.minsize(340, 300)
        w.transient(self.root)

        head = tk.Frame(w, bg=COL["win"], height=44)
        head.pack(fill="x")
        tk.Label(head, text="板子上此刻的画面", bg=COL["win"], fg=COL["text"],
                 font=("Microsoft YaHei UI", 11, "bold")).pack(side="left", padx=16, pady=12)
        self.zoom_info = tk.Label(head, text="", bg=COL["win"], fg=COL["dim"],
                                  font=("Microsoft YaHei UI", 9))
        self.zoom_info.pack(side="right", padx=16)

        self.zoom_lbl = tk.Label(w, bg="#000000", bd=0)
        self.zoom_lbl.pack(fill="both", expand=True, padx=14, pady=(0, 8))

        bar = tk.Frame(w, bg=COL["win"], height=40)
        bar.pack(fill="x", pady=(0, 10))
        tk.Button(bar, text="另存为图片", command=self._zoom_save,
                  bg=COL["card"], fg=COL["text"], relief="flat", bd=0, cursor="hand2",
                  font=("Microsoft YaHei UI", 9), padx=16, pady=5).pack(side="left", padx=16)
        tk.Button(bar, text="关闭", command=w.destroy,
                  bg=COL["card"], fg=COL["text"], relief="flat", bd=0, cursor="hand2",
                  font=("Microsoft YaHei UI", 9), padx=16, pady=5).pack(side="right", padx=16)

        self._zoom_photo = None
        self._tick_zoom()

    def _tick_zoom(self):
        if self._zoom_win is None or not self._zoom_win.winfo_exists():
            self._zoom_win = None
            return
        p = self._view_image()
        if p is not None:
            try:
                a = self.zoom_lbl.winfo_width() or 620
                b = self.zoom_lbl.winfo_height() or 440
                if a > 20 and b > 20:
                    sc = min((a - 8) / float(p.width), (b - 8) / float(p.height))
                    nw, nh = max(1, int(p.width * sc)), max(1, int(p.height * sc))
                    im = p.resize((nw, nh), Image.LANCZOS)
                    self._zoom_photo = ImageTk.PhotoImage(im)
                    self.zoom_lbl.config(image=self._zoom_photo)
                    self.zoom_info.config(text="%d × %d · %s" % (
                        p.width, p.height, self._view_caption()))
            except Exception:
                pass
        self._zoom_win.after(200, self._tick_zoom)

    def _zoom_save(self):
        p = self._view_image()
        if p is None:
            self.hint.config(text="现在没有画面可保存", fg=COL["warn"])
            return
        from tkinter import filedialog
        f = filedialog.asksaveasfilename(
            defaultextension=".png", filetypes=[("PNG 图片", "*.png")],
            initialfile="板子画面_%s.png" % time.strftime("%H%M%S"))
        if not f:
            return
        try:
            p.save(f)
            self.hint.config(text="已保存：%s" % f, fg=COL["ok"])
        except Exception as e:
            self.hint.config(text="保存失败：%s" % e, fg=COL["bad"])

    def _view_image(self):
        """缩略图 / 放大窗 / 另存为 统一从这里取图。

        板子放壁纸时没有投屏帧，`_thumb_pil` 会是空的（或停在最后一帧电脑画面上），
        所以壁纸模式下要用合成好的壁纸预览，否则点开放大窗是黑的、存出来的也是旧画面。
        """
        st = self.board_state or {}
        if st.get("wall") and self._wall_img is not None:
            return self._wall_img
        return self._thumb_pil

    def _view_caption(self):
        """取图同时给一句说明（放大窗右上角用）。"""
        st = self.board_state or {}
        if st.get("wall") and self._wall_img is not None:
            ck = st.get("clockNow") or ""
            return ("壁纸 + 时钟  %s" % ck).strip() if ck else "壁纸 + 时钟"
        return "%.1f fps" % self.last_fps

    def _tick_thumb(self):
        # 壁纸模式下 _view_image() 返回合成好的壁纸预览（没有投屏帧时会停在最后一帧）
        _st = self.board_state or {}
        p = self._view_image()
        if _st.get("wall") and self._wall_img is not None:
            _ck = _st.get("clockNow") or ""
            self.lbl_prevcap.config(text=("板子上：壁纸 %s" % _ck).strip(),
                                    fg=C_SIDE_TEXT)
        elif not _st.get("wall"):
            self.lbl_prevcap.config(text="板子上此刻的样子", fg=C_SIDE_DIM)
        # 同一帧不重复转图：每 300 毫秒重建一次 PhotoImage 会跟推流抢 GIL，
        # 帧率敏感，所以只在真的拿到新帧时重画。
        if p is not None and p is not self._thumb_shown:
            try:
                self._thumb_img = ImageTk.PhotoImage(p.resize((158, 119), Image.BILINEAR))
                self.thumb_lbl.config(image=self._thumb_img, text="")
                self._thumb_shown = p
            except Exception:
                pass
        elif p is None and self._thumb_shown is not None:
            # 从有画面变回没有（停止投屏 / 切走壁纸）：清掉旧图，给一句占位
            self._thumb_shown = None
            self._thumb_img = None
            try:
                self.thumb_lbl.config(image="", text="投屏后这里显示\n板子上的画面",
                                      fg=C_SIDE_DIM, justify="center")
            except Exception:
                pass
        self.root.after(400, self._tick_thumb)

    # ---------- 刷新 ----------
    def _refresh(self):
        try:
            cpu = self.sys.cpu()
            used, total, pct = self.sys.memory()
            free, dtot, dq = self.sys.disk()
            g = self.sys.gpu_poll()
            t = self.sys.cpu_temp_poll()

            ds = self.sys.disks()
            tot_u = sum(x["used"] for x in ds)
            tot_a = sum(x["total"] for x in ds)
            disk_all = (tot_u / tot_a * 100.0) if tot_a else 0.0
            disk_list = "  ".join("%s %d%%" % (x["letter"], round(x["percent"])) for x in ds) or "无磁盘"

            v, sb = self.hw_cards["cpu"]
            v.config(text="%2.0f%%" % cpu)
            sb.config(text=("温度 %d°C" % t) if t else "温度 —")
            v, sb = self.hw_cards["ram"]
            v.config(text="%2.0f%%" % pct)
            sb.config(text="%.1f / %.1f GB" % (used, total))
            v, sb = self.hw_cards["gpu"]
            v.config(text=("%d%%" % g["util"]) if g["util"] is not None else "—")
            sb.config(text=(("%d°C  %s MB" % (g["temp"], g["mem"]))
                            if g["temp"] is not None else (g["name"] or "无独显")[:20]))
            v, sb = self.hw_cards["disk"]
            v.config(text="%2.0f%%" % disk_all)
            sb.config(text=disk_list)
            self._paint_mode_now()
            self._paint_mode_hint(self.board_state or {})

            if self.running:
                now = time.time()
                if not hasattr(self, "_t_last"):
                    self._t_last, self._n_last = now, 0
                st = self.streamer.stats() if self.streamer else (0, 0, "")
                if now - self._t_last >= 1.0:
                    self.last_fps = (st[0] - self._n_last) / (now - self._t_last)
                    self._t_last, self._n_last = now, st[0]
                if st[0] == 0 and st[1] == 0:
                    # 还没发出第一帧，也没报错 —— 正在建立连接
                    self.st1.config(text="正在连接 %s:3333 …" % self.board_ip,
                                    fg=COL["warn"])
                    self._set_top_state("正在连接…", "warn")
                    self.st2.config(text="")
                elif st[0] == 0 and st[1] > 0:
                    # 一帧都没发出去 → 连不上，别假装已连接
                    err = (st[2] or "连接失败")[:46]
                    self.st1.config(text="连不上板子 %s —— %s" % (self.board_ip, err),
                                    fg=COL["bad"])
                    self._set_top_state("连不上板子", "bad")
                    self.hint.config(text="连不上板子，检查：板子和电脑在同一个热点、"
                                          "板子已经开机、上面的提示是不是「等待电脑端连接」",
                                     fg=COL["bad"])
                    # 板子重启或热点重新分配地址后 IP 会变，这里自动再找一次
                    if now - getattr(self, "_auto_find_t", 0.0) > 8.0:
                        self._auto_find_t = now
                        self.hint.config(text="连不上 %s，正在重新查找板子…" % self.board_ip,
                                         fg=COL["warn"])
                        self.on_find()
                else:
                    self.st1.config(
                        text="已连接 %s:3333    累计 %d 帧    JPEG %d KB    Q%d" % (
                            self.board_ip, st[0], self.kbytes, self._quality),
                        fg=COL["text"])
                    self._set_top_state("投屏中   %.1f fps" % self.last_fps, "ok")
                    if self.hint.cget("fg") != COL["ok"]:
                        self.hint.config(text="投屏中 → %s" % self.board_ip, fg=COL["ok"])
                _mv = getattr(self, "_bat_mv", 0)
                self.st2.config(text="实时 %.1f fps    编码 %.0f ms    错误 %d    自适应 %.0f fps   %s%s" % (
                    self.last_fps, self._send_ms, st[1],
                    float(self.cfg.get("fps", 8)), (st[2] or "")[:30],
                    ("    电池 %.2fV" % (_mv / 1000.0)) if _mv > 3000 else ""),
                    fg=COL["dim"])
            else:
                self.st1.config(
                    text=("未连接" if not self.board_ip else "已就绪：%s（未投屏）" % self.board_ip),
                    fg=COL["dim"])
                self._set_top_state("已就绪 · 未投屏" if self.board_ip
                                    else "板子未连接", "dim")
                self.st2.config(text="")
        except Exception:
            pass
        self._set_bat()
        self._set_wifi()
        self.root.after(600, self._refresh)

    # ---------- 其它 ----------
    def on_open_log(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        try:
            os.startfile(LOG_DIR)
        except Exception:
            pass

    def on_close(self):
        if self._quitting:
            self._quit()
            return
        # 有托盘就收进托盘；没有就真退出
        if self.tray:
            self._hide_to_tray()
        else:
            self._quit()


def main():
    root = tk.Tk()
    app = App(root)
    if "--auto" in sys.argv:
        root.after(1500, app.on_start)
    # 调试/自检用：指定打开哪一页、用哪套外观（audit_shot.py 依赖这两个参数）
    def _argval(name):
        if name in sys.argv:
            i = sys.argv.index(name)
            if i + 1 < len(sys.argv):
                return sys.argv[i + 1]
        return None
    _look = _argval("--look")
    if _look in ("dark", "light"):
        app.apply_look(_look, silent=True)
    _page = _argval("--page")
    if _page in ("main", "theme", "flash", "sd", "wall", "hid", "help"):
        root.after(300, lambda: app.on_nav(_page))
    if "--theme" in sys.argv:
        root.after(400, lambda: app.on_nav("theme"))
    if "--flash" in sys.argv:
        root.after(500, lambda: app.on_nav("flash"))
    if "--sd" in sys.argv:
        root.after(500, lambda: app.on_nav("sd"))
    if "--min" in sys.argv or app.cfg.get("tray"):
        root.after(900, app._hide_to_tray)
    root.mainloop()


if __name__ == "__main__":
    import traceback
    try:
        main()
    except Exception:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, "error.log"), "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())
        raise