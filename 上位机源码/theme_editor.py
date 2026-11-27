"""主题制作中心 · 可视化编辑器

对标原软件的「主题制作中心」：
  · 画布 320x240（放大 2 倍显示），所见即所得
  · 元素：文字 / 数值 / 进度条 / 图片，可加可删
  · 鼠标拖拽移动，右下角手柄缩放
  · 属性：坐标、尺寸、字号、颜色、粗细、对齐、数据源、前后缀、进度条槽色/圆角
  · 背景：纯色或整张图片
  · 保存 / 打开 .esptheme（与原软件同格式，双向兼容）
  · 一键应用到板子（主程序切到「自定义主题」模式）

数据源跟原软件一致：cpu_load / cpu_temp / ram_load / ram_used / gpu_load /
gpu_temp / gpu_mem / disk_used / date / time，另加 disk_free。
"""

import os
import shutil
import time
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import Image, ImageTk

import theme_render as TR
import ui_kit

HERE = os.path.dirname(os.path.abspath(__file__))
SCALE = 2                       # 画布放大倍数
CW, CH = 320, 240               # 主题逻辑尺寸

# 色板由 main.py 注入（见 set_palette），这样切深浅外观时编辑器跟着变
C = {
    "win": "#0a0e15", "panel": "#0d131c", "card": "#141b26", "card_hi": "#1c2634",
    "input": "#070b11", "line": "#1c2533", "text": "#e6edf3", "dim": "#8b98a9",
    "title": "#f2f6fb", "accent": "#2d7ff9", "accent_hi": "#4a94ff", "nav": "#1a4d85",
    "stop": "#6b3a3e", "ok": "#3fb950", "warn": "#d29922", "bad": "#f85149",
    "ok_bg": "#14532d", "bad_bg": "#3a1f24", "canvas": "#05080d",
}


def set_palette(col):
    """main.py 换肤后调用，把最新的色板同步进来。"""
    global C
    C = col
    ui_kit.set_palette(C)

F_H = ui_kit.FONTS["h2"]
F_BODY = ui_kit.FONTS["body"]
F_SMALL = ui_kit.FONTS["small"]
F_MONO = ui_kit.FONTS["mono"]

FIELD_KEYS = list(TR.FIELD_LABELS.keys())
FIELD_NAMES = [TR.FIELD_LABELS[k] for k in FIELD_KEYS]
TYPE_NAMES = {"text": "文字", "value": "数值", "bar": "进度条", "image": "图片"}


class ThemeEditor(tk.Frame):
    """内嵌式编辑器：放进主窗口右栏，不再单开窗口。"""
    WIDTH = 1030

    def __init__(self, master, layout=None, on_apply=None, assets_dir=None, app=None,
                 on_close=None, width=None):
        super().__init__(master, bg=C.get("win", "#0a0e15"))
        self.app = app
        self.on_close = on_close
        if width:
            self.WIDTH = width

        self.layout = layout or TR.default_theme()
        self.assets_dir = assets_dir or os.path.join(HERE, "theme_assets")
        os.makedirs(self.assets_dir, exist_ok=True)
        self.assets = {}            # 包内路径 -> 本地路径
        self.sel = None             # 选中的元素 dict
        self.on_apply = on_apply
        self._drag = None
        self._resize = None
        self._props = []

        self._build()
        self._refresh_canvas()
        self._refresh_list()
        try:
            els = self.layout.get("elements") or []
            if els:
                self.sel = els[0]
                self.lb.selection_set(0)
                self._build_props()
                self._refresh_canvas()
        except Exception:
            pass
        self._tick()

    def _on_wm_close(self):
        cb = self.on_close
        self.on_close = None
        try:
            self.destroy()
        finally:
            if cb:
                try:
                    cb()
                except Exception:
                    pass

    # ---------------- 布局 ----------------
    def _mkbtn(self, parent, text, cmd, x, y, w, h=36, kind="normal"):
        """统一做按钮，kind: normal / main / quiet"""
        variant = {"normal": "secondary", "main": "primary", "quiet": "ghost"}[kind]
        pbg = "win" if parent is self else "win"
        b = ui_kit.Btn(parent, text, w=w, h=h, cmd=cmd, variant=variant,
                       parent_bg=pbg, font=("body_b" if kind == "main" else "body"))
        b.place(x=x, y=y, width=w, height=h)
        return b

    def _mkmenu(self, parent, text, items, x, y, w, h=36):
        """下拉按钮，items 为 [(label, callable), ...]，None 表示分隔线"""
        m = tk.Menu(parent, tearoff=0, bg=C.get("card", "#141b26"),
                    fg=C.get("text", "#e6edf3"),
                    activebackground=C.get("accent", "#2d7ff9"),
                    activeforeground="#ffffff",
                    bd=0, font=F_BODY)
        for it in items:
            if it is None:
                m.add_separator()
            else:
                lbl, fn = it
                m.add_command(label="  " + lbl, command=fn)
        mb = ui_kit.Btn(parent, text, w=w, h=h, cmd=lambda: self._pop(mb, m),
                        variant="secondary", parent_bg="win", font="body",
                        icon="chevron")
        mb.place(x=x, y=y, width=w, height=h)
        return mb

    def _pop(self, btn, menu):
        try:
            menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height() + 2)
        finally:
            menu.grab_release()

    def _build(self):
        # 页头
        hd = tk.Frame(self, bg=C.get("win", "#0a0e15"))
        hd.place(x=0, y=0, width=self.WIDTH, height=90)
        tk.Label(hd, text="主题工坊", bg=C.get("win", "#0a0e15"), fg=C.get("title", "#f2f6fb"),
                 font=ui_kit.FONTS["hero"], anchor="w").place(x=24, y=12, width=400, height=44)
        tk.Label(hd, text="在左边画布上摆元素，右边改属性，做好一键推到板子",
                 bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"),
                 font=ui_kit.FONTS["small"], anchor="w").place(x=26, y=60, width=720, height=24)

        # 顶部工具条：只留 5 个入口，其余收进下拉，别再糊一墙按钮
        bar = tk.Frame(self, bg=C.get("win", "#0a0e15"), height=52)
        bar.place(x=0, y=92, width=self.WIDTH, height=52)

        self._mkmenu(bar, "添加", [
            ("文字", lambda: self.add_element("text")),
            ("数值", lambda: self.add_element("value")),
            ("进度条", lambda: self.add_element("bar")),
            ("图片", lambda: self.add_element("image")),
        ], 24, 6, 96)

        self._mkmenu(bar, "风格 ▾", [
            (n, (lambda _n=n: self.apply_preset(_n))) for n in TR.PRESET_STYLES
        ] + [None, ("恢复默认", lambda: self.apply_preset(None))], 128, 6, 92)

        self._mkmenu(bar, "外观 ▾", [
            ("换背景图", self.pick_background),
            ("改底色", self.pick_bg_color),
        ], 228, 6, 92)

        self._mkmenu(bar, "文件 ▾", [
            ("打开主题…", self.open_theme),
            ("保存主题…", self.save_theme),
        ], 328, 6, 92)

        # 主操作：说到做到的那个按钮，单独做得显眼
        self._mkbtn(bar, "应用到板子", self.apply_theme, 432, 6, 148, kind="main")

        self.bg_lbl = tk.Label(bar, text="", bg=C.get("win", "#0a0e15"),
                               fg=C.get("dim", "#8b98a9"), font=F_SMALL, anchor="w")
        self.bg_lbl.place(x=596, y=14, width=240, height=26)

        self._mkbtn(bar, "返回", self._on_wm_close, 926, 6, 80, kind="quiet")

        # 分隔线，把「改画面」和「存文件」两块隔开
        tk.Frame(bar, bg=C.get("line", "#1c2533")).place(x=400, y=12, width=1, height=28)

        # 画布
        cv_w, cv_h = CW * SCALE, CH * SCALE
        self.canvas = tk.Canvas(self, width=cv_w, height=cv_h, bg=C.get("canvas", "#05080d"),
                                highlightthickness=1, highlightbackground=C.get("line", "#1c2533"))
        self.canvas.place(x=24, y=152, width=cv_w, height=cv_h)
        self.canvas.bind("<Button-1>", self.on_down)
        self.canvas.bind("<B1-Motion>", self.on_move)
        self.canvas.bind("<ButtonRelease-1>", self.on_up)

        tk.Label(self, text="提示：点一下选中，拖动移动；选中后右下角小方块拖动可改尺寸。Ctrl+S 保存。",
                 bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"), font=F_SMALL).place(x=24, y=152 + cv_h + 8)

        # 右侧：元素列表
        rx = 24 + cv_w + 22
        rw = self.WIDTH - rx - 20
        tk.Label(self, text="元素", bg=C.get("win", "#0a0e15"), fg=C.get("title", "#f2f6fb"), font=F_H, anchor="w").place(x=rx, y=142, width=rw, height=26)
        self.lb = tk.Listbox(self, bg=C.get("input", "#070b11"), fg=C.get("text", "#e6edf3"), selectbackground=C.get("accent", "#2d7ff9"),
                             relief="flat", highlightthickness=1, highlightbackground=C.get("line", "#1c2533"),
                             font=F_BODY, activestyle="none", exportselection=False)
        self.lb.place(x=rx, y=176, width=rw - 10, height=176)
        self._vbar = ui_kit.VBar(self, self.lb, w=6, parent_bg="win")
        self._vbar.place(x=rx + rw - 6, y=180, width=6, height=168)
        self.lb.bind("<<ListboxSelect>>", self.on_pick_list)
        self._mkbtn(self, "删除选中", self.del_element, rx + rw - 96, 368, 96, h=30, kind="normal")

        # 右侧：属性
        tk.Label(self, text="属性", bg=C.get("win", "#0a0e15"), fg=C.get("title", "#f2f6fb"), font=F_H, anchor="w").place(x=rx, y=406, width=rw, height=26)
        self.prop = tk.Frame(self, bg=C.get("win", "#0a0e15"))
        self.prop.place(x=rx, y=434, width=rw, height=348)

        self.hint = tk.Label(self, text="", bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"), font=F_SMALL, anchor="w")
        self.hint.place(x=rx, y=790, width=rw)

        self.bind("<Control-s>", lambda e: self.save_theme())

    # ---------------- 画布 ----------------
    def _tick(self):
        """数值会变，定时重画。"""
        try:
            self._refresh_canvas()
        except Exception:
            pass
        self.after(700, self._tick)

    def _data(self):
        app = self.app if self.app is not None else self.master
        d = {}
        try:
            si = app.sys
            cpu = si.cpu()
            used, total, pct = si.memory()
            free, dtot, dq = si.disk()
            ds = si.disks()
            tot_u = sum(x["used"] for x in ds)
            tot_a = sum(x["total"] for x in ds)
            g = si.gpu_poll()
            d.update({
                "cpu_load": cpu, "cpu_temp": si.cpu_temp_poll(),
                "ram_load": pct, "ram_used": used,
                "gpu_load": g.get("util"), "gpu_temp": g.get("temp"),
                "gpu_mem": g.get("mem"), "disk_used": dq, "disk_free": free,
                "disk_all": (tot_u / tot_a * 100.0) if tot_a else 0.0,
                "disk_list": "   ".join("%s %d%%" % (x["letter"], round(x["percent"])) for x in ds) or "—",
                "date": time.strftime("%Y/%m/%d"), "time": time.strftime("%H:%M:%S"),
            })
        except Exception:
            d = {"cpu_load": 0, "ram_load": 0, "gpu_load": 0, "disk_used": 0,
                 "date": time.strftime("%Y/%m/%d"), "time": time.strftime("%H:%M:%S")}
        return d

    def _refresh_canvas(self):
        img = TR.render(self.layout, self._data(), self.assets_dir, (CW, CH))
        img = img.resize((CW * SCALE, CH * SCALE), Image.NEAREST)
        self._photo = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._photo, anchor="nw")

        # 选中框
        if self.sel is not None:
            e = self.sel
            x, y = e["x"] * SCALE, e["y"] * SCALE
            w, h = e["w"] * SCALE, e["h"] * SCALE
            self.canvas.create_rectangle(x, y, x + w, y + h, outline=C.get("accent", "#2d7ff9"), width=2)
            self.canvas.create_rectangle(x + w - 6, y + h - 6, x + w + 2, y + h + 2,
                                         fill=C.get("accent", "#2d7ff9"), outline="")
        self.bg_lbl.config(text=self.layout.get("background_color") or "")

    # ---------------- 元素操作 ----------------
    def apply_preset(self, name):
        """套用一套配色预设（保留用户自己调过的位置？不保留，整版替换更可控）。"""
        try:
            if name is None:
                lay = TR.preset_theme("深空蓝")
            else:
                lay = TR.preset_theme(name)
            self.layout = lay
            self.assets = {}
            self.sel_id = lay["elements"][0]["id"] if lay["elements"] else None
            self._refresh_list()
            self._build_props()
            self._refresh_canvas()
            self.hint.config(text="已套用风格：%s（点「应用到板子」生效）" % (name or "深空蓝"),
                             fg=C.get("ok", "#3fb950"))
        except Exception as e:
            self.hint.config(text="套用失败：%s" % e, fg=C.get("bad", "#f85149"))

    def add_element(self, kind):
        e = TR.new_element(kind)
        self.layout["elements"].append(e)
        self.sel = e
        self._refresh_list()
        self._refresh_canvas()
        self._build_props()
        self.hint.config(text="已添加 %s" % TYPE_NAMES.get(kind, kind), fg=C.get("ok", "#3fb950"))

    def del_element(self):
        if self.sel is None:
            self.hint.config(text="先在画布或列表里选一个元素", fg=C.get("dim", "#8b98a9"))
            return
        try:
            self.layout["elements"].remove(self.sel)
        except ValueError:
            pass
        self.sel = None
        self._refresh_list()
        self._refresh_canvas()
        self._build_props()

    def _refresh_list(self):
        self.lb.delete(0, tk.END)
        for i, e in enumerate(self.layout.get("elements") or []):
            kind = TYPE_NAMES.get(e.get("type"), e.get("type"))
            if e.get("type") == "text":
                desc = e.get("text") or "（空）"
            elif e.get("type") == "image":
                desc = os.path.basename(e.get("image_path") or "（无图）")
            else:
                desc = TR.FIELD_LABELS.get(e.get("field"), e.get("field") or "（未绑定）")
            self.lb.insert(tk.END, "%02d  %s  %s" % (i + 1, kind, desc))

    def on_pick_list(self, _evt=None):
        idx = self.lb.curselection()
        els = self.layout.get("elements") or []
        if idx and idx[0] < len(els):
            self.sel = els[idx[0]]
            self._refresh_canvas()
            self._build_props()

    # ---------------- 鼠标 ----------------
    def _hit(self, cx, cy):
        els = self.layout.get("elements") or []
        for e in reversed(els):          # 上层优先
            x, y = e["x"] * SCALE, e["y"] * SCALE
            w, h = e["w"] * SCALE, e["h"] * SCALE
            if x <= cx <= x + w and y <= cy <= y + h:
                return e
        return None

    def on_down(self, ev):
        cx, cy = ev.x, ev.y
        # 先看是不是在缩放手柄上
        if self.sel is not None:
            e = self.sel
            hx = (e["x"] + e["w"]) * SCALE
            hy = (e["y"] + e["h"]) * SCALE
            if abs(cx - hx) <= 8 and abs(cy - hy) <= 8:
                self._resize = (e, cx - hx, cy - hy)
                return
        hit = self._hit(cx, cy)
        self.sel = hit
        if hit is not None:
            self._drag = (hit, cx - hit["x"] * SCALE, cy - hit["y"] * SCALE)
            # 列表同步选中
            try:
                i = (self.layout["elements"]).index(hit)
                self.lb.selection_clear(0, tk.END)
                self.lb.selection_set(i)
            except ValueError:
                pass
        self._refresh_canvas()
        self._build_props()

    def on_move(self, ev):
        cx, cy = ev.x, ev.y
        if self._resize:
            e, ox, oy = self._resize
            nw = max(4, int((cx - ox) / SCALE) - e["x"])
            nh = max(4, int((cy - oy) / SCALE) - e["y"])
            e["w"], e["h"] = nw, nh
            self._set_prop_values()
            self._refresh_canvas()
            return
        if self._drag:
            e, ox, oy = self._drag
            nx = int((cx - ox) / SCALE + 0.5)
            ny = int((cy - oy) / SCALE + 0.5)
            e["x"] = max(-20, min(CW - 4, nx))
            e["y"] = max(-20, min(CH - 4, ny))
            self._set_prop_values()
            self._refresh_canvas()

    def on_up(self, _ev):
        self._drag = None
        self._resize = None

    # ---------------- 属性面板 ----------------
    def _build_props(self):
        for w in self.prop.winfo_children():
            w.destroy()
        self._props = []
        if self.sel is None:
            tk.Label(self.prop, text="在上面的画布或列表里选一个元素", bg=C.get("win", "#0a0e15"),
                     fg=C.get("dim", "#8b98a9"), font=F_BODY).place(x=0, y=8)
            return
        e = self.sel
        y = 0

        def row(label, widget_builder, keyname=None):
            nonlocal y
            # 标签必须给足高度：8 号字被压到 8px 会削掉笔画（2026-11-25 修）
            tk.Label(self.prop, text=label, bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"),
                     font=ui_kit.FONTS["small"], anchor="w"
                     ).place(x=0, y=y + 2, width=78, height=26)
            wdg = widget_builder()
            wdg.place(x=82, y=y, width=126, height=26)
            if keyname:
                self._props.append((keyname, wdg))
            y += 32
            return wdg

        def entry_num(key):
            var = tk.StringVar(value=str(e.get(key, 0)))

            def commit(*_):
                try:
                    v = int(float(var.get()))
                except ValueError:
                    return
                e[key] = v
                self._refresh_canvas()

            var.trace_add("write", commit)
            return tk.Entry(self.prop, textvariable=var, bg=C.get("input", "#070b11"), fg=C.get("text", "#e6edf3"),
                            insertbackground=C.get("text", "#e6edf3"), relief="flat", font=F_MONO,
                            highlightthickness=1, highlightbackground=C.get("line", "#1c2533"))

        def entry_str(key, width=None):
            var = tk.StringVar(value=str(e.get(key, "")))

            def commit(*_):
                e[key] = var.get()
                self._refresh_canvas()
                self._refresh_list()

            var.trace_add("write", commit)
            return tk.Entry(self.prop, textvariable=var, bg=C.get("input", "#070b11"), fg=C.get("text", "#e6edf3"),
                            insertbackground=C.get("text", "#e6edf3"), relief="flat", font=F_BODY,
                            highlightthickness=1, highlightbackground=C.get("line", "#1c2533"))

        def color_btn(key, fallback):
            # 色块上直接显示十六进制值，按底色亮度自动选黑/白字，避免"一片黑看不出是什么色"
            def _fg(bg):
                try:
                    r, g, bl = int(bg[1:3], 16), int(bg[3:5], 16), int(bg[5:7], 16)
                    return "#0b1220" if (r * 299 + g * 587 + bl * 114) / 1000 > 140 else "#ffffff"
                except Exception:
                    return "#ffffff"

            def _paint(c):
                c = c if str(c).startswith("#") else "#" + str(c)
                btn.config(bg=c, fg=_fg(c), text=c.upper())

            def pick():
                cur = e.get(key) or fallback
                c = colorchooser.askcolor(color=cur, parent=self)[1]
                if c:
                    e[key] = c
                    _paint(c)
                    self._refresh_canvas()

            btn = tk.Button(self.prop, text="", command=pick,
                            relief="flat", bd=0, cursor="hand2", font=F_SMALL,
                            highlightthickness=0)
            _paint(e.get(key) or fallback)
            return btn

        kind = e.get("type")

        row("X", lambda: entry_num("x"))
        row("Y", lambda: entry_num("y"))
        row("宽", lambda: entry_num("w"))
        row("高", lambda: entry_num("h"))

        if kind in ("text", "value"):
            row("字号", lambda: entry_num("font_size"))
            row("颜色", lambda: color_btn("color", "#FFFFFF"))
            row("底框色", lambda: color_btn("back_color", "#000000"))

            bold_var = tk.BooleanVar(value=bool(e.get("bold")))
            def toggle_bold():
                e["bold"] = bool(bold_var.get())
                self._refresh_canvas()
            cb = ui_kit.Check(self.prop, "加粗", bold_var, w=120, h=26, parent_bg="win",
                              cmd=toggle_bold)
            cb.place(x=82, y=y - 2, width=120, height=26)
            y += 30

            align_var = tk.StringVar(value=e.get("align") or "left")
            def set_align(*_):
                e["align"] = align_var.get()
                self._refresh_canvas()
            # 原生 Combobox 的边框/底色跟这套圆角控件对不上，改成自绘按钮 + 菜单
            _ALIGN_CN = {"left": "左对齐", "center": "居中", "right": "右对齐"}
            btn_al = ui_kit.Btn(self.prop, _ALIGN_CN.get(align_var.get(), "左对齐"),
                                w=126, h=26, variant="secondary", parent_bg="win",
                                icon="down", isize=14, pad=10, font="small")
            btn_al.place(x=82, y=y - 2, width=126, height=26)
            menu_al = tk.Menu(self.prop, tearoff=False)
            for _v, _cn in _ALIGN_CN.items():
                menu_al.add_command(label=_cn,
                                    command=lambda v=_v, c=_cn: (btn_al.set_text(c),
                                                                 align_var.set(v)))
            btn_al.config(command=lambda: self._pop(btn_al, menu_al))
            tk.Label(self.prop, text="对齐", bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"), font=F_SMALL).place(x=0, y=y + 3, width=78)
            align_var.trace_add("write", set_align)
            y += 30

        if kind in ("value", "bar"):
            cur_name = TR.FIELD_LABELS.get(e.get("field") or "", FIELD_NAMES[0])
            fvar = tk.StringVar(value=cur_name)

            def set_field(*_):
                idx = FIELD_NAMES.index(fvar.get()) if fvar.get() in FIELD_NAMES else 0
                e["field"] = FIELD_KEYS[idx]
                self._refresh_canvas()
                self._refresh_list()

            btn_fd = ui_kit.Btn(self.prop, fvar.get(), w=126, h=26, variant="secondary",
                                parent_bg="win", icon="down", isize=14, pad=10,
                                font="small")
            btn_fd.place(x=82, y=y - 2, width=126, height=26)
            menu_fd = tk.Menu(self.prop, tearoff=False)
            for _cn in FIELD_NAMES:
                menu_fd.add_command(label=_cn,
                                    command=lambda c=_cn: (btn_fd.set_text(c), fvar.set(c)))
            btn_fd.config(command=lambda: self._pop(btn_fd, menu_fd))
            tk.Label(self.prop, text="数据源", bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"), font=F_SMALL).place(x=0, y=y + 3, width=78)
            fvar.trace_add("write", set_field)
            y += 30

        if kind == "value":
            row("前缀", lambda: entry_str("prefix"))
            row("后缀", lambda: entry_str("suffix"))

        if kind == "text":
            row("文字", lambda: entry_str("text"))

        if kind == "bar":
            row("槽底色", lambda: color_btn("back_color", "#152A40"))
            row("填充色", lambda: color_btn("color", "#38BDF8"))
            row("最大值", lambda: entry_num("max_value"))
            row("圆角", lambda: entry_num("radius"))

        if kind == "image":
            def pick_img():
                p = filedialog.askopenfilename(
                    parent=self, title="选图片",
                    filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp")])
                if not p:
                    return
                name = "assets/" + os.path.basename(p)
                dst = os.path.join(self.assets_dir, os.path.basename(p))
                try:
                    shutil.copyfile(p, dst)
                except Exception:
                    return
                self.assets[name] = dst
                e["image_path"] = name
                self.sel = e
                self._refresh_list()
                self._refresh_canvas()
                self._build_props()

            ui_kit.Btn(self.prop, "选图片", w=126, h=26, cmd=pick_img,
                       variant="secondary", parent_bg="win", font="small",
                       icon="image").place(x=82, y=y - 2, width=126, height=26)
            tk.Label(self.prop, text="图片", bg=C.get("win", "#0a0e15"), fg=C.get("dim", "#8b98a9"), font=F_SMALL).place(x=0, y=y + 4, width=78)

    def _set_prop_values(self):
        """拖动时同步属性框里的数字。"""
        if self.sel is None:
            return
        for key, wdg in self._props:
            try:
                cur = wdg.get()
                want = str(self.sel.get(key, ""))
                if cur != want:
                    wdg.delete(0, tk.END)
                    wdg.insert(0, want)
            except Exception:
                continue

    # ---------------- 背景 / 存取 ----------------
    def pick_background(self):
        p = filedialog.askopenfilename(
            parent=self, title="选背景图",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.webp")])
        if not p:
            return
        name = "assets/bg_" + os.path.basename(p)
        dst = os.path.join(self.assets_dir, "bg_" + os.path.basename(p))
        try:
            shutil.copyfile(p, dst)
        except Exception as ex:
            self.hint.config(text="复制失败：%s" % ex, fg=C.get("bad", "#f85149"))
            return
        self.assets[name] = dst
        self.layout["background_path"] = name
        self._refresh_canvas()
        self.hint.config(text="背景已换", fg=C.get("ok", "#3fb950"))

    def pick_bg_color(self):
        c = colorchooser.askcolor(color=self.layout.get("background_color") or "#07111F",
                                  parent=self)[1]
        if c:
            self.layout["background_color"] = c
            self.layout["background_path"] = ""
            self._refresh_canvas()

    def save_theme(self):
        p = filedialog.asksaveasfilename(
            parent=self, title="保存主题", defaultextension=".esptheme",
            initialfile="我的主题.esptheme",
            filetypes=[("ESP 主题", "*.esptheme")])
        if not p:
            return
        try:
            TR.save_theme(p, self.layout, self.assets)
            self.hint.config(text="已保存：%s" % os.path.basename(p), fg=C.get("ok", "#3fb950"))
        except Exception as ex:
            messagebox.showerror("保存失败", str(ex), parent=self)

    def open_theme(self):
        p = filedialog.askopenfilename(parent=self, title="打开主题",
                                       filetypes=[("ESP 主题", "*.esptheme")])
        if not p:
            return
        try:
            layout, adir = TR.load_theme(p, self.assets_dir)
            if not layout:
                messagebox.showwarning("打开失败", "这个文件里没有 layout.json", parent=self)
                return
            self.layout = layout
            self.sel = None
            self.assets = {}
            for e in layout.get("elements") or []:
                ip = e.get("image_path")
                if ip:
                    self.assets[ip] = os.path.join(self.assets_dir, ip.replace("/", os.sep))
            self._refresh_list()
            self._refresh_canvas()
            self._build_props()
            self.hint.config(text="已打开：%s（%d 个元素）" % (
                os.path.basename(p), len(layout.get("elements") or [])), fg=C.get("ok", "#3fb950"))
        except Exception as ex:
            messagebox.showerror("打开失败", str(ex), parent=self)

    def apply_theme(self):
        if self.on_apply:
            self.on_apply(self.layout, self.assets_dir)
            self.hint.config(text="已应用到板子（主程序切到「自定义主题」）", fg=C.get("ok", "#3fb950"))
        else:
            self.hint.config(text="主程序没接上回调", fg=C.get("bad", "#f85149"))
        self.destroy()