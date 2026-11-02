"""Mechanical SVG repairs for the ppt-master Quick checker.

These never decide layout. They fix bookkeeping the checker requires and models often get wrong:

- every visible root <g> needs data-pptx-bounds="x y w h" (computed here from its content);
- the root needs data-pptx-page-role;
- filter only on a shape, never on <g>/<polygon> (moved to the group's first rect/circle/path);
- a marker's fill must equal the stroke of the line using it (a recoloured copy per stroke);
- a gradient stroke on a horizontal/vertical <line> does not render (its first stop colour instead).
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from typing import Iterable

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

Matrix = tuple[float, float, float, float, float, float]
IDENT: Matrix = (1, 0, 0, 1, 0, 0)
NON_VISUAL = {"defs", "title", "desc", "metadata", "style", "filter", "marker", "linearGradient",
              "radialGradient", "clipPath", "mask", "pattern", "symbol"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _num(v: str | None, default: float = 0.0) -> float:
    if v is None:
        return default
    m = re.match(r"\s*(-?[\d.]+(?:e-?\d+)?)", str(v))
    return float(m.group(1)) if m else default


def _mul(a: Matrix, b: Matrix) -> Matrix:
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def parse_transform(text: str | None) -> Matrix:
    m = IDENT
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        v = [float(x) for x in re.findall(r"-?[\d.]+(?:e-?\d+)?", args)]
        if name == "translate":
            t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
        elif name == "scale":
            t = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate":
            a = math.radians(v[0])
            c, s = math.cos(a), math.sin(a)
            t = (c, s, -s, c, 0, 0)
            if len(v) == 3:
                t = _mul(_mul((1, 0, 0, 1, v[1], v[2]), t), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "matrix" and len(v) == 6:
            t = tuple(v)  # type: ignore[assignment]
        elif name == "skewX":
            t = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == "skewY":
            t = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        else:
            continue
        m = _mul(m, t)  # type: ignore[arg-type]
    return m


def _apply(m: Matrix, pts: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    return [(m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]) for x, y in pts]


def _path_points(d: str) -> list[tuple[float, float]]:
    """End and control points of a path (enough for a bounding box)."""
    toks = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|-?(?:\d+\.?\d*|\.\d+)(?:e-?\d+)?", d or "")
    pts: list[tuple[float, float]] = []
    x = y = sx = sy = 0.0
    cmd = ""
    i = 0
    sizes = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}
    while i < len(toks):
        t = toks[i]
        if re.match(r"[A-Za-z]", t):
            cmd = t
            i += 1
            if cmd in "Zz":
                x, y = sx, sy
                continue
        n = sizes.get(cmd.upper(), 0)
        if n == 0 or i + n > len(toks):
            break
        v = [float(a) for a in toks[i:i + n]]
        i += n
        rel = cmd.islower()
        u = cmd.upper()
        if u == "H":
            x = x + v[0] if rel else v[0]
        elif u == "V":
            y = y + v[0] if rel else v[0]
        elif u == "A":
            nx, ny = (x + v[5], y + v[6]) if rel else (v[5], v[6])
            r = max(abs(v[0]), abs(v[1]))
            cx, cy = (x + nx) / 2, (y + ny) / 2
            pts += [(cx - r, cy - r), (cx + r, cy + r)] if r < 4 * math.dist((x, y), (nx, ny)) + 1 else []
            x, y = nx, ny
        else:
            for k in range(0, n, 2):
                px, py = (x + v[k], y + v[k + 1]) if rel else (v[k], v[k + 1])
                pts.append((px, py))
            x, y = pts[-1]
        pts.append((x, y))
        if u == "M":
            sx, sy = x, y
            cmd = "l" if rel else "L"
    return pts


def _text_width(text: str, size: float, bold: bool, spacing: float) -> float:
    w = 0.0
    for ch in text:
        if ord(ch) > 0x2E80:
            w += size
        elif ch in "il.,:;'|!":
            w += size * 0.3
        elif ch.isupper() or ch in "mwMW@%":
            w += size * (0.72 if bold else 0.68)
        elif ch == " ":
            w += size * 0.28
        else:
            w += size * (0.58 if bold else 0.55)
        w += spacing
    return w


def _inherit(el: ET.Element, attr: str, parents: dict[ET.Element, ET.Element], default: str = "") -> str:
    cur: ET.Element | None = el
    while cur is not None:
        v = cur.get(attr)
        if v is not None:
            return v
        cur = parents.get(cur)
    return default


def _text_boxes(el: ET.Element, parents: dict[ET.Element, ET.Element]) -> list[tuple[float, float, float, float]]:
    boxes = []
    lines: list[tuple[float, float, str, ET.Element]] = []
    x0, y0 = _num(el.get("x")), _num(el.get("y"))
    direct = (el.text or "").strip()
    spans = [c for c in el if _local(c.tag) == "tspan"]
    inline = direct + "".join((c.text or "") + (c.tail or "") for c in spans
                              if c.get("x") is None and c.get("dy") is None and c.get("y") is None)
    if inline.strip():
        size_src = next((c for c in spans if c.get("font-size")), el) if not direct else el
        lines.append((x0, y0, inline, size_src))
    cx, cy = x0, y0
    for c in spans:
        if c.get("x") is None and c.get("y") is None and c.get("dy") is None:
            continue
        cx = _num(c.get("x"), cx) if c.get("x") is not None else cx
        cy = _num(c.get("y"), cy) if c.get("y") is not None else cy + _num(c.get("dy"))
        lines.append((cx, cy, (c.text or "") + (c.tail or ""), c))
    for x, y, txt, src in lines:
        if not txt.strip():
            continue
        size = _num(_inherit(src, "font-size", parents, "16"), 16)
        bold = _inherit(src, "font-weight", parents, "normal") in ("bold", "600", "700", "800", "900")
        spacing = _num(_inherit(src, "letter-spacing", parents, "0"))
        w = _text_width(txt.strip(), size, bold, spacing) * 1.06
        anchor = _inherit(src, "text-anchor", parents, "start")
        left = x - w / 2 if anchor == "middle" else x - w if anchor == "end" else x
        boxes.append((left, y - size * 0.9, left + w, y + size * 0.38))
    return boxes


def element_points(el: ET.Element, parents: dict[ET.Element, ET.Element]) -> list[tuple[float, float]]:
    tag = _local(el.tag)
    if tag == "rect" or tag == "image" or tag == "use":
        x, y = _num(el.get("x")), _num(el.get("y"))
        w, h = _num(el.get("width")), _num(el.get("height"))
        return [(x, y), (x + w, y + h)] if w > 0 and h > 0 else []
    if tag == "circle":
        cx, cy, r = _num(el.get("cx")), _num(el.get("cy")), _num(el.get("r"))
        return [(cx - r, cy - r), (cx + r, cy + r)]
    if tag == "ellipse":
        cx, cy, rx, ry = (_num(el.get(k)) for k in ("cx", "cy", "rx", "ry"))
        return [(cx - rx, cy - ry), (cx + rx, cy + ry)]
    if tag == "line":
        sw = _num(_inherit(el, "stroke-width", parents, "1"), 1) / 2
        x1, y1, x2, y2 = (_num(el.get(k)) for k in ("x1", "y1", "x2", "y2"))
        return [(min(x1, x2) - sw, min(y1, y2) - sw), (max(x1, x2) + sw, max(y1, y2) + sw)]
    if tag in ("polygon", "polyline"):
        v = [float(a) for a in re.findall(r"-?[\d.]+(?:e-?\d+)?", el.get("points") or "")]
        return list(zip(v[0::2], v[1::2]))
    if tag == "path":
        return _path_points(el.get("d") or "")
    if tag == "text":
        out = []
        for a, b, c, d in _text_boxes(el, parents):
            out += [(a, b), (c, d)]
        return out
    return []


def bbox(group: ET.Element, parents: dict[ET.Element, ET.Element]) -> tuple[float, float, float, float] | None:
    pts: list[tuple[float, float]] = []

    def walk(el: ET.Element, m: Matrix) -> None:
        tag = _local(el.tag)
        if tag in NON_VISUAL or el.get("display") == "none" or el.get("visibility") == "hidden":
            return
        m = _mul(m, parse_transform(el.get("transform")))
        if tag == "text":
            local = element_points(el, parents)
            if local:
                xs, ys = [p[0] for p in local], [p[1] for p in local]
                corners = [(min(xs), min(ys)), (max(xs), min(ys)), (min(xs), max(ys)), (max(xs), max(ys))]
                pts.extend(_apply(m, corners))
            return
        local = element_points(el, parents)
        if local:
            xs, ys = [p[0] for p in local], [p[1] for p in local]
            pts.extend(_apply(m, [(min(xs), min(ys)), (max(xs), min(ys)), (min(xs), max(ys)), (max(xs), max(ys))]))
        for c in el:
            walk(c, m)

    walk(group, IDENT)
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _canvas(root: ET.Element) -> tuple[float, float]:
    v = [float(a) for a in re.findall(r"-?[\d.]+", root.get("viewBox") or "0 0 1280 720")]
    return (v[2], v[3]) if len(v) == 4 else (1280.0, 720.0)


def add_bounds(svg: str, role: str | None = None, pad: float = 2.0) -> str:
    """Adds data-pptx-bounds to visible root groups that lack it (and the page role)."""
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return svg
    parents = {c: p for p in root.iter() for c in p}
    W, H = _canvas(root)
    edits: list[tuple[int, str]] = []
    k = 0
    for child in list(root):
        if _local(child.tag) != "g":
            continue
        k += 1
        if child.get("data-pptx-bounds") is not None:
            continue
        b = bbox(child, parents)
        if b is None:
            b = (0, 0, W, H)
        x0, y0 = max(0.0, math.floor(b[0] - pad)), max(0.0, math.floor(b[1] - pad))
        x1, y1 = min(W, math.ceil(b[2] + pad)), min(H, math.ceil(b[3] + pad))
        if x1 - x0 < 1:
            x0, x1 = max(0.0, x0 - 1), min(W, x0 + 1)
        if y1 - y0 < 1:
            y0, y1 = max(0.0, y0 - 1), min(H, y0 + 1)
        edits.append((k, f"{x0:g} {y0:g} {x1 - x0:g} {y1 - y0:g}"))
    # text edit, so the author's formatting and attribute order stay as written
    out = svg
    if edits:
        wanted = dict(edits)
        depth = 0
        n = 0
        pieces = []
        pos = 0
        body = out.find(">", out.find("<svg")) + 1
        for m in re.finditer(r"<(/?)([A-Za-z][\w:.-]*)([^>]*?)(/?)>|<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>",
                             out[body:]):
            if m.group(0).startswith("<!"):
                continue
            closing, name, _attrs, selfclose = m.group(1), m.group(2), m.group(3), m.group(4)
            if closing:
                depth -= 1
                continue
            if depth == 0 and name.split(":")[-1] == "g":
                n += 1
                if n in wanted:
                    a = body + m.start() + 2
                    pieces.append(out[pos:a])
                    pieces.append(f' data-pptx-bounds="{wanted[n]}"')
                    pos = a
            if not selfclose:
                depth += 1
        pieces.append(out[pos:])
        out = "".join(pieces)
    if "data-pptx-page-role" not in out[:out.find(">", out.find("<svg")) + 1]:
        out = re.sub(r"<svg\b", f'<svg data-pptx-page-role="{role or "content"}"', out, count=1)
    return out


def lift_filters(svg: str) -> str:
    """<g filter=X> ... -> the filter on the group's first rect/circle/path/ellipse."""
    out = []
    pos = 0
    for m in re.finditer(r'<(g|polygon|polyline|line)\b([^>]*?)\sfilter="(url\(#[^)]+\))"([^>]*)>', svg):
        if m.start() < pos:
            continue
        tag = m.group(1)
        out.append(svg[pos:m.start()])
        if tag != "g":  # non-native shape: drop the shadow
            out.append(f"<{tag}{m.group(2)}{m.group(4)}>")
            pos = m.end()
            continue
        out.append(f"<g{m.group(2)}{m.group(4)}>")
        pos = m.end()
        sub = re.search(r"<(rect|circle|path|ellipse)\b(?![^>]*\sfilter=)", svg[pos:])
        close = svg.find("</g>", pos)
        if sub and (close < 0 or pos + sub.start() < close):
            a = pos + sub.start()
            name = sub.group(1)
            out.append(svg[pos:a])
            out.append(f'<{name} filter="{m.group(3)}"')
            pos = a + len(name) + 1
    out.append(svg[pos:])
    return "".join(out)


def match_markers(svg: str) -> str:
    markers = {m.group(1): m.group(0) for m in re.finditer(r'<marker\b[^>]*\bid="([^"]+)"[\s\S]*?</marker>', svg)}
    if not markers:
        return svg
    made: dict[tuple[str, str], str] = {}

    def fix(m: re.Match) -> str:
        tag = m.group(0)
        stroke = re.search(r'\sstroke="(#[0-9A-Fa-f]{6})"', tag)
        if not stroke:
            return tag
        col = stroke.group(1).upper()
        for ref in re.findall(r'marker-(?:end|start|mid)="url\(#([^)]+)\)"', tag):
            if ref not in markers:
                continue
            fills = {f.upper() for f in re.findall(r'(?:fill|stroke)="(#[0-9A-Fa-f]{6})"', markers[ref])}
            if fills <= {col}:
                continue
            new_id = made.setdefault((ref, col), f"{ref}_{col[1:]}")
            tag = tag.replace(f"url(#{ref})", f"url(#{new_id})")
        return tag

    svg = re.sub(r'<(?:line|path|polyline)\b[^>]*marker-(?:end|start|mid)="[^"]*"[^>]*>', fix, svg)
    extra = []
    for (mid, col), new_id in made.items():
        body = markers[mid].replace(f'id="{mid}"', f'id="{new_id}"', 1)
        body = re.sub(r'fill="#[0-9A-Fa-f]{6}"', f'fill="{col}"', body)
        body = re.sub(r'stroke="#[0-9A-Fa-f]{6}"', f'stroke="{col}"', body)
        extra.append(body)
    if extra and "</defs>" in svg:
        svg = svg.replace("</defs>", "\n".join(extra) + "\n</defs>", 1)
    return svg


def line_gradients(svg: str) -> str:
    stops = {}
    for g in re.finditer(r'<linearGradient\b[^>]*\bid="([^"]+)"[\s\S]*?</linearGradient>', svg):
        c = re.search(r'stop-color="(#[0-9A-Fa-f]{6})"', g.group(0))
        if c:
            stops[g.group(1)] = c.group(1)

    def fix(m: re.Match) -> str:
        tag = m.group(0)
        g = re.search(r'stroke="url\(#([^)]+)\)"', tag)
        if g and g.group(1) in stops:
            return tag.replace(g.group(0), f'stroke="{stops[g.group(1)]}"')
        return tag

    return re.sub(r"<line\b[^>]*>", fix, svg)


def html_entities(svg: str) -> str:
    """HTML named entities are not XML: the checker rejects &nbsp; &mdash; ..."""
    table = {"nbsp": "\u00a0", "mdash": "\u2014", "ndash": "\u2013", "hellip": "\u2026", "copy": "\u00a9",
             "reg": "\u00ae", "trade": "\u2122", "middot": "\u00b7", "times": "\u00d7", "rarr": "\u2192",
             "larr": "\u2190", "ldquo": "\u201c", "rdquo": "\u201d", "lsquo": "\u2018", "rsquo": "\u2019",
             "bull": "\u2022", "deg": "\u00b0", "plusmn": "\u00b1", "le": "\u2264", "ge": "\u2265"}
    return re.sub(r"&([a-zA-Z]+);", lambda m: table.get(m.group(1), m.group(0))
                  if m.group(1) not in ("amp", "lt", "gt", "quot", "apos") else m.group(0), svg)


def repair(svg: str, role: str | None = None) -> str:
    svg = html_entities(svg)
    svg = lift_filters(svg)
    svg = match_markers(svg)
    svg = line_gradients(svg)
    return add_bounds(svg, role)


LOGO_BOX = (1100.0, 0.0, 1280.0, 64.0)


def logo_zone_hits(svg: str) -> list[str]:
    """Filled shapes / text inside the top-right logo area (ibm-ppt-style-skill section 9)."""
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return []
    parents = {c: p for p in root.iter() for c in p}
    hits: list[str] = []

    def walk(el: ET.Element, m: Matrix) -> None:
        tag = _local(el.tag)
        if tag in NON_VISUAL or el.get("display") == "none":
            return
        m = _mul(m, parse_transform(el.get("transform")))
        if tag == "rect" and el.get("data-pptx-role") == "background":
            fill = (el.get("fill") or "").strip()
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", fill):
                r, g, b = (int(fill[i:i + 2], 16) for i in (1, 3, 5))
                if 0.2126 * r + 0.7152 * g + 0.0722 * b < 150:
                    hits.append(f"整页背景 {fill} 太深，蓝色 logo 看不见（右上角要是浅色）")
        if tag != "g" and el.get("data-pptx-role") != "background":
            fill = _inherit(el, "fill", parents, "#000000").strip().lower()
            filled = tag in ("text", "use", "image") or (fill not in ("none", "transparent") and
                                                        _num(_inherit(el, "fill-opacity", parents, "1"), 1) > 0.02)
            pts = element_points(el, parents)
            if filled and pts:
                xs, ys = zip(*_apply(m, pts))
                if min(xs) < LOGO_BOX[2] and max(xs) > LOGO_BOX[0] and min(ys) < LOGO_BOX[3] and max(ys) > LOGO_BOX[1]:
                    if not (min(xs) <= 1 and max(xs) >= 1279 and min(ys) <= 1 and max(ys) >= 719):  # full-page layer
                        label = (el.text or "").strip()[:20] if tag == "text" else el.get("id") or ""
                        hits.append(f"<{tag}{' ' + label if label else ''}> 在 ({min(xs):.0f},{min(ys):.0f})-({max(xs):.0f},{max(ys):.0f})")
            if tag == "text":
                return
        for c in el:
            walk(c, m)

    walk(root, IDENT)
    return hits[:8]


def visible_texts(svg: str) -> list[str]:
    """Every visible text line, in document order."""
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return []
    out = []
    for el in root.iter():
        if _local(el.tag) in ("text", "tspan"):
            for t in (el.text, el.tail if _local(el.tag) == "tspan" else None):
                if t and t.strip():
                    out.append(t.strip())
    return out


def replace_text(svg: str, old: str, new: str) -> tuple[str, int]:
    """Replaces one visible text run (as returned by visible_texts) everywhere it appears as element text."""
    from xml.sax.saxutils import escape

    old_e, new_e = escape(old), escape(new)
    pat = re.compile(r">(\s*)" + re.escape(old_e) + r"(\s*)<")
    out, n = pat.subn(lambda m: ">" + m.group(1) + new_e + m.group(2) + "<", svg)
    if n == 0 and old_e in svg:
        out, n = svg.replace(old_e, new_e), svg.count(old_e)
    return out, n


def small_text(svg: str, min_size: float = 12) -> list[str]:
    """Text runs set below min_size (page footer and faint watermarks excepted): unreadable when projected."""
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return []
    parents = {c: p for p in root.iter() for c in p}
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("text", "tspan") or not (el.text or "").strip():
            continue
        size = _num(_inherit(el, "font-size", parents, "16"), 16)
        y = _num(_inherit(el, "y", parents, "0"))
        faint = _num(_inherit(el, "fill-opacity", parents, "1"), 1) < 0.3
        if size < min_size and y < 680 and not faint:
            out.append(f"{el.text.strip()[:16]}（{size:g}px）")
    return out


# ---------------------------------------------------------------- text that runs out of its card

def _abs_rect(el: ET.Element, m: Matrix) -> tuple[float, float, float, float] | None:
    x, y = _num(el.get("x")), _num(el.get("y"))
    w, h = _num(el.get("width")), _num(el.get("height"))
    if w <= 0 or h <= 0:
        return None
    pts = _apply(m, [(x, y), (x + w, y + h)])
    (x0, y0), (x1, y1) = pts
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def text_overflows(svg: str, pad: float = 6.0, limit: int = 8) -> list[str]:
    """Lines of text that run past the card (rect) they sit in, or off the page.

    The container of a text line is the smallest visible rect that contains the point where the line
    starts (its centre for centred text). Widths are estimated a little wide (CJK = 1 em), so a hit means the
    line will touch or cross the edge in PowerPoint too. The ppt-master checker cannot see this: the root
    group's bounds are computed from the content itself."""
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return []
    parents = {c: p for p in root.iter() for c in p}
    W, H = _canvas(root)
    rects: list[tuple[float, float, float, float]] = []
    lines: list[tuple[tuple[float, float, float, float], float, float, str]] = []  # box, anchor x, anchor y, text

    def walk(el: ET.Element, m: Matrix) -> None:
        tag = _local(el.tag)
        if tag in NON_VISUAL or el.get("display") == "none":
            return
        m = _mul(m, parse_transform(el.get("transform")))
        if abs(m[1]) > 1e-3 or abs(m[2]) > 1e-3:  # rotated / skewed: not checked
            return
        if tag == "rect" and el.get("data-pptx-role") != "background":
            fill = (el.get("fill") or "").strip().lower()
            stroke = (el.get("stroke") or "").strip().lower()
            faint = _num(el.get("fill-opacity"), 1) < 0.12 and stroke in ("", "none")
            if (fill not in ("", "none", "transparent") or stroke not in ("", "none")) and not faint:
                r = _abs_rect(el, m)
                if r and r[2] - r[0] >= 50 and r[3] - r[1] >= 24 and (r[2] - r[0]) * (r[3] - r[1]) < 0.85 * W * H:
                    rects.append(r)
        elif tag == "text":
            anchor = _inherit(el, "text-anchor", parents, "start")
            for l, t, r_, b in _text_boxes(el, parents):
                (x0, y0), (x1, y1) = _apply(m, [(l, t), (r_, b)])
                x0, x1 = min(x0, x1), max(x0, x1)
                y0, y1 = min(y0, y1), max(y0, y1)
                ax = (x0 + x1) / 2 if anchor == "middle" else x1 - 2 if anchor == "end" else x0 + 2
                txt = "".join(el.itertext()).strip()
                lines.append(((x0, y0, x1, y1), ax, (y0 + y1) / 2, txt))
            return
        for c in el:
            walk(c, m)

    walk(root, IDENT)
    out: list[str] = []
    for (x0, y0, x1, y1), ax, ay, txt in lines:
        if not txt:
            continue
        size = y1 - y0
        if x1 > W - 20 or x0 < 20 - 0.5 * size and x0 < 0:
            out.append(f"「{txt[:16]}」超出页面（右端 x≈{x1:.0f}，页面宽 {W:.0f}）")
            continue
        box = None
        for r in rects:
            if r[0] <= ax <= r[2] and r[1] <= ay <= r[3] and (r[2] - r[0]) < W * 0.99:
                if box is None or (r[2] - r[0]) * (r[3] - r[1]) < (box[2] - box[0]) * (box[3] - box[1]):
                    box = r
        if box is None:
            continue
        if x1 > box[2] - pad:
            out.append(f"「{txt[:16]}」右端 x≈{x1:.0f} 超出所在卡片（卡片右边 x={box[2]:.0f}，要留 {pad:.0f}px 内边距），"
                       f"这一行要缩短或换行")
        elif x0 < box[0] + pad - 4:
            out.append(f"「{txt[:16]}」左端 x≈{x0:.0f} 超出所在卡片（卡片左边 x={box[0]:.0f}）")
    return list(dict.fromkeys(out))[:limit]
