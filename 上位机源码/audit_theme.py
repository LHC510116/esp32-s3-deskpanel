# -*- coding: utf-8 -*-
"""两套外观下的颜色对比度自检：找出「深底深字 / 白底白字」这类看不清的控件。

用法: python audit_theme.py            # 检查当前 config 里的外观
      python audit_theme.py light      # 强制检查浅色
      python audit_theme.py dark
"""
import sys, os

for arg in sys.argv[1:]:
    if arg in ("light", "dark"):
        pass


def _lum(hexv):
    hexv = str(hexv).strip().lstrip("#")
    if len(hexv) == 3:
        hexv = "".join(c * 2 for c in hexv)
    try:
        r, g, b = (int(hexv[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return None
    def f(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast(fg, bg):
    a, b = _lum(fg), _lum(bg)
    if a is None or b is None:
        return None
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def walk(w):
    yield w
    for c in w.winfo_children():
        for x in walk(c):
            yield x


def check(root, label):
    bad = []
    for w in walk(root):
        try:
            if not w.winfo_exists():
                continue
        except Exception:
            continue
        cls = w.winfo_class()
        if cls not in ("Label", "Button", "Entry", "Checkbutton", "Menubutton", "Text"):
            continue
        txt = ""
        try:
            txt = str(w.cget("text"))
        except Exception:
            pass
        if cls in ("Entry", "Text"):
            try:
                fg, bg = w.cget("fg"), w.cget("bg")
            except Exception:
                continue
        else:
            if not txt.strip():
                continue
            try:
                fg, bg = w.cget("fg"), w.cget("bg")
            except Exception:
                continue
        # 按钮的实际底色可能是 activebackground，这里按常态 bg 判
        c = contrast(fg, bg)
        if c is not None and c < 3.0:
            bad.append((round(c, 2), cls, txt[:26].replace("\n", " "), fg, bg))
    bad.sort()
    print("\n==== %s 外观：对比度 < 3.0 的控件 %d 个 ====" % (label, len(bad)))
    for c, cls, txt, fg, bg in bad:
        print("  %.2f  %-11s %-28s fg=%s bg=%s" % (c, cls, txt or "(无文字)", fg, bg))
    return len(bad)


def main():
    import main as M
    import tkinter as tk
    want = [a for a in sys.argv[1:] if a in ("light", "dark")]
    token = None
    # 用 main 的启动逻辑跑到 apply_look 之后，再逐个外观检查
    root = tk.Tk()
    app = M.App(root)
    root.update_idletasks()
    root.update()
    total = 0
    for look in (want or ["dark", "light"]):
        app.apply_look(look, silent=True)
        root.update_idletasks()
        root.update()
        total += check(root, look + " / 主界面")

        # 运行态：投屏中（开始按钮变绿）
        try:
            app.btn_start.config(bg=M.COL["ok_bg"], fg=M.COL["ok"],
                                 activebackground=M.COL["ok_bg"],
                                 activeforeground=M.COL["ok"])
            root.update()
            total += check(root, look + " / 主界面（投屏中）")
            app.btn_start.config(bg=M.COL["accent"], fg=M.COL["sel_fg"],
                                 activebackground=M.COL["accent_hi"],
                                 activeforeground=M.COL["sel_fg"])
            root.update()
        except Exception as e:
            print("  [运行态检查失败] %s" % e)

        # 主题工坊
        try:
            app.on_nav("theme")
            root.update_idletasks()
            root.update()
            root.after(80, lambda: None)
            root.update()
            total += check(root, look + " / 主题工坊")
        except Exception as e:
            print("  [主题工坊打不开] %s" % e)

        # 固件烧录
        try:
            app.on_nav("flash")
            root.update_idletasks()
            root.update()
            total += check(root, look + " / 固件烧录")
            app.on_nav("sd")
            root.update_idletasks()
            root.update()
            total += check(root, look + " / TF 卡")
            app.on_nav("wall")
            root.update_idletasks()
            root.update()
            total += check(root, look + " / 壁纸")
            app.on_nav("help")
            root.update()
            total += check(root, look + " / 使用说明")
        except Exception as e:
            print("  [固件烧录打不开] %s" % e)

        # 实时画面放大窗
        try:
            app.on_nav("main")
            app.open_zoom()
            root.update_idletasks()
            root.update()
            total += check(root, look + " / 放大窗")
            if app._zoom_win is not None:
                app._zoom_win.destroy()
                app._zoom_win = None
        except Exception as e:
            print("  [放大窗打不开] %s" % e)
    print("\n合计问题: %d" % total)
    try:
        root.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    main()
