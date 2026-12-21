"""Engine output → card view models (numbers, ranges, verdicts, evidence chips, wording).

Wording rules: docs/answer-cards-v1.md (heating) and docs/iaq-spec-v0.md §0, §7 (air: recommend only when the whole
5-95% range sits on one side of the threshold). Every number travels with its range and its evidence chip.
"""

from __future__ import annotations

import math

from . import scope
from .questions import BY_KEY, NON_ROOM_TEMPERATURE, UNKNOWN

CO2_LIMIT = 1000.0  # ppm, multi-use facility standard used as a reference (no legal limit for homes)
PM_LIMIT = 35.0  # ug/m3, "다" group standard from 2026
MOULD_RH = 80.0  # surface RH, ISO 13788

EVIDENCE = {  # chip modifier, short label, long description
    "measured": ("measured", "계량 자료 관찰", "부재를 추정해 비교한 값으로 난방 조작은 확인되지 않음"),
    "model-measured": ("model-measured", "모델 + 실측 방향 확인", "모델 값이고, 실측과 방향이 맞음"),
    "model": ("model", "모델 추정", "모델 값만 있고 아직 검증하지 않음"),
    "assumption": ("assumption", "가정(D) 포함", "근거 없는 값이 결과에 들어감"),
    "draft": ("draft", "공기질 모델 추정", "실제 집에서 검증되지 않은 초안"),
}
VERDICT = {
    "over": ("over", "기준 넘음", "범위 전체가 기준선 위"),
    "mixed": ("mixed", "집마다 다름", "범위가 기준선에 걸침. 측정해 보면 알 수 있음"),
    "under": ("under", "기준 아래", "범위 전체가 기준선 아래"),
}


# ---------------------------------------------------------------- helpers
def ok(q: dict | None) -> bool:
    return bool(q) and all(isinstance(q.get(k), (int, float)) and math.isfinite(q[k]) for k in ("p5", "median", "p95"))


def chip(kind: str) -> dict:
    mod, label, desc = EVIDENCE[kind]
    return dict(mod=mod, label=label, desc=desc)


def evidence_chips(text: str) -> list[dict]:
    """answers_v1 label strings → chips."""
    if text.startswith(("실측", "계량 자료 관찰")):
        chips = [chip("measured")]
    elif "실측과 방향 같음" in text:
        chips = [chip("model-measured")]
    else:
        chips = [chip("model")]
    if "가정(D)" in text:
        chips.append(chip("assumption"))
    return chips


def verdict(q: dict, limit: float) -> dict:
    v = "over" if q["p5"] > limit else "under" if q["p95"] < limit else "mixed"
    mod, label, desc = VERDICT[v]
    return dict(key=v, mod=mod, label=label, desc=desc)


def gain(what: str, amount: str, tail: str, note: str = "") -> dict:
    """What the household gets (▲, green), read as a sentence: what <amount> tail."""
    return dict(way="gain", what=what, amount=amount, tail=tail, note=note)


def cost(what: str, amount: str) -> dict:
    """What it costs them (▼, amber): 대신 what <amount> 더 써요."""
    return dict(way="cost", what=f"대신 {what}", amount=amount, tail="더 써요", note="")


def co2_note(before: dict, after: dict, verb: str) -> str:
    """How stuffy the bedroom is in the morning now and after the change, against the 1,000 ppm line (a % alone
    hides whether it is still over). The tip only exists when `before` is not clearly under the line."""
    now = "현재 습관에서 아침 CO₂ 추정 범위는 참고선(1,000ppm)"
    now += "보다 높아요." if verdict(before, CO2_LIMIT)["key"] == "over" else "을 포함해요."
    then = {"under": f"{verb}면 추정 범위 전체가 참고선 아래로 내려가요",
            "over": {"켜": "켜도", "열": "열어도"}.get(verb, verb) + " 추정 범위 전체가 참고선보다 높아요",
            "mixed": f"{verb}면 추정 범위에 참고선이 포함돼요"}[verdict(after, CO2_LIMIT)["key"]]
    return f"{now} {then}"


def airing_effects(m: dict) -> list[dict]:
    """Opening once a day for 10 minutes against not opening: how long the living room is stuffy, and the heat."""
    none, once, heat = (m.get("living_min_over_1000_airing_none"), m.get("living_min_over_1000_airing_1x10"),
                        m.get("heat_vs_no_airing_airing_1x10"))
    out = []
    if ok(none) and ok(once):
        out.append(gain("거실이 답답한 시간이 하루",
                        f"{n0(none['median'])}분 → {n0(once['median'])}분", "으로 줄어요"))
    if ok(heat):
        out.append(cost("겨울 난방 에너지", f"{n0(abs(change(heat)['median']))}%"))
    return out


def tier(pct: float) -> str:
    """How loud a saving is on screen: 40%+ stands out, under 10% stays quiet."""
    return "hi" if pct >= 40 else "mid" if pct >= 10 else "lo"


def down(before: float, after: float) -> float:
    """before → after as a % decrease (CO2 1,810 → 1,139 = 37)."""
    return (before - after) / before * 100 if before else 0.0


def short(name: str, sub: str, pct: float | None = None, unit: str = "%") -> dict:
    """The one-line row: an action, what it changes, and one number (median)."""
    d = dict(name=name, sub=sub)
    if pct is not None:
        d |= dict(value=f"{n0(pct)}{unit}", tier=tier(pct), effect=pct)
    return d


def saving(q: dict, scale: float = 100.0) -> dict:
    """Engine change (−0.2 = 20% less) → saving in % (positive = less heat)."""
    return dict(p5=-q["p95"] * scale, median=-q["median"] * scale, p95=-q["p5"] * scale)


def change(q: dict, scale: float = 100.0) -> dict:
    return {k: q[k] * scale for k in ("p5", "median", "p95")}


def n0(v: float) -> str:
    r = round(v)
    return f"{r + 0:,}"


def n1(v: float) -> str:
    return f"{v:.1f}"


def span(q: dict, fmt=n0, unit: str = "") -> str:
    return f"{fmt(q['p5'])}–{fmt(q['p95'])}{unit}"


def signed(v: float) -> str:
    r = round(v)
    return f"+{r}" if r > 0 else f"{r + 0}"


def bar(q: dict, lo: float, hi: float, *, kind: str = "heat", limit: float | None = None, log: bool = False,
        fmt=n0, unit: str = "", label: str = "") -> dict:
    """Range-bar view model; positions are % of the track."""
    def f(v):
        return math.log10(max(v, 1e-9)) if log else v

    a, b = f(lo), f(hi)

    def pos(v):
        return round(min(max((f(v) - a) / (b - a) * 100, 0), 100), 2)

    aria = f"{label} 중앙값 {fmt(q['median'])}{unit}, 범위 {span(q, fmt, unit)}"
    if limit is not None:
        aria += f", 기준선 {fmt(limit)}{unit}"
    return dict(lo=pos(q["p5"]), hi=pos(q["p95"]), mid=pos(q["median"]), thr=None if limit is None else pos(limit),
                kind=kind, scale=(fmt(lo) + unit, fmt(hi) + unit), aria=aria, label=label,
                value=fmt(q["median"]) + unit, range=span(q, fmt, unit))


def nice_ceil(v: float, step: float = 10) -> float:
    return max(step, math.ceil(v / step) * step)


def nice_floor(v: float, step: float = 10) -> float:
    return min(0.0, math.floor(v / step) * step)


# ---------------------------------------------------------------- heating (answers_v1)
POSITION = {"mid": "중간층", "top": "최상층", "low_ground": "1층(아래 주차장·창고)", "low_pilotis": "1층(아래 필로티)"}


def _not_here(id_: str, title: str, name: str) -> dict:
    """A card the household cannot act on (valves only, central heating): listed last, no numbers."""
    return dict(id=id_, title=title, applicable=False, reason=scope.VALVE_NA, na=scope.VALVE_NA,
                **short(name, "해당 없음"))


def _control_view(a: dict) -> dict | None:
    """The one question a central-heating home answers on the result page (webapp/scope.py)."""
    if a.get("heating") != "central":
        return None
    q = BY_KEY["control"]
    now = a.get("control", UNKNOWN)
    return dict(title=f"중앙난방 단지예요. {q.title}", key=q.key, answered=now != UNKNOWN,
                hint="답에 따라 집에서 할 수 없는 카드를 빼요.",
                options=[dict(value=o.value, label=o.label, note=o.note, current=o.value == now) for o in q.options])


def heat_cards(out: dict, answers: dict | None = None) -> dict:
    """answers: the household's answers, for which cards apply (webapp/scope.py). The numbers come from `out` only."""
    c = out["cards"]
    ans = answers or {}
    ctl = scope.control(ans)  # "own" | "valve" | "ask"
    ask = scope.CENTRAL_ASK if ctl == "ask" else ""
    cards: list[dict] = []
    ranking: list[tuple[str, str, dict]] = []  # (anchor, name, saving)

    def unavailable(key, name, reason="비교 기준이 되는 난방량이 너무 작아요"):
        cards.append(dict(id=key, title=name, applicable=False, reason=reason, na=reason, **short(name, reason)))

    a = c["away_days"]
    eff = saving(a["effect"])
    cards.append(dict(
        id="away-days", title="하루 이상 집을 비운 날의 난방은 어땠나요?",
        answer=f"마곡에서 집을 비운 것으로 추정한 날에는 난방량이 평소 예상보다 약 {n0(eff['median'])}% 적었어요.",
        stat=dict(value=n0(eff["median"]), unit="% 적음", range=f"90% 신뢰구간 {span(eff, unit='%')}", note="부재일 전체"),
        bars=[bar(eff, 0, 100, label="예상 대비 차이", unit="%")], chips=[chip("measured")],
        caption="점은 전체 관찰값, 띠는 세대 단위로 다시 뽑아 계산한 90% 신뢰구간이에요.",
        details=["마곡 2014년 단지 411세대의 전기·수도·급탕 사용으로 부재를 추정했어요. 총 1,574일을 비교했어요.",
                 "그날 집에 있던 세대의 평균에 각 세대의 평소 사용 배율을 곱해 예상량을 구했어요.",
                 "하루만 비운 경우 30%, 연속 부재 둘째 날부터는 61% 적었어요. 마곡 9단지의 부재일 전체는 54% 적었어요."],
        caveat="난방을 껐는지, 외출 모드를 썼는지는 알 수 없어요. " + (scope.VALVE_AWAY if ctl == "valve" else ask),
        caption_short="적었어요", **short("하루 이상 비운 날", "마곡 관찰 · 그날 예상량 대비", eff["median"])))

    air_control = ans.get("comfort") not in NON_ROOM_TEMPERATURE
    unsupported = "실내 설정온도를 직접 조절하는 집에서만 비교할 수 있어요"
    d = c["day_away"]
    if ctl == "valve":
        cards.append(_not_here("day-away", "평일 낮 난방", "평일 낮 난방"))
    elif not air_control:
        unavailable("day-away", "평일 낮 난방", unsupported)
    elif ans.get("mode") == "weekday_day_off" or out["household"].get("mode") == "weekday_day_off":
        unavailable("day-away", "평일 낮 난방", "이미 평일 낮에 끄고 있어요")
    elif ok(d["off"]) and ok(d["setback"]):
        off, sb = saving(d["off"]), saving(d["setback"])
        lo, hi = nice_floor(min(off["p5"], sb["p5"])), nice_ceil(max(off["p95"], sb["p95"]))
        cards.append(dict(
            id="day-away", title="평일 낮에 난방을 줄이면 어떻게 될까요?",
            answer="평일 9–18시에 설정을 바꾼 모의 계산이에요. 음수는 난방이 늘어난 경우예요.",
            stat=dict(value=n0(off["median"]), unit="% 절감률", range=f"범위 {span(off, unit='%')}", note="10℃ 설정"),
            bars=[bar(off, lo, hi, label="끄기 가정(10℃)", unit="%"),
                  bar(sb, lo, hi, label="2.5℃ 낮추기", unit="%")],
            chips=[chip("model")],
            details=["평일 낮에만 설정을 바꾸고 겨울 전체 난방열을 비교했어요.",
                     f"비교 전부터 낮에 끄거나 낮추는 조건이 {n0(d['already'] * 100)}%였어요."],
            caveat="마곡에서 낮에 집을 비우는 세대의 오후 난방은 모델만큼 줄지 않았어요. 실제 조작 효과는 모릅니다. " + ask,
            **short("평일 낮 난방", "실측과 차이가 있어 참고용으로만 봐주세요")))
        ranking.append(("day-away", "평일 낮 10℃ 가정", off))
    else:
        unavailable("day-away", "평일 낮 난방")

    sp = c["setpoint"]
    bd = saving(sp["building"]) if ok(sp["building"]) else None
    if ctl == "valve":
        cards.append(_not_here("setpoint", "설정온도를 1도 낮추면 얼마나 줄어요?", "설정온도 1도 낮추기"))
    elif not air_control:
        unavailable("setpoint", "설정온도 1도 낮추기", unsupported)
    elif bd is not None:
        cards.append(dict(
            id="setpoint", title="모두가 설정온도를 1도 낮추면요?",
            answer="이웃도 우리 집과 같은 생활을 하고 온도를 함께 1도 낮추는 경우의 겨울 난방열을 계산했어요.",
            stat=dict(value=n0(bd["median"]), unit="% 절감률", range=f"범위 {span(bd, unit='%')}",
                      note="건물 전체가 낮출 때"),
            bars=[bar(bd, nice_floor(bd["p5"]), nice_ceil(bd["p95"]), label="건물 전체", unit="%")],
            chips=evidence_chips(sp["evidence"]),
            details=["우리 집만 낮출 때는 이웃과 오가는 열이 달라져요. 마곡 계량 자료와 비교해 보니 "
                     "모델이 아랫집의 영향을 실제보다 크게 계산했어요."],
            caveat="우리 집만 바꾸면 얼마나 줄어들지는 알 수 없어요. " + ask,
            **short("설정온도 1도 낮추기", "건물 전체가 함께 낮출 때", bd["median"])))
        ranking.append(("setpoint", "건물 전체가 설정온도 1도 낮추기", bd))
    else:
        unavailable("setpoint", "설정온도 1도 낮추기")

    cr = c["close_room"]
    if ans.get("room_control") == "no":
        unavailable("close-room", "안 쓰는 방 밸브 잠그기", "방별 조절이 어려운 집이에요")
    elif cr["applicable"] and ok(cr["effect"]):
        e = saving(cr["effect"])
        room_t = cr["closed_room_t"]["median"]
        cards.append(dict(
            id="close-room", title="안 쓰는 방 밸브를 잠그면요?",
            answer=f"작은 방 하나를 더 잠근 조건에서 그 방의 겨울 평균 온도는 약 {n0(room_t)}℃로 계산됐어요.",
            stat=dict(value=n0(e["median"]), unit="% 절감률", range=f"범위 {span(e, unit='%')}", note="겨울 전체"),
            bars=[bar(e, nice_floor(e["p5"]), nice_ceil(e["p95"]), label="방 하나 더 잠그기", unit="%")],
            chips=evidence_chips(cr["evidence"]),
            details=["작은 침실부터 하나 더 잠글 수 있는 경우만 비교했어요.",
                     "밸브를 잠가도 지나가는 배관에서 원래 출력의 10–20%가 들어온다고 가정했어요. 실측 근거는 부족해요."],
            caveat="방별로 난방을 조절할 수 있을 때의 추정이에요.",
            **short("안 쓰는 방 밸브 잠그기", "방별 조절이 가능할 때 · 배관 열 가정", e["median"])))
        ranking.append(("close-room", "안 쓰는 방 하나 더 잠그기", e))
    else:
        unavailable("close-room", "안 쓰는 방 밸브 잠그기",
                    "이미 두 방을 잠가 추가 비교가 어려워요" if not cr["applicable"] else "비교할 난방량이 부족해요")

    v = c["ventilation"]
    vent = None
    habit = ans.get("vent", "")
    if v["applicable"] and ok(v["regular_vs_off"]):
        reg = saving(v["regular_vs_off"])
        current = saving(v["current_vs_off"]) if ok(v["current_vs_off"]) else None
        vent = dict(regular=reg, current=current)
        live = habit in ("short", "long") and current is not None
        q = current if live else reg
        label = "하루 2시간" if live and habit == "short" else "하루 8시간"
        note = "이미 꺼져 있어요 · 8시간 가동과 비교" if habit == "never" else f"{label} 가동 대비 미가동"
        cards.append(dict(
            id="ventilation", title="환기장치가 난방에 미치는 영향은요?",
            answer=("지금은 꺼져 있어 추가 절감이 없어요. " if habit == "never" else "")
                   + f"{label} 켠 경우를 기준으로 전혀 켜지 않았을 때의 난방열 차이예요.",
            stat=dict(value=n0(q["median"]), unit="% 절감률", range=f"범위 {span(q, unit='%')}", note=label + " 대비"),
            bars=[bar(q, nice_floor(q["p5"]), nice_ceil(q["p95"]), label=label + " 대비 미가동", unit="%")],
            chips=evidence_chips(v["evidence"]),
            details=["열회수 후 남는 환기 열손실을 시간당 0.15–0.35회 환기로 가정했어요.",
                     "하루 1–3시간은 2시간, 8시간 이상은 8시간으로 계산해요."],
            caveat="장치를 끄면 실내 공기가 나빠질 수 있어요. 환기 탭에서 공기질 변화도 함께 확인하세요.",
            **short("환기장치와 난방", note, q["median"] if live else None)))
    else:
        unavailable("ventilation", "환기장치와 난방", v.get("reason", "비교할 난방량이 부족해요"))

    wd = c["windows"]
    if wd["applicable"] and ok(wd["effect"]):
        e = saving(wd["effect"])
        # 1990 era key (approved 1987.7-2000.12): the Seoul district-heating check found the model makes these homes
        # use 2.0x newer ones vs 1.32x measured (docs/seoul-dh-results.md D2a) -> state the original-window premise
        rest = wd.get("start") == "balcony"  # model-spec-v1.1 §10.2: balcony windows already done -> the rest
        unknown = wd.get("start") == "unknown"
        orig = unknown or (out["home"]["year"] == 1990 and not rest)
        details = ["바깥에 닿는 창의 열관류율을 교체 창 범위(1.3–2.7)로 바꿨습니다.",
                   "발코니를 확장하지 않은 집은 안쪽 창도 같이 바꾼 것으로 근사했습니다."]
        if rest:
            details[0] = "발코니 창은 이미 바꾼 것으로 두고, 나머지 바깥 창의 열관류율을 교체 창 범위(1.3–2.7)로 바꿨습니다."
        if orig and out["home"]["year"] == 1990:
            details.append("서울 지역난방 411단지의 2025년 1–2월 난방 요금으로 보면 1990년대 단지는 새 단지의 약 1.5배를 "
                           "썼습니다. 모델은 원래 창이면 2배로 봅니다. 이 %는 원래 창을 기준으로 한 값이라, 이미 창을 바꾼 "
                           "집에는 맞지 않습니다.")
        cards.append(dict(
            id="windows", title="샷시(창) 바꾸면 얼마나 줄어요?",
            answer=("나머지 창도 요즘" if rest else "창이 원래 창일 때, 요즘" if orig else "창을 요즘")
                   + " 복층 창으로 바꾼 조건에서 겨울 난방열을 비교했어요.",
            stat=dict(value=n0(e["median"]), unit="% 절감률", range=f"범위 {span(e, unit='%')}",
                      note="원래 창일 때 · 겨울 전체" if orig else "겨울 전체"),
            bars=[bar(e, nice_floor(e["p5"]), nice_ceil(e["p95"]), label="창 교체", unit="%")],
            chips=evidence_chips(wd["evidence"]),
            details=details,
            caveat=("창 교체 여부를 몰라 원래 창에서 시작하는 예시만 계산했어요. " if unknown else "")
                   + "요금과 비용 회수 기간은 추정하지 않아요.",
            **short("나머지 창 바꾸기" if rest else "창(샷시) 바꾸기",
                    "원래 창일 때의 예시" if unknown else "겨울 난방 · 원래 창일 때" if orig else "겨울 난방",
                    None if unknown else e["median"])))
        if not unknown:
            name = "나머지 창 교체" if rest else "창 교체(원래 창일 때)" if orig else "창 교체"
            ranking.append(("windows", name, e))
    else:
        unavailable("windows", "창(샷시) 바꾸기", wd.get("reason", "비교할 난방량이 부족해요"))

    cm = c["compare"]["vs_mid"]
    pos = out["home"]["position"]
    rows = []
    for p, q in cm.items():
        if ok(q):
            rows.append(dict(name=POSITION[p], value=f"{n1(q['median'])}배", range=span(q, n1, "배"), me=p == pos,
                             bar=bar(q, 0.5, nice_ceil(max(x["p95"] for x in cm.values() if ok(x)), 0.5), fmt=n1,
                                     unit="배", label=POSITION[p])))
    compare = dict(
        id="compare", title="층 위치에 따라 난방량이 어떻게 달라지나요?",
        answer="같은 동, 같은 생활에서 위치만 바꾼 계산이에요." if rows else "중간층의 기준 난방량이 작아 비교하기 어려워요.",
        rows=rows,
        chips=[chip("model")],
        details=["최상층 비율은 마곡 실측 범위 안에 들었습니다.", "1층은 모델(약 1.1–1.3배)이 실측(1.50배)보다 낮게 냅니다."],
        caveat="1층은 실제로 더 클 수 있어요." if pos.startswith("low") else "",
        name="층에 따라 다른 난방", sub="중간층과 비교",
        value=next((r["value"] for r in rows if r["me"]), "비교 어려움"))
    # Keep an index for consumers of the older view model. The page groups scenarios by premise.
    cards.sort(key=lambda card: not card.get("applicable", True))
    groups = [
        ("난방 습관을 바꾼다면", ("setpoint", "close-room", "day-away")),
        ("설비와 창 비교", ("ventilation", "windows")),
        ("마곡 계량 자료에서 본 차이", ("away-days",)),
    ]
    by_id = {card["id"]: card for card in cards}
    sections = [(title, [by_id[key] for key in keys]) for title, keys in groups]
    pair = c.get("room_vs_day")
    uncertain = (ok(pair) and pair["p5"] <= 0 <= pair["p95"]
                 and all(by_id[key].get("applicable", True) for key in ("close-room", "day-away")))
    for key, q in (("setpoint", sp["building"]), ("day-away", d["off"]), ("close-room", cr["effect"]),
                   ("windows", wd.get("effect"))):
        card = by_id[key]
        if card.get("applicable", True) and ok(q) and "n" in q:
            card["details"].append(f"전체 {out['n']}개 조건 중 비교 가능한 {q['n']}개로 계산했어요.")
    for card in cards:
        if card.get("effect") is not None and card["id"] != "away-days":
            card["caption_short"] = "절감률"

    ranking = [item for item in ranking if round(item[2]["median"]) > 0]
    ranking.sort(key=lambda r: -r[2]["median"])  # may be empty: a valve-only home with no other lever
    lo = nice_floor(min((r[2]["p5"] for r in ranking), default=0.0))
    hi = nice_ceil(max((r[2]["p95"] for r in ranking), default=0.0))
    rank_rows = [dict(anchor=a_, name=nm, bar=bar(q, lo, hi, label=nm, unit="%"), value=f"{n0(q['median'])}%",
                      range=span(q, unit="%")) for a_, nm, q in ranking]
    tips = []
    # A collective estimate can be a reference, never a personal saving or a guaranteed minimum.
    if (ctl == "own" and air_control and bd is not None and bd["p5"] > 0 and round(bd["median"]) > 0
            and sp["building"].get("n", out["n"]) == out["n"]):
        tips.append(dict(kind="heat", href="#setpoint", title="설정온도 1도 낮추기",
                         detail="건물 전체가 함께 낮출 때 · 모델 추정", value=f"{n0(bd['median'])}%",
                         tier=tier(bd["median"]), effects=[gain("건물 전체가 함께 낮추면 난방 에너지가",
                         f"{n0(bd['median'])}%", "줄어들 것으로 추정해요", "건물 전체 기준이에요")]))
    return dict(cards=cards, sections=sections, uncertain=uncertain, compare=compare, ranking=rank_rows, vent=vent, n=out["n"], n_low=out["n_low_base"],
                tips=tips, bill=scope.bill_note(ans),
                control=_control_view(ans))  # no total kWh/m2: out of range in the Magok check, % only (model-spec-v1 §6)


# ---------------------------------------------------------------- air (iaq_v0 metrics)
def _co2_bar(q, label, top, me=False):
    return dict(bar=bar(q, 400, top, kind="air", limit=CO2_LIMIT, label=label, unit="ppm"),
                verdict=verdict(q, CO2_LIMIT), name=label, me=me)


VENT_TEXT = {"absent": "장치 없음", "never": "안 켬", "short": "하루 2시간 가정", "long": "하루 8시간 가정",
             "": "설치와 사용 시간 가정"}


def air_cards(res: dict, answers: dict) -> dict:
    m = res["metrics"]
    out: list[dict] = []
    tradeoffs: list[dict] = []
    tips: list[dict] = []
    door, vent, airing = answers.get("door", ""), answers.get("vent", ""), answers.get("airing", "")
    hood, stove = answers.get("hood", ""), answers.get("stove", "")
    # The run already conditions on sleepers. Use every draw, including single-person homes.
    qc, qo = m.get("wake_co2_door_closed"), m.get("wake_co2_door_open")
    vent_text = VENT_TEXT[vent] if res.get("mech_installed") or vent else "연식으로 미설치 가정"
    if ok(qc) and ok(qo):
        top = nice_ceil(max(qc["p95"], qo["p95"], 1600), 500)
        rows = [_co2_bar(qc, "문 닫고 잘 때", top, door == "closed"), _co2_bar(qo, "문 열고 잘 때", top, door == "open")]
        vc, vo = rows[0]["verdict"]["key"], rows[1]["verdict"]["key"]
        if vc == "over":
            ans = "문을 닫고 잘 때 아침 안방 CO₂ 추정 범위가 1,000ppm 위예요. "
        elif vc == "mixed":
            ans = "문을 닫고 자면 아침 안방 CO₂가 1,000ppm을 넘을 수 있어요. 집마다 달라요. "
        else:
            ans = "문을 닫고 자도 아침 안방 CO₂는 1,000ppm 아래예요. "
        ans += {"over": "문을 열어도 넘어요.", "mixed": "문을 열 때도 1,000ppm 아래인지는 집마다 달라요.",
                "under": "문을 열면 1,000 아래로 내려가요."}[vo]
        if door == "closed" and vc == "over" and vo == "under":
            pct = down(qc["median"], qo["median"])
            tips.append(dict(kind="air", href="#door", title="잘 때 안방 문 열어 두기", tier=tier(pct),
                             effects=[gain("아침 안방 CO₂가 닫을 때보다", f"{n0(pct)}%", "줄어 덜 답답해요", co2_note(qc, qo, "열"))]))
        out.append(dict(
            id="door", title="잘 때 안방 문 닫아도 되나요?", answer=ans, rows=rows,
            note=f"환기장치 조건은 두 경우 모두 같아요({vent_text}).",
            chips=[chip("draft"), chip("assumption")],
            details=["안방 기상 시각의 CO₂ 중앙값이에요. 수면 인원 미응답 시 1인 가구는 1명, 나머지는 2명으로 계산해요.",
                     "닫힌 문 틈으로 오가는 공기 0–30 m³/h는 근거가 없는 값(D)입니다. 이 값이 결론을 가장 크게 좌우합니다.",
                     "여기서는 1,000ppm을 비교용 참고선으로 사용해요."],
            measure="CO₂ 측정기를 안방에 하루 두면 우리 집이 어느 쪽인지 바로 알 수 있어요.",
            name="잘 때 안방 문",
            sub={"over": "닫고 자면 아침 CO₂가 기준을 넘어요", "mixed": "닫고 자면 기준을 넘을 수 있어요",
                 "under": "닫고 잘 때 아침 CO₂ 추정 범위가 참고선 아래예요"}[vc]))

    # B. ventilator trade-off
    qv0, qv8, hv = m.get("wake_co2_vent_off"), m.get("wake_co2_vent_night"), m.get("heat_vent_night_vs_off")
    if res.get("mech_installed") and ok(qv0) and ok(qv8):
        current = m.get("wake_co2_base")
        top = nice_ceil(max(qv0["p95"], qv8["p95"], current["p95"] if ok(current) else 0, 1600), 500)
        heat = change(hv) if ok(hv) else None
        vent_rows = [_co2_bar(qv0, "끔", top, vent == "never")]
        if vent == "short" and ok(current):
            vent_rows.append(_co2_bar(current, "2시간 켬", top, True))
        vent_rows.append(_co2_bar(qv8, "밤 8시간 켬", top, vent == "long"))
        vent_effects = [gain("아침 안방 CO₂가 안 켤 때보다", f"{n0(down(qv0['median'], qv8['median']))}%", "줄어요")]
        heat_effects = [cost("미가동 대비 겨울 난방 에너지", f"{n0(abs(heat['median']))}%")] if heat else []
        tradeoffs.append(dict(
            effects=vent_effects + heat_effects,
            id="vent-tradeoff", title="환기장치: 난방과 공기", lever="밤 11시부터 8시간 켜기 vs 끄기",
            heat=dict(value=f"{signed(heat['median'])}%", range=span(heat, n0, "%"),
                      bar=bar(heat, nice_floor(heat["p5"], 5), nice_ceil(heat["p95"], 5), label="난방 변화", unit="%"))
            if heat else None,
            rows=vent_rows,
            note="아침 안방 CO₂ · 난방 변화는 미가동 대비 8시간 가동 기준",
            name="자는 동안 환기장치",
            sub=f"미가동 대비 8시간 가동 시 난방 {signed(heat['median'])}%" if heat else "아침 안방 CO₂"))
        if (vent in ("never", "short") and ok(current) and verdict(current, CO2_LIMIT)["key"] == "over"
                and verdict(qv8, CO2_LIMIT)["key"] == "under"):
            pct = down(current["median"], qv8["median"])
            tips.append(dict(kind="air", href="#vent-tradeoff", title="자는 동안 환기장치 8시간 켜기",
                             effects=[gain("아침 안방 CO₂가 지금 습관보다", f"{n0(pct)}%", "줄어요",
                                           co2_note(current, qv8, "켜"))] + heat_effects,
                             detail="지금 습관 대비 아침 안방 CO₂ 추정치", value=f"{n0(pct)}%", tier=tier(pct)))

    # C. airing
    rows = []
    mine = {"0x0": "airing_none", "1x10": "airing_1x10", "2x10": "airing_2x10"}.get(airing)
    for v, label in (("airing_none", "안 연다"), ("airing_1x10", "1번 10분"), ("airing_2x10", "2번 10분"),
                     ("airing_3x10", "3번 10분")):
        mins, heat = m.get(f"living_min_over_1000_{v}"), m.get(f"heat_vs_no_airing_{v}")
        if ok(mins):
            rows.append(dict(name=label, me=v == mine, minutes=f"{n0(mins['median'])}분", minutes_range=span(mins, unit="분"),
                             heat=f"{signed(change(heat)['median'])}%" if ok(heat) and v != "airing_none" else "기준",
                             heat_range=span(change(heat), unit="%") if ok(heat) and v != "airing_none" else ""))
    if rows:
        tradeoffs.append(dict(
            id="airing-tradeoff", title="창 열기: 난방과 공기", lever="하루 창 여는 횟수(거실·안방, 10분씩)",
            table=rows, note="거실 CO₂가 1,000ppm을 넘는 시간(하루), 난방 변화는 창을 안 여는 경우 대비",
            extra=("30분씩 여는 경우는 표에 따로 없어요. 우리 집 다른 카드에는 지금 습관(30분)이 들어가 있어요."
                   if airing.endswith("x30") else ""),
            name="하루 한 번 10분 창 열기", sub="10분씩 열 때 공기와 난방",
            effects=airing_effects(m)))

    # D. cooking and the hood. The window after cooking does not change the peak, only how long it stays high,
    # so it is a note on the "hood on" row rather than another bar. Boiling stays in the details.
    def mins(cls, v):
        q = m.get(f"pm_min_over35_{cls}_{v}")
        return f"{n0(q['median'])}분" if ok(q) else ""

    peaks = [m[k]["p95"] for k in m if k.startswith("pm_peak_") and ok(m.get(k))]
    groups: dict[str, list] = {}
    if peaks:
        top = 10 ** math.ceil(math.log10(max(peaks + [100])))
        for cls, label in (("grill", "구이"), ("fry", "볶음·튀김")):
            for v, hl in (("hood_never", "후드 안 켬"), ("hood_always", "후드 켬")):
                q = m.get(f"pm_peak_{cls}_{v}")
                if not ok(q):
                    continue
                extra = f"35 넘는 시간 {mins(cls, v)}"
                if v == "hood_always" and mins(cls, "hood_window"):
                    extra += f" → 요리 뒤 창 10분이면 {mins(cls, 'hood_window')}"
                groups.setdefault(label, []).append(dict(
                    name=hl, verdict=verdict(q, PM_LIMIT), minutes=extra, me=hood == v.removeprefix("hood_"), q=q,
                    bar=bar(q, 10, top, kind="air", limit=PM_LIMIT, log=True, label=f"{label} {hl}", unit="µg/㎥")))
    if groups:
        grill = groups.get("구이", [])
        ans = "조리 종류와 후드 사용에 따라 거실 미세먼지 최고값이 달라져요. 창을 열 때는 바깥 농도도 확인하세요."
        if (len(grill) == 2 and hood == "never" and answers.get("grill") not in (None, "", "0")
                and grill[0]["verdict"]["key"] == "over" and grill[1]["verdict"]["key"] != "mixed"
                and grill[1]["q"]["median"] < grill[0]["q"]["median"]):
            pct = down(grill[0]["q"]["median"], grill[1]["q"]["median"])
            tips.append(dict(kind="air", href="#cooking", title="구이 때 후드 켜기",
                             detail="거실 미세먼지 최고값 추정" + (" · 켜도 참고선 초과" if
                                     grill[1]["verdict"]["key"] == "over" else ""),
                             value=f"{n0(pct)}%", tier=tier(pct)))
        boil = m.get("pm_peak_boil_hood_never")
        out.append(dict(
            id="cooking", title="요리할 때 후드와 창문", answer=ans, groups=groups,
            chips=[chip("draft"), chip("model-measured")],
            details=["요리 종류별 하루 최고 거실 PM2.5(중앙값)입니다. 막대는 로그 눈금이고, 빨간 선이 35µg/㎥입니다.",
                     *([f"끓이기만 한 날은 후드 없이도 최고 {n0(boil['median'])}µg/㎥({span(boil)})입니다."]
                       if ok(boil) else []),
                     "국내 시험(66㎡ 단위세대) 최고값 1,130–2,400 µg/㎥, 후드 제거율 88–93%와 방향이 같습니다.",
                     "구이 방출량 상한(삼겹살 배출계수)은 무게 기준을 확인하지 못했습니다."],
            name="요리할 때 후드",
            sub=("구이는 후드를 켜도 최고값이 참고선을 넘어요"
                 if len(grill) > 1 and grill[1]["verdict"]["key"] == "over" else "조리 종류별 미세먼지 최고값 비교")))

    # E. gas vs induction
    qg, qi = m.get("dinner_co2_peak_gas"), m.get("dinner_co2_peak_induction")
    if ok(qg) and ok(qi):
        top = nice_ceil(max(qg["p95"], qi["p95"], 1600), 500)
        rows = [_co2_bar(qg, "가스레인지", top, stove == "gas"), _co2_bar(qi, "인덕션", top, stove == "induction")]
        out.append(dict(
            id="stove", title="가스레인지는 공기에 얼마나 영향을 주나요?",
            answer=("가스레인지를 쓰는 조건에서 저녁 거실 CO₂ 최고값이 1,000ppm을 넘어요. 사람의 호흡도 포함해요."
                    if rows[0]["verdict"]["key"] == "over" else
                    "가스레인지는 저녁 요리 때 거실 CO₂를 인덕션보다 높여요."),
            rows=rows, chips=[chip("draft")],
            details=["저녁 18–20시 거실 CO₂ 최고값입니다. 가스 연소는 kW당 CO₂ 0.100 m³/h(도시가스 조성에서 계산).",
                     "후드가 연소 가스를 얼마나 빨아들이는지는 잰 값이 없어(D) 요리 미세먼지와 같은 범위로 뒀습니다."],
            name="가스레인지와 공기",
            sub=("가스 사용 시 저녁 거실 CO₂ 최고값이 참고선을 넘어요" if rows[0]["verdict"]["key"] == "over"
                 else "인덕션보다 거실 CO₂가 높아요")))

    # F. bad outdoor air days
    io, bad = m.get("pm_io_night"), m.get("pm_bad_night_indoor")
    if ok(io):
        rows = []
        if ok(bad):
            rows.append(dict(name="바깥 '나쁨'인 밤, 창 닫음", verdict=verdict(bad, PM_LIMIT),
                             bar=bar(bad, 0, nice_ceil(max(bad["p95"], 60), 20), kind="air", limit=PM_LIMIT,
                                     label="나쁨인 밤 실내", unit="µg/㎥")))
        out.append(dict(
            id="bad-air", title="미세먼지 나쁜 날 환기해도 되나요?",
            answer=(f"창을 닫아 두면 실내는 바깥의 약 {n0(io['median'] * 100)}%"
                    f"({n0(io['p5'] * 100)}–{n0(io['p95'] * 100)}%)예요. "
                    "실내에서 요리를 하는 시간에는 이 비율을 적용하기 어려워요."),
            rows=rows, chips=[chip("draft")],
            details=["새벽 3–5시 안방(실내 발생 없음)의 실내/바깥 비율입니다.",
                     "바람과 굴뚝 효과에 따른 유입 변화는 모델에 없습니다. 고농도 날은 대개 바람이 약해 조금 과대일 수 있습니다."],
            measure="'나쁨'인 날 우리 집 실내가 기준을 넘는지는 집마다 달라요. 측정기로 확인하는 게 가장 정확해요.",
            name="미세먼지 나쁜 날", ratio=f"{n0(io['median'] * 100)}%", sub=f"창을 닫으면 실내는 바깥의 {n0(io['median'] * 100)}%예요"))

    # G. humidifier target
    rows = []
    for v, label in (("humid_off", "가습 안 함"), ("humid_40", "40%까지"), ("humid_50", "50%까지"),
                     ("humid_60", "60%까지")):
        rh, risk, cond = m.get(f"master_rh_{v}"), m.get(f"mould_risk_share_{v}"), m.get(f"condensation_day_share_{v}")
        if ok(rh) and isinstance(risk, (int, float)):
            rows.append(dict(name=label, key=v, rh=f"{n0(rh['median'])}%", rh_range=span(rh, unit="%"),
                             risk=f"{n0(risk * 100)}%", cond=f"{n0(cond['median'] * 100)}%" if ok(cond) else "자료 없음",
                             cond_range=span(change(cond), unit="%") if ok(cond) else ""))
    if rows:
        old = res.get("tdr", [0, 0])[1] > 0.26
        ans = "같은 습도에서도 벽과 창의 온도에 따라 결로가 달라져요. 아래 범위만으로 안전한 상한을 정할 수 없어요."
        out.append(dict(
            id="humidity", title="가습은 몇 %까지 해도 되나요?", answer=ans,
            table=rows, chips=[chip("draft"), chip("assumption")],
            details=[f"모서리 표면 온도는 결로 설계기준의 온도차이비율(TDR {res['tdr'][0]}–{res['tdr'][1]})로 계산했습니다.",
                     "곰팡이 위험은 1월 안방 평균 표면 상대습도가 80% 이상인 계산 조건의 비율이에요.",
                     "집 전체에서 하루 10g 이상 물이 맺힌 날의 비율이에요. 괄호는 5–95백분위 범위예요. 10g은 가정입니다.",
                     "이 승인 시기에는 표면 온도를 넓은 범위로 가정했어요." if old else
                     "표면 온도는 결로 설계기준을 참고해 계산했어요."],
            name="가습은 어디까지",
            sub="가습 목표별 습도와 결로 발생일 범위"))
    return dict(cards=out, tradeoffs=tradeoffs, tips=tips)
