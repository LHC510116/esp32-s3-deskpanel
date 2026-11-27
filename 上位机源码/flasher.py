"""固件烧录：把 ESP32-S3 固件写进板子。

设计要点
--------
* 依赖 esptool 的 Python 接口（不是外部 exe），这样打包成单文件 exe 后依然能用。
* 只烧 3 个分区：bootloader(0x0) + 分区表(0x8000) + 程序(0x10000)。
  otadata 留空（0xFF）表示从 app0 启动，符合当前分区方案。
* esptool 会把进度和日志打到 stdout，这里重定向出来喂给界面。
"""

import io
import os
import re
import sys
import threading
import time

try:
    import serial.tools.list_ports as _ports
except Exception:  # pragma: no cover
    _ports = None

# 板子常见的 USB 串口芯片
KNOWN_VIDPID = {
    (0x303A, 0x1001),  # ESP32-S3 原生 USB（应用模式 CDC）
    (0x303A, 0x1002),  # ESP32-S3 原生 USB（下载模式）
    (0x1A86, 0x7523),  # CH340
    (0x1A86, 0x55D4),  # CH9102
    (0x10C4, 0xEA60),  # CP210x
    (0x0403, 0x6001),  # FT232
}

FLASH_BAUD = "921600"

# 偏移 -> 文件名（相对固件目录）
FLASH_LAYOUT = [
    (0x0, "bootloader.bin"),
    (0x8000, "partitions.bin"),
    (0x10000, "app.bin"),
]


def list_ports(only_known=True):
    """返回可用串口列表：[{port, desc, known}]，已知的 ESP32 排前面。"""
    out = []
    if _ports is None:
        return out
    for p in _ports.comports():
        vid = pid = None
        try:
            vid, pid = p.vid, p.pid
        except Exception:
            pass
        known = (vid, pid) in KNOWN_VIDPID
        if only_known and not known:
            continue
        out.append({"port": p.device, "desc": p.description or "", "known": known})
    out.sort(key=lambda d: (not d["known"], d["port"]))
    return out


def _parse_pct(text):
    """从 esptool 输出里抠出百分比，返回 0~100 或 None。"""
    m = re.search(r"\((\d+)\s*%\)", text)
    if m:
        return int(m.group(1))
    m = re.search(r"Writing at 0x[0-9a-fA-F]+\.\.\.\s*\((\d+)\s*%\)", text)
    if m:
        return int(m.group(1))
    return None


class _Tee(io.TextIOBase):
    """把 esptool 的输出同时喂给回调，并按行解析进度。"""

    def __init__(self, on_log, on_progress, buf):
        self.on_log = on_log
        self.on_progress = on_progress
        self._buf = buf
        self._line = ""

    def write(self, s):
        self._buf.write(s)
        self._line += s
        if "\n" in self._line:
            parts = self._line.split("\n")
            self._line = parts.pop()
            for ln in parts:
                ln = ln.strip()
                if not ln or "Deprecated:" in ln:
                    continue
                if self.on_log:
                    self.on_log(ln)
                pct = _parse_pct(ln)
                if pct is not None and self.on_progress:
                    self.on_progress(pct)
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False


def check_layout(bin_dir):
    """检查固件目录是否齐全，返回 (ok, 说明, 实际文件列表)。"""
    files = []
    for off, name in FLASH_LAYOUT:
        p = os.path.join(bin_dir, name)
        if not os.path.isfile(p) or os.path.getsize(p) < 64:
            return False, "缺少 %s" % name, []
        files.append((off, p))
    return True, "就绪", files


def flash(port, bin_dir, on_log=None, on_progress=None, timeout=180):
    """阻塞烧录，返回 (ok, message)。on_log(str) / on_progress(int 0-100)。"""
    ok, msg, files = check_layout(bin_dir)
    if not ok:
        return False, msg

    argvs = ["--port", port, "--baud", FLASH_BAUD,
             "--before", "default_reset", "--after", "hard_reset",
             "--no-stub", "write_flash", "-z"]
    for off, path in files:
        argvs.extend(["0x%x" % off, path])
    # --no-stub 更快也更稳（S3 自带 ROM 写入已足够），但老 esptool 不认 → 去掉更保险
    argvs = [a for a in argvs if a != "--no-stub"]

    buf = io.StringIO()
    tee = _Tee(on_log, on_progress, buf)
    old_out, old_err = sys.stdout, sys.stderr
    done = {"ok": False, "err": ""}

    def worker():
        try:
            import esptool
            sys.stdout = tee
            sys.stderr = tee
            try:
                esptool.main(argvs)
                done["ok"] = True
            except SystemExit as e:
                done["ok"] = (e.code in (0, None))
                if not done["ok"]:
                    done["err"] = "esptool 退出码 %s" % e.code
        except Exception as e:  # noqa: BLE001
            done["err"] = "%s: %s" % (type(e).__name__, e)
        finally:
            sys.stdout, sys.stderr = old_out, old_err

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout)
    timed_out = t.is_alive()

    text = buf.getvalue()
    if timed_out:
        return False, "超时 %d 秒还没烧完" % timeout
    if done["ok"]:
        if on_progress:
            on_progress(100)
        return True, "烧录完成"
    # 把 esptool 的关键报错摘出来给人看
    hay = (text + "\n" + done.get("err", "")).lower()
    friendly = [
        ("no serial data received", "板子没连上，可能不在烧录状态"),
        ("failed to connect", "板子没连上，可能不在烧录状态"),
        ("wrong boot mode", "板子启动了但没进烧录模式"),
        ("invalid head of packet", "串口有别的程序在用，或者线不稳"),
        ("could not open port", "端口打不开，别的程序可能正占着它"),
        ("permission denied", "端口被占用或被拒绝访问"),
        ("timed out", "等待超时"),
    ]
    for kw, human in friendly:
        if kw in hay:
            return False, human
    first = (done.get("err") or "").split("\n")[0].strip()
    return False, first or "烧录失败（详情见下方日志）"


def build_layout_from_merged(merged_path, out_dir):
    """从 16MB 合并镜像里拆出 3 个分区文件（给没有分文件的情况兜底）。"""
    import struct
    d = open(merged_path, "rb").read()
    os.makedirs(out_dir, exist_ok=True)
    if d[0x8000:0x8002] != b"\xaa\x50":
        return False, "合并镜像里 0x8000 不是分区表"
    # 分区表长度：到第一个非 0xAA50 的 32 字节项为止
    n = 0
    while d[0x8000 + n * 32:0x8000 + n * 32 + 2] == b"\xaa\x50" and n < 95:
        n += 1
    part_len = (n + 1) * 32  # 含 md5 项
    # 找 app 分区
    app_off = app_size = None
    for i in range(n):
        e = d[0x8000 + i * 32:0x8000 + i * 32 + 32]
        t, st, off, sz = struct.unpack("<BBII", e[2:12])
        if t == 0 and st in (0x00, 0x10, 0x20):
            app_off, app_size = off, sz
            break
    if app_off is None:
        return False, "分区表里没有 app 分区"

    open(os.path.join(out_dir, "bootloader.bin"), "wb").write(d[0:0x8000])
    open(os.path.join(out_dir, "partitions.bin"), "wb").write(d[0x8000:0x8000 + part_len])
    # app 末尾去掉 0xFF 填充
    end = app_off + app_size
    while end > app_off and d[end - 1] == 0xFF:
        end -= 1
    open(os.path.join(out_dir, "app.bin"), "wb").write(d[app_off:end])
    return True, "已拆分：bootloader %d / partitions %d / app %d" % (
        0x8000, part_len, end - app_off)