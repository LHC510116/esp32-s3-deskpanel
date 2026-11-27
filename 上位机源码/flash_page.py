"""固件烧录页：插上板子点一下就把固件写进去。

界面是 tk.Frame，嵌在主窗口右半边（1030x820），配色跟随主程序 set_palette。
"""

import os
import sys
import threading
import tkinter as tk
import tkinter.font as _tkfont
from tkinter import messagebox

import flasher
import ui_kit

WIDTH = 1030
FW_VERSION_FALLBACK = "3.9.0"


def _fw_version():
    """随包发布的那版固件号（firmware/version.txt 由打包脚本写入）；读不到就用兜底值。"""
    for base in (os.path.dirname(os.path.abspath(__file__)),
                 getattr(sys, "_MEIPASS", "")):
        if not base:
            continue
        f = os.path.join(base, "firmware", "version.txt")
        try:
            with open(f, "r", encoding="utf-8") as fh:
                v = fh.read().strip()
            if v:
                return v
        except Exception:
            pass
    return FW_VERSION_FALLBACK
C = {}          # 由 set_palette 注入主程序配色


def set_palette(col):
    global C
    C = dict(col)
    ui_kit.set_palette(C)


_FK = {17: "hero", 15: "h1", 12: "h2", 11: "h1", 10: "body", 9: "small", 8: "tiny"}


def _wrap(text, px, font):
    _f = _tkfont.Font(font=font)
    out, cur = [], ""
    for ch in text:
        if cur and _f.measure(cur + ch) > px:
            out.append(cur); cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return ui_kit.fix_punct("\n".join(out))


def _font(size, bold=False):
    """字号 → ui_kit 统一字体阶梯。"""
    k = _FK.get(int(size), "body")
    f = ui_kit.FONTS.get(k, ui_kit.FONTS["body"])
    if bold and (len(f) < 3 or f[2] != "bold"):
        return (f[0], f[1], "bold")
    return f


class FlashPage(tk.Frame):
    def __init__(self, master, app=None, on_back=None):
        tk.Frame.__init__(self, master, bg=C.get("win", "#0a0e15"))
        self.app = app
        self.on_back = on_back
        self._busy = False
        self.top = self.winfo_toplevel()
        self._build()
        self.refresh_ports()

    # ---------- 配色快捷 ----------
    def _c(self, key, dflt):
        return C.get(key, dflt)

    # ---------- 界面 ----------
    def _label(self, parent, text, x, y, w=None, size=9, fg=None, bold=False, anchor="w"):
        f = _font(size, bold)
        lb = tk.Label(parent, text=text, bg=self._c("win", "#0a0e15"),
                      fg=fg or self._c("text", "#e6edf3"), font=f, anchor=anchor)
        if w:
            lb.place(x=x, y=y, width=w, height=max(20, int(size * 2.3) + 8))
        else:
            lb.place(x=x, y=y)
        return lb

    def _build(self):
        win = self._c("win", "#0a0e15")
        card = self._c("card", "#141b26")

        self._label(self, "固件烧录", 24, 16, w=260, size=17, bold=True)
        self._label(self, "把当前固件写进板子 · 让别人不用装任何开发工具也能用", 26, 64, w=700, size=9,
                    fg=self._c("dim", "#8b98a9"))

        # --- 第一步：选串口 ---
        y1 = 108
        self._label(self, "① 选择板子的串口", 24, y1, size=10, bold=True)

        self.port_var = tk.StringVar(value="")
        self.cb_port = ui_kit.Btn(self, "还没选串口", w=340, h=36,
                                  cmd=self._open_port_menu, variant="secondary",
                                  parent_bg="win", icon="chip", align="left", pad=14)
        self.cb_port.place(x=24, y=y1 + 26, width=340, height=36)
        self._menu = tk.Menu(self, tearoff=False,
                             bg=self._c("card", "#141b26"),
                             fg=self._c("text", "#e6edf3"),
                             activebackground=self._c("accent", "#2d7ff9"),
                             activeforeground="#ffffff",
                             font=ui_kit.FONTS["body"], bd=0)

        self.btn_refresh = ui_kit.Btn(self, "刷新", w=112, h=34, cmd=self.refresh_ports,
                                      variant="secondary", parent_bg="win", icon="refresh")
        self.btn_refresh.place(x=374, y=y1 + 26, width=112, height=34)

        self.port_hint = self._label(self, "", 500, y1 + 32, w=200, size=9, fg=self._c("dim", "#8b98a9"))

        # --- 第二步：提示按 BOOT ---
        y2 = 196
        self._label(self, "② 让板子进入烧录状态", 24, y2, size=10, bold=True)

        inp = self._c("input", "#070b11")
        box = ui_kit.Card(self, 670, 106, radius=10, fill="input", border="line",
                          parent_bg="win")
        box.place(x=24, y=y2 + 26, width=670, height=106)
        self._box = box
        self._box_y = y2 + 26
        self._step_txt = []
        steps = [("①", "按住板子上的 BOOT 键不放", self._c("warn", "#d29922")),
                 ("②", "保持按住，拔插一次 USB 线", self._c("text", "#e6edf3")),
                 ("③", "松开 BOOT 键，再点下面的「开始烧录」", self._c("text", "#e6edf3"))]
        for i, (num, txt, col) in enumerate(steps):
            yy = 12 + i * 30
            tk.Label(box, text=num, bg=inp, fg=self._c("accent", "#2d7ff9"),
                     font=ui_kit.FONTS["body_b"], anchor="w").place(
                x=16, y=yy, width=24, height=26)
            _l = tk.Label(box, text=txt, bg=inp, fg=col,
                          font=ui_kit.FONTS["small"], anchor="w")
            _l.place(x=44, y=yy, width=600, height=26)
            self._step_txt.append(_l)

        # --- 第三步：烧录按钮 ---
        y3 = 356
        self.btn_flash = ui_kit.Btn(self, "开始烧录", w=200, h=46,
                                    cmd=self.start_flash, variant="primary",
                                    parent_bg="win", icon="play", font="body_b")
        self.btn_flash.place(x=24, y=y3, width=200, height=46)

        self.pct_lbl = self._label(self, "", 240, y3 + 12, size=10, fg=self._c("dim", "#8b98a9"))

        # 进度条（自绘，跟随主题配色）
        self.bar = ui_kit.Bar(self, 670, 10, parent_bg="win")
        self.bar.place(x=24, y=y3 + 62, width=670, height=10)
        self._y3 = y3
        self.bar.set(0)

        # --- 日志 ---
        logcard = ui_kit.Card(self, 670, 300, radius=10, fill="input", border="line",
                              parent_bg="win")
        logcard.place(x=24, y=y3 + 84, width=670, height=300)
        self._logcard = logcard
        self.log = tk.Text(logcard, bg=self._c("input", "#070b11"),
                           fg=self._c("dim", "#8b98a9"), relief="flat", bd=0,
                           font=ui_kit.FONTS["mono"], wrap="none", highlightthickness=0,
                           insertbackground=self._c("text", "#e6edf3"))
        self.log.place(x=12, y=10, width=646, height=280)
        self.log.tag_configure("hint", foreground=self._c("dim", "#8b98a9"))
        self.log.insert("end", "烧录日志会显示在这里。\n\n"
                              "点上面的「开始烧录」之后，每一步都会写在这里："
                              "找串口 → 连板子 → 擦除 → 写入 → 校验。\n"
                              "卡住了就把这段贴给我看。", "hint")
        self.log.configure(state="disabled")

        # 右侧说明
        side = ui_kit.Card(self, 320, 560, radius=12, fill="card", border="line",
                           parent_bg="win")
        side.place(x=702, y=108, width=320, height=560)
        self._side = side
        tk.Label(side, text="烧完之后", bg=card, fg=self._c("title", "#f2f6fb"),
                 font=ui_kit.FONTS["h2"], anchor="w").place(x=16, y=16, width=280, height=26)
        tips = [
            "1. 拔插一次 USB，让板子重新启动",
            "2. 板子会自己找电脑的热点",
            "3. 电脑热点必须是 2.4GHz",
            "   （这块芯片只支持 2.4G）",
            "4. 回到「连接与投屏」，点开始投屏",
            "",
            "触摸板要开的话，点左侧「触摸板」",
            "",
            "⚠ 烧录会覆盖板子里原来的固件",
            "  想换回来，重新烧别的固件即可",
        ]
        ty = 52
        for t in tips:
            body = _wrap(t, 286, ui_kit.FONTS["small"]) if t.strip() else ""
            lines = body.count("\n") + 1
            tk.Label(side, text=body, bg=card,
                     fg=self._c("dim", "#8b98a9") if t.startswith(("  ", "⚠")) else self._c("text", "#e6edf3"),
                     font=ui_kit.FONTS["small"], anchor="w",
                     justify="left").place(x=16, y=ty, width=290,
                                          height=lines * ui_kit.line_h("small"))
            ty += lines * ui_kit.line_h("small") + 10

        self._lbl_ver = self._label(
            self, "固件版本：DeskPanel v%s · ESP32-S3 2.8 寸 ILI9341 + 触摸板鼠标"
            % _fw_version(), 24, y3 + 396, size=8, fg=self._c("dim", "#8b98a9"))
        self.on_resize(self.winfo_width(), self.winfo_height())

    # ---------- 跟随窗口尺寸 ----------
    def on_resize(self, w, h):
        if w < 400 or h < 300:
            return
        side_w = 320
        side_x = max(420, w - 24 - side_w)
        lw = max(420, side_x - 48)
        try:
            self._box.place(x=24, y=self._box_y, width=lw, height=106)
            for _l in self._step_txt:
                _l.place_configure(width=max(200, lw - 60))
            self.bar.place(x=24, y=self._y3 + 62, width=lw, height=10)
            lh = max(220, h - (self._y3 + 84) - 64)
            self._logcard.place(x=24, y=self._y3 + 84, width=lw, height=lh)
            self.log.place(x=12, y=10, width=max(200, lw - 24), height=max(160, lh - 20))
            self._side.place(x=side_x, y=108, width=side_w, height=max(400, h - 132))
            self._lbl_ver.place(x=24, y=h - 40)
        except Exception:
            pass

    # ---------- 逻辑 ----------
    def _open_port_menu(self):
        if not self._menu.index("end"):
            return
        try:
            x = self.cb_port.winfo_rootx()
            y = self.cb_port.winfo_rooty() + self.cb_port.winfo_height() + 2
            self._menu.tk_popup(x, y)
        finally:
            self._menu.grab_release()

    def _pick_port(self, name):
        self.port_var.set(name)
        self.cb_port.config(text=name.split(" ")[0])

    def refresh_ports(self):
        ports = flasher.list_ports()
        import re as _re
        names = []
        for p in ports:
            d = _re.sub(r"\s*\(COM\d+\)\s*$", "", p["desc"] or "").strip()
            names.append(("%s · %s" % (p["port"], d)) if d else p["port"])
        menu = self._menu
        menu.delete(0, "end")
        for n in names:
            menu.add_command(label=n, command=lambda v=n: self._pick_port(v))
        if names:
            if not self.port_var.get() or self.port_var.get() not in names:
                self._pick_port(names[0])
            self.cb_port.set_text(self.port_var.get().split(" ")[0])
            self.port_hint.config(text="找到 %d 个串口" % len(names))
        else:
            self.port_var.set("")
            self.cb_port.set_text("没找到串口")
            self.port_hint.config(text="没找到板子，插上 USB 再点刷新")

    def _cur_port(self):
        v = self.port_var.get().strip()
        return v.split()[0] if v else ""

    def _ui(self, fn):
        """后台线程 → 主线程。tkinter 不是线程安全的，after() 不能从工作线程调。"""
        def guarded():
            try:
                if not self.winfo_exists():
                    return
                fn()
            except tk.TclError:
                pass
        app = getattr(self, "app", None)
        if app is not None and hasattr(app, "_ui_call"):
            app._ui_call(guarded)
        else:
            try:
                self.top.after(0, guarded)
            except Exception:
                pass

    def _log(self, s):
        def add():
            if not getattr(self, "_log_started", False):
                self._log_started = True
                self.log.configure(state="normal")
                self.log.delete("1.0", "end")
            self.log.insert("end", s + "\n")
            self.log.see("end")
        self._ui(add)

    def _pct(self, p):
        def upd():
            self.pct_lbl.config(text="%d%%" % p)
            self.bar.set(p / 100.0)
        self._ui(upd)

    def start_flash(self):
        if self._busy:
            return
        port = self._cur_port()
        if not port:
            messagebox.showwarning("没有串口", "先插上板子的 USB，再点「刷新」。", parent=self)
            return
        ok, msg, _ = flasher.check_layout(self._bin_dir())
        if not ok:
            messagebox.showerror("固件缺失", msg, parent=self)
            return
        if not messagebox.askokcancel(
                "确认烧录",
                "即将把固件写入 %s。\n\n烧录会覆盖板子里原来的程序，大约 20 秒。\n如果板子之前烧过固件，请先按住 BOOT 键拔插一次 USB。" % port,
                parent=self):
            return

        self._busy = True
        self.btn_flash.config(state="disabled", text="烧录中…")
        self._pct(0)
        self._log("—— 开始烧录 %s ——" % port)

        def work():
            t0 = __import__("time").time()
            ok2, msg2 = flasher.flash(port, self._bin_dir(), self._log, self._pct)
            dt = __import__("time").time() - t0

            def fin():
                self._busy = False
                self.btn_flash.config(state="normal", text="开始烧录")
                if ok2:
                    self._pct(100)
                    self._log("—— 烧录完成，用时 %.1f 秒 ——" % dt)
                    self._log("拔插一次 USB，板子就会跑新固件了")
                    messagebox.showinfo("烧录完成",
                                        "固件已经写进去了。\n\n拔插一次 USB，板子就会启动新固件。",
                                        parent=self)
                else:
                    self._log("—— 失败：%s ——" % msg2)
                    hint = ""
                    if "connect" in msg2.lower() or "No serial" in msg2:
                        hint = "\n\n多半是板子没进烧录状态：\n按住 BOOT 键 → 拔插 USB → 松开，再点一次开始烧录。"
                    messagebox.showerror("烧录失败", msg2 + hint, parent=self)
            self._ui(fin)

        threading.Thread(target=work, daemon=True).start()

    def _bin_dir(self):
        base = os.path.dirname(os.path.abspath(__file__))
        for cand in (os.path.join(base, "firmware"), getattr(__import__("sys"), "_MEIPASS", "") and os.path.join(__import__("sys")._MEIPASS, "firmware")):
            if cand and os.path.isdir(cand):
                return cand
        return os.path.join(base, "firmware")