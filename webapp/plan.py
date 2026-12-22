"""The home as the model sees it: a schematic plan from the answers, the windows the household can open, and
which of them to open now (docs/model-spec-v1.1.md §2, §5, §6).

The drawing is not the real floor plan. Its rooms follow the LH 4-bay plan (LH 2020 Fig. 3.1: master 3.8 m,
living 4.7 m, bedrooms 3.16 m wide) rearranged by the bay answer, so people can check what the calculation assumes
and correct it. The window advice uses airlab.airing with today's forecast wind at the airing hour.
"""

from __future__ import annotations

import math

import numpy as np

from .questions import UNKNOWN

FACING = {"N": 0.0, "NE": 45.0, "E": 90.0, "SE": 135.0, "S": 180.0, "SW": 225.0, "W": 270.0, "NW": 315.0}
FACING_KO = {"N": "북", "NE": "북동", "E": "동", "SE": "남동", "S": "남", "SW": "남서", "W": "서", "NW": "북서"}
MASTER_M2 = {"3": 9.9, "4": 13.2, "5": 16.5}
LH_MASTER_M2 = 13.2
CALM = 1.5  # m/s at 10 m: below this the temperature difference, not the wind, drives the airing

# Window catalogue: id -> (label, room). Which side each one sits on depends on the bay answer.
WINDOW_LABEL = {"living": "거실 창", "master": "안방 창", "bed2": "작은방1 창", "bed3": "작은방2 창",
                "kitchen": "주방 창", "side": "옆벽 창"}
ROOMS = ("master", "bed2", "bed3")  # windows behind a room door
DEFAULT_WINDOWS = ("living", "master", "kitchen")  # the IAQ v0 airing windows and its back (kitchen) sash
CEILING_H = 2.3


def facing_az(a: dict) -> float:
    return FACING.get(a.get("facing", UNKNOWN), 180.0)


def bays(a: dict) -> int:
    return int(a.get("bays") or 4)


def window_sides(a: dict) -> dict[str, str]:
    """Candidate windows of this home: id -> side ("front" | "back" | "side")."""
    b = bays(a)
    out = {"living": "front", "master": "front", "kitchen": "back",
           "bed2": "front" if b >= 3 else "back", "bed3": "front" if b == 4 else "back"}
    if a.get("end_unit") == "yes":
        out["side"] = "side"
    return out


def selected(a: dict) -> list[str]:
    """Windows the household can open (the answer, or the default set), limited to this home's candidates."""
    cand = window_sides(a)
    raw = a.get("windows", UNKNOWN)
    ids = DEFAULT_WINDOWS if raw == UNKNOWN else tuple(x for x in raw.split(",") if x and x != "none")
    return [w for w in cand if w in ids]


def clean_windows(raw: str | list) -> str:
    """Form value(s) -> the stored answer: known ids in catalogue order, "none" for an explicit empty choice."""
    items = raw if isinstance(raw, list) else str(raw).split(",")
    keep = [w for w in WINDOW_LABEL if w in {str(x).strip() for x in items}]
    if keep:
        return ",".join(keep)
    return "none" if any(str(x).strip() == "none" for x in items) else UNKNOWN


# ---------------------------------------------------------------- drawing
VIEW_W = 100.0
BOX_MAX_W, BOX_MAX_D = 76.0, 58.0
TOP = 18.0  # room above the box for the back label and wind arrow


def _rooms(a: dict) -> tuple[list, list, float, float]:
    """(front row, back row, width m, depth m): rows are lists of (id, name, width in metres)."""
    m = 3.8 * min(max(MASTER_M2.get(a.get("master", UNKNOWN), LH_MASTER_M2) / LH_MASTER_M2, 0.75), 1.3)
    liv, bed = 4.7, 3.16
    b = bays(a)
    if b == 4:
        front = [("master", "안방", m), ("living", "거실", liv), ("bed2", "작은방1", bed), ("bed3", "작은방2", bed)]
        back = [("bath", "욕실", m), ("kitchen", "주방", liv), ("hall", "현관·욕실", 2 * bed)]
        depth = 7.5
    elif b == 3:
        front = [("master", "안방", m), ("living", "거실", liv), ("bed2", "작은방1", bed)]
        back = [("hall", "욕실·현관", m), ("kitchen", "주방", liv), ("bed3", "작은방2", bed)]
        depth = 9.0
    else:
        front = [("master", "안방", m), ("living", "거실", liv)]
        back = [("bed2", "작은방1", m / 2), ("bed3", "작은방2", m / 2), ("kitchen", "주방", liv * 0.6),
                ("hall", "현관·욕실", liv * 0.4)]
        depth = 11.0
    return front, back, sum(w for *_, w in front), depth


def _screen(az: float, facing: float) -> float:
    """Screen angle (deg, clockwise from up) of a compass azimuth when the front facade faces down the screen."""
    return (az - (facing + 180.0)) % 360.0


def _point(cx: float, cy: float, r: float, ang: float) -> tuple[float, float]:
    t = math.radians(ang)
    return cx + r * math.sin(t), cy - r * math.cos(t)


def drawing(a: dict, open_ids: list[str] | None = None, flows: dict | None = None,
            wind_dir: float | None = None) -> dict:
    """View model of the SVG: rooms, windows (with on / recommended / in-out flags), compass and wind arrow."""
    front, back, width_m, depth_m = _rooms(a)
    s = min(BOX_MAX_W / width_m, BOX_MAX_D / depth_m)
    w, d = width_m * s, depth_m * s
    x0, y0 = (VIEW_W - w) / 2, TOP
    yf = y0 + d  # the front wall (down the screen)
    split = y0 + d * 0.42  # back row depth 42 %
    rooms, anchors = [], {}
    for row, (ya, yb) in ((front, (split, yf)), (back, (y0, split))):
        x = x0
        rw_tot = sum(rw for *_, rw in row)
        for rid, name, rw in row:
            ww = rw / rw_tot * w
            rooms.append(dict(id=rid, name=name, x=round(x, 2), y=round(ya, 2), w=round(ww, 2), h=round(yb - ya, 2)))
            anchors[rid] = (x, ww, ya, yb)
            x += ww
    sides = window_sides(a)
    on = set(selected(a) if open_ids is None else open_ids)
    flows = flows or {}
    wins = []
    for wid, side in sides.items():
        if side == "side":  # the end unit's gable: the right wall of the rightmost front room
            rx, rw, ya, yb = anchors[front[-1][0]]
            x1 = x2 = x0 + w
            y1, y2 = ya + (yb - ya) * 0.3, ya + (yb - ya) * 0.7
            nx, ny = 1.0, 0.0
        else:
            rx, rw, ya, yb = anchors[wid]
            span = 0.7 if wid == "living" else 0.45 if wid == "kitchen" else 0.55
            x1, x2 = rx + rw * (1 - span) / 2, rx + rw * (1 + span) / 2
            y1 = y2 = yf if side == "front" else y0
            nx, ny = 0.0, (1.0 if side == "front" else -1.0)
        wins.append(dict(id=wid, label=WINDOW_LABEL[wid], side=side, on=wid in on, x1=round(x1, 2), y1=round(y1, 2),
                         x2=round(x2, 2), y2=round(y2, 2), arrow=_arrow(x1, y1, x2, y2, nx, ny, flows.get(wid))))
    return dict(rooms=rooms, windows=wins, walls=None, **_frame(a, x0, y0, w, d, wind_dir))


def _arrow(x1, y1, x2, y2, nx, ny, f):
    """A chevron outside the wall pointing in (air entering) or out; None without a flow direction."""
    if not f:
        return None
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    tip = (mx + nx * (3.5 if f == "out" else 1.2), my + ny * (3.5 if f == "out" else 1.2))
    base = (mx + nx * (1.2 if f == "out" else 3.5), my + ny * (1.2 if f == "out" else 3.5))
    px, py = -ny, nx
    return dict(tip=(round(tip[0], 2), round(tip[1], 2)), l=(round(base[0] + px * 1.6, 2), round(base[1] + py * 1.6, 2)),
                r=(round(base[0] - px * 1.6, 2), round(base[1] - py * 1.6, 2)), dir=f)


def _frame(a: dict, x0: float, y0: float, w: float, d: float, wind_dir: float | None) -> dict:
    """View box, front/back labels, compass and wind arrow around a drawing occupying (x0, y0, w, d)."""
    fa = facing_az(a)
    yf = y0 + d
    cx, cy = VIEW_W - 9.0, 8.5
    north = _point(cx, cy, 5.0, _screen(0.0, fa))
    wind = None
    if wind_dir is not None:  # an arrow just outside the drawing on the side the wind comes from, pointing in
        t = math.radians(_screen(wind_dir, fa))
        mx, my = x0 + w / 2, y0 + d / 2
        at = lambda gap: (mx + (w / 2 + gap) * math.sin(t), my - (d / 2 + gap) * math.cos(t))  # noqa: E731
        (sx, sy), (ex, ey) = at(12.0), at(4.5)
        wind = dict(x1=round(sx, 2), y1=round(sy, 2), x2=round(ex, 2), y2=round(ey, 2))
    known = a.get("facing", UNKNOWN) != UNKNOWN
    return dict(view=f"0 0 {VIEW_W:g} {yf + 16.0:.2f}",
                box=dict(x=round(x0, 2), y=round(y0, 2), w=round(w, 2), h=round(d, 2)),
                front_label=dict(x=round(x0, 2), y=round(yf + 13.0, 2),
                                 text=f"앞쪽 · {FACING_KO.get(a.get('facing', 'S'), '남')}향" + ("" if known else "(가정)")),
                back_label=dict(x=round(x0, 2), y=round(y0 - 4.0, 2), text="뒤쪽"),
                compass=dict(cx=cx, cy=cy, nx=round(north[0], 2), ny=round(north[1], 2)), wind=wind)


NORMAL = {"S": (0.0, 1.0), "N": (0.0, -1.0), "E": (1.0, 0.0), "W": (-1.0, 0.0)}


def drawing_floor(a: dict, fp, flows: dict | None = None, pick: tuple = (), wind_dir: float | None = None) -> dict:
    """View model of a drawn plan (webapp/floorplan.py): rooms, outer walls by what they touch, windows."""
    from . import floorplan as F

    x_lo = min(r.x for r in fp.rooms)
    y_lo = min(r.y for r in fp.rooms)
    width = max(r.x + r.w for r in fp.rooms) - x_lo
    depth = max(r.y + r.h for r in fp.rooms) - y_lo
    s = min(BOX_MAX_W / width, BOX_MAX_D / depth)
    w, d = width * s, depth * s
    x0, y0 = (VIEW_W - w) / 2, TOP
    X = lambda v: round(x0 + (v - x_lo) * s, 2)  # noqa: E731
    Y = lambda v: round(y0 + (v - y_lo) * s, 2)  # noqa: E731
    rooms = [dict(id=r.id, name=r.name, x=X(r.x), y=Y(r.y), w=round(r.w * s, 2), h=round(r.h * s, 2),
                  kind=r.kind) for r in fp.rooms]
    to_view = (X, Y)
    walls = []
    for r in fp.rooms:
        for side in F.SIDES:
            c, *_ , axis = r.edge(side)
            for a0, a1 in F.outer_segments(fp, r, side):
                if axis == "x":
                    walls.append(dict(x1=X(a0), y1=Y(c), x2=X(a1), y2=Y(c), kind=r.sides[side]))
                else:
                    walls.append(dict(x1=X(c), y1=Y(a0), x2=X(c), y2=Y(a1), kind=r.sides[side]))
    flows = flows or {}
    wins = []
    for i, win in enumerate(fp.windows):
        r = fp.room(win.room)
        c, s0, s1, axis = r.edge(win.side)
        mid = s0 + win.at * (s1 - s0)
        half = min(win.w * 500.0, (s1 - s0) / 2)
        a0, a1 = mid - half, mid + half
        nx, ny = NORMAL[win.side]
        if axis == "x":
            x1, y1, x2, y2 = X(a0), Y(c), X(a1), Y(c)
        else:
            x1, y1, x2, y2 = X(c), Y(a0), X(c), Y(a1)
        wid = f"w{i}"
        wins.append(dict(id=wid, label=f"{r.name} 창", side=win.side, on=win.open, x1=x1, y1=y1, x2=x2, y2=y2,
                         arrow=_arrow(x1, y1, x2, y2, nx, ny, flows.get(wid)), pick=wid in pick))
    return dict(rooms=rooms, windows=wins, walls=walls, to_view=to_view, **_frame(a, x0, y0, w, d, wind_dir))


# ---------------------------------------------------------------- advice
def _names(ids: list[str]) -> str:
    return " · ".join(WINDOW_LABEL[i].replace(" 창", "") for i in ids) + " 창"


def _span(m: dict) -> str:
    lo, hi = max(1, round(m["p5"])), max(1, round(m["p95"]))
    return f"{lo}분" if lo == hi else f"{lo}–{hi}분"


def compass_ko(az: float) -> str:
    keys = list(FACING)
    return FACING_KO[keys[int(((az % 360) + 22.5) // 45) % 8]]


def floor_of(a: dict):
    """The home's drawn plan (webapp/floorplan.py), or None when it has none."""
    from . import floorplan

    return floorplan.load(a.get("plan", UNKNOWN)) if a.get("plan") else None


SIDE_NOTE = {"S": "앞쪽", "N": "뒤쪽", "E": "옆쪽", "W": "옆쪽"}


def candidates(a: dict) -> dict:
    """The window list under the drawing: ids in order, labels, a note on each, and which are ticked."""
    fp = floor_of(a)
    if fp is None:
        sides = window_sides(a)
        notes = {w: {"front": "앞쪽", "back": "뒤쪽"}.get(s, "끝 세대 옆벽") for w, s in sides.items()}
        return dict(ids=list(sides), labels={w: WINDOW_LABEL[w] for w in sides}, notes=notes, selected=selected(a),
                    floor=False)
    from . import floorplan

    ops = floorplan.openings(fp, facing_az(a))
    return dict(ids=[o["id"] for o in ops], labels={o["id"]: o["label"] for o in ops},
                notes={o["id"]: SIDE_NOTE[o["side"]] for o in ops}, selected=[o["id"] for o in ops if o["open"]],
                floor=True)


def _hour(hour: dict | None) -> tuple[float, float, float | None]:
    t_out = hour["temp"] if hour and hour.get("temp") is not None else 0.0
    u10 = hour["wind"] if hour and hour.get("wind") is not None else 2.5
    return 22.0 - t_out, u10, (hour.get("wind_dir") if hour else None)


def _why(hour: dict) -> str:
    """Why that hour (today.advice picks the warmest daytime hour with PM2.5 at or under 35, else the cleanest)."""
    return "낮 중 가장 따뜻하고 미세먼지가 낮은 때" if hour.get("ok", True) else "오늘 미세먼지가 가장 낮은 때"


def _wind(u10: float, wd: float | None) -> dict:
    """The wind in plain words: where from, how strong (calm under 1.5 m/s, where the direction stops mattering)."""
    strength = "잔잔한" if u10 < CALM else "약한" if u10 < 4 else "보통" if u10 < 8 else "센"
    return dict(speed=round(u10, 1), dir_ko=compass_ko(wd) if wd is not None else "", strength=strength)


def _when(out: dict, hour: dict | None, u10: float, wd: float | None) -> None:
    if hour:
        out["when"] = f"{hour.get('day', '오늘')} {hour['hour']}시"
        out["why"] = _why(hour)
        if hour.get("wind") is not None:
            out["wind"] = _wind(u10, wd)


def advice_floor(a: dict, fp, hour: dict | None) -> dict:
    """Window advice on a drawn plan: every openable window keeps its own wall direction (airing.flow_openings);
    the pair on different walls that changes the air fastest is recommended."""
    from itertools import combinations

    from airlab import airing

    from . import floorplan

    fa = facing_az(a)
    ops = floorplan.openings(fp, fa)
    by = {o["id"]: o for o in ops}
    sel = [o["id"] for o in ops if o["open"]]
    vol = floorplan.summary(fp)["area"] * CEILING_H
    d_t, u10, wd = _hour(hour)
    opening = {o["id"]: airing.Opening(o["id"], o["w"], o["h"], o["az"], o["sr"]) for o in ops}
    out = dict(when=None, wind=None, empty=not sel, rows=[], pick=[], note="", in_side=None, minutes="")
    _when(out, hour, u10, wd)
    if not sel:
        out["drawing"] = drawing_floor(a, fp, None, (), wd)
        return out
    d = airing.draw_openings(list(opening.values()), wind_dir_known=wd is not None)
    memo: dict = {}

    def run(ids):
        k = tuple(sorted(ids))
        if k not in memo:
            total, q = airing.flow_openings([opening[i] for i in k], d, u10, wd, d_t)
            memo[k] = (airing.minutes(total, vol), dict(zip(k, q.mean(0))))
        return memo[k]

    def label(ids):
        return " + ".join(by[i]["label"] for i in ids)

    lead = max(sel, key=lambda i: (by[i]["living"], by[i]["w"] * by[i]["h"]))
    apart = lambda i, j: abs((by[i]["az"] - by[j]["az"] + 180) % 360 - 180) >= 45  # noqa: E731
    pairs = [p for p in combinations(sel, 2) if apart(*p)]
    flows: dict[str, str] = {}
    if pairs:
        best_pair = min(pairs, key=lambda p: (run(p)[0]["median"], lead not in p))
        best, q = run(best_pair)
        single = run([lead])[0]
        out["rows"].append(dict(name=label(best_pair), sub="다른 벽 창 같이 열기", value=_span(best), best=True))
        out["rows"].append(dict(name=by[lead]["label"], sub="한쪽만 열기", value=_span(single), best=False))
        if len(sel) > 2:
            out["rows"].append(dict(name=" · ".join(by[i]["label"].removesuffix(" 창") for i in sel) + " 창 모두",
                                    sub="방문도 열고", value=_span(run(sel)[0]),
                                    best=False))
        calm = u10 < CALM
        strong = max(abs(v) for v in q.values()) > 0.15 * vol  # a real through-flow, not a whisper
        if not calm and wd is not None and strong:
            flows = {i: ("in" if q[i] > 0 else "out") for i in best_pair}
            entry = next(i for i in best_pair if q[i] > 0)
            leave = next(i for i in best_pair if q[i] <= 0)
            out["note"] = f"바람은 {by[entry]['label']}으로 들어와요."
            out["through"] = f"{by[entry]['label']}으로 들어와 {by[leave]['label']}으로 나가요"
            out["in_side"] = by[entry]["side"]
        elif calm:
            out["note"] = "바람이 약해서 안팎 온도 차로 공기가 바뀌어요."
            out["through"] = "바람이 약해 안팎 온도 차로 바뀌어요"
        elif wd is not None:
            out["note"] = "바람이 두 창 사이로 잘 통하지 않는 방향이에요."
        rooms = {fp.room(by[i]["room"]).kind for i in best_pair}
        if rooms & {"master", "bed", "other", "dress"}:
            out["note"] = (out["note"] + " 방 창이면 방문을 열어 두어야 바람길이 생겨요.").strip()
        pick = list(best_pair)
        out["headline"] = f"{label(pick)}을 같이 여세요"
    else:
        pick = sel
        best = run(sel)[0]
        out["rows"].append(dict(name=label(sel), sub="한쪽 벽만 열 수 있어요", value=_span(best), best=True))
        out["note"] = "다른 벽에 열 수 있는 창이 있으면 맞통풍이 돼요."
        out["headline"] = f"{label(pick)}을 여세요"
    out["pick"] = pick
    out["minutes"] = _span(best)
    out["open_min"] = max(1, round(best["p95"]))  # the top of the range: where the airflow picture stops
    out["drawing"] = drawing_floor(a, fp, flows, tuple(pick), wd)
    return out


def advice(a: dict, hour: dict | None) -> dict:
    """Which windows to open at `hour`: on the drawn plan when the home has one, else on the schematic."""
    fp = floor_of(a)
    if fp is not None:
        return advice_floor(a, fp, hour)
    return advice_schematic(a, hour)


def advice_schematic(a: dict, hour: dict | None) -> dict:
    """Which windows to open at `hour` ({"hour", "day", "temp", "wind", "wind_dir"} from today.advice; None = no
    forecast: typical 2.5 m/s from any direction). Returns the view model of the advice and of the drawing."""
    from airlab import airing

    sides = window_sides(a)
    sel = selected(a)
    area = float(a.get("area") or 84)
    vol = area * CEILING_H
    fa = facing_az(a)
    t_out = hour["temp"] if hour and hour.get("temp") is not None else 0.0
    d_t = 22.0 - t_out
    u10 = hour["wind"] if hour and hour.get("wind") is not None else 2.5
    wd = hour.get("wind_dir") if hour else None
    d = airing.draw(sides, wind_dir_known=wd is not None)
    fronts = [w for w in sel if sides[w] == "front"]
    backs = [w for w in sel if sides[w] == "back"]
    others = [w for w in sel if sides[w] == "side"]

    def opt(ids):
        return airing.minutes(airing.flow({i: sides[i] for i in ids}, d, fa, u10, wd, d_t), vol)

    out = dict(when=None, wind=None, empty=not sel, rows=[], pick=[], note="", in_side=None)
    if hour:
        out["when"] = f"{hour.get('day', '오늘')} {hour['hour']}시"
        out["why"] = _why(hour)
        if hour.get("wind") is not None:
            out["wind"] = _wind(u10, wd)
    if not sel:
        out["drawing"] = drawing(a, [], None, wd)
        return out
    lead_f = "living" if "living" in fronts else (fronts[0] if fronts else None)
    lead_b = "kitchen" if "kitchen" in backs else (backs[0] if backs else None)
    flows: dict[str, str] = {}
    if lead_f and lead_b:
        pick = [lead_f, lead_b]
        best = opt(pick)
        calm = u10 < CALM
        side_in = None if calm else airing.windward(fa, wd)
        out["in_side"] = side_in
        if side_in:
            flows = {lead_f: "in" if side_in == "front" else "out", lead_b: "in" if side_in == "back" else "out"}
        out["rows"].append(dict(name=_names(pick), sub="앞뒤로 같이 열기", value=_span(best), best=True))
        single = opt([lead_f])
        out["rows"].append(dict(name=_names([lead_f]), sub="한쪽만 열기", value=_span(single), best=False))
        if len(sel) > 2:
            out["rows"].append(dict(name=f"{_names(sel).removesuffix(' 창')} 창 모두", sub="방문도 열고", value=_span(opt(sel)),
                                    best=False))
        if side_in:
            a_in, a_out = (lead_f, lead_b) if side_in == "front" else (lead_b, lead_f)
            out["through"] = f"{WINDOW_LABEL[a_in]}으로 들어와 {WINDOW_LABEL[a_out]}으로 나가요"
        elif calm:
            out["through"] = "바람이 약해 안팎 온도 차로 바뀌어요"
        if calm:
            why = "바람이 약해서 안팎 온도 차로 공기가 바뀌어요."
        elif side_in:
            why = f"바람은 {'앞쪽(거실 쪽)' if side_in == 'front' else '뒤쪽(주방 쪽)'}으로 들어와요."
        elif wd is not None:
            why = "바람이 동과 나란히 불어서 앞뒤로 열어도 덜 빨라져요."
        else:
            why = ""
        door = " 방 창이면 방문을 열어 두어야 바람길이 생겨요." if any(w in ROOMS for w in pick) else ""
        out["note"] = (why + door).strip()
        out["headline"] = f"{_names(pick)}을 같이 여세요"
    else:
        pick = fronts or backs or others
        best = opt(pick)
        out["rows"].append(dict(name=_names(pick), sub="한쪽만 열 수 있어요", value=_span(best), best=True))
        if not backs and "kitchen" in sides:
            # what a back window would add: the kitchen sash opened with the front ones
            alt = opt([*pick, "kitchen"])
            out["note"] = f"주방처럼 반대쪽 창을 같이 열 수 있으면 {_span(alt)}으로 줄어요."
        out["headline"] = f"{_names(pick)}을 여세요"
    out["pick"] = pick
    out["minutes"] = _span(best)
    out["open_min"] = max(1, round(best["p95"]))  # the top of the range: where the airflow picture stops
    out["drawing"] = drawing(a, sel, flows, wd)
    return out


# ---------------------------------------------------------------- airflow view (room by room, airlab.roomflow)
SNAPSHOT_MIN = 5.0  # the moment the summary sentence describes
AIRFLOW_MIN = 30.0  # long enough that the slow rooms' time to 90% changed is usually inside the run


def _topic(words: list[str]) -> str:
    """'거실 · 주방은' / '드레스는': the topic particle that fits the last syllable."""
    text = " · ".join(words)
    last = text[-1]
    batchim = "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 != 0
    return text + ("은" if batchim else "는")


def airflow_view(a: dict, hour: dict | None, open_ids: list[str] | None = None, shut: set[str] | None = None,
                 at: float | None = None) -> dict:
    """Room-by-room airflow for one set of open windows and closed doors, as drawing coordinates, old-air shares
    over time and particle paths. Without a drawn plan the closest starting shape stands in."""
    from airlab import roomflow as rf

    from . import floorplan

    fp = floor_of(a)
    own = fp is not None
    if fp is None:
        fp = floorplan.template(floorplan.default_template(a))
    fa = facing_az(a)
    ops = {o["id"]: o for o in floorplan.openings(fp, fa)}
    d_t, u10, wd = _hour(hour)
    guessed = wd is None
    if guessed:  # no forecast direction: wind from the front, a little to the side
        wd = (fa + 30.0) % 360.0
    if open_ids is None:
        if own:
            open_ids = advice_floor(a, fp, hour)["pick"]
        else:
            living = [i for i, o in ops.items() if o["living"]][:1]
            kitchen = [i for i, o in ops.items() if o["kitchen"]][:1]
            open_ids = living + kitchen
    open_ids = [i for i in open_ids if i in ops]
    shut = {r for r in (shut or set()) if any(x.id == r for x in fp.rooms)}
    volumes, gaps = floorplan.network(fp, shut)
    res = rf.solve(volumes, [rf.Window(i, ops[i]["room"], ops[i]["w"], ops[i]["h"], ops[i]["az"], ops[i]["sr"])
                             for i in open_ids],
                   [rf.Gap(g["a"], g["b"], g["kind"], g["length"]) for g in gaps], u10, wd, 22.0 - d_t,
                   minutes=AIRFLOW_MIN)
    d = drawing_floor(a, fp, None, (), wd)
    X, Y = d.pop("to_view")
    room_by = {r["id"]: r for r in d["rooms"]}
    centre = {r["id"]: (r["x"] + r["w"] / 2, r["y"] + r["h"] / 2) for r in d["rooms"]}
    door_rooms = {g["door"] for g in gaps if g.get("door")}
    k5 = int(np.argmin(np.abs(res.times - SNAPSHOT_MIN)))
    t90 = rf.time_to(res.old, res.times, 0.1)
    t50 = rf.time_to(res.old, res.times, 0.5)  # the yellow on the drawing: still mostly old air
    rooms = []
    for i, rid in enumerate(res.rooms):
        rooms.append(dict(room_by[rid], door=rid in door_rooms, shut=rid in shut,
                          old=[round(float(c), 3) for c in res.old[:, i]], t90=t90[i], t50=t50[i]))
    links, crossings = [], []
    for g, q in zip(gaps, res.q_gap):
        if abs(q) < 30 or g.get("mid") is None:
            continue
        mid = (X(g["mid"][0]), Y(g["mid"][1]))
        path = [centre[g["a"]], mid, centre[g["b"]]]
        # the chevrons cross this wall at the door, square to it (webapp/chevrons.py)
        ra = room_by[g["a"]]
        upright = min(abs(mid[0] - ra["x"]), abs(mid[0] - ra["x"] - ra["w"])) < min(abs(mid[1] - ra["y"]),
                                                                                  abs(mid[1] - ra["y"] - ra["h"]))
        a_, b_ = (g["a"], g["b"]) if q > 0 else (g["b"], g["a"])
        half = 8.0 if g["kind"] == "open" else 3.0  # an opening between open spaces is wide; a door is not
        along = mid[1] if upright else mid[0]
        crossings.append(dict(a=a_, b=b_, x=mid[0], y=mid[1], flat=not upright, lo=along - half, hi=along + half,
                              q=abs(q)))
        links.append(dict(path=path if q > 0 else path[::-1], q=round(abs(q))))
    wins = []
    for w in d["windows"]:
        if w["id"] not in ops:
            continue
        q = res.q_window.get(w["id"])
        nx, ny = NORMAL[w["side"]]
        mid = ((w["x1"] + w["x2"]) / 2, (w["y1"] + w["y2"]) / 2)
        wins.append(dict(id=w["id"], label=ops[w["id"]]["label"], x1=w["x1"], y1=w["y1"], x2=w["x2"], y2=w["y2"],
                         open=w["id"] in open_ids, q=None if q is None else round(q)))
        if q is not None and abs(q) >= 30:
            outside = (round(mid[0] + nx * 6, 2), round(mid[1] + ny * 6, 2))
            path = [outside, mid, centre[ops[w["id"]]["room"]]]
            room = ops[w["id"]]["room"]
            span = sorted((w["y1"], w["y2"])) if nx else sorted((w["x1"], w["x2"]))
            crossings.append(dict(a="out" if q > 0 else room, b=room if q > 0 else "out", x=mid[0], y=mid[1],
                                  flat=not nx, lo=(span[0] + span[1]) / 2, hi=(span[0] + span[1]) / 2, q=abs(q),
                                  out=outside))  # the way goes through the window's middle
            links.append(dict(path=path if q > 0 else path[::-1], q=round(abs(q))))
    # one line: the rooms the open windows barely reach (their doors matter), or that every room changes
    # the rooms people live in (not the hall, not an unheated balcony), at the minutes the card recommends,
    # by the drawing's own rule: yellow = old air at or above half
    lived = [r for r in rooms if r["kind"] not in ("entry", "balcony")]
    ka = int(np.argmin(np.abs(res.times - at))) if at else None
    slow_at = [r["name"] for r in lived if ka is not None and r["old"][ka] >= 0.5]
    fast_at = [r["name"] for r in lived if ka is not None and r["old"][ka] < 0.5]
    slow_shut = any(r["shut"] for r in lived if r["name"] in slow_at)
    clear = [r["t50"] for r in lived]
    clear_min = None if any(c is None for c in clear) else int(math.ceil(max(clear, default=0) / 5) * 5)
    stale = [r for r in rooms if r["old"][k5] >= 0.7]
    summary = "바람길을 따라 모든 방 공기가 바뀌어요"
    if stale:
        summary = f"다만 {_topic([r['name'] for r in stale])} 바람길에서 멀어 더 오래 걸려요"
        if any(r["shut"] for r in stale):  # only then is the door the lever
            summary += " · 방문을 열어 두면 빨라져요"
    from . import chevrons

    return dict(view=d["view"], walls=d["walls"], rooms=rooms, windows=wins, links=links,
                chevrons=chevrons.chains(crossings), sprites=chevrons.SPRITES,
                times=[round(float(x), 2) for x in res.times], summary=summary, own=own,
                at=at, slow_at_open=slow_at, fast_at_open=fast_at, slow_shut=slow_shut, clear_min=clear_min,
                wind=dict(speed=round(u10, 1), dir_ko=compass_ko(wd), guessed=guessed),
                open=open_ids, shut=sorted(shut))
