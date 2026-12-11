"""The today map's moving layer. Fine dust: small specks around the home, their colour and number from today's
PM2.5 grade (none when the air is good). Weather: pixel clouds drifting when it is overcast, rain lines or big
snow dots falling across the map. Positions are fixed so a reload draws the same picture; the motion is CSS
(components.css `.dust`, `.weather`). Units are the map's (webapp/korea.py VIEW)."""

from __future__ import annotations

import math
import random

from . import korea

W, H = (float(v) for v in korea.VIEW.split()[2:])
# grade key, specks; thresholds as today.PM_BANDS
GRADES = ((15, "good", 0), (35, "ok", 12), (50, "bad", 22), (75, "vbad", 34), (math.inf, "worst", 48))
CLOUD = ("....###.....", "..#######...", ".#########..", "############", "+++++++++++.")
CLOUD_PX = 3.0
CLOUDS = ((88.0, 30.0), (4.0, 96.0), (84.0, 150.0))  # clear of the home's dot in Seoul (top left)


def grade(pm: float | None) -> tuple[str, int]:
    if pm is None:
        return "good", 0
    return next((key, n) for limit, key, n in GRADES if pm <= limit)


def view(pin: tuple[float, float], sky: dict | None, pm: float | None) -> dict:
    rnd = random.Random(7)
    level, n = grade(pm)
    hx, hy = pin
    specks = []
    for _ in range(n):
        a, d = rnd.uniform(0, 2 * math.pi), 5 + rnd.uniform(0, 1) ** 0.8 * 28
        specks.append(dict(x=round(hx + math.cos(a) * d * 0.9, 1), y=round(hy + math.sin(a) * d, 1),
                           delay=round(-rnd.uniform(0, 8), 1), dur=round(rnd.uniform(6, 10), 1),
                           bx=round(rnd.uniform(-3, 3), 1), by=round(rnd.uniform(-4, 2), 1)))
    kind = sky["kind"] if sky else ""
    clouds, drops = [], []
    if kind in ("cloud", "partly", "fog"):
        for i, (cx, cy) in enumerate(CLOUDS):
            cells = [dict(x=round(cx + c * CLOUD_PX, 1), y=round(cy + r * CLOUD_PX, 1), soft=ch == "+")
                     for r, row in enumerate(CLOUD) for c, ch in enumerate(row) if ch != "."]
            clouds.append(dict(cells=cells, delay=-6 * i))
    elif kind in ("rain", "storm", "snow"):
        snow = kind == "snow"
        for _ in range(18):
            dur = rnd.uniform(5, 7) if snow else 1.1
            drops.append(dict(x=round(rnd.uniform(0, W - 14), 1), y=round(rnd.uniform(-20, H - 30), 1),
                              dur=round(dur, 1), delay=round(-rnd.uniform(0, dur), 2)))
    return dict(level=level, specks=specks, clouds=clouds, px=CLOUD_PX, drops=drops,
                fall="snow" if kind == "snow" else "rain" if drops else "")
