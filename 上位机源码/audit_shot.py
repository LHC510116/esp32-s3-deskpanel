"""界面截图自检：把每个页面都截一张，改完界面用它肉眼确认，不要只信脚本。

用法（在 pc_app 目录下）：
    python audit_shot.py            截深色 + 浅色各 4 个页面
    python audit_shot.py light      只截浅色

为什么需要它：
    audit_ui.py 能查出「控件互相压住」和「超出边框」，
    但查不出「Label 自己高度不够、把字上下削掉」——
    tk 的 winfo_reqheight() 是按 pack/grid 算的，跟 place 的精确高度不可比，
    强行比会报一堆假问题。这类只能靠看图。

注意：
    用 PrintWindow 抓 tkinter 窗口会拿到旧帧（两次 md5 一模一样），别用。
    这里是把挡路的窗口最小化 + 目标窗口置顶 后用 ImageGrab 抓客户区。
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

ctypes.windll.shcore.SetProcessDpiAwareness(2)
from PIL import ImageGrab  # noqa: E402

U = ctypes.windll.user32
SW_MIN, SW_RESTORE = 6, 9
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOZORDER = 0x0001, 0x0004
TITLE = "ESP32-S3 副屏 v5.6"
PAGES = [("main", "连接与投屏"), ("theme", "主题工坊"),
         ("flash", "固件烧录"), ("sd", "TF 卡"), ("wall", "壁纸"),
         ("hid", "触摸板"), ("help", "使用说明")]


def _windows_matching(keys):
    out = []

    def cb(h, lp):
        if not U.IsWindowVisible(h):
            return True
        buf = ctypes.create_unicode_buffer(256)
        U.GetWindowTextW(h, buf, 256)
        t = buf.value
        if t and any(k.lower() in t.lower() for k in keys):
            out.append(h)
        return True

    U.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(cb), 0)
    return out


def _grab(hwnd, path):
    cr = wintypes.RECT()
    U.GetClientRect(hwnd, ctypes.byref(cr))
    pt = wintypes.POINT(0, 0)
    U.ClientToScreen(hwnd, ctypes.byref(pt))
    box = (pt.x, pt.y, pt.x + cr.right, pt.y + cr.bottom)
    ImageGrab.grab().crop(box).save(path)
    return box


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    outdir = os.path.join(here, "_shots")
    os.makedirs(outdir, exist_ok=True)
    wants = sys.argv[1:] or ["dark", "light"]
    look_of = {"dark": "dark", "light": "light"}
    wants = [w for w in wants if w in look_of]

    pyw = os.path.join(os.getcwd(), "main.py")
    made = []
    try:
        for look in wants:
            for key, name in PAGES:
                # 先杀干净残留实例，否则新旧窗口会叠在一起，截图看不清
                for exe in ("pythonw.exe", "ESP32-S3 副屏.exe"):
                    subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True)
                time.sleep(1.0)
                proc = subprocess.Popen(
                    [sys.executable.replace("python.exe", "pythonw.exe"), pyw,
                     "--page", key, "--look", look],
                    cwd=here, creationflags=0x00000008 | 0x00000200, close_fds=True)
                made.append(proc)
                hwnd = 0
                for _ in range(40):
                    time.sleep(0.25)
                    hwnd = U.FindWindowW(None, TITLE)
                    if hwnd:
                        break
                if not hwnd:
                    print("  [%s/%s] 窗口没出现" % (look, name))
                    continue
                cover = _windows_matching(("DeepSeek", "Edge", "chrome", "微信"))
                for c in cover:
                    U.ShowWindow(c, SW_MIN)
                time.sleep(0.5)
                U.ShowWindow(hwnd, SW_RESTORE)
                U.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOSIZE)
                U.SetForegroundWindow(hwnd)
                time.sleep(2.4)
                path = os.path.join(outdir, "%s_%s.png" % (look, key))
                box = _grab(hwnd, path)
                print("  %s/%s -> %s  %s" % (look, name, os.path.basename(path),
                                             (box[2] - box[0], box[3] - box[1])))
                U.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOZORDER)
                for c in cover:
                    U.ShowWindow(c, SW_RESTORE)
                try:
                    proc.terminate()
                except Exception:
                    pass
                time.sleep(0.8)
    finally:
        for p in made:
            try:
                p.terminate()
            except Exception:
                pass
    print("\n截图都在: %s" % outdir)


if __name__ == "__main__":
    main()