"""使用说明页：把板子上、软件里那些"藏起来"的操作一次性写清楚。

界面是 tk.Frame，嵌在主窗口右半边（1030x820），配色跟随主程序 set_palette。
卡片和排版统一走 ui_kit，和主界面同一套圆角 / 字号 / 间距。
"""

import tkinter as tk
import tkinter.font as tkfont

import ui_kit

WIDTH = 1030

C = {}


def set_palette(col):
    global C
    C = dict(col)
    ui_kit.set_palette(C)


def _c(key, default):
    return C.get(key, default)


def _wrap(text, px, font):
    """按像素宽度手动折行（tk 的 wraplength 在高 DPI 下靠不住）。"""
    f = tkfont.Font(font=font)
    out, cur = [], ""
    for ch in text:
        if ch == "\n":
            out.append(cur); cur = ""
            continue
        if cur and f.measure(cur + ch) > px:
            out.append(cur); cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return ui_kit.fix_punct("\n".join(out))


class HelpPage(tk.Frame):
    def __init__(self, master, app=None):
        bg = _c("win", "#0a0e15")
        super().__init__(master, bg=bg)
        self.app = app
        self.configure(bg=bg)
        self._built_w = 0
        self._built_h = 0
        self._build()

    # ---------- 跟随窗口尺寸 ----------
    def on_resize(self, w, h):
        if w < 400 or h < 300:
            return
        if abs(w - self._built_w) < 30 and abs(h - self._built_h) < 30:
            return
        try:
            for ch in self.winfo_children():
                ch.destroy()
            self._build(w, h)
        except Exception:
            pass

    # ---------- 小工具 ----------
    def _label(self, parent, text, x, y, w=280, font="body", fg=None, bg=None,
               anchor="w", height=None, wrap=False):
        lb = tk.Label(parent, text=text, font=ui_kit.FONTS[font],
                      bg=bg or _c("win", "#0a0e15"),
                      fg=fg or _c("text", "#e6edf3"),
                      anchor=anchor, justify="left",
                      wraplength=(w - 8) if wrap else 0)
        lb.place(x=x, y=y, width=w, height=height or ui_kit.line_h(font))
        return lb

    def _card_h(self, w, rows):
        """按内容估算卡片需要多高 —— 窗口拉高时不要把卡片拉成一面空墙。"""
        cy = 66
        dh = ui_kit.line_h("small")
        for _op, desc in rows:
            body = _wrap(desc, w - 40, ui_kit.FONTS["small"])
            cy += 26 + (body.count("\n") + 1) * dh + 10
        return cy + 8

    def _card(self, x, y, w, h, title, rows):
        card = ui_kit.Card(self, w, h, radius=12, fill="card", border="line",
                           parent_bg="win")
        card.place(x=x, y=y, width=w, height=h)
        cardbg = _c("card", "#141b26")

        # 标题前一条竖向强调线，比整条顶部色带更克制
        bar = tk.Frame(card, bg=_c("accent", "#2d7ff9"))
        bar.place(x=0, y=18, width=3, height=22)

        tk.Label(card, text=title, font=ui_kit.FONTS["h2"],
                 bg=cardbg, fg=_c("title", "#f2f6fb"),
                 anchor="w").place(x=16, y=16, width=w - 32, height=28)

        ui_kit.hline(card, 16, w - 32, 54, _c("line", "#1c2533"))

        cy = 66
        dh = ui_kit.line_h("small")
        for op, desc in rows:
            tk.Label(card, text=op, font=ui_kit.FONTS["body_b"],
                     bg=cardbg, fg=_c("accent", "#2f6bf0"),
                     anchor="w").place(x=16, y=cy, width=w - 32, height=24)
            cy += 26
            body = _wrap(desc, w - 40, ui_kit.FONTS["small"])
            lines = body.count("\n") + 1
            tk.Label(card, text=body, font=ui_kit.FONTS["small"],
                     bg=cardbg, fg=_c("dim", "#8b98a9"),
                     anchor="nw", justify="left",
                     ).place(x=16, y=cy, width=w - 32, height=lines * dh)
            cy += lines * dh + 10
            if cy > h - 50:
                break
        return card

    # ---------- 页面 ----------
    def _build(self, W=None, H=None):
        W = max(900, W or self.winfo_width())
        H = max(600, H or self.winfo_height())
        self._built_w, self._built_h = W, H
        self._label(self, "使用说明", 24, 20, w=260, font="hero",
                    fg=_c("title", "#f2f6fb"), height=36)
        self._label(self,
                    "板子上那些「藏起来」的操作都在这儿 —— 以前只在固件里写着，软件上看不到。",
                    28, 62, w=940, font="small", fg=_c("dim", "#8b98a9"))

        gap = 25
        avail = W - 48 - 2 * gap
        cw = max(300, min(430, avail // 3))
        x1 = 24
        x2 = x1 + cw + gap
        x3 = x2 + cw + gap
        top = 96
        self._cols = []

        col_a = [
            ("轻点屏幕", "触摸板开着 = 电脑鼠标点一下；关着 = 换配色"),
            ("按住屏幕拖", "拖窗口、拉滚动条，像笔记本触摸板"),
            ("按住屏幕 3 秒", "息屏 / 唤醒。屏幕黑了就是这么关的，再按 3 秒亮"),
            ("按一下 BOOT 键", "切换显示模式：电脑状态 → 叠加 → 壁纸时钟，循环"),
            ("按住 BOOT 10 秒", "清空 WiFi 重新配网。平时别按这么久"),
            ("触摸板开关", "软件左侧「触摸板」点一下：绿=开、灰=关、红=没连上"),
        ]

        col_b = [
            ("三个模式按钮", "壁纸时钟 / 电脑状态 / 桌面叠加，点哪个板子显示哪个"),
            ("旋转按钮", "点一下转 90°，所有模式都能转"),
            ("主题工坊", "自己排「电脑状态」那页：加文字、进度条、改颜色"),
            ("固件烧录", "板子接电脑、选串口、点开始烧录，不用装 Arduino"),
            ("TF 卡", "列卡里的文件、传图、删文件，也能把卡格成 FAT32"),
            ("关窗口≠退出", "关掉只是收到托盘，投屏继续；真退出走托盘右键"),
        ]

        col_c = [
            ("先看 WiFi 频段", "板子只支持 2.4G。电脑热点开 5G 永远连不上"),
            ("板子 IP 变了", "热点每次分发新地址，软件自动找，不用手填"),
            ("重新烧固件", "按住 BOOT 别松 → 拔插 USB → 松手 → 点开始烧录"),
            ("屏幕卡住 / 花屏", "拔插一次 USB 就好，比按复位靠谱"),
            ("卡认不出来", "TF 卡页点「格式化…」，会格成 FAT32"),
            ("看详细日志", "「打开日志目录」；板子插上还能串口 status"),
        ]

        # 卡片高度按最长那栏算，窗口再高也不把卡拉成一面空墙
        ch = max(self._card_h(cw, col_a), self._card_h(cw, col_b),
                 self._card_h(cw, col_c))
        ch = max(300, min(ch, H - top - 72))
        self._card(x1, top, cw, ch, "板子上怎么操作", col_a)
        self._card(x2, top, cw, ch, "软件上能做什么", col_b)
        self._card(x3, top, cw, ch, "连不上 / 出问题", col_c)

        tip = tk.Label(self,
                       text="提示：所有窗口和板子都靠同一个 WiFi 热点说话，"
                       "热点关掉就会掉线，重开热点后回来自动连上。",
                       font=ui_kit.FONTS["small"], bg=_c("win", "#0a0e15"),
                       fg=_c("dim", "#8b98a9"), anchor="w")
        tip.place(x=24, y=H - 44, width=W - 48, height=20)