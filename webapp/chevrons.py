"""Pixel chevrons along the air's way through the home: the window card's small drawing (today) and the
room-by-room airflow view (the run page, /runs/{id}/airflow).

A way is made of horizontal and vertical legs, and every right-angle turn is cut by a short 45° leg so the chevrons turn in two steps instead of snapping. Each
chevron is a pixel sprite in one of the eight directions (a straight one turned in quarter turns, or a
corner one for the diagonals), so its cells stay square. They sit close together and light up one after
another in the direction the air goes (components.css `.plan__chev`)."""

from __future__ import annotations

import math

CELL = 0.75  # drawing units per pixel cell
GAP = 4.2  # between chevrons along the way
CUT = 4.0  # how much of a right-angle turn a 45° leg cuts off
STRAIGHT = (  # pointing right (+x)
    "##...",
    ".##..",
    "..##.",
    "...##",
    "..##.",
    ".##..",
    "##...",
)
CORNER = (  # pointing down-right: the straight one turned 45°, about as heavy
    "....#",
    "....#",
    "....#",
    "...##",
    "#####",
)


def _sprite(rows: tuple[str, ...]) -> str:
    h, w = len(rows), len(rows[0])
    out = ""
    for y, row in enumerate(rows):
        for x, c in enumerate(row):
            if c == "#":
                out += f"M{(x - w / 2) * CELL:.3f} {(y - h / 2) * CELL:.3f}h{CELL}v{CELL}h-{CELL}z"
    return out


SPRITES = {"straight": _sprite(STRAIGHT), "corner": _sprite(CORNER)}


def _dir(p, q) -> int:
    """Direction of p→q in eighths of a turn, 0 = right, 2 = down (screen y grows down)."""
    return round(math.atan2(q[1] - p[1], q[0] - p[0]) / (math.pi / 4)) % 8


def connect(p, q) -> list[tuple[float, float]]:
    """p→q in straight legs: along the longer axis first, then the shorter (a tiny jog is dropped)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    if min(abs(dx), abs(dy)) < 0.3:
        return [p, (q[0], p[1]) if abs(dx) > abs(dy) else (p[0], q[1])]
    corner = (q[0], p[1]) if abs(dx) > abs(dy) else (p[0], q[1])
    return [p, corner, q]


def _clean(pts):
    out = [pts[0]]
    for p in pts[1:]:
        if math.dist(p, out[-1]) > 0.05:
            out.append(p)
    # merge legs going the same way
    merged = [out[0]]
    for i in range(1, len(out) - 1):
        if _dir(merged[-1], out[i]) != _dir(out[i], out[i + 1]):
            merged.append(out[i])
    merged.append(out[-1])
    return merged


def octilinear(points) -> list[tuple[float, float]]:
    """Through the given points with eight-direction legs; right-angle turns cut by a 45° leg."""
    pts = [tuple(points[0])]
    for p, q in zip(points, points[1:]):
        pts += connect(tuple(p), tuple(q))[1:]
    pts = _clean(pts)
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        a, b, c = pts[i - 1], pts[i], pts[i + 1]
        turn = (_dir(b, c) - _dir(a, b)) % 8
        if turn in (2, 6):  # a right angle: cut it
            k = min(CUT, math.dist(a, b) / 2, math.dist(b, c) / 2)
            u = ((b[0] - a[0]) / math.dist(a, b), (b[1] - a[1]) / math.dist(a, b))
            v = ((c[0] - b[0]) / math.dist(b, c), (c[1] - b[1]) / math.dist(b, c))
            out += [(b[0] - u[0] * k, b[1] - u[1] * k), (b[0] + v[0] * k, b[1] + v[1] * k)]
        else:
            out.append(b)
    out.append(pts[-1])
    return _clean(out)


def place(pts, *, start: float = GAP * 0.6, end: float = GAP * 0.4) -> list[dict]:
    """Chevrons every GAP along the way; each takes its leg's direction."""
    legs = [(p, q, math.dist(p, q)) for p, q in zip(pts, pts[1:]) if math.dist(p, q) > 1e-9]
    total = sum(n for *_, n in legs)
    marks, s, k = [], start, 0
    while s <= total - end:
        walked = 0.0
        for p, q, n in legs:
            if walked + n >= s:
                f = (s - walked) / n
                d = _dir(p, q)
                diag = d % 2 == 1
                marks.append(dict(x=round(p[0] + (q[0] - p[0]) * f, 2), y=round(p[1] + (q[1] - p[1]) * f, 2),
                                  sprite="corner" if diag else "straight",
                                  rot=((d - 1) // 2 * 90) % 360 if diag else (d // 2 * 90) % 360, i=k))
                break
            walked += n
        s += GAP
        k += 1
    return marks


def between(p, p_flat: bool, q, q_flat: bool) -> list[tuple[float, float]]:
    """From one wall crossing to the next (a window or a door; `flat` = on a horizontal wall), leaving and
    entering square to the wall: straight, one turn, or a jog halfway."""
    (px, py), (qx, qy) = p, q
    if p_flat and q_flat:
        if abs(px - qx) < 1:
            return [p, (px, qy)]
        m = (py + qy) / 2
        return [p, (px, m), (qx, m), q]
    if not p_flat and not q_flat:
        if abs(py - qy) < 1:
            return [p, (qx, py)]
        m = (px + qx) / 2
        return [p, (m, py), (m, qy), q]
    return [p, (px, qy), q] if p_flat else [p, (qx, py), q]


def _mid(w: dict) -> tuple[float, float, bool]:
    return (w["x1"] + w["x2"]) / 2, (w["y1"] + w["y2"]) / 2, abs(w["y1"] - w["y2"]) < 1e-6


def view(drawing: dict, pick) -> list[dict]:
    """Chevrons on the window card's drawing, in by the windward window and out by the other; none when the
    wind direction is unknown."""
    picked = [w for w in drawing["windows"] if w["id"] in pick and w.get("arrow")]
    ins = [w for w in picked if w["arrow"]["dir"] == "in"]
    outs = [w for w in picked if w["arrow"]["dir"] == "out"]
    if not ins or not outs:
        return []
    a, z = ins[0], outs[0]
    ax, ay, af = _mid(a)
    zx, zy, zf = _mid(z)
    if af == zf:  # facing walls: run straight where the two windows overlap
        span = (lambda w: sorted((w["x1"], w["x2"]))) if af else (lambda w: sorted((w["y1"], w["y2"])))
        lo, hi = max(span(a)[0], span(z)[0]), min(span(a)[1], span(z)[1])
        if hi - lo > 2:
            m = (lo + hi) / 2
            ax, zx = (m, m) if af else (ax, zx)
            ay, zy = (ay, zy) if af else (m, m)
    return place(octilinear(between((ax, ay), af, (zx, zy), zf)))


def chains(crossings: list[dict]) -> list[dict]:
    """Chevrons for the airflow view. `crossings` are the flows through walls: dict(a, b, x, y, flat, q, out)
    from node a to node b ("out" = outside, else a room id), crossing at (x, y); a window flow also has `out`,
    a point just outside it. Each way starts at a window letting air in and follows the strongest flow out
    of every room it reaches, so it runs window → doors → window without passing through the rooms' middles
    (where their names are). Stronger flows cycle faster."""
    used: set[int] = set()
    out = []
    starts = sorted((i for i, c in enumerate(crossings) if c["a"] == "out"), key=lambda i: -crossings[i]["q"])
    for n, i in enumerate(starts):
        if i in used:
            continue
        path = [i]
        used.add(i)
        node = crossings[i]["b"]
        while node != "out" and len(path) < 12:
            nxt = [j for j, c in enumerate(crossings) if c["a"] == node and j not in used]
            if not nxt:
                break
            j = max(nxt, key=lambda j: crossings[j]["q"])
            used.add(j)
            path.append(j)
            node = crossings[j]["b"]
        cs = [dict(crossings[j]) for j in path]
        # slide each crossing along its wall, within its window or door, to line up with its neighbours so
        # the way runs straight where it can (two passes: toward the one before, then the one after)
        for order in (cs, cs[::-1]):
            for c, d in zip(order, order[1:]):
                if c["flat"] == d["flat"]:
                    k = "x" if d["flat"] else "y"
                    d[k] = min(max(c[k], d["lo"]), d["hi"])  # a window's lo == hi: it stays at its middle
                    if "out" in d:  # the point outside a window moves with it
                        d["out"] = (d[k], d["out"][1]) if k == "x" else (d["out"][0], d[k])
        pts = [tuple(cs[0]["out"])]
        for c, d in zip(cs, cs[1:]):
            pts += between((c["x"], c["y"]), c["flat"], (d["x"], d["y"]), d["flat"])[:-1]
        pts.append((cs[-1]["x"], cs[-1]["y"]))
        if cs[-1]["b"] == "out":
            pts.append(tuple(cs[-1]["out"]))
        dur = round(max(0.9, min(2.4, 2.6 - min(c["q"] for c in cs) / 1500)), 2)
        for m in place(octilinear(pts), start=GAP * 0.5, end=GAP * 0.3):
            out.append(m | dict(way=n, dur=dur))
    return out
