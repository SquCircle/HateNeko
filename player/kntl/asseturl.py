"""资源 URL / data URI 的公共小工具（编译期与 emit 共用）。

- data URI（base64 / 百分号编码）解码
- 按 MIME 决定落盘扩展名（emit 与下载共用同一套规则，避免文件名不一致）
- SVG 内在尺寸：用 xml.etree.ElementTree 解析（不再用正则，兼容单双引号/单位/viewBox）
"""
import base64
import re
import urllib.parse
import xml.etree.ElementTree as ET

MIME_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/svg+xml": "svg",   # 由调用方栅格化成 png
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
}


def is_data_uri(url):
    return str(url or "").startswith("data:")


def parse_data_uri(url):
    """返回 (mime, bytes) 或 (None, None)。支持 ;base64 与百分号编码。"""
    s = str(url or "")
    if not s.startswith("data:"):
        return None, None
    head, sep, payload = s[5:].partition(",")
    if not sep:
        return None, None
    parts = head.split(";")
    mime = (parts[0] or "").strip().lower() or "application/octet-stream"
    is_b64 = any(p.strip().lower() == "base64" for p in parts[1:])
    try:
        if is_b64:
            data = base64.b64decode(urllib.parse.unquote_to_bytes(payload), validate=False)
        else:
            data = urllib.parse.unquote_to_bytes(payload)
    except Exception:
        return None, None
    return mime, data


def url_ext(url, default="png"):
    """URL / data URI 对应文件的扩展名（不查询网络）。SVG 统一落成 png（运行期用 png）。"""
    s = str(url or "")
    if is_data_uri(s):
        mime, _ = parse_data_uri(s)
        ext = MIME_EXT.get(mime or "", default)
        return "png" if ext == "svg" else ext
    base = s.split("?")[0].split("#")[0]
    m = re.search(r"\.(\w+)$", base)
    ext = (m.group(1) if m else default).lower()
    if ext == "svg":
        return "png"
    return ext


def _svg_root(data):
    """解析 SVG 根元素。测试/历史数据里常有「只有 <svg ...> 开标签」的片段，
    这里用 XML 解析；不完整时截取开标签补齐 </svg>（仍然是 ET 解析属性，不用正则拆属性）。"""
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        pass
    s = data.decode("utf-8", "ignore") if isinstance(data, (bytes, bytearray)) else str(data)
    i = s.find("<svg")
    if i < 0:
        raise ValueError("no <svg>")
    j, quote = i, None
    while j < len(s):
        ch = s[j]
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == ">":
            break
        j += 1
    if j >= len(s):
        raise ValueError("unterminated svg tag")
    return ET.fromstring(s[i:j + 1] + "</svg>")


def svg_intrinsic(data):
    """用 ElementTree 解析 SVG 的显示尺寸：width/height（含单位）/ viewBox。
    无任何尺寸信息 → None（由调用方决定兜底）。"""
    root = _svg_root(data)
    if root.tag.split("}")[-1].lower() != "svg":
        raise ValueError("not an svg")

    def num(v):
        if v is None:
            return None
        m = re.match(r"^\s*([-+0-9.eE]+)\s*(px|pt|mm|cm|in|%)?\s*$", str(v))
        if not m:
            return None
        x = float(m.group(1))
        unit = (m.group(2) or "px").lower()
        scale = {"px": 1.0, "pt": 96.0 / 72.0, "mm": 96.0 / 25.4,
                 "cm": 96.0 / 2.54, "in": 96.0}.get(unit)
        if unit == "%":
            return ("pct", x)
        return x * (scale or 1.0)

    w = num(root.get("width"))
    h = num(root.get("height"))
    vb = root.get("viewBox")
    vw = vh = None
    if vb:
        parts = re.split(r"[\s,]+", vb.strip())
        if len(parts) == 4:
            try:
                vw, vh = float(parts[2]), float(parts[3])
            except ValueError:
                vw = vh = None
    if isinstance(w, tuple):
        w = (vw or 64) * w[1] / 100.0
    if isinstance(h, tuple):
        h = (vh or 64) * h[1] / 100.0
    if not w and vw:
        w = vw
    if not h and vh:
        h = vh
    if not w and not h:
        return None
    elif not w:
        w = h * (vw / vh) if (vw and vh) else h
    elif not h:
        h = w * (vh / vw) if (vw and vh) else w
    return max(1.0, float(w)), max(1.0, float(h))
