"""无外部依赖的 SVG → PNG 兜底栅格化（编译期用；有 rsvg-convert / cairosvg 时优先用它们）。

支持范围（覆盖作品里常见的 KittenPainter / 内联 SVG）：
  rect / circle / ellipse / line / polygon / polyline / path(M,L,H,V,C,S,Q,T,Z)
  g 继承、transform(translate/scale/rotate/matrix)、fill/stroke/opacity、use
不支持（跳过）：text、image、渐变、clipPath、mask、滤镜。
解析用 xml.etree.ElementTree；抗锯齿用 2x 超采样 + 盒式降采样。
"""
import base64
import math
import re
import struct
import xml.etree.ElementTree as ET
import zlib

from .asseturl import svg_intrinsic

SS = 2  # 超采样倍数

_NAMED = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0),
    "lime": (0, 255, 0), "green": (0, 128, 0), "blue": (0, 0, 255),
    "yellow": (255, 255, 0), "cyan": (0, 255, 255), "aqua": (0, 255, 255),
    "magenta": (255, 0, 255), "fuchsia": (255, 0, 255), "gray": (128, 128, 128),
    "grey": (128, 128, 128), "silver": (192, 192, 192), "maroon": (128, 0, 0),
    "olive": (128, 128, 0), "purple": (128, 0, 128), "teal": (0, 128, 128),
    "navy": (0, 0, 128), "orange": (255, 165, 0), "pink": (255, 192, 203),
    "brown": (165, 42, 42), "transparent": (0, 0, 0),
}

_NUM = re.compile(r"[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")


def _tag(el):
    return el.tag.split("}")[-1].lower()


def _parse_color(v):
    """返回 (r,g,b,a) 0..1；'none'/'' → None。"""
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("", "none"):
        return None
    if s in _NAMED:
        r, g, b = _NAMED[s]
        a = 0.0 if s == "transparent" else 1.0
        return r / 255.0, g / 255.0, b / 255.0, a
    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3:
            r, g, b = (int(c * 2, 16) for c in h)
            return r / 255.0, g / 255.0, b / 255.0, 1.0
        if len(h) == 6:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return r / 255.0, g / 255.0, b / 255.0, 1.0
        if len(h) == 8:
            r, g, b, a = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16)
            return r / 255.0, g / 255.0, b / 255.0, a / 255.0
        return None
    m = re.match(r"rgba?\(([^)]*)\)", s)
    if m:
        parts = [p.strip() for p in re.split(r"[,\s/]+", m.group(1)) if p.strip()]
        try:
            vals = [float(p.rstrip("%")) for p in parts[:4]]
        except ValueError:
            return None
        if len(vals) >= 4 and "%" in parts[3]:
            vals[3] /= 100.0
        r, g, b = (min(255.0, max(0.0, x)) / 255.0 for x in vals[:3])
        a = min(1.0, max(0.0, vals[3])) if len(vals) >= 4 else 1.0
        return r, g, b, a
    return None


# ---- 仿射矩阵（a,b,c,d,e,f）：x' = a x + c y + e, y' = b x + d y + f ----
def _m_id():
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _m_mul(p, q):
    a1, b1, c1, d1, e1, f1 = p
    a2, b2, c2, d2, e2, f2 = q
    return (a1 * a2 + c1 * b2, b1 * a2 + d1 * b2,
            a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1)


def _m_apply(m, x, y):
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _m_scale(m):
    a, b, c, d, _, _ = m
    return math.sqrt(abs(a * d - b * c))


def _parse_transform(s):
    if not s:
        return _m_id()
    out = _m_id()
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", s):
        vals = [float(x) for x in _NUM.findall(args)]
        if name == "translate" and vals:
            tx = vals[0]
            ty = vals[1] if len(vals) > 1 else 0.0
            out = _m_mul(out, (1, 0, 0, 1, tx, ty))
        elif name == "scale" and vals:
            sx = vals[0]
            sy = vals[1] if len(vals) > 1 else sx
            out = _m_mul(out, (sx, 0, 0, sy, 0, 0))
        elif name == "rotate" and vals:
            a = math.radians(vals[0])
            cx = vals[1] if len(vals) > 1 else 0.0
            cy = vals[2] if len(vals) > 2 else 0.0
            ca, sa = math.cos(a), math.sin(a)
            m = (ca, sa, -sa, ca, 0, 0)
            out = _m_mul(out, _m_mul(_m_mul((1, 0, 0, 1, cx, cy), m), (1, 0, 0, 1, -cx, -cy)))
        elif name == "matrix" and len(vals) == 6:
            out = _m_mul(out, tuple(vals))
    return out


# ---- 形状 → 折线 ----
def _flatten_cubic(p0, p1, p2, p3, n=14):
    pts = []
    for i in range(1, n + 1):
        t = i / float(n)
        u = 1.0 - t
        x = u*u*u*p0[0] + 3*u*u*t*p1[0] + 3*u*t*t*p2[0] + t*t*t*p3[0]
        y = u*u*u*p0[1] + 3*u*u*t*p1[1] + 3*u*t*t*p2[1] + t*t*t*p3[1]
        pts.append((x, y))
    return pts


def _flatten_quad(p0, p1, p2, n=12):
    pts = []
    for i in range(1, n + 1):
        t = i / float(n)
        u = 1.0 - t
        pts.append((u*u*p0[0] + 2*u*t*p1[0] + t*t*p2[0],
                    u*u*p0[1] + 2*u*t*p1[1] + t*t*p2[1]))
    return pts


def _parse_path(d):
    """返回 [(points, closed), ...]（用户坐标）。"""
    toks = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|" + _NUM.pattern, d or "")
    subs, cur, start = [], [], (0.0, 0.0)
    x = y = 0.0
    i = 0
    cmd = None
    last_c = None
    last_q = None
    while i < len(toks):
        t = toks[i]
        if re.fullmatch(r"[A-Za-z]", t):
            cmd = t
            i += 1
            if cmd in "Zz":
                if cur:
                    subs.append((cur, True))
                cur = []
                x, y = start
                last_c = last_q = None
                continue
            continue
        if cmd is None:
            i += 1
            continue
        rel = cmd.islower()
        C = cmd.upper()
        need = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}.get(C, 2)
        vals = []
        while len(vals) < need and i < len(toks) and not re.fullmatch(r"[A-Za-z]", toks[i]):
            vals.append(float(toks[i]))
            i += 1
        if len(vals) < need:
            break
        if C == "M":
            nx, ny = vals
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            if cur:
                subs.append((cur, False))
            cur = [(x, y)]
            start = (x, y)
            cmd = "l" if rel else "L"
        elif C == "L":
            nx, ny = vals
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            cur.append((x, y))
        elif C == "H":
            nx = vals[0]
            x = x + nx if rel else nx
            cur.append((x, y))
        elif C == "V":
            ny = vals[0]
            y = y + ny if rel else ny
            cur.append((x, y))
        elif C == "C":
            p1 = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
            p2 = (x + vals[2], y + vals[3]) if rel else (vals[2], vals[3])
            p3 = (x + vals[4], y + vals[5]) if rel else (vals[4], vals[5])
            cur.extend(_flatten_cubic((x, y), p1, p2, p3))
            last_c = (p2, p3)
            x, y = p3
        elif C == "S":
            p2 = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
            p3 = (x + vals[2], y + vals[3]) if rel else (vals[2], vals[3])
            p1 = (x, y)
            if last_c:
                p1 = (2 * x - last_c[0][0], 2 * y - last_c[0][1])
            cur.extend(_flatten_cubic((x, y), p1, p2, p3))
            last_c = (p2, p3)
            x, y = p3
        elif C == "Q":
            p1 = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
            p2 = (x + vals[2], y + vals[3]) if rel else (vals[2], vals[3])
            cur.extend(_flatten_quad((x, y), p1, p2))
            last_q = p1
            x, y = p2
        elif C == "T":
            p2 = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
            p1 = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
            cur.extend(_flatten_quad((x, y), p1, p2))
            last_q = p1
            x, y = p2
        elif C == "A":
            # 圆弧：近似的折线（用终点直连，避免复杂实现）
            x2, y2 = vals[5], vals[6]
            nx, ny = (x + x2, y + y2) if rel else (x2, y2)
            cur.append((nx, ny))
            x, y = nx, ny
        if C not in ("C", "S"):
            last_c = None
        if C not in ("Q", "T"):
            last_q = None
    if cur:
        subs.append((cur, False))
    return subs


def _shape_polys(el):
    t = _tag(el)
    g = el.get
    try:
        if t == "rect":
            x, y = float(g("x") or 0), float(g("y") or 0)
            w, h = float(g("width") or 0), float(g("height") or 0)
            return [[(x, y), (x + w, y), (x + w, y + h), (x, y + h)]]
        if t in ("circle", "ellipse"):
            if t == "circle":
                cx, cy, rx = float(g("cx") or 0), float(g("cy") or 0), float(g("r") or 0)
                ry = rx
            else:
                cx, cy = float(g("cx") or 0), float(g("cy") or 0)
                rx, ry = float(g("rx") or 0), float(g("ry") or 0)
            n = max(16, min(96, int(max(rx, ry) * 2)))
            return [[(cx + rx * math.cos(2 * math.pi * i / n),
                      cy + ry * math.sin(2 * math.pi * i / n)) for i in range(n)]]
        if t in ("polygon", "polyline"):
            nums = [float(v) for v in _NUM.findall(g("points") or "")]
            pts = list(zip(nums[0::2], nums[1::2]))
            return [pts] if pts else []
        if t == "line":
            return [[(float(g("x1") or 0), float(g("y1") or 0)),
                     (float(g("x2") or 0), float(g("y2") or 0))]]
        if t == "path":
            return [pts for pts, _closed in _parse_path(g("d"))]
    except (TypeError, ValueError):
        return []
    return []


# ---- 内嵌 PNG（KittenPainter 的 <image> 常用） ----
def _png_decode(data):
    """只支持 8bit：灰度/灰度+alpha/RGB/RGBA/调色板。返回 (w, h, rgba bytes)。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    w = h = depth = ctype = 0
    idat = b""
    plte = None
    trns = None
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        dat = data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            w, h, depth, ctype = struct.unpack(">IIBB", dat[:10])
        elif typ == b"PLTE":
            plte = dat
        elif typ == b"tRNS":
            trns = dat
        elif typ == b"IDAT":
            idat += dat
        elif typ == b"IEND":
            break
    if depth != 8 or w <= 0 or h <= 0:
        return None
    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if not ch:
        return None
    raw = zlib.decompress(idat)
    stride = w * ch
    out = bytearray(w * h * 4)
    prev = bytearray(stride)
    for y in range(h):
        f = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if f == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i - ch]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                left = line[i - ch] if i >= ch else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                b = prev[i]
                c = prev[i - ch] if i >= ch else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        for x in range(w):
            j = (y * w + x) * 4
            if ctype == 3:
                idx = line[x] * 3
                if plte and idx + 2 < len(plte):
                    out[j] = plte[idx]
                    out[j + 1] = plte[idx + 1]
                    out[j + 2] = plte[idx + 2]
                    out[j + 3] = trns[x] if (trns and x < len(trns)) else 255
                else:
                    out[j + 3] = 0
            elif ctype == 6:
                out[j:j + 4] = line[x * 4:x * 4 + 4]
            elif ctype == 2:
                out[j] = line[x * 3]
                out[j + 1] = line[x * 3 + 1]
                out[j + 2] = line[x * 3 + 2]
                out[j + 3] = 255
            elif ctype == 4:
                out[j] = out[j + 1] = out[j + 2] = line[x * 2]
                out[j + 3] = line[x * 2 + 1]
            else:
                out[j] = out[j + 1] = out[j + 2] = line[x]
                out[j + 3] = 255
        prev = line
    return w, h, out


def _draw_image(canvas, img, m, sx, sy, sw, sh):
    if not img:
        return
    iw, ih, src = img
    # 目标 bbox（设备坐标）
    corners = [_m_apply(m, sx, sy), _m_apply(m, sx + sw, sy),
               _m_apply(m, sx, sy + sh), _m_apply(m, sx + sw, sy + sh)]
    xs = [p[0] for p in corners]
    ys = [p[1] for p in corners]
    x0 = max(0, int(math.floor(min(xs))))
    x1 = min(canvas.w - 1, int(math.ceil(max(xs))))
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(canvas.h - 1, int(math.ceil(max(ys))))
    if sw <= 0 or sh <= 0 or x1 < x0 or y1 < y0:
        return
    # 逆矩阵
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return
    ia, ib, ic, id_, ie, if_ = (d / det, -b / det, -c / det, a / det,
                                (c * f - d * e) / det, (b * e - a * f) / det)
    for py in range(y0, y1 + 1):
        for px in range(x0, x1 + 1):
            ux, uy = ia * (px + 0.5) + ic * (py + 0.5) + ie, ib * (px + 0.5) + id_ * (py + 0.5) + if_
            tx = (ux - sx) / sw * iw
            ty = (uy - sy) / sh * ih
            if tx < 0 or ty < 0 or tx >= iw or ty >= ih:
                continue
            x0i = min(iw - 1, int(tx)); y0i = min(ih - 1, int(ty))
            x1i = min(iw - 1, x0i + 1); y1i = min(ih - 1, y0i + 1)
            fx, fy = tx - x0i, ty - y0i
            def s(xx, yy):
                k = (yy * iw + xx) * 4
                return src[k], src[k + 1], src[k + 2], src[k + 3]
            r0, g0, b0, a0 = s(x0i, y0i); r1, g1, b1, a1 = s(x1i, y0i)
            r2, g2, b2, a2 = s(x0i, y1i); r3, g3, b3, a3 = s(x1i, y1i)
            def mix(v0, v1, v2, v3):
                return ((v0 * (1 - fx) + v1 * fx) * (1 - fy) + (v2 * (1 - fx) + v3 * fx) * fy)
            canvas.blend(px, py, mix(r0, r1, r2, r3) / 255.0, mix(g0, g1, g2, g3) / 255.0,
                         mix(b0, b1, b2, b3) / 255.0, mix(a0, a1, a2, a3) / 255.0)


# ---- 画布 ----
class _Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.buf = bytearray(w * h * 4)

    def blend(self, x, y, r, g, b, a):
        if a <= 0.0 or x < 0 or y < 0 or x >= self.w or y >= self.h:
            return
        i = (y * self.w + x) * 4
        buf = self.buf
        dr, dg, db, da = buf[i], buf[i + 1], buf[i + 2], buf[i + 3]
        na = a + da / 255.0 * (1.0 - a)
        if na <= 0.0:
            return
        buf[i] = int(round((r * a + dr / 255.0 * (da / 255.0) * (1.0 - a)) / na * 255))
        buf[i + 1] = int(round((g * a + dg / 255.0 * (da / 255.0) * (1.0 - a)) / na * 255))
        buf[i + 2] = int(round((b * a + db / 255.0 * (da / 255.0) * (1.0 - a)) / na * 255))
        buf[i + 3] = int(round(na * 255))


def _fill_polys(canvas, polys, color, m, rule="evenodd"):
    if not polys or color is None:
        return
    r, g, b, a0 = color
    dev = [[_m_apply(m, x, y) for (x, y) in poly] for poly in polys]
    ys = [p[1] for poly in dev for p in poly]
    if not ys:
        return
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(canvas.h - 1, int(math.ceil(max(ys))))
    for py in range(y0, y1 + 1):
        yc = py + 0.5
        xs = []
        for poly in dev:
            n = len(poly)
            for i in range(n):
                x1, y1_ = poly[i]
                x2, y2_ = poly[(i + 1) % n]
                if (y1_ <= yc < y2_) or (y2_ <= yc < y1_):
                    t = (yc - y1_) / (y2_ - y1_)
                    xs.append(x1 + t * (x2 - x1))
        if not xs:
            continue
        xs.sort()
        for k in range(0, len(xs) - 1, 2):
            xa, xb = xs[k], xs[k + 1]
            if xb <= 0 or xa >= canvas.w:
                continue
            x0 = max(0, int(math.floor(xa)))
            x1 = min(canvas.w - 1, int(math.ceil(xb)))
            for px in range(x0, x1 + 1):
                canvas.blend(px, py, r, g, b, a0)


def _stroke_polys(canvas, polys, color, m, width):
    if not polys or color is None or width <= 0:
        return
    r, g, b, a0 = color
    half = max(0.35, width * _m_scale(m) * 0.5)
    for poly in polys:
        dev = [_m_apply(m, x, y) for (x, y) in poly]
        if len(dev) < 2:
            continue
        for i in range(len(dev) - 1):
            (x1, y1), (x2, y2) = dev[i], dev[i + 1]
            bx0 = max(0, int(math.floor(min(x1, x2) - half - 1)))
            bx1 = min(canvas.w - 1, int(math.ceil(max(x1, x2) + half + 1)))
            by0 = max(0, int(math.floor(min(y1, y2) - half - 1)))
            by1 = min(canvas.h - 1, int(math.ceil(max(y1, y2) + half + 1)))
            dx, dy = x2 - x1, y2 - y1
            L2 = dx * dx + dy * dy
            for py in range(by0, by1 + 1):
                for px in range(bx0, bx1 + 1):
                    if L2 <= 1e-9:
                        t = 0.0
                    else:
                        t = max(0.0, min(1.0, ((px + 0.5 - x1) * dx + (py + 0.5 - y1) * dy) / L2))
                    qx, qy = x1 + t * dx, y1 + t * dy
                    d = math.hypot(px + 0.5 - qx, py + 0.5 - qy)
                    if d <= half:
                        canvas.blend(px, py, r, g, b, a0)


def _style_inherit(parent, el):
    st = dict(parent)

    def f(key):
        return el.get(key)

    def num(key):
        v = el.get(key)
        if v is None:
            return None
        m = _NUM.match(str(v).strip())
        return float(m.group(0)) if m else None

    fill = f("fill")
    if fill is not None:
        st["fill"] = _parse_color(fill)
    stroke = f("stroke")
    if stroke is not None:
        st["stroke"] = _parse_color(stroke)
    sw = num("stroke-width")
    if sw is not None:
        st["stroke-width"] = sw
    fo = num("fill-opacity")
    if fo is not None:
        st["fill-opacity"] = fo
    so = num("stroke-opacity")
    if so is not None:
        st["stroke-opacity"] = so
    op = num("opacity")
    if op is not None:
        st["opacity"] = st.get("opacity", 1.0) * op
    return st


def _walk(el, m, st, canvas, by_id):
    tag = _tag(el)
    if tag in ("defs", "title", "desc", "metadata", "style", "linearGradient", "radialGradient"):
        return
    st = _style_inherit(st, el)
    m = _m_mul(m, _parse_transform(el.get("transform")))
    if str(el.get("display") or "") == "none" or str(el.get("visibility") or "") == "hidden":
        return
    if tag == "use":
        href = (el.get("href") or el.get("{http://www.w3.org/1999/xlink}href")
                or el.get("xlink:href") or "")
        ref = by_id.get(href.lstrip("#"))
        if ref is not None:
            tx = float(el.get("x") or 0)
            ty = float(el.get("y") or 0)
            _walk(ref, _m_mul(m, (1, 0, 0, 1, tx, ty)), st, canvas, by_id)
        return
    if tag in ("svg", "g", "a"):
        for ch in list(el):
            _walk(ch, m, st, canvas, by_id)
        return
    if tag == "image":
        href = (el.get("href") or el.get("{http://www.w3.org/1999/xlink}href")
                or el.get("xlink:href") or "")
        img = None
        if href.startswith("data:"):
            _mime, raw = (None, None)
            try:
                from .asseturl import parse_data_uri
                _mime, raw = parse_data_uri(href)
            except Exception:
                raw = None
            if raw:
                img = _png_decode(raw)
        if img:
            ix = float(el.get("x") or 0); iy = float(el.get("y") or 0)
            iw2 = float(el.get("width") or img[0]); ih2 = float(el.get("height") or img[1])
            _draw_image(canvas, img, m, ix, iy, iw2, ih2)
        return
    if tag in ("rect", "circle", "ellipse", "line", "polygon", "polyline", "path"):
        polys = _shape_polys(el)
        if st.get("fill") is not None:
            col = list(st["fill"])
            col[3] *= st.get("fill-opacity", 1.0) * st.get("opacity", 1.0)
            _fill_polys(canvas, polys, tuple(col), m)
        if st.get("stroke") is not None:
            col = list(st["stroke"])
            col[3] *= st.get("stroke-opacity", 1.0) * st.get("opacity", 1.0)
            _stroke_polys(canvas, polys, tuple(col), m, st.get("stroke-width", 1.0))
    # text/image/其它：跳过


def _png_bytes(w, h, rgba):
    raw = b"".join(b"\x00" + bytes(rgba[y * w * 4:(y + 1) * w * 4]) for y in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def render_png(data):
    """SVG 字节 → (png_bytes, w, h)。"""
    size = svg_intrinsic(data)
    w, h = size if size else (64.0, 64.0)
    root = ET.fromstring(data)
    W, H = max(1, int(round(w * SS))), max(1, int(round(h * SS)))
    canvas = _Canvas(W, H)
    by_id = {}
    for el in root.iter():
        i = el.get("id")
        if i:
            by_id[i] = el
    # 用户坐标 → 超采样画布
    vb = root.get("viewBox")
    base = (float(W) / w, 0, 0, float(H) / h, 0, 0)
    if vb:
        parts = [float(v) for v in re.split(r"[\s,]+", vb.strip()) if v]
        if len(parts) == 4:
            vx, vy, vw, vh = parts
            sx = (w / vw) if vw else 1.0
            sy = (h / vh) if vh else 1.0
            base = (sx * SS, 0, 0, sy * SS, -vx * sx * SS, -vy * sy * SS)
    st = {"fill": (0.0, 0.0, 0.0, 1.0), "stroke": None, "stroke-width": 1.0,
          "fill-opacity": 1.0, "stroke-opacity": 1.0, "opacity": 1.0}
    for ch in list(root):
        _walk(ch, base, st, canvas, by_id)
    # 降采样
    ow, oh = int(round(w)), int(round(h))
    out = bytearray(ow * oh * 4)
    for oy in range(oh):
        for ox in range(ow):
            r = g = b = a = 0.0
            n = 0
            for sy in range(SS):
                for sx in range(SS):
                    px = min(W - 1, ox * SS + sx)
                    py = min(H - 1, oy * SS + sy)
                    i = (py * W + px) * 4
                    aa = canvas.buf[i + 3] / 255.0
                    r += canvas.buf[i] * aa
                    g += canvas.buf[i + 1] * aa
                    b += canvas.buf[i + 2] * aa
                    a += aa
                    n += 1
            if a <= 0.0:
                continue
            j = (oy * ow + ox) * 4
            out[j] = int(round(r / a))
            out[j + 1] = int(round(g / a))
            out[j + 2] = int(round(b / a))
            out[j + 3] = int(round(a / n * 255))
    return _png_bytes(ow, oh, out), w, h
