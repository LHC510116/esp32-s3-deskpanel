"""界面遮挡自检：检查所有子控件的矩形是否重叠、是否超出父容器。"""
import sys, tkinter as tk


def rect(w):
    try:
        w.update_idletasks()
        return (w.winfo_x(), w.winfo_y(), w.winfo_width(), w.winfo_height())
    except Exception:
        return None



def _text_fits_unused(w):
    """控件被 place 压得比它自己要的高度还矮 → 文字会被削掉。
    用 winfo_reqheight()（tk 自己算的自然高度）比，比字体度量更准。"""
    try:
        if w.winfo_class() not in ("Label", "Button", "Checkbutton", "Radiobutton"):
            return None
        if not str(w.cget("text") or "").strip():
            return None
        req = w.winfo_reqheight()
        h = w.winfo_height()
        # 差 3px 以上才算真被削；1~2px 是边框误差
        if h > 1 and req - h >= 3:
            return (req, h)
    except Exception:
        pass
    return None


def _check_text_fits_unused(parent, path, out):
    for k in parent.winfo_children():
        if k.winfo_manager() == "place":
            r = text_fits(k)
            if r:
                try:
                    txt = str(k.cget("text"))[:18]
                except Exception:
                    txt = ""
                out.append(("TEXT_CUT", path,
                            "%s[%s]" % (k.winfo_class(), txt), r, None))
        check_text_fits(k, path, out)


def audit(parent, depth=0, out=None, path="root"):
    if out is None:
        out = []
    kids = [k for k in parent.winfo_children() if k.winfo_manager() == "place"]
    boxes = []
    pw, ph = parent.winfo_width(), parent.winfo_height()
    for k in kids:
        r = rect(k)
        if not r or r[2] <= 1 or r[3] <= 1:
            continue
        x, y, w, h = r
        name = k.winfo_class()
        txt = ""
        try:
            txt = str(k.cget("text"))[:16]
        except Exception:
            pass
        label = "%s[%s]" % (name, txt) if txt else name
        # 全屏覆盖层（如主题工坊整页）本身就盖住一切，不参与重叠判定
        if w >= pw * 0.9 and h >= ph * 0.9:
            continue
        # 出界
        if x < 0 or y < 0 or x + w > pw + 1 or y + h > ph + 1:
            out.append(("OUT", path, label, (x, y, w, h), (pw, ph)))
        boxes.append((label, x, y, w, h, k))
    # 兄弟重叠
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            l1, x1, y1, w1, h1, k1 = boxes[i]
            l2, x2, y2, w2, h2, k2 = boxes[j]
            ox = max(0, min(x1 + w1, x2 + w2) - max(x1, x2))
            oy = max(0, min(y1 + h1, y2 + h2) - max(y1, y2))
            if ox <= 2 or oy <= 2:
                continue
            # 只有「遮住对方大部分」才算真遮挡；标签与输入框贴边几像素是正常排版
            # 遮挡面积占比：占较小的那个控件多大比例
            area = ox * oy
            sev = area / float(min(w1 * h1, w2 * h2))
            if sev >= 0.35:
                out.append(("OVL", path, "%s <-> %s" % (l1, l2),
                            round(sev, 2), (x1, y1, w1, h1), (x2, y2, w2, h2)))
    for k in kids:
        audit(k, depth + 1, out, path + "/" + k.winfo_class())
    return out


if __name__ == "__main__":
    sys.path.insert(0, ".")
    import main as M

    root = tk.Tk()
    root.geometry("1220x820")
    app = M.App(root)
    root.update_idletasks()
    root.update()

    # 覆盖所有页面：主界面 / 主题工坊 / 固件烧录 / 触摸板页
    pages = [("主界面", None), ("主题工坊", "theme"),
             ("固件烧录", "flash"), ("TF 卡", "sd"), ("壁纸", "wall"),
             ("触摸板", "hid"), ("使用说明", "help")]
    total = 0
    for name, key in pages:
        try:
            if key:
                app.on_nav(key)
            else:
                app.on_nav("main")
            root.update_idletasks()
            root.update()
            root.update_idletasks()
            root.update()
            res = audit(root, path=name)
        except Exception as e:
            print("  [%s 检查失败] %s" % (name, e))
            res = []
        total += len(res)
        print("\n==== %s：问题 %d 个 ====" % (name, len(res)))
        for r in res[:20]:
            print("  ", r)

    print("\n============ 问题总数: %d ============" % total)
    root.destroy()
