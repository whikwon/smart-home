"""Answer cards v1: the questions a resident can ask, computed for one home on the frozen model spec v1.0.

Card rules, wording and evidence labels: docs/answer-cards-v1.md. Engine and ranges: docs/model-spec-v1.md.

uv run python -m airlab.answers_v1   # example homes -> artifacts/answer-cards-v1.json, artifacts/answer-cards-v1.md
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace

import numpy as np

from airlab import apt_rc as rc
from airlab import spec_v1 as s

N = 40
SEASON_DAYS = (s.SEASON[1] - s.SEASON[0]).days + 1
VENT_REGULAR = 8 / 24  # "8 hours or more a day"
# Magok measurement (docs/magok-occupancy-results.md): 2014 complexes, 411 units, 1,574 absent days; MG09 replicates
AWAY_DAY = dict(median=-0.52, p5=-0.59, p95=-0.44)
AWAY_NEXT_DAY = -0.09
LABEL = {"measured": "계량 자료 관찰", "model": "모델 추정(미검증)"}


def _pct(x: np.ndarray, keep: np.ndarray) -> dict:
    x = x[keep & np.isfinite(x)]
    if x.size == 0:
        return dict(n=0, median=float("nan"), p5=float("nan"), p95=float("nan"))
    p5, p50, p95 = np.percentile(x, [5, 50, 95])
    return dict(n=int(x.size), median=float(p50), p5=float(p5), p95=float(p95))


def _season_hours(w: rc.Weather) -> np.ndarray:
    return np.array([s.SEASON[0] <= (t - dt.timedelta(minutes=1)).date() <= s.SEASON[1] for t in w.time])


def compute(home: s.Home, hh: s.Household = s.Household(), n: int = N, seed: int = s.SEED,
            w: rc.Weather | None = None) -> dict:
    old = s.apply_constants()
    try:
        return _compute(home, hh, n, seed, w or s.weather())
    finally:
        for k, v in old.items():
            setattr(rc, k, v)


def _compute(home, hh, n, seed, w) -> dict:
    rng = np.random.default_rng(seed)
    env = rc.envelope_for(home.area)
    bld = [s.draw_building(rng, home) for _ in range(n)]
    user = [s.draw_household(rng, hh, home.area) for _ in range(n)]
    nbh = [s.draw_household(rng, s.Household(), home.area) for _ in range(n)]
    vacant = rng.random(n) < s.DEFAULT["neighbour_vacant_p"]
    vacant_t = rng.uniform(*s.DEFAULT["vacant_t"], n)
    r = s.era_ranges(home.year)
    win_new = [_u2(rng, r["u_win_replaced"]) for _ in range(n)]

    mid = replace(home, position="mid", end_unit=False)
    pn = s.params_for(mid, list(zip(bld, nbh)))
    tset_n = np.array([s.setpoint_series(w.time, h["t_set"], h["mode"]) for h in nbh])
    nb_air, nb_heat = rc.neighbour_series(env, pn, w, t_set_h=tset_n)
    nb_air[vacant], nb_heat[vacant] = vacant_t[vacant, None, None], vacant_t[vacant, None, None]

    def window(b, u):
        b = dict(b, u_win_dir=u)
        if not home.extended:  # inner sash of an unextended balcony replaced as well (approximation)
            b["u_win_ind"] = min(b["u_win_ind"], u)
        return b

    v11 = home.window_state != "v1"  # model-spec-v1.1 §10: the card runs to "full" from the household's own state

    def full(b):
        return window(dict(b, u_win_ind=b["u_win_ind0"]), b["u_win_new"])

    def original(b):
        return dict(b, u_win_dir=b["u_win_dir0"], u_win_ind=b["u_win_ind0"])

    variants = {
        "base": lambda b, h, i: (b, h),
        "minus1": lambda b, h, i: (b, {**h, "t_set": h["t_set"] - 1.0}),
        "day_off": lambda b, h, i: (b, {**h, "mode": "weekday_day_off"}),
        "day_setback": lambda b, h, i: (b, {**h, "mode": "weekday_day_setback"}),
        "close_room": lambda b, h, i: (b, {**h, "closed": min(h["closed"] + 1, 2)}),
        "vent_off": lambda b, h, i: (b, {**h, "vent": 0.0}),
        "vent_regular": lambda b, h, i: (b, {**h, "vent": VENT_REGULAR}),
        "window": (lambda b, h, i: (full(b), h)) if v11 else (lambda b, h, i: (window(b, win_new[i]), h)),
    }
    if v11 and home.window_state == "unknown":  # the card's premise is "창이 원래 창일 때": start from original
        variants["window_from"] = lambda b, h, i: (original(b), h)
    rows, tsets = [], []
    for f in variants.values():
        for i, (b, h) in enumerate(zip(bld, user)):
            b2, h2 = f(b, h, i)
            rows.append((b2, h2))
            tsets.append(s.setpoint_series(w.time, h2["t_set"], h2["mode"]))
    p = s.params_for(home, rows)
    k = len(variants)
    tsets = np.array(tsets)
    res = rc.simulate(env, home.position, p, w, t_set_h=tsets, nb_air=np.tile(nb_air, (k, 1, 1)),
                      nb_heated=np.tile(nb_heat, (k, 1, 1)), record_zones=True)
    tot = dict(zip(variants, s.season_kwh_m2(res).reshape(k, n)))
    hours = _season_hours(w)
    zone_t = res.zone_air_h[:, hours].mean(1).reshape(k, n, s.NZ)  # season mean air temperature per room
    zt = dict(zip(variants, zone_t))
    # whole building lowers 1 K (neighbours mirror this unit)
    pb = s.params_for(home, rows[:2 * n])
    every = s.season_kwh_m2(rc.simulate(env, home.position, pb, w, t_set_h=tsets[:2 * n])).reshape(2, n)
    # same home and household at the other positions of the line
    pos_tot = {}
    for pos in rc.POSITIONS:
        if pos == home.position:
            pos_tot[pos] = tot["base"]
            continue
        hp = replace(home, position=pos)
        pp = s.params_for(hp, rows[:n])
        rr = rc.simulate(env, pos, pp, w, t_set_h=tsets[:n], nb_air=nb_air, nb_heated=nb_heat)
        pos_tot[pos] = s.season_kwh_m2(rr)

    base = tot["base"]
    keep = base >= s.MIN_BASE
    ch = {v: tot[v] / np.where(keep, base, np.nan) - 1 for v in variants}
    out = dict(home=home.__dict__, household=hh.__dict__, n=n, season_days=SEASON_DAYS,
               base_kwh_m2=s.summary(base), n_low_base=int((~keep).sum()))
    cards = {}

    # 1. away for a day or more: measured, not modelled
    cards["away_days"] = dict(evidence=LABEL["measured"], effect=AWAY_DAY, next_day=AWAY_NEXT_DAY)

    # 2. weekday daytime off / setback
    cards["day_away"] = dict(evidence=LABEL["model"], off=_pct(ch["day_off"], keep),
                             setback=_pct(ch["day_setback"], keep),
                             already=sum(h["mode"] != "continuous" for h in user) / n)

    # 3. setpoint -1 K, alone and whole building
    mirror_ok = every[0] >= s.MIN_BASE
    every_ch = every[1] / np.where(mirror_ok, every[0], np.nan) - 1
    cards["setpoint"] = dict(evidence=LABEL["model"], alone=_pct(ch["minus1"], keep),
                             building=_pct(every_ch, mirror_ok),
                             living_room_t=s.summary(zt["base"][:, 0]),
                             living_room_t_after=s.summary(zt["minus1"][:, 0]))

    # 4. close one more unused room
    rows_change = np.array([min(h["closed"] + 1, 2) != h["closed"] for h in user])
    z_closed = np.array([s.ZONE_CLOSE_ORDER[min(h["closed"], 1)] for h in user])
    t_closed = zt["close_room"][np.arange(n), z_closed]
    t_living = zt["close_room"][:, 0]
    cards["close_room"] = dict(evidence=LABEL["model"] + ", 닫은 방 누설은 가정(D)",
                               effect=_pct(ch["close_room"], keep & rows_change),
                               closed_room_t=s.summary(t_closed[rows_change]) if rows_change.any() else None,
                               gap_to_living=s.summary((t_living - t_closed)[rows_change]) if rows_change.any() else None,
                               applicable=bool(rows_change.any()))

    # 5. ventilation habit: regular (8 h+) vs off
    if home.has_ventilator:
        v = tot["vent_off"] / np.where(tot["vent_regular"] >= s.MIN_BASE, tot["vent_regular"], np.nan) - 1
        cards["ventilation"] = dict(evidence=LABEL["model"], applicable=True,
                                    regular_vs_off=_pct(v, np.isfinite(v)), current_vs_off=_pct(ch["vent_off"], keep))
    else:
        cards["ventilation"] = dict(applicable=False, reason="세대 환기장치가 없는 조건이에요")

    # 6. windows
    if v11:  # model-spec-v1.1 §10.2: from the household's state ("모름" -> original, the card's premise) to "full"
        r_era = s.era_ranges(home.year)
        start = home.window_state
        open_ = start in ("original", "unknown") or (start == "balcony" and not home.extended)
        if r_era["u_win_replaced"] != r_era["u_win_dir"] and open_:
            frm = tot.get("window_from", base)
            window_ok = frm >= s.MIN_BASE
            eff = tot["window"] / np.where(window_ok, frm, np.nan) - 1
            cards["windows"] = dict(evidence=LABEL["model"] + (", 비확장은 근사" if not home.extended else ""),
                                    applicable=True, effect=_pct(eff, window_ok), start=start)
        else:
            cards["windows"] = dict(applicable=False, reason="이미 전부 교체했거나, 원래 창이 교체 창과 성능 차이가 작다")
    elif np.median([b["u_win_dir"] for b in bld]) > np.median(win_new) + 0.2 and not home.window_replaced:
        cards["windows"] = dict(evidence=LABEL["model"] + (", 비확장은 근사" if not home.extended else ""),
                                applicable=True, effect=_pct(ch["window"], keep))
    else:
        cards["windows"] = dict(applicable=False, reason="이미 교체했거나, 원래 창이 교체 창과 성능 차이가 작다")

    # 7. compare with the other positions of the same building
    ok_mid = pos_tot["mid"] >= s.MIN_BASE
    rel = {pos: _pct(pos_tot[pos] / np.where(ok_mid, pos_tot["mid"], np.nan), ok_mid) for pos in pos_tot}
    cards["compare"] = dict(evidence="층 위치 효과는 마곡에서 최상층 맞음, 1층은 모델이 낮게 냄",
                            vs_mid=rel, base_kwh_m2=s.summary(base))

    # Paired difference in savings on the same base. Whole-building, daily and investment
    # comparisons have different premises and cannot be ranked against household habits.
    cards["room_vs_day"] = _pct(ch["day_off"] - ch["close_room"], keep & rows_change)
    out["cards"] = cards
    return out


def _u2(rng, r):
    return float(rng.uniform(*r))


# ---------------------------------------------------------------- wording (docs/answer-cards-v1.md)
def _n(v: float) -> str:
    return f"{round(v) + 0:.0f}"


def _r(x, scale=100, unit="%"):
    if not np.isfinite(x["median"]):
        return "비교할 난방량 부족"
    return f"{_n(-x['median'] * scale)}{unit}(범위 {_n(-x['p95'] * scale)}–{_n(-x['p5'] * scale)}{unit})"


def render(out: dict) -> str:
    c = out["cards"]
    h = out["home"]
    pos = {"mid": "중간층", "top": "최상층", "low_ground": "1층(아래 주차장·창고)", "low_pilotis": "1층(필로티 위)"}
    lines = [f"### {h['area']:.0f}㎡, {h['year']}년 승인 기준, {pos[h['position']]}"
             f"{', 발코니 확장' if h['extended'] else ', 발코니 비확장'}", ""]
    a = c["away_days"]
    obs = a["effect"]
    lines.append(f"- **하루 이상 비운 날** [{a['evidence']}] 마곡에서 부재로 추정한 날의 난방량은 예상보다 "
                 f"{-obs['median'] * 100:.0f}% 적었습니다(90% 신뢰구간 {-obs['p95'] * 100:.0f}–"
                 f"{-obs['p5'] * 100:.0f}%). 난방을 껐는지는 알 수 없습니다.")
    d = c["day_away"]
    if out["household"]["mode"] != "weekday_day_off":
        lines.append(f"- **평일 낮(9–18시) 난방 절감률** [{d['evidence']}] 10℃ 설정 {_r(d['off'])}, "
                     f"2.5℃ 낮춤 {_r(d['setback'])}. 음수는 난방 증가입니다.")
    sp = c["setpoint"]
    lines.append(f"- **설정온도 1도 낮추기** [{sp['evidence']}] 건물 전체가 함께 낮출 때 절감률 {_r(sp['building'])}. "
                 "우리 집만 바꿀 때의 효과는 확인되지 않았습니다.")
    cr = c["close_room"]
    if cr["applicable"]:
        lines.append(f"- **작은 방 하나 더 잠그기** [{cr['evidence']}] 절감률 {_r(cr['effect'])}.")
    v = c["ventilation"]
    if v["applicable"]:
        use = out["household"]["vent_use"]
        if use == 0:
            lines.append("- **환기장치** 이미 사용하지 않아 추가 절감이 없습니다.")
        else:
            baseline = "하루 8시간 가동 예시" if use is None else f"하루 {use * 24:g}시간 가동"
            delta = v["regular_vs_off"] if use is None else v["current_vs_off"]
            lines.append(f"- **환기장치** [{v['evidence']}] {baseline} 대비 미가동 시 난방 절감률 "
                         f"{_r(delta)}. 공기질 변화는 별도로 확인하세요.")
    wd = c["windows"]
    if wd["applicable"]:
        premise = "나머지 창" if wd.get("start") == "balcony" else "원래 창"
        lines.append(f"- **{premise} 교체** [{wd['evidence']}] 절감률 {_r(wd['effect'])}.")
    cm = c["compare"]["vs_mid"]
    ratios = [f"{pos[k]} {q['median']:.1f}배" for k, q in cm.items() if np.isfinite(q["median"])]
    if ratios:
        lines.append(f"- **중간층 대비** [{c['compare']['evidence']}] " + ", ".join(ratios))
    # no total kWh/m2 line: out of range in the Magok check, so v1 says % only (docs/model-spec-v1.md §6)
    return "\n".join(lines)


EXAMPLES = [
    (s.Home(84.0, 2009, "mid"), s.Household()),
    (s.Home(59.0, 1990, "top", extended=False), s.Household(people=2, comfort="warm")),
    (s.Home(84.0, 2020, "low_ground"), s.Household(people=4, vent_use=VENT_REGULAR, closed_rooms=0)),
]


def main() -> None:
    w = s.weather()
    outs = [compute(h, hh, w=w) for h, hh in EXAMPLES]
    s.ART.mkdir(exist_ok=True)
    (s.ART / "answer-cards-v1.json").write_text(json.dumps(outs, indent=1, ensure_ascii=False, default=float))
    md = "\n\n".join(render(o) for o in outs)
    (s.ART / "answer-cards-v1.md").write_text(md + "\n")
    print(md)


if __name__ == "__main__":
    main()
