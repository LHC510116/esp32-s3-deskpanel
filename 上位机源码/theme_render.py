"""主题渲染引擎

完全按原软件的 .esptheme 格式解析与绘制（schema_version 4）。

主题包是个 zip：
    manifest.json   {format, schema_version, app_version, target, canvas_width, canvas_height}
    layout.json     {schema_version, canvas_width, canvas_height, background_path,
                     background_color, elements:[...]}
    assets/*.png

元素字段（与原软件一致）：
    id / type(text|value|bar|image) / field / text / prefix / suffix
    x / y / w / h / font / font_size / color / back_color / bold / align
    image_path / max_value / radius / orientation
"""

import json
import os
import time
import zipfile

from PIL import Image, ImageDraw, ImageFont

THEME_FORMAT = "ESP32C3-MultiSystem-Theme"
SCHEMA_VERSION = 4
APP_VERSION = 210

# 数据源（field）→ 可读名字，编辑器下拉框用这个
FIELD_LABELS = {
    "": "（不绑定）",
    "cpu_load": "CPU 占用 %",
    "cpu_temp": "CPU 温度",
    "ram_load": "内存 占用 %",
    "ram_used": "内存 已用 GB",
    "gpu_load": "显卡 占用 %",
    "gpu_temp": "显卡 温度",
    "gpu_mem": "显存 已用 MB",
    "disk_used": "硬盘 占用 %",
    "disk_free": "硬盘 总可用 GB",
    "disk_all": "所有磁盘 合计占用 %",
    "disk_list": "各磁盘占用（自动列举）",
    "date": "日期",
    "time": "时间",
}

# 原软件有、但我们不采集的（读到时候显示 —）
FOREIGN_FIELDS = {
    "source_name", "connection_state", "storage_summary", "fan_speed",
    "mobo_temp", "disk_temp", "gpu_vram_used", "net_up", "net_down",
}

ELEMENT_DEFAULTS = {
    "text": {
        "type": "text", "field": "", "text": "文字", "prefix": "", "suffix": "",
        "x": 20, "y": 20, "w": 120, "h": 26, "font": "Microsoft YaHei UI",
        "font_size": 14, "color": "#E8F3FF", "back_color": "", "bold": False,
        "align": "left", "image_path": "",
    },
    "value": {
        "type": "value", "field": "cpu_load", "text": "", "prefix": "", "suffix": "%",
        "x": 20, "y": 20, "w": 90, "h": 26, "font": "Microsoft YaHei UI",
        "font_size": 16, "color": "#FFFFFF", "back_color": "", "bold": True,
        "align": "left", "image_path": "",
    },
    "bar": {
        "type": "bar", "field": "cpu_load", "text": "", "prefix": "", "suffix": "",
        "x": 20, "y": 60, "w": 160, "h": 8, "font": "Microsoft YaHei UI",
        "font_size": 16, "color": "#38BDF8", "back_color": "#18334C", "bold": False,
        "align": "left", "image_path": "", "max_value": 100, "radius": 3,
        "orientation": "horizontal",
    },
    "panel": {
        "type": "panel", "field": "", "text": "", "prefix": "", "suffix": "",
        "x": 8, "y": 40, "w": 148, "h": 92, "font": "Microsoft YaHei UI",
        "font_size": 14, "color": "#FFFFFF", "back_color": "#141E30",
        "bold": False, "align": "left", "image_path": "",
        "radius": 10,
    },
    "image": {
        "type": "image", "field": "", "text": "", "prefix": "", "suffix": "",
        "x": 0, "y": 0, "w": 64, "h": 64, "font": "Microsoft YaHei UI",
        "font_size": 14, "color": "#FFFFFF", "back_color": "", "bold": False,
        "align": "left", "image_path": "",
    },
}


_ID_SEQ = [0]


def new_element(kind):
    e = dict(ELEMENT_DEFAULTS.get(kind, ELEMENT_DEFAULTS["text"]))
    _ID_SEQ[0] += 1
    e["id"] = "e%d_%d" % (int(time.time() * 1000), _ID_SEQ[0])
    return e


def default_theme():
    """默认主题：2x2 卡片布局，大数字 + 细进度条。"""
    els = []

    # 顶部标题
    t = new_element("text")
    t.update({"text": "ESP32-S3", "x": 12, "y": 6, "w": 150, "h": 24,
              "font_size": 16, "bold": True, "color": "#F0F6FF"})
    els.append(t)

    clock = new_element("value")
    clock.update({"field": "time", "x": 226, "y": 7, "w": 82, "h": 22,
                  "font_size": 14, "align": "right", "color": "#8194AC",
                  "suffix": "", "prefix": "", "bold": False})
    els.append(clock)

    # 四张卡片：2 列 x 2 行
    cards = [
        ("CPU",  "cpu_load",  "cpu_temp", 8,   40,  "#38BDF8"),
        ("内存", "ram_load",  "ram_used", 164, 40,  "#A78BFA"),
        ("显卡", "gpu_load",  "gpu_temp", 8,   140, "#34D399"),
        ("磁盘", "disk_all",  "disk_list", 164, 140, "#FBBF24"),
    ]
    CW, CH = 148, 92
    for label, field, sub, cx, cy, accent in cards:
        pn = new_element("panel")
        pn.update({"x": cx, "y": cy, "w": CW, "h": CH,
                   "back_color": "#131C2B", "color": "#1E2A3D", "radius": 10})
        els.append(pn)

        lb = new_element("text")
        lb.update({"text": label, "x": cx + 12, "y": cy + 8, "w": 70, "h": 18,
                   "font_size": 13, "bold": True, "color": "#AFC3DA"})
        els.append(lb)

        v = new_element("value")
        v.update({"field": field, "x": cx + 12, "y": cy + 26, "w": CW - 24, "h": 30,
                  "font_size": 26, "bold": True, "align": "right", "suffix": "%",
                  "color": "#FFFFFF"})
        els.append(v)

        b = new_element("bar")
        b.update({"field": field, "x": cx + 12, "y": cy + 58, "w": CW - 24, "h": 7,
                  "color": accent, "back_color": "#1D2839", "radius": 4,
                  "max_value": 100})
        els.append(b)

        st = new_element("value")
        st.update({"field": sub, "x": cx + 12, "y": cy + 70, "w": CW - 24, "h": 16,
                   "font_size": 12, "bold": True, "align": "left",
                   "color": "#8FA3BB", "prefix": "",
                   "suffix": {"cpu_temp": " °C", "gpu_temp": " °C",
                              "ram_used": " GB"}.get(sub, "")})
        els.append(st)

    return {
        "schema_version": SCHEMA_VERSION,
        "canvas_width": 320,
        "canvas_height": 240,
        "background_path": "",
        "background_color": "#0A1220",
        "elements": els,
    }


# ---------------- 字体 ----------------
_FONT_CACHE = {}


def _font(size, bold=False):
    key = (size, bold)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    names = ["msyhbd.ttc", "msyh.ttc"] if bold else ["msyh.ttc", "msyhbd.ttc"]
    f = None
    for n in names + ["simhei.ttf", "arial.ttf"]:
        # msyhbd.ttc 的 index 0 是字距错乱的变体（渲染成 "ESP3 2-S3"），必须用 index 1
        idxs = (1, 0) if "msyhbd" in n else (0, 1)
        for idx in idxs:
            try:
                f = ImageFont.truetype(n, size, index=idx)
                break
            except Exception:
                continue
        if f is not None:
            break
    if f is None:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _hex(c, fallback=None):
    if not c:
        return fallback
    c = c.strip()
    if c.startswith("#") and len(c) == 7:
        try:
            return (int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16))
        except ValueError:
            return fallback
    return fallback


# ---------------- 数值格式化 ----------------
def field_value(field, data):
    """返回 (显示文本, 0~100 的百分比 或 None)。"""
    if not field:
        return "", None
    if field in ("date",):
        return data.get("date") or time.strftime("%Y/%m/%d"), None
    if field in ("time",):
        return data.get("time") or time.strftime("%H:%M:%S"), None
    if field in FOREIGN_FIELDS:
        return "—", None

    v = data.get(field)
    if v is None:
        return "—", None
    if field == "ram_used":
        return ("%.1f" % v), None
    if field == "disk_list":
        return (data.get("disk_list") or "—"), None
    if field == "disk_all":
        try:
            return ("%.0f" % v), max(0.0, min(100.0, float(v)))
        except (TypeError, ValueError):
            return "—", None
    if field in ("gpu_mem", "disk_free"):
        return ("%.0f" % v), None
    # 百分比类
    try:
        return ("%.0f" % v), max(0.0, min(100.0, float(v)))
    except (TypeError, ValueError):
        return str(v), None


# ---------------- 绘制 ----------------
def render(layout, data, assets_dir=None, size=None):
    """按 layout 画一张图。assets_dir 是解包后的主题目录（取图片用）。"""
    W = int(layout.get("canvas_width") or 320)
    H = int(layout.get("canvas_height") or 240)
    if size:
        W, H = size

    img = Image.new("RGB", (W, H), _hex(layout.get("background_color"), (7, 17, 31)))

    # 背景图
    bgp = layout.get("background_path") or ""
    if bgp and assets_dir:
        p = os.path.join(assets_dir, bgp.replace("/", os.sep))
        if os.path.exists(p):
            try:
                bg = Image.open(p).convert("RGB")
                bg = _fit(bg, W, H, mode="cover")
                img.paste(bg, (0, 0))
            except Exception:
                pass

    d = ImageDraw.Draw(img)

    for e in layout.get("elements") or []:
        try:
            _draw_element(d, img, e, data, assets_dir, W, H)
        except Exception:
            continue
    return img


def _fit(im, W, H, mode="cover"):
    sw, sh = im.size
    if not sw or not sh:
        return im
    scale = max(W / float(sw), H / float(sh)) if mode == "cover" else min(W / float(sw), H / float(sh))
    nw, nh = max(1, int(sw * scale + 0.5)), max(1, int(sh * scale + 0.5))
    im = im.resize((nw, nh), Image.LANCZOS)
    if mode == "cover":
        left = max(0, (nw - W) // 2)
        top = max(0, (nh - H) // 2)
        return im.crop((left, top, left + W, top + H))
    return im


def _draw_element(d, img, e, data, assets_dir, W, H):
    kind = e.get("type") or "text"
    x, y = int(e.get("x") or 0), int(e.get("y") or 0)
    w, h = int(e.get("w") or 0), int(e.get("h") or 0)
    if w <= 0 or h <= 0:
        return

    if kind == "image":
        p = e.get("image_path") or ""
        if p and assets_dir:
            full = os.path.join(assets_dir, p.replace("/", os.sep))
            if os.path.exists(full):
                try:
                    im = Image.open(full).convert("RGBA")
                    im = ImageOps_contain(im, w, h)
                    img.paste(im, (x, y), im)
                except Exception:
                    pass
        return

    back = _hex(e.get("back_color"))
    if kind == "panel":
        # 圆角底板，用来做卡片背景
        r = int(e.get("radius") or 0)
        _rounded(d, [x, y, x + w, y + h], r, back or (20, 30, 48))
        edge = _hex(e.get("color"))
        if edge:
            d.rounded_rectangle([x, y, x + w, y + h], radius=r, outline=edge, width=1)
        return

    if kind == "bar":
        # 进度条：底槽 + 填充
        r = int(e.get("radius") or 0)
        track = back or (24, 40, 58)
        _rounded(d, [x, y, x + w, y + h], r, track)
        _, pct = field_value(e.get("field") or "", data)
        pct = 0.0 if pct is None else pct
        maxv = float(e.get("max_value") or 100) or 100.0
        frac = max(0.0, min(1.0, pct / maxv))
        fw = int(w * frac)
        if fw > 0:
            _rounded(d, [x, y, x + max(1, fw), y + h], r, _hex(e.get("color"), (56, 189, 248)))
        return

    # text / value
    if back:
        d.rectangle([x, y, x + w, y + h], fill=back)

    if kind == "value":
        txt, _ = field_value(e.get("field") or "", data)
    else:
        txt = e.get("text") or ""
    txt = "%s%s%s" % (e.get("prefix") or "", txt, e.get("suffix") or "")
    if not txt:
        return

    fs = int(e.get("font_size") or 14)
    f = _font(fs, bool(e.get("bold")))
    color = _hex(e.get("color"), (255, 255, 255))
    align = e.get("align") or "left"

    bb = d.textbbox((0, 0), txt, font=f)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    if align == "right":
        tx = x + w - tw - bb[0]
    elif align == "center":
        tx = x + (w - tw) // 2 - bb[0]
    else:
        tx = x - bb[0]
    ty = y + (h - th) // 2 - bb[1]
    d.text((tx, ty), txt, font=f, fill=color)


def ImageOps_contain(im, w, h):
    sw, sh = im.size
    if not sw or not sh:
        return im
    scale = min(w / float(sw), h / float(sh))
    nw, nh = max(1, int(sw * scale + 0.5)), max(1, int(sh * scale + 0.5))
    return im.resize((nw, nh), Image.LANCZOS)


def _rounded(d, box, r, fill):
    if r <= 0:
        d.rectangle(box, fill=fill)
    else:
        d.rounded_rectangle(box, radius=r, fill=fill)


# ---------------- 读写主题包 ----------------
def save_theme(path, layout, assets=None):
    """存成 .esptheme（zip）。assets: {包内相对路径: 本地绝对路径}"""
    manifest = {
        "format": THEME_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "app_version": APP_VERSION,
        "target": "pc",
        "canvas_width": int(layout.get("canvas_width") or 320),
        "canvas_height": int(layout.get("canvas_height") or 240),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        z.writestr("layout.json", json.dumps(layout, ensure_ascii=False, indent=2).encode("utf-8"))
        for arc, local in (assets or {}).items():
            if os.path.exists(local):
                z.write(local, arc)


def load_theme(path, workdir=None):
    """读 .esptheme。workdir 给了就把 assets 解到那儿，返回 (layout, assets_dir)。"""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        layout = {}
        if "layout.json" in names:
            layout = json.loads(z.read("layout.json").decode("utf-8"))
        if workdir:
            os.makedirs(workdir, exist_ok=True)
            for n in names:
                if n.startswith("assets/") and not n.endswith("/"):
                    dst = os.path.join(workdir, n.replace("/", os.sep))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    with open(dst, "wb") as f:
                        f.write(z.read(n))
            return layout, workdir
    return layout, None

# ────────────────────────────────────────────────────────────────
# 主题预设：每套是一组配色，套进同一个 2×2 卡片版式里
# ────────────────────────────────────────────────────────────────
PRESET_STYLES = {
    "深空蓝": dict(bg="#0A1220", card="#131C2B", line="#22314A", text="#E6EDF3",
                   dim="#8FA3BB", label="#93A7BF", accent="#38BDF8",
                   c1="#38BDF8", c2="#A78BFA", c3="#34D399", c4="#FBBF24"),
    "极简白": dict(bg="#F7F9FC", card="#FFFFFF", line="#E3E8EF", text="#0F1720",
                   dim="#5C6B80", label="#7A8899", accent="#2E7CF6",
                   c1="#2E7CF6", c2="#7C5CF6", c3="#12A594", c4="#E8A33D"),
    "赛博紫": dict(bg="#0D0618", card="#1A0F2E", line="#3B1E5C", text="#F2E8FF",
                   dim="#A98BD6", label="#B79Ae0", accent="#FF2E9A",
                   c1="#FF2E9A", c2="#9B5CFF", c3="#2EE6D6", c4="#FFC93C"),
    "薄荷绿": dict(bg="#06120F", card="#0D1F1A", line="#1C3A31", text="#D6F5EA",
                   dim="#7FBFA9", label="#8FCCB8", accent="#3DE0A8",
                   c1="#3DE0A8", c2="#6EE7F0", c3="#A7F060", c4="#FFD166"),
    "日落橙": dict(bg="#140A06", card="#24120A", line="#4A2517", text="#FFE8D6",
                   dim="#C08D72", label="#CF9E82", accent="#FF7A45",
                   c1="#FF7A45", c2="#FFB020", c3="#FF4D6D", c4="#FFD23F"),
    "终端绿": dict(bg="#000000", card="#061206", line="#1B3D1B", text="#B8FFC8",
                   dim="#4FA862", label="#5FBF74", accent="#33FF66",
                   c1="#33FF66", c2="#66FF99", c3="#99FFBB", c4="#CCFFDD"),
}


def preset_theme(name):
    """按预设名生成一整套 layout。"""
    st = PRESET_STYLES.get(name) or PRESET_STYLES["深空蓝"]
    CW, CH = 148, 92
    POS = [(8, 40), (164, 40), (8, 140), (164, 140)]
    cards = [
        ("CPU", "cpu_load", "cpu_temp", "%", "°C", st["c1"]),
        ("内存", "ram_load", "ram_used", "%", "GB", st["c2"]),
        ("显卡", "gpu_load", "gpu_temp", "%", "°C", st["c3"]),
        ("磁盘", "disk_all", "disk_list", "%", "", st["c4"]),
    ]
    els = []
    els.append(dict(id="p_title", type="text", text="ESP32-S3",
                    x=8, y=6, w=160, h=26, font="Microsoft YaHei UI", font_size=16, color=st["text"], bold=True))
    els.append(dict(id="p_time", type="value", field="time",
                    x=170, y=8, w=142, h=22, font="Microsoft YaHei UI", font_size=13,
                    color=st["dim"], align="right"))
    for i, (label, f_val, f_sub, suf, ssuf, col) in enumerate(cards):
        cx, cy = POS[i]
        base = cx * 1000 + cy
        els.append(dict(id="p_pan%d" % i, type="panel",
                        x=cx, y=cy, w=CW, h=CH, radius=8,
                        back_color=st["card"], color=st["line"]))
        els.append(dict(id="p_lab%d" % i, type="text", text=label,
                        x=cx + 12, y=cy + 8, w=90, h=16,
                        font="Microsoft YaHei UI", font_size=12, color=st["label"], bold=True))
        els.append(dict(id="p_val%d" % i, type="value", field=f_val, suffix=suf,
                        x=cx + 12, y=cy + 26, w=CW - 24, h=32,
                        font="Microsoft YaHei UI", font_size=26, color=col, bold=True, align="right"))
        els.append(dict(id="p_bar%d" % i, type="bar", field=f_val, max_value=100,
                        x=cx + 12, y=cy + 62, w=CW - 24, h=7,
                        radius=4, color=col, back_color=st["line"]))
        els.append(dict(id="p_sub%d" % i, type="value", field=f_sub, suffix=ssuf,
                        x=cx + 12, y=cy + 73, w=CW - 24, h=16,
                        font="Microsoft YaHei UI", font_size=11, color=st["dim"], align="left"))
    return dict(schema_version=SCHEMA_VERSION, canvas_width=320, canvas_height=240,
                background_path="", background_color=st["bg"], elements=els)
