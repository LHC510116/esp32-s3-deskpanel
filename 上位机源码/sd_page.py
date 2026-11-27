"""TF 卡页：在软件里直接管板子上那张卡，不跳浏览器、不靠「我的电脑」里的盘。

阶段一只有这几件事（都跑通了，剩下的预览/删除/设为屏保/离线相册放阶段二）：
  · 显示卡在不在、总容量、已用多少
  · 列目录、进文件夹、回上一级
  · 从电脑上传文件到卡上
  · 把卡上的文件下载到电脑

所有网络操作都在后台线程跑，界面更新一律走 app._ui_call()，
因为 tkinter 不是线程安全的（跨线程直接改控件会静默丢事件）。
"""

import os
import shutil
import tempfile
import threading
import tkinter as tk
import tkinter.font as _tkfont
from tkinter import filedialog, messagebox

import ui_kit

import protocol

WIDTH = 1030

C = {}


def set_palette(col):
    global C
    C = dict(col)


def _c(key, default):
    return C.get(key, default)


_FK = {17: "hero", 15: "h1", 12: "h2", 11: "h1", 10: "body", 9: "small", 8: "tiny"}


def _wrap(text, px, font):
    """按像素宽度折行（tk 的 wraplength 在高 DPI 下不按像素走）。"""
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


def _font(size, bold=False):
    """老代码传的是字号，这里翻译成 ui_kit 的统一字体阶梯。"""
    k = _FK.get(int(size), "body")
    f = ui_kit.FONTS.get(k, ui_kit.FONTS["body"])
    if bold and (len(f) < 3 or f[2] != "bold"):
        return (f[0], f[1], "bold")
    return f


def _fmt_size(n):
    """字节 → 人看的字符串。卡上的 size 是字节。"""
    try:
        n = float(n)
    except Exception:
        return "—"
    if n < 1024:
        return "%d B" % n
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024 or unit == "TB":
            return ("%.0f %s" % (n, unit)) if n >= 100 else ("%.1f %s" % (n, unit))
    return "—"


_IMG_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp")
_IS_IMG = _IMG_EXT          # 板子只认 JPEG，其余格式上传前先转

# 屏幕是 320x240（rotation=3 的横屏），设为屏保 / 加入相册都按这个尺寸转
SCREEN_W, SCREEN_H = 320, 240


def _to_screen_jpeg(src, dst, quality=88):
    """把任意图片转成 320x240 的 JPEG（铺满整屏）—— 板子只解这个。

    按"铺满"处理：等比放大到刚好盖住 320x240，再从中心裁掉多余，
    所以竖图/方图都不会出现黑边。
    返回 dst；PIL 打不开就抛异常，调用方自己兜。
    """
    from PIL import Image
    im = Image.open(src)
    try:
        im = im.convert("RGB")
    except Exception:
        pass
    # 铺满：先按"长边正好盖住"缩放，再从中心裁掉多出来的部分。
    # 之前是先缩到能放下再居中贴黑底，四周会留黑边（板子上看就是没铺满）。
    sw, sh = im.size
    if sw > 0 and sh > 0:
        ratio = max(float(SCREEN_W) / sw, float(SCREEN_H) / sh)
        nw, nh = max(SCREEN_W, int(round(sw * ratio))), max(SCREEN_H, int(round(sh * ratio)))
        im = im.resize((nw, nh), Image.LANCZOS)
        left = (nw - SCREEN_W) // 2
        top = (nh - SCREEN_H) // 2
        im = im.crop((left, top, left + SCREEN_W, top + SCREEN_H))
    else:
        im = Image.new("RGB", (SCREEN_W, SCREEN_H), (0, 0, 0))
    im.save(dst, "JPEG", quality=quality, optimize=True)
    return dst


def _icon(name, is_dir):
    if is_dir:
        return "📁"
    if name.lower().endswith(_IMG_EXT):
        return "🖼"
    return "📄"


class SdPage(tk.Frame):
    def __init__(self, master, app=None):
        bg = _c("win", "#0a0e15")
        super().__init__(master, bg=bg)
        self.app = app
        self.configure(bg=bg)
        self.cur_path = "/"
        self.entries = []          # [{"name","dir","size"}]
        self.busy = False
        self._has_card = None      # None=还不知道 True/False
        self._build()
        self.after(200, self.refresh)

    # ---------- 布局小工具 ----------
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

    # ---------- 页面 ----------
    def _build(self):
        self._label(self, "TF 卡", 24, 16, w=260, h=44, size=17, bold=True,
                    fg=_c("title", "#f2f6fb"))
        self._label(self,
                    "板子上的那张存储卡。上传/下载都走 WiFi，不拔卡、不用读卡器。",
                    26, 64, w=940, h=24, size=10, fg=_c("dim", "#8b98a9"))

        # ===== 容量卡 =====
        card = ui_kit.Card(self, 982, 84, radius=12, fill="card", border="line",
                           parent_bg="win")
        card.place(x=24, y=104, width=982, height=84)
        self.card_cap = card
        tk.Frame(card, bg=_c("accent", "#2d7ff9")).place(x=0, y=22, width=3, height=20)
        self.lbl_card_title = self._label(card, "还没有读卡", 16, 20, w=300, h=24,
                                          size=10, bold=True, bg=_c("card", "#141b26"))
        self.lbl_card_right = self._label(card, "", 640, 20, w=326, h=24, size=10,
                                          fg=_c("dim", "#8b98a9"),
                                          bg=_c("card", "#141b26"), anchor="e")
        self.bar = ui_kit.Bar(card, 950, 10, parent_bg="card")
        self.bar.place(x=16, y=44, width=950, height=10)
        self.bar.set(0)
        self.lbl_usage = self._label(card, "容量读取中…", 16, 58, w=950, h=24, size=9,
                                     fg=_c("dim", "#8b98a9"), bg=_c("card", "#141b26"))

        # ===== 工具行（第一行：位置与卡） =====
        self.btn_root = self._button(self, "根目录", 24, 204, 96, 40, self._go_root,
                                     icon="folder")
        self.btn_up = self._button(self, "上一级", 128, 204, 96, 40, self._go_up,
                                   icon="up")
        self.lbl_path = self._label(self, "/", 236, 204, w=124, h=40, size=10,
                                    fg=_c("text", "#e6edf3"))
        self.btn_shot = self._button(self, "截屏存卡", 372, 204, 116, 40, self._capture,
                                     icon="image")
        self.btn_refresh = self._button(self, "刷新", 496, 204, 100, 40, self.refresh,
                                        icon="refresh")
        self.btn_format = self._button(self, "格式化…", 604, 204, 126, 40, self._format,
                                       icon="trash")
        self.btn_format.config(state="disabled")

        # ===== 工具行（第二行：对文件动手） =====
        self.btn_preview = self._button(self, "预览", 24, 252, 88, 40, self._preview,
                                        icon="image")
        self.btn_delete = self._button(self, "删除", 120, 252, 88, 40, self._delete,
                                       icon="trash")
        self.btn_wall = self._button(self, "设为屏保", 216, 252, 112, 40,
                                     self._set_screensaver)
        self.btn_album_add = self._button(self, "加入相册", 336, 252, 112, 40,
                                          self._album_add)
        self.btn_album = self._button(self, "轮播：关", 456, 252, 116, 40,
                                      self._toggle_album)
        self.var_iv = tk.StringVar(value="8")
        self.f_iv = ui_kit.Field(self, var=self.var_iv, w=64, h=40, radius=8,
                                 parent_bg="win")
        self.f_iv.place(x=580, y=252, width=64, height=40)
        self.lbl_iv = self._label(self, "秒/张", 650, 252, w=52, h=40, size=9,
                                  fg=_c("dim", "#8b98a9"))
        self.btn_upload = self._button(self, "上传文件", 716, 252, 124, 40,
                                       self._upload, primary=True, icon="upload")
        self.btn_download = self._button(self, "下载到电脑", 848, 252, 148, 40,
                                         self._download, icon="download")
        self._album_on = False

        # ===== 文件列表 =====
        box = ui_kit.Card(self, 982, 400, radius=12, fill="card", border="line",
                          parent_bg="win")
        box.place(x=24, y=304, width=982, height=356)
        self.card_box = box
        self._label(box, "名称", 16, 10, w=600, h=24, size=9, bold=True,
                    fg=_c("dim", "#8b98a9"), bg=_c("card", "#141b26"))
        self.lbl_head_right = self._label(
            box, "双击文件夹进入 / 双击文件下载", 620, 10, w=346, h=24,
            size=9, fg=_c("dim", "#8b98a9"),
            bg=_c("card", "#141b26"), anchor="e")

        self.listbox = tk.Listbox(
            box, bg=_c("input", "#070b11"), fg=_c("text", "#e6edf3"),
            selectbackground=_c("nav", "#1a4d85"), selectforeground=_c("sel_fg", "#ffffff"),
            relief="flat", bd=0, highlightthickness=0, activestyle="none",
            font=ui_kit.FONTS["body"], exportselection=False)
        self.listbox.place(x=16, y=40, width=920, height=344)
        self.listbox.bind("<Double-Button-1>", self._on_double)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)
        self.listbox.bind("<Delete>", lambda e: self._delete())

        sb = ui_kit.VBar(box, self.listbox, w=6, parent_bg="card")
        sb.place(x=944, y=44, width=6, height=336)
        self._vbar = sb

        # ===== 状态行 =====
        self.lbl_state = self._label(self, "", 24, 668, w=982, h=24, size=10,
                                     fg=_c("dim", "#8b98a9"))
        self._pv = None            # 预览窗的状态
        tip = _wrap("提示：卡必须是 FAT32，认不出来就点「格式化…」让板子自己格（会清空卡）。"
                    "「设为屏保 / 加入相册」会自动把图片转成屏幕尺寸的 JPEG，PNG 也行。"
                    "没插卡时投屏、主题、烧录照常能用。",
                    940, _font(9))
        self.lbl_tip = self._label(self, tip, 24, 700, w=982,
                                   h=(tip.count("\n") + 1) * ui_kit.line_h("small"),
                                   size=9, fg=_c("dim", "#8b98a9"), anchor="nw")
        # 建完先按当前尺寸排一次，保证默认窗口下也走同一套坐标
        self.on_resize(max(1030, self.winfo_width()), max(820, self.winfo_height()))

    # ---------- 跟随窗口拉伸 ----------
    def on_resize(self, w, h):
        """窗口变大时把卡片和列表撑开，别在右边留一大块空地。"""
        try:
            cw = max(600, w - 48)
            self.card_cap.place(x=24, y=104, width=cw, height=84)
            self.lbl_card_right.place(x=cw - 16 - 326, y=20, width=326, height=24)
            self.bar.place(x=16, y=44, width=cw - 32, height=10)
            self.lbl_usage.place(x=16, y=58, width=cw - 32, height=24)

            # 第一行：右侧三颗按钮贴右缘，路径标签吃掉中间的空
            x_fm = 24 + cw - 24 - 126
            x_rf = x_fm - 8 - 100
            x_sh = x_rf - 8 - 116
            self.btn_format.place(x=x_fm, y=204, width=126, height=40)
            self.btn_refresh.place(x=x_rf, y=204, width=100, height=40)
            self.btn_shot.place(x=x_sh, y=204, width=116, height=40)
            self.lbl_path.place(x=236, y=204, width=max(120, x_sh - 12 - 236), height=40)

            # 第二行：从左往右排，宽度固定的按钮照 list 摆
            row2 = [(self.btn_preview, 84), (self.btn_delete, 84),
                    (self.btn_wall, 112), (self.btn_album_add, 112),
                    (self.btn_album, 116)]
            x = 24
            for b, bw in row2:
                b.place(x=x, y=252, width=bw, height=40)
                x += bw + 8
            self.f_iv.place(x=x, y=252, width=64, height=40)
            x += 64 + 6
            self.lbl_iv.place(x=x, y=252, width=52, height=40)
            # 上传/下载贴右缘，中间留白
            x_dl = 24 + cw - 24 - 148
            x_up = x_dl - 8 - 124
            self.btn_download.place(x=x_dl, y=252, width=148, height=40)
            self.btn_upload.place(x=x_up, y=252, width=124, height=40)

            bh = max(200, h - 304 - 136)
            self.card_box.place(x=24, y=304, width=cw, height=bh)
            self.lbl_head_right.place(x=cw - 16 - 346, y=10, width=346, height=24)
            self.listbox.place(x=16, y=40, width=cw - 16 - 16 - 26, height=bh - 56)
            self._vbar.place(x=cw - 22, y=44, width=6, height=bh - 54)
            self.lbl_state.place(x=24, y=304 + bh + 12, width=cw, height=24)
            self.lbl_tip.place(x=24, y=304 + bh + 44, width=cw,
                               height=self.lbl_tip.winfo_reqheight() or 46)
        except Exception:
            pass

    # ---------- 状态 ----------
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
        """后台线程 → 主线程。绝不在这里直接改控件。

        注意：这里不能先调 self.winfo_exists() —— 那是 Tk 调用，
        在非主线程里会抛 RuntimeError 并被 except 吞掉，表现就是
        「一直卡在正在读卡…」。直接入队，由主线程的轮询自己判断控件还在不在。
        """
        def guarded():
            # 真正执行时页面可能已经被切走 / 换肤重建，控件没了就直接放弃这条回写
            try:
                if not self.winfo_exists():
                    return
                fn()
            except tk.TclError:
                pass

        if self.app is not None and hasattr(self.app, "_ui_call"):
            self.app._ui_call(guarded)
        else:
            guarded()

    # ---------- 格卡 ----------
    def _format(self):
        """卡是 exFAT / 没格式化时 FAT 挂不上，这个按钮让板子把它格成 FAT32。"""
        ip = self._board_ip()
        if not ip:
            self._set_state("还没找到板子", "warn")
            return
        if not messagebox.askyesno(
                "格式化存储卡",
                "这会把卡上的所有文件全部清空，再由板子格成 FAT32。\n\n"
                "只在「板子没检测到存储卡」但卡确实插好时用；卡里有东西先拷出来。\n\n"
                "确定现在格式化？",
                icon="warning", parent=self):
            return
        self._set_state("正在格式化，板子要几秒…", "dim")
        self.btn_format.config(state="disabled")

        def work():
            self._pause_stream(True)
            try:
                ok = protocol.SdCard(ip).format()
            finally:
                self._pause_stream(False)
            self._ui(lambda: self._after_format(ok))

        threading.Thread(target=work, daemon=True).start()

    def _after_format(self, ok):
        self._enable_format(True)
        if ok:
            self._set_state("格式化指令已发出，正在重新读卡…", "ok")
            self.root_after_refresh()
        else:
            self._set_state("格式化请求没被受理（板子连不上 / 固件太旧）", "bad")

    def root_after_refresh(self):
        self.cur_path = "/"
        self.refresh()

    # ---------- 刷新 ----------
    def refresh(self):
        if self.busy:
            return
        ip = self._board_ip()
        if not ip:
            self._set_state("还没找到板子 —— 先在左边「连接与投屏」里点「查找板子」", "warn")
            self._fill_list([])
            return
        self.busy = True
        self._set_state("正在读卡…", "dim")
        path = self.cur_path

        def work():
            sd = protocol.SdCard(ip)
            has, total, used, alive = sd.status()
            data, err = None, None
            if has:
                try:
                    data = sd.listdir(path)
                except Exception as exc:
                    err = "%s: %s" % (type(exc).__name__, exc)
            elif has is None and alive:
                err = "板子能连上，但这版固件还没有 TF 卡功能（刷到 3.6 就有了）"
            elif has is None:
                err = "板子连不上（%s:80）" % ip
            self._ui(lambda: self._apply(has, total, used, data, err))

        threading.Thread(target=work, daemon=True).start()

    def _apply(self, has, total, used, data, err):
        # 页面可能已经切走/换肤重建（控件被 destroy），这时回写会抛 TclError，
        # 还会把后面该更新的东西整段跳过 —— 一律兜住。
        try:
            self._apply1(has, total, used, data, err)
        except tk.TclError:
            pass

    def _apply1(self, has, total, used, data, err):
        self.busy = False
        self._has_card = has
        self._enable_format(has is not None)

        if has is None:
            old_fw = bool(err and "固件" in err)
            self.lbl_card_title.config(
                text="这版固件还没有 TF 卡功能" if old_fw else "读不到板子状态")
            self.lbl_card_right.config(text="")
            self.lbl_usage.config(
                text=("板子在线，只是 3.6 以前固件不认卡 —— 刷 v3.6 就能用"
                      if old_fw else "没读到 /status，检查板子电量和 WiFi"))
            self.bar.set(0)
            self._fill_list([])
            self._set_state(err or "没连上板子", "warn" if old_fw else "bad")
            self._enable(False)
            # 老固件时把「刷新」留着，刷完固件点一下就变正常
            return

        if not has:
            self.lbl_card_title.config(text="没有插卡")
            self.lbl_card_right.config(text="")
            self.lbl_usage.config(text="板子没检测到存储卡 —— 插卡后点「刷新」，不用重启板子")
            self.bar.set(0)
            self._fill_list([])
            self._set_state("没插卡：上传/下载暂时不可用，其它功能一切照常", "warn")
            self._enable(False)
            return

        # 有卡
        pct = 0.0
        if total > 0:
            pct = max(0.0, min(1.0, float(used) / float(total)))
        self.lbl_card_title.config(text="存储卡已挂载")
        self.lbl_card_right.config(text="已用 %d%%" % int(round(pct * 100)))
        self.lbl_usage.config(
            text="已用 %s / 共 %s（剩 %s）" % (_fmt_size(used * 1024),
                                              _fmt_size(total * 1024),
                                              _fmt_size(max(0, total - used) * 1024)))
        self.bar.set(pct)

        if err:
            self._fill_list([])
            self._set_state("列目录失败：%s" % err, "bad")
            self._enable(True)
            return

        files = (data or {}).get("files") or []
        # 文件夹排前面，同类按名字排
        files.sort(key=lambda x: (0 if x.get("dir") else 1, str(x.get("name", "")).lower()))
        self._fill_list(files)
        here = (data or {}).get("path") or self.cur_path
        self.cur_path = here
        self.lbl_path.config(text=here)
        self._set_state("这个文件夹里有 %d 项" % len(files), "dim")
        self._enable(True)
        at_root = here in ("/", "")
        self.btn_up.config(state="disabled" if at_root else "normal",
                           bg=_c("card", "#141b26"),
                           fg=_c("dim", "#8b98a9") if at_root else _c("text", "#e6edf3"))
        self.btn_root.config(state="disabled" if at_root else "normal")

    def _style_primary(self, b, on):
        """上传键是主色按钮，禁用时也要跟着变灰（Btn 内部按 state 配色）。"""
        try:
            b.config(state="normal" if on else "disabled")
        except Exception:
            pass

    def _enable_format(self, on):
        """格卡按钮只看板子在不在：卡挂不上（exFAT）时恰恰要能点它。"""
        try:
            self.btn_format.config(state="normal" if on else "disabled")
        except Exception:
            pass

    def _enable(self, on):
        # 刷新永远可点：板子刚上电/刚插卡时全靠它重试
        try:
            self.btn_refresh.config(state="normal")
        except Exception:
            pass
        for b in (self.btn_upload, self.btn_root, self.btn_album_add, self.btn_wall,
                  self.btn_album):
            try:
                b.config(state="normal" if on else "disabled")
            except Exception:
                pass
        self._style_primary(self.btn_upload, on)
        # 截屏存卡只看板子在不在（不依赖卡里已有东西）
        try:
            self.btn_shot.config(state="normal" if self._has_card is not None else "disabled")
        except Exception:
            pass
        for b in (self.btn_preview, self.btn_delete, self.btn_download):
            try:
                b.config(state="normal" if on else "disabled")
            except Exception:
                pass
        if on:
            self._sync_file_buttons()

    def _fill_list(self, files):
        try:
            self.listbox.delete(0, "end")
        except Exception:
            return
        self.entries = list(files)
        if not files:
            self.listbox.insert("end", "　（这里没有文件）")
            self.listbox.itemconfig(0, fg=_c("dim", "#8b98a9"))
            return
        for it in files:
            name = str(it.get("name", ""))
            icon = _icon(name, bool(it.get("dir")))
            text = "%s  %s" % (icon, name)
            self.listbox.insert("end", text)
            if it.get("dir"):
                self.listbox.itemconfig(self.listbox.size() - 1,
                                        fg=_c("accent_hi", "#4a94ff"))

    # ---------- 选中 ----------
    def _selected(self):
        try:
            sel = self.listbox.curselection()
        except Exception:
            return None
        if not sel:
            return None
        i = int(sel[0])
        if i < 0 or i >= len(self.entries):
            return None
        return self.entries[i]

    def _on_select(self, _evt=None):
        it = self._selected()
        if not it:
            return
        name = str(it.get("name", ""))
        if it.get("dir"):
            self._set_state("选中文件夹：%s（双击进入）" % name, "dim")
            try:
                self.btn_download.config(state="disabled")
            except Exception:
                pass
        else:
            img = name.lower().endswith(_IMG_EXT)
            self._set_state("选中文件：%s · %s（双击%s）"
                            % (name, _fmt_size(it.get("size", 0)),
                               "预览" if img else "下载到电脑"), "dim")
            if self._has_card:
                try:
                    self.btn_download.config(state="normal")
                    self.btn_delete.config(state="normal")
                    self.btn_preview.config(state="normal" if img else "disabled")
                    self.btn_wall.config(state="normal" if img else "disabled")
                    self.btn_album_add.config(state="normal" if img else "disabled")
                except Exception:
                    pass
        self._sync_file_buttons()

    def _sync_file_buttons(self):
        """没选中/选的是目录时，预览、删除、屏保、相册这些按钮要有正确的灰态。"""
        it = self._selected()
        img = bool(it) and not it.get("dir") and \
            str(it.get("name", "")).lower().endswith(_IMG_EXT)
        has_sel = bool(it)
        for b, on in ((self.btn_preview, img), (self.btn_delete, has_sel),
                      (self.btn_wall, img), (self.btn_album_add, img)):
            try:
                b.config(state="normal" if on else "disabled")
            except Exception:
                pass

    def _on_double(self, _evt=None):
        it = self._selected()
        if not it:
            return
        if it.get("dir"):
            self._enter(str(it.get("name", "")))
            return
        name = str(it.get("name", ""))
        if name.lower().endswith(_IMG_EXT):
            self._preview()
        else:
            self._download()

    # ---------- 导航 ----------
    def _join(self, name):
        base = self.cur_path if self.cur_path.endswith("/") else self.cur_path + "/"
        return base + name

    def _enter(self, name):
        self.cur_path = self._join(name)
        self.refresh()

    def _go_up(self):
        if self.cur_path in ("/", ""):
            return
        p = self.cur_path.rstrip("/")
        i = p.rfind("/")
        self.cur_path = p[:i] if i > 0 else "/"
        self.refresh()

    def _go_root(self):
        self.cur_path = "/"
        self.refresh()

    # ---------- 上传 ----------
    def _streaming_now(self):
        """上位机现在是不是正在往板子推帧。"""
        app = getattr(self, "app", None)
        return bool(getattr(app, "streamer", None)) if app is not None else False

    def _stop_stream_for_wall(self):
        """设屏保时必须真的把投屏停掉，不然下一帧就把图盖了。"""
        app = getattr(self, "app", None)
        stop = getattr(app, "on_stop", None)
        if callable(stop):
            try:
                stop()
                return True
            except Exception:
                pass
        return False

    def _pause_stream(self, on):
        """传文件期间暂停投屏，传完恢复；没有 app/没在推流就什么也不做。"""
        fn = getattr(getattr(self, "app", None), "stream_pause", None)
        if callable(fn):
            try:
                fn(on)
            except Exception:
                pass

    def _upload(self):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子再上传", "warn")
            return
        paths = filedialog.askopenfilenames(
            parent=self, title="选要传到板子上的文件",
            filetypes=[("所有文件", "*.*"), ("图片", "*.jpg *.jpeg *.png *.bmp *.gif")])
        if not paths:
            return
        paths = list(paths)

        def work():
            self._pause_stream(True)
            sd = protocol.SdCard(ip)
            done, failed = 0, []
            for idx, p in enumerate(paths, 1):
                name = os.path.basename(p)
                target = self._join(name)
                try:
                    def prog(sent, total, _i=idx, _n=name):
                        self._ui(lambda: self._set_state(
                            "正在上传 %d/%d：%s  %s / %s"
                            % (_i, len(paths), _n, _fmt_size(sent), _fmt_size(total)), "ok"))
                    prog(0, os.path.getsize(p))
                    sd.upload(p, target, progress=prog)
                    done += 1
                except Exception as exc:
                    failed.append("%s（%s）" % (name, exc))
            self._pause_stream(False)
            self._ui(lambda: self._upload_done(done, failed))

        self._set_state("开始上传 %d 个文件…" % len(paths), "ok")
        threading.Thread(target=work, daemon=True).start()

    def _upload_done(self, done, failed):
        if failed:
            self._set_state("上传完成 %d 个，失败 %d 个：%s"
                            % (done, len(failed), "；".join(failed[:3])), "bad")
        else:
            self._set_state("上传完成，共 %d 个文件" % done, "ok")
        self.refresh()

    # ---------- 下载 ----------
    def _download(self):
        ip = self._board_ip()
        it = self._selected()
        if not ip or not it:
            return
        if it.get("dir"):
            self._set_state("文件夹不能直接下载，进去挑文件", "warn")
            return
        name = str(it.get("name", ""))
        local = filedialog.asksaveasfilename(
            parent=self, title="保存到电脑", initialfile=name)
        if not local:
            return
        target = self._join(name)

        def work():
            self._pause_stream(True)
            sd = protocol.SdCard(ip)
            try:
                def prog(got, total):
                    self._ui(lambda: self._set_state(
                        "正在下载 %s  %s / %s"
                        % (name, _fmt_size(got), _fmt_size(total) if total else "?"), "ok"))
                prog(0, it.get("size", 0))
                n = sd.download(target, local, progress=prog)
                self._ui(lambda: self._set_state(
                    "已保存到 %s（%s）" % (local, _fmt_size(n)), "ok"))
            except Exception as exc:
                self._ui(lambda: self._set_state("下载失败：%s" % exc, "bad"))
            finally:
                self._pause_stream(False)

        self._set_state("开始下载 %s…" % name, "ok")
        threading.Thread(target=work, daemon=True).start()

    # ================= 阶段二：预览 / 删除 / 屏保 / 相册 / 截屏 =================
    def _images_here(self):
        """当前目录里所有图片，返回 [(name, size)]，给预览窗口翻页用。"""
        out = []
        for it in self.entries:
            if it.get("dir"):
                continue
            n = str(it.get("name", ""))
            if n.lower().endswith(_IMG_EXT):
                out.append((n, it.get("size", 0)))
        return out

    def _fetch_to_temp(self, ip, remote, tag="sd_page"):
        """把卡上的文件抓到本地临时目录，返回本地路径。"""
        d = tempfile.mkdtemp(prefix=tag + "_")
        local = os.path.join(d, os.path.basename(remote) or "file.jpg")
        protocol.SdCard(ip).download(remote, local)
        return local

    def _preview(self):
        """预览：把图拉到临时目录，用系统窗口看，能左右翻页。"""
        ip = self._board_ip()
        it = self._selected()
        if not ip or not it:
            self._set_state("先选中一张图片再预览", "warn")
            return
        if it.get("dir"):
            self._set_state("文件夹不能预览，进去挑一张图", "warn")
            return
        name = str(it.get("name", ""))
        if not name.lower().endswith(_IMG_EXT):
            self._set_state("这个文件不是图片，没法预览", "warn")
            return
        imgs = self._images_here()
        try:
            idx = [n for n, _ in imgs].index(name)
        except ValueError:
            imgs, idx = [(name, it.get("size", 0))], 0
        remote = self._join(name)
        self._set_state("正在取 %s …" % name, "dim")

        def work():
            try:
                self._pause_stream(True)
                local = self._fetch_to_temp(ip, remote)
            except Exception as exc:
                self._ui(lambda: self._set_state("取图失败：%s" % exc, "bad"))
                return
            finally:
                self._pause_stream(False)
            self._ui(lambda: self._show_preview(ip, imgs, idx, local))

        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, ip, imgs, idx, local):
        """预览窗口：图 + 上一张/下一张/设为屏保/关闭。"""
        try:
            from PIL import Image, ImageTk
        except Exception as exc:
            self._set_state("预览需要 PIL：%s" % exc, "bad")
            return
        if self._pv is not None:
            try:
                self._pv["win"].destroy()
            except Exception:
                pass
            self._pv = None

        win = tk.Toplevel(self)
        win.title("预览 · %s" % os.path.basename(local))
        win.configure(bg=_c("card", "#141b26"))
        win.transient(self.winfo_toplevel())
        # 图片按最大 720x540 显示，小图不放大
        try:
            im = Image.open(local)
            im.load()
            w0, h0 = im.size
            sc = min(1.0, 720.0 / max(1, w0), 540.0 / max(1, h0))
            if sc < 1.0:
                im = im.resize((max(1, int(w0 * sc)), max(1, int(h0 * sc))),
                               Image.LANCZOS)
            photo = ImageTk.PhotoImage(im)
        except Exception as exc:
            self._set_state("这张图打不开：%s" % exc, "bad")
            win.destroy()
            return

        win.geometry("%dx%d" % (max(420, photo.width()), photo.height() + 64))
        lbl = tk.Label(win, image=photo, bg=_c("card", "#141b26"), bd=0)
        lbl.image = photo
        lbl.place(x=0, y=0, width=photo.width(), height=photo.height())

        name = os.path.basename(local)
        bar = tk.Frame(win, bg=_c("card", "#141b26"))
        bar.place(x=0, y=photo.height(), width=max(420, photo.width()), height=64)
        info = tk.Label(bar, text="%d / %d    %s" % (idx + 1, len(imgs), name),
                        bg=_c("card", "#141b26"), fg=_c("dim", "#8b98a9"),
                        font=_font(9), anchor="w")
        info.place(x=14, y=8, width=max(200, photo.width() - 300), height=24)
        b_wall = self._button(bar, "设为屏保", max(420, photo.width()) - 400, 12, 116, 36,
                              lambda: self._set_screensaver(name))
        b_prev = self._button(bar, "上一张", max(420, photo.width()) - 276, 12, 84, 36,
                              lambda: self._preview_step(-1))
        b_next = self._button(bar, "下一张", max(420, photo.width()) - 184, 12, 84, 36,
                              lambda: self._preview_step(1))
        b_close = self._button(bar, "关闭", max(420, photo.width()) - 92, 12, 84, 36,
                               win.destroy)
        self._pv = {"win": win, "ip": ip, "imgs": imgs, "idx": idx, "tmp": local,
                    "labels": (b_wall, b_prev, b_next, b_close), "info": info}
        if len(imgs) <= 1:
            b_prev.config(state="disabled")
            b_next.config(state="disabled")
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Left>", lambda e: self._preview_step(-1))
        win.bind("<Right>", lambda e: self._preview_step(1))

    def _preview_step(self, delta):
        if not self._pv:
            return
        imgs = self._pv["imgs"]
        if not imgs:
            return
        idx = (self._pv["idx"] + delta) % len(imgs)
        name = imgs[idx][0]
        remote = self._join(name)
        ip = self._pv["ip"]
        self._set_state("正在取 %s …" % name, "dim")

        def work():
            try:
                self._pause_stream(True)
                local = self._fetch_to_temp(ip, remote)
            except Exception as exc:
                self._ui(lambda: self._set_state("取图失败：%s" % exc, "bad"))
                return
            finally:
                self._pause_stream(False)
            self._ui(lambda: self._show_preview(ip, imgs, idx, local))

        threading.Thread(target=work, daemon=True).start()

    # ---------- 删除 ----------
    def _delete(self):
        ip = self._board_ip()
        it = self._selected()
        if not ip or not it:
            self._set_state("先选中要删的文件或文件夹", "warn")
            return
        name = str(it.get("name", ""))
        what = "文件夹（连同里面所有文件）" if it.get("dir") else "文件"
        if not messagebox.askyesno("删除", "确定从卡上删掉这个%s？\n\n%s"
                                   % (what, name), icon="warning", parent=self):
            return
        target = self._join(name)

        def work():
            try:
                ok = protocol.SdCard(ip).delete(target)
            except Exception as exc:
                self._ui(lambda: self._set_state("删除失败：%s" % exc, "bad"))
                return
            self._ui(lambda: self._after_delete(ok, name))

        self._set_state("正在删 %s …" % name, "dim")
        threading.Thread(target=work, daemon=True).start()

    def _after_delete(self, ok, name):
        if ok:
            self._set_state("已删除 %s" % name, "ok")
        else:
            self._set_state("板子没删掉 %s（可能是只读或路径不对）" % name, "bad")
        self.refresh()

    # ---------- 设为屏保 ----------
    def _pick_source_image(self):
        """没有选中卡上的图时，退一步让用户挑电脑里的图。"""
        it = self._selected()
        if it and not it.get("dir") and str(it.get("name", "")).lower().endswith(_IMG_EXT):
            return ("card", self._join(str(it.get("name", ""))))
        p = filedialog.askopenfilename(
            parent=self, title="选一张图做屏保",
            filetypes=[("图片", "*.jpg *.jpeg *.png *.bmp *.gif *.webp"),
                       ("所有文件", "*.*")])
        if not p:
            return (None, None)
        return ("local", p)

    def _set_screensaver(self, name=None):
        """把一张图转成 320x240 JPEG 传到 /theme/screensaver.jpg，并立刻显示。"""
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        kind, src = self._pick_source_image()
        if not kind:
            return

        # 投屏中每帧都在刷屏，屏保图一显示就会被下一帧盖掉 —— 先停投屏
        was_stream = self._streaming_now()
        if was_stream:
            self._stop_stream_for_wall()

        def work():
            tmpd = tempfile.mkdtemp(prefix="wall_")
            try:
                self._pause_stream(True)
                if kind == "card":
                    local = self._fetch_to_temp(ip, src, "wall")
                else:
                    local = src
                out = os.path.join(tmpd, "screensaver.jpg")
                _to_screen_jpeg(local, out)
                sd = protocol.SdCard(ip)
                sd.upload(out, "/theme/screensaver.jpg")
                ok = sd.view("/theme/screensaver.jpg")
            except Exception as exc:
                self._ui(lambda: self._set_state("设屏保失败：%s" % exc, "bad"))
                return
            finally:
                self._pause_stream(False)
                shutil.rmtree(tmpd, ignore_errors=True)
            self._ui(lambda: self._after_wall(ok, was_stream))

        self._set_state("正在把它设成屏保…", "dim")
        threading.Thread(target=work, daemon=True).start()

    def _after_wall(self, ok, was_stream=False):
        if ok:
            msg = "已设为屏保，板子屏幕现在显示这张图"
            if was_stream:
                msg += "（投屏已停，想恢复就点上边的「开始投屏」）"
            self._set_state(msg, "ok")
        else:
            self._set_state("图传上去了，但板子没显示出来（检查是不是 JPEG 坏了）", "warn")

    # ---------- 加入相册 ----------
    def _album_add(self):
        """把选中的图（或电脑里挑的几张）转成屏幕尺寸放进 /album。"""
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        it = self._selected()
        locals_ = []
        if it and not it.get("dir") and str(it.get("name", "")).lower().endswith(_IMG_EXT):
            picks = filedialog.askopenfilenames(
                parent=self, title="要加入相册的图片（可直接确定，就用卡上选中的这张）",
                filetypes=[("图片", "*.jpg *.jpeg *.png *.bmp *.gif *.webp"),
                           ("所有文件", "*.*")])
            if picks:
                locals_ = list(picks)
            else:
                locals_ = [("card", self._join(str(it.get("name", ""))))]
        else:
            picks = filedialog.askopenfilenames(
                parent=self, title="选要加入相册的图片",
                filetypes=[("图片", "*.jpg *.jpeg *.png *.bmp *.gif *.webp"),
                           ("所有文件", "*.*")])
            if not picks:
                return
            locals_ = list(picks)

        def work():
            tmpd = tempfile.mkdtemp(prefix="album_")
            sd = protocol.SdCard(ip)
            done, failed = 0, []
            self._pause_stream(True)
            try:
                for k, src in enumerate(locals_, 1):
                    try:
                        if isinstance(src, tuple):
                            local = self._fetch_to_temp(ip, src[1], "album")
                            base = os.path.basename(src[1])
                        else:
                            local = src
                            base = os.path.basename(src)
                        stem = os.path.splitext(base)[0] or "img"
                        out = os.path.join(tmpd, "%s.jpg" % stem)
                        _to_screen_jpeg(local, out)
                        self._ui(lambda: self._set_state(
                            "正在加入相册 %d/%d：%s" % (k, len(locals_), base), "ok"))
                        sd.upload(out, "/album/%s.jpg" % stem)
                        done += 1
                    except Exception as exc:
                        failed.append("%s（%s）" % (os.path.basename(str(src)), exc))
            finally:
                self._pause_stream(False)
                shutil.rmtree(tmpd, ignore_errors=True)
            self._ui(lambda: self._after_album_add(done, failed))

        self._set_state("正在转码并加入相册…", "ok")
        threading.Thread(target=work, daemon=True).start()

    def _after_album_add(self, done, failed):
        if failed:
            self._set_state("加入相册 %d 张，失败 %d 张：%s"
                            % (done, len(failed), "；".join(failed[:2])), "bad")
        else:
            self._set_state("已加入相册 %d 张（板子没投屏时会自己轮播）" % done, "ok")
        self.refresh()

    # ---------- 轮播开关 ----------
    def _toggle_album(self):
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return
        want = not self._album_on
        try:
            iv = int(float(self.var_iv.get() or "8"))
        except Exception:
            iv = 8
        iv = max(2, min(3600, iv))

        def work():
            d = protocol.SdCard(ip).album(on=want, interval=iv, folder="/album")
            self._ui(lambda: self._after_album_toggle(d, want))

        self._set_state("正在%s轮播…" % ("开启" if want else "关闭"), "dim")
        threading.Thread(target=work, daemon=True).start()

    def _after_album_toggle(self, d, want):
        if not d:
            self._set_state("板子没应答（固件要 3.7 才有轮播）", "bad")
            return
        self._album_on = bool(d.get("on"))
        self._paint_album_btn()
        cnt = int(d.get("count") or 0)
        if self._album_on:
            self._set_state("相册轮播已开启：%d 张，每 %d 秒一张（板子没在投屏时才会翻）"
                            % (cnt, int(d.get("interval") or 0)), "ok")
            if cnt == 0:
                self._set_state("相册里还没有图 —— 先用「加入相册」放几张进去", "warn")
        else:
            self._set_state("相册轮播已关闭", "dim")

    def _paint_album_btn(self):
        try:
            self.btn_album.config(text="轮播：开" if self._album_on else "轮播：关",
                                  bg=_c("accent", "#2d7ff9") if self._album_on
                                  else _c("card", "#141b26"),
                                  fg=_c("sel_fg", "#ffffff") if self._album_on
                                  else _c("text", "#e6edf3"))
        except Exception:
            pass

    # ---------- 截屏存卡 ----------
    def _capture(self):
        """板子把此刻屏幕上那一帧存到 /shots/。没投屏时板子会回「还没收到过画面」。"""
        ip = self._board_ip()
        if not ip:
            self._set_state("先找到板子", "warn")
            return

        def work():
            ok, info = protocol.SdCard(ip).capture()
            self._ui(lambda: self._after_capture(ok, info))

        self._set_state("正在让板子截屏…", "dim")
        threading.Thread(target=work, daemon=True).start()

    def _after_capture(self, ok, info):
        if ok:
            self._set_state("已存到卡上：%s" % info, "ok")
            self.refresh()
        else:
            self._set_state("没存成：%s" % info, "warn")
