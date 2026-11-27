"""和 ESP32-S3 副屏通信：UDP 自动发现、TCP 推 JPEG 帧、触摸板开关。

协议来自固件源码（PcDisplayTcp.ino）：
  发现：UDP 广播 "ESP32-DISCOVER" 到 3334 端口，
        板子回 "ESP32-DISPLAY|<板子IP>|3333"
  帧：  连 TCP 3333，每帧发 8 字节头 + JPEG 数据
        头 = b"ESPF" + struct.pack("<I", len(jpeg))
  触摸板开关：GET http://<板子IP>/hid          切换
              GET http://<板子IP>/hid?on=1/0   指定开关
"""

import socket
import struct
import threading
import time
import re
import urllib.request

DISCOVERY_PORT = 3334
STREAM_PORT = 3333
DISCOVER_MSG = b"ESP32-DISCOVER"
MAGIC = b"ESPF"


def discover(timeout=1.5):
    """找板子，返回 IP 字符串或 None。

    依次尝试：
      1) UDP 广播（最快，但热点/防火墙常常不放行）
      2) 扫本机所在网段的 3333 端口（最可靠，1~2 秒）
      3) 从已有的 3333 连接反查
    """
    ip = _discover_udp(timeout)
    if ip:
        return ip
    ip = _discover_scan()
    if ip:
        return ip
    return discover_from_connections()


def _discover_udp(timeout=1.5):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(min(timeout, 0.4))
    try:
        for target in ("255.255.255.255", local_broadcast()):
            if not target:
                continue
            for _ in range(1):
                try:
                    sock.sendto(DISCOVER_MSG, (target, DISCOVERY_PORT))
                except OSError:
                    continue
                try:
                    data, _addr = sock.recvfrom(256)
                except socket.timeout:
                    continue
                text = data.decode("ascii", "ignore").strip()
                if text.startswith("ESP32-DISPLAY|"):
                    parts = text.split("|")
                    if len(parts) >= 3:
                        return parts[1]
    finally:
        sock.close()
    return None


def local_broadcast():
    """本机主网段的广播地址，例如 192.168.137.255。取不到就返回 None。"""
    nets = local_subnets()
    return nets[0] + ".255" if nets else None


def local_subnets():
    """本机所有私有网段前缀，例如 ['192.168.137', '10.12.6']。

    热点网卡和普通网卡会同时存在（用户机器上就有 192.168.137.1 这个热点口
    和 10.x 的校园网口），所以要把它们全部扫一遍。
    """
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    for probe in ("8.8.8.8", "192.168.255.255"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((probe, 80))
            ips.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass

    nets = []
    # 排个优先序：Windows 移动热点固定用 192.168.137.x，先扫它命中最快
    def rank(ip):
        if ip.startswith("192.168.137."):
            return 0
        if ip.startswith("192.168."):
            return 1
        if ip.startswith("10."):
            return 2
        return 3
    for ip in sorted(ips, key=rank):
        if ip.startswith("127.") or ip.startswith("0."):
            continue
        parts = ip.split(".")
        if len(parts) != 4:
            continue
        prefix = ".".join(parts[:3])
        if prefix not in nets:
            nets.append(prefix)
    return nets


def _discover_scan(timeout=0.22, workers=160):
    """扫本机所有网段 1~254 的 3333 端口。板子一开 TCP 监听就能被扫到。"""
    nets = local_subnets()
    if not nets:
        return None

    def probe(addr):
        prefix, i = addr
        ip = "%s.%d" % (prefix, i)
        s = socket.socket()
        s.settimeout(timeout)
        try:
            s.connect((ip, STREAM_PORT))
            return ip
        except OSError:
            return None
        finally:
            try:
                s.close()
            except OSError:
                pass

    addrs = [(p, i) for p in nets for i in range(1, 255)]
    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(probe, a) for a in addrs]
            for fut in as_completed(futures):
                ip = fut.result()
                if ip:
                    return ip
    except Exception:
        return None
    return None


def discover_from_connections():
    """兜底：从已建立的 3333 连接里找板子 IP（上位机在推流时用）。"""
    try:
        import subprocess
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=6
        ).stdout
        for line in out.splitlines():
            if ":3333" in line and "ESTABLISHED" in line:
                for token in line.split():
                    if token.endswith(":3333"):
                        return token.split(":")[0]
    except Exception:
        pass
    return None


def board_url(ip):
    return "http://%s" % ip


class HidSwitch:
    """板子上的触摸板开关。"""

    def __init__(self, ip):
        self.ip = ip

    def _get(self, path, timeout=5):
        req = urllib.request.Request(board_url(self.ip) + path)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def state(self):
        """读当前状态，不改动。返回 True/False/None(未知)。

        注意：固件的 /hid 不带参数会切换，这里传 on 参数才安全。
        为了避免切换，这里用 /hid?on=1 或 ?on=0 会改变状态——
        所以只解析页面上的文字，仍然会触发一次设置。
        正确做法是用下面的 read_only()。
        """
        return self.read_only()

    def read_only(self):
        """只读：查 /status 的 JSON 里 hid 字段，不改动任何状态。

        返回 True / False / None(读不到)。
        """
        try:
            import json as _json
            raw = self._get("/status", timeout=4)
            data = _json.loads(raw)
            v = data.get("hid")
            return None if v is None else bool(v)
        except Exception:
            return None

    def set(self, on):
        """设置开或关，返回设置后的状态文本（'开启'/'关闭'）。"""
        html = self._get("/hid?on=%d" % (1 if on else 0))
        txt = self._parse(html)
        if txt not in ("开启", "关闭"):
            got = self.read_only()
            txt = "开启" if got else ("关闭" if got is False else "?")
        return txt

    def toggle(self):
        """切换，返回切换后的状态文本。"""
        html = self._get("/hid")
        return self._parse(html)

    @staticmethod
    def _parse(html):
        # 固件页面里 <span class=ok>开启</span> / <span class=off>关闭</span>
        for pat in (r'class=ok>\s*开启', r'class=off>\s*关闭',
                    r'触摸板现在是\s*开启', r'触摸板现在是\s*关闭'):
            if re.search(pat, html):
                return "开启" if ("开启" in re.search(pat, html).group(0)) else "关闭"
        return "?"



class BoardControl:
    """板子的两类控制：关屏/亮屏、重连 WiFi。"""

    def __init__(self, ip):
        self.ip = ip

    def _get(self, path, timeout=6):
        req = urllib.request.Request(board_url(self.ip) + path)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def sleeping(self):
        """只读：板子现在是否息屏。返回 True/False/None。"""
        try:
            import json as _json
            data = _json.loads(self._get("/status", timeout=4))
            v = data.get("sleeping")
            return None if v is None else bool(v)
        except Exception:
            return None

    def set_sleep(self, on):
        """设置息屏/亮屏，返回设置后的 sleeping 值（True=息屏）。"""
        try:
            import json as _json
            data = _json.loads(self._get("/sleep?on=%d" % (1 if on else 0)))
            return bool(data.get("sleeping"))
        except Exception:
            return self.sleeping()

    def toggle_sleep(self):
        try:
            import json as _json
            data = _json.loads(self._get("/sleep"))
            return bool(data.get("sleeping"))
        except Exception:
            return self.sleeping()

    def reconnect(self):
        """让板子重连 WiFi（不清配置）。返回 True=请求已发出。"""
        try:
            txt = self._get("/reconnect", timeout=6)
            return "ok" in txt
        except Exception:
            return False

class Streamer:
    """把截屏结果按协议推给板子。独立线程跑。"""

    def __init__(self, ip, grab_and_encode, fps_limit=15.0):
        self.ip = ip
        self.grab_and_encode = grab_and_encode   # 返回 JPEG bytes 或 None
        self.fps_limit = fps_limit
        self.sock = None
        self.running = False
        self.thread = None
        self.frames = 0
        self.errors = 0
        self.last_error = ""
        self.paused = False          # 传文件时暂停推流，把带宽让给 TF 卡
        self._lock = threading.Lock()

    def start(self):
        if self.running:
            return
        self.running = True
        self.frames = 0
        self.errors = 0
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def pause(self, on=True):
        """暂停/恢复推流。不发帧也不断开，恢复后直接接着推。
        板子在传输期间不收帧，所以屏幕保持最后一帧。"""
        self.paused = bool(on)

    def stop(self):
        self.running = False
        sock = self.sock
        self.sock = None
        if sock:
            try:
                sock.close()
            except OSError:
                pass
        if self.thread:
            self.thread.join(timeout=2.0)
            self.thread = None

    def _connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(4.0)
        sock.connect((self.ip, STREAM_PORT))
        return sock

    def _loop(self):
        interval = 1.0 / max(1.0, self.fps_limit)
        while self.running:
            if self.paused:              # 让出带宽，不动套接字
                time.sleep(0.05)
                continue
            t0 = time.time()
            try:
                if self.sock is None:
                    self.sock = self._connect()
                data = self.grab_and_encode()
                if data:
                    header = MAGIC + struct.pack("<I", len(data))
                    self.sock.sendall(header)
                    self.sock.sendall(data)
                    with self._lock:
                        self.frames += 1
            except Exception as exc:          # 断线就重连，不让线程死掉
                with self._lock:
                    self.errors += 1
                    self.last_error = "%s: %s" % (type(exc).__name__, exc)
                try:
                    if self.sock:
                        self.sock.close()
                except OSError:
                    pass
                self.sock = None
                time.sleep(0.3)
            elapsed = time.time() - t0
            if elapsed < interval:
                time.sleep(interval - elapsed)

        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def stats(self):
        with self._lock:
            return self.frames, self.errors, self.last_error

# ============================================================
# TF 卡
# ------------------------------------------------------------
# 固件侧路由（sd_card.h）：
#   GET  /sd?path=/目录            → {sd,path,total,used,free,count,files:[{name,dir,size}]}
#   GET  /sd/download?path=/a.jpg  → 文件流
#   POST /sd/upload?path=/a.jpg    → multipart 上传（字段名随意）
#   POST /sd/delete?path=/a.jpg
#   POST /sd/mkdir?path=/theme
# 容量单位统一是 KB。
# ============================================================

class SdCard:
    """TF 卡的文件操作。所有方法都是阻塞的，调用方自己丢到线程里。"""

    def __init__(self, ip):
        self.ip = ip

    # ---------- 内部 ----------
    def _get_json(self, path, timeout=8):
        import json as _json
        req = urllib.request.Request(board_url(self.ip) + path)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        raw = raw.strip()
        return _json.loads(raw) if raw else {}

    def _post_json(self, path, timeout=10):
        import json as _json
        req = urllib.request.Request(board_url(self.ip) + path, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        raw = raw.strip()
        return _json.loads(raw) if raw else {}

    # ---------- 格卡 ----------
    def format(self, timeout=90):
        """让板子把卡格成 FAT32 并立刻挂载。会清空卡上全部内容。

        返回 True 表示固件接口受理了（格式化和挂载在板子后台做，
        真正成功与否看随后 status() 里的 sd）。连不上返回 False。
        """
        try:
            d = self._post_json("/sd/format?confirm=1", timeout=timeout)
        except Exception:
            return False
        return bool(d.get("ok"))

    # ---------- 状态 ----------
    def status(self):
        """返回 (有无卡, 总KB, 已用KB, 板子是否应答)。

        有没有卡完全看固件 /status 里的 sd 字段：
          True  = 卡挂上了，能读写
          False = 没插卡 / 挂载失败（固件会在后台自己再试）
          None  = /status 里没有 sd 字段：要么是老固件（3.5 及以前），
                  要么板子没应答
        第 4 个值区分这两种 None —— 应答了就是老固件，没应答才是连不上。
        """
        try:
            d = self._get_json("/status", timeout=4)
        except Exception:
            return None, 0, 0, False
        if "sd" not in d:
            return None, 0, 0, True
        try:
            return (bool(d.get("sd")), int(d.get("sdTotal") or 0),
                    int(d.get("sdUsed") or 0), True)
        except Exception:
            return bool(d.get("sd")), 0, 0, True

    # ---------- 阶段二：看图 / 相册 / 截图存卡 ----------
    def view(self, path, timeout=20):
        """让板子把卡上的某张 JPEG 铺到屏幕上。返回 True 表示已经显示。

        固件只认 JPEG：PNG/BMP 之类要先在电脑上转成 320x240 的 JPEG
        （sd_page 里的「设为屏保 / 加入相册」会自动转）。
        """
        import urllib.parse as _up
        q = _up.quote(str(path), safe="/")
        d = self._get_json("/sd/view?path=" + q, timeout=timeout)
        return bool(d.get("ok"))

    def album(self, on=None, interval=None, folder=None, timeout=20):
        """离线相册：没在投屏时板子自己按间隔轮播 /album 里的 JPEG。

        on 传 True/False 开关，interval 是秒（2..3600），folder 换目录。
        返回固件回的字典 {ok,on,interval,dir,count}；连不上返回 {}。
        """
        import urllib.parse as _up
        qs = []
        if on is not None:
            qs.append("on=" + ("1" if on else "0"))
        if interval is not None:
            qs.append("interval=%d" % int(interval))
        if folder:
            qs.append("dir=" + _up.quote(str(folder), safe="/"))
        path = "/album" + (("?" + "&".join(qs)) if qs else "")
        try:
            return self._get_json(path, timeout=timeout)
        except Exception:
            return {}

    def capture(self, timeout=20):
        """把板子屏幕上正在显示的这一帧存到卡上 /shots/。

        返回 (成功与否, 存到卡上的路径或错误文字)。
        """
        try:
            d = self._post_json("/capture", timeout=timeout)
        except Exception as exc:
            return False, str(exc)
        if d.get("ok"):
            return True, d.get("path") or ""
        return False, d.get("error") or "板子没存下来"

    # ---------- 壁纸 / 锁屏 ----------
    def wall(self, show=None, clock=None, path=None, style=None, timeout=20):
        """壁纸与时钟叠层（固件 3.8.0 起，style 需要 4.1.0+）。

        show=True/False  立刻显示 / 退出壁纸模式
        clock=True/False 是否在图上叠时间与日期
        path             卡上的 JPEG 路径（None 表示沿用板子记住的那张）
        style            时钟版式 0~5（None 表示不动）
        返回固件 dict（ok / show / clock / style / path / clockSynced / now）。
        """
        import urllib.parse as up
        q = []
        if show is not None:
            q.append("show=" + ("1" if show else "0"))
        if clock is not None:
            q.append("clock=" + ("1" if clock else "0"))
        if style is not None:
            q.append("style=%d" % max(0, min(5, int(style))))
        if path:
            q.append("path=" + up.quote(path, safe="/"))
        return self._get_json("/wall" + ("?" + "&".join(q) if q else ""), timeout=timeout)

    def wall_state(self):
        """从 /status 里挑壁纸相关字段；老固件没有就返回 None。

        注意：这里必须直接读 /status 的原始 JSON，不能走 status() ——
        status() 返回的是 (有无卡, 总KB, 已用KB, 板子应答) 这个元组，
        拿它判 "wall" in st 永远为假，会让 3.8.0 也显示成"没有壁纸接口"。
        """
        try:
            st = self._get_json("/status", timeout=6)
        except Exception:
            return None
        if not isinstance(st, dict):
            return None
        if "wall" not in st and "wallPath" not in st:
            return None
        return {
            "on": bool(st.get("wall")),
            "clock": bool(st.get("wallClock")),
            "style": int(st.get("wallStyle") or 0) if "wallStyle" in st else None,
            "path": st.get("wallPath") or "",
            "synced": bool(st.get("clockSynced")),
            "now": st.get("clockNow") or "",
            # 预览要跟屏上一模一样，顺手把电量和 WiFi 信号带出来
            "bat": bool(st.get("bat")),
            "batPct": st.get("batPct") if st.get("bat") else None,
            "rssi": st.get("rssi"),
            "ssid": st.get("ssid") or "",
        }

    # ---------- 目录 ----------
    def listdir(self, path="/"):
        """列目录。返回固件原始 dict（含 files 列表），失败抛异常。"""
        import urllib.parse as up
        return self._get_json("/sd?path=" + up.quote(path or "/"), timeout=10)

    # ---------- 上传 ----------
    def upload(self, local_path, remote_path, progress=None):
        """把本地文件传到卡上。progress(已发字节, 总字节) 可选。

        走 multipart/form-data：这是 ESP32 WebServer 唯一能流式吃大文件的格式
        （纯 octet-stream 的 body 它根本不会读，会卡在 5 秒超时）。
        """
        import http.client
        import json as _json
        import os as _os
        import urllib.parse as up
        import uuid

        if not _os.path.isfile(local_path):
            raise IOError("本地没有这个文件：%s" % local_path)
        size = _os.path.getsize(local_path)
        fname = _os.path.basename(local_path) or "upload.bin"
        boundary = "----ESP32S3" + uuid.uuid4().hex

        head = ("--%s\r\n"
                "Content-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n"
                % (boundary, fname)).encode("utf-8")
        tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        total = len(head) + size + len(tail)

        conn = http.client.HTTPConnection(self.ip, 80, timeout=90)
        try:
            conn.putrequest("POST", "/sd/upload?path=" + up.quote(remote_path))
            conn.putheader("Content-Type",
                           "multipart/form-data; boundary=%s" % boundary)
            conn.putheader("Content-Length", str(total))
            conn.endheaders()
            conn.send(head)
            sent = 0
            with open(local_path, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent += len(chunk)
                    if progress:
                        try:
                            progress(sent, size)
                        except Exception:
                            pass
            conn.send(tail)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "replace").strip()
        finally:
            try:
                conn.close()
            except Exception:
                pass

        try:
            data = _json.loads(raw) if raw else {}
        except Exception:
            raise IOError("板子回的看不懂：%s" % raw[:120])
        if not data.get("ok"):
            raise IOError(data.get("error") or "上传失败")
        return data

    # ---------- 下载 ----------
    def download(self, remote_path, local_path, progress=None):
        """把卡上的文件拉到电脑。progress(已收字节, 总字节) 可选。"""
        import urllib.parse as up
        url = board_url(self.ip) + "/sd/download?path=" + up.quote(remote_path)
        got = 0
        with urllib.request.urlopen(url, timeout=90) as resp:
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except Exception:
                total = 0
            with open(local_path, "wb") as f:
                while True:
                    block = resp.read(64 * 1024)
                    if not block:
                        break
                    f.write(block)
                    got += len(block)
                    if progress:
                        try:
                            progress(got, total)
                        except Exception:
                            pass
        if got == 0:
            raise IOError("板子回了个空文件")
        return got

    # ---------- 删除 / 建目录（阶段二用，先放着） ----------
    def delete(self, remote_path):
        import urllib.parse as up
        data = self._post_json("/sd/delete?path=" + up.quote(remote_path))
        if not data.get("ok"):
            raise IOError(data.get("error") or "删除失败")
        return True

    def mkdir(self, remote_path):
        import urllib.parse as up
        data = self._post_json("/sd/mkdir?path=" + up.quote(remote_path))
        if not data.get("ok"):
            raise IOError(data.get("error") or "建目录失败")
        return True
