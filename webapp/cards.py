"""Engine output → card view models (numbers, ranges, verdicts, evidence chips, wording).

Wording rules: docs/answer-cards-v1.md (heating) and docs/iaq-spec-v0.md §0, §7 (air: recommend only when the whole
5-95% range sits on one side of the threshold). Every number travels with its range and its evidence chip.
"""

from __future__ import annotations

import math

from . import scope
from .questions import BY_KEY, UNKNOWN

CO2_LIMIT = 1000.0  # ppm, multi-use facility standard used as a reference (no legal limit for homes)
PM_LIMIT = 35.0  # ug/m3, "다" group standard from 2026
MOULD_RH = 80.0  # surface RH, ISO 13788

EVIDENCE = {  # chip modifier, short label, long description
    "measured": ("measured", "실측", "계량 자료에서 직접 잰 값"),
    "model-measured": ("model-measured", "모델 + 실측 방향 확인", "모델 값이고, 실측과 방향이 맞음"),
    "model": ("model", "모델 추정", "모델 값만 있고 아직 검증하지 않음"),
    "assumption": ("assumption", "가정(D) 포함", "근거 없는 값이 결과에 들어감"),
    "draft": ("draft", "초안 모델 v0", "공기질 모델은 동결 전 초안"),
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
    if text.startswith("실측"):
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
    now = "지금은 아침마다 권장 기준(1,000ppm)을 넘고" if verdict(before, CO2_LIMIT)["key"] == "over" \
        else "지금은 권장 기준(1,000ppm)을 넘는 날도 있고"
    then = {"under": f"{verb}면 기준 아래로 내려가요", "over": {"켜": "켜도", "열": "열어도"}.get(verb, verb) + " 기준보다 높아요",
            "mixed": f"{verb}면 기준 근처까지 내려가요"}[verdict(after, CO2_LIMIT)["key"]]
    return f"{now}, {then}"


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

    a = c["away_days"]
    eff = saving(a["effect"])
    cards.append(dict(
        id="away-days", title="며칠 집을 비울 때 끄는 게 나아요?",
        answer=f"끈 날은 그날 난방이 약 {n0(eff['median'])}% 줄어요. 돌아온 날 더 쓰는 양은 거의 없어요"
               f"(다음 날 {n0(-a['next_day'] * 100)}% 감소).",
        stat=dict(value=n0(eff["median"]), unit="% 감소", range=f"범위 {span(eff, unit='%')}", note="끈 날 하루 기준"),
        bars=[bar(eff, 0, 100, label="끈 날 감소", unit="%")], chips=evidence_chips(a["evidence"]),
        details=["마곡 2014년 단지 411세대, 1,574 부재일의 계량 자료입니다. 9단지에서도 −54%로 재현됐습니다.",
                 "모델이 아니라 실측값입니다. 모델은 하루 이상 외출의 반응을 잘 맞추지 못해서 쓰지 않았습니다."],
        caveat=" ".join(x for x in ("외출 모드와 완전히 끄기의 차이는 말할 수 없어요. 실측은 두 경우가 섞인 값이에요.",
                                    scope.VALVE_AWAY if ctl == "valve" else ask) if x),
        scope="비우는 날마다", **short("며칠 비울 땐 끄기", "비운 날 하루 난방", eff["median"])))

    d = c["day_away"]
    if ctl == "valve":
        cards.append(_not_here("day-away", "출근할 때 꺼야 해요, 켜둬야 해요?", "출근할 때 끄기"))
    elif ok(d["off"]):
        off, sb = saving(d["off"]), saving(d["setback"])
        cards.append(dict(
            id="day-away", title="출근할 때 꺼야 해요, 켜둬야 해요?",
            answer=f"평일 낮(9–18시)에 끄면 겨울 난방이 약 {n0(off['median'])}% 줄어요. "
                   f"2–3℃만 낮추면 약 {n0(sb['median'])}%. 바닥에 열이 남아 있어서 효과가 작아요.",
            stat=dict(value=n0(off["median"]), unit="% 감소", range=f"범위 {span(off, unit='%')}", note="겨울 전체"),
            bars=[bar(off, 0, nice_ceil(max(off["p95"], sb["p95"])), label="끄기", unit="%"),
                  bar(sb, 0, nice_ceil(max(off["p95"], sb["p95"])), label="2–3℃ 낮추기", unit="%")],
            chips=evidence_chips(d["evidence"]),
            details=["평일 9–18시 설정을 10℃(끄기) 또는 2.5℃ 낮춤으로 바꿔 겨울 전체를 다시 계산했습니다.",
                     "마곡에서 낮에 집이 비는 세대의 난방량은 상시 재실 세대와 같거나 4.5% 적었습니다(방향 일치).",
                     f"지금 표본 중 {n0(d['already'] * 100)}%는 이미 낮에 끄거나 낮추는 가구로 뽑혔습니다."],
            caveat=ask, **short("출근할 때 끄기", "겨울 난방", off["median"])))
        ranking.append(("day-away", "평일 낮 끄기", off))

    sp = c["setpoint"]
    if ctl == "valve":
        cards.append(_not_here("setpoint", "설정온도를 1도 낮추면 얼마나 줄어요?", "설정온도 1도 낮추기"))
    else:
        bd = saving(sp["building"])
        lt, lt2 = sp["living_room_t"], sp["living_room_t_after"]
        # Lead with the whole-building saving: it matches the literature and is a floor for "only us" (which can only
        # add heat from the neighbours). The "only us" number is not shown: in the Magok neighbour check the model
        # overstated the coupling to the unit below (docs/magok-neighbour-results.md, rule "모델 과대").
        cards.append(dict(
            id="setpoint", title="설정온도를 1도 낮추면 얼마나 줄어요?",
            answer=f"적어도 약 {n0(bd['median'])}% 줄어요. 건물 전체가 함께 낮출 때의 값이에요. "
                   "우리 집만 낮추면 위아래 이웃에게서 열이 더 들어와서 이보다 더 줄어요.",
            stat=dict(value=n0(bd["median"]), unit="% 감소", range=f"범위 {span(bd, unit='%')}",
                      note="건물 전체가 낮출 때"),
            bars=[bar(bd, 0, nice_ceil(bd["p95"]), label="건물 전체", unit="%")],
            chips=evidence_chips(sp["evidence"]),
            details=[f"거실 겨울 평균 온도는 약 {n1(lt['median'])}℃에서 {n1(lt2['median'])}℃가 됩니다.",
                     "건물 전체 값은 선행연구의 1℃당 8.5%와 같은 크기입니다. 우리 집만 낮출 때의 절감은 이보다 항상 큽니다.",
                     "우리 집만 낮출 때 얼마나 더 주는지는 숫자로 말하지 않아요. 마곡 실측에서 윗집이 난방을 안 할 때의 "
                     "영향은 모델과 맞았지만, 아랫집 쪽 영향은 모델이 실제보다 크게 냈습니다."],
            caveat=" ".join(x for x in ("우리 집만 낮출 때 더 줄어드는 몫은 이웃 열에 기대는 절감이에요.", ask) if x),
            **short("설정온도 1도 낮추기", "겨울 난방 · 우리 집만이면 더 줄어요", bd["median"])))
        ranking.append(("setpoint", "설정온도 1도 낮추기", bd))

    cr = c["close_room"]
    if cr["applicable"] and ok(cr["effect"]):
        e = saving(cr["effect"])
        gap = cr["gap_to_living"]["median"]
        room_t = cr["closed_room_t"]["median"]
        gap_txt = "거실과 거의 차이가 없어요(이웃·옆방 열이 들어와서)" if gap < 0.75 else f"거실보다 {n0(gap)}℃쯤 낮아져요"
        cards.append(dict(
            id="close-room", title="안 쓰는 방 밸브를 잠그면요?",
            answer=f"작은 방 하나를 더 잠그면 약 {n0(e['median'])}% 줄어요. 그 방은 겨울 평균 약 {n0(room_t)}℃로, {gap_txt}.",
            stat=dict(value=n0(e["median"]), unit="% 감소", range=f"범위 {span(e, unit='%')}", note="겨울 전체"),
            bars=[bar(e, 0, nice_ceil(e["p95"]), label="방 하나 더 잠그기", unit="%")],
            chips=evidence_chips(cr["evidence"]),
            details=["작은 침실부터 하나 더 잠근 경우와 비교했습니다.",
                     ("잠근 방에도 지나가는 배관에서 원래 출력의 10–20%가 새어 들어온다고 가정했습니다(근거 D). "
                      "공급을 끊은 거실이 24℃를 유지한 실측(Lee 2014)이 정성적 근거입니다.")],
            **short("안 쓰는 방 밸브 잠그기", "겨울 난방", e["median"])))
        ranking.append(("close-room", "안 쓰는 방 하나 더 잠그기", e))

    v = c["ventilation"]
    vent = None
    if v["applicable"] and ok(v["regular_vs_off"]):
        reg = saving(v["regular_vs_off"])
        vent = dict(regular=reg, current=saving(v["current_vs_off"]) if ok(v["current_vs_off"]) else None)
        cards.append(dict(
            id="ventilation", title="겨울에 환기장치 틀면 손해예요?",
            answer=f"하루 8시간 넘게 켜는 집이 끄면 난방이 약 {n0(reg['median'])}% 줄어요. "
                   "대신 실내 공기는 나빠질 수 있어요('환기' 탭 참고).",
            stat=dict(value=n0(reg["median"]), unit="% 감소", range=f"범위 {span(reg, unit='%')}",
                      note="8시간 이상 → 끄기"),
            bars=[bar(reg, 0, nice_ceil(reg["p95"]), label="8시간 이상 → 끄기", unit="%")],
            chips=evidence_chips(v["evidence"]),
            details=["열교환형 환기장치의 실효 환기량 0.15–0.35회/h(0.5–0.7회/h × 열회수 후 남는 30–50%)를 썼습니다.",
                     "설치 단지 사용률은 47.5%(2011 설문)입니다."],
            caveat="'끄세요'라고 권하지 않아요. 공기질 손해와 함께 봐야 해요.",
            **short("환기장치 덜 켜기", "겨울 난방 · 대신 공기는 나빠져요", reg["median"])))
        if vent["current"] is not None:
            ranking.append(("ventilation", "환기장치 끄기(지금 습관 대비)", vent["current"]))
    else:
        cards.append(dict(id="ventilation", title="겨울에 환기장치 틀면 손해예요?", applicable=False,
                          reason=v.get("reason", "계산할 수 없어요"), **short("환기장치 덜 켜기", "해당 없음")))

    wd = c["windows"]
    if wd["applicable"] and ok(wd["effect"]):
        e = saving(wd["effect"])
        # 1990 era key (approved 1987.7-2000.12): the Seoul district-heating check found the model makes these homes
        # use 2.0x newer ones vs 1.32x measured (docs/seoul-dh-results.md D2a) -> state the original-window premise
        rest = wd.get("start") == "balcony"  # model-spec-v1.1 §10.2: balcony windows already done -> the rest
        orig = out["home"]["year"] == 1990 and not rest
        details = ["바깥에 닿는 창의 열관류율을 교체 창 범위(1.3–2.7)로 바꿨습니다.",
                   "발코니를 확장하지 않은 집은 안쪽 창도 같이 바꾼 것으로 근사했습니다."]
        if rest:
            details[0] = "발코니 창은 이미 바꾼 것으로 두고, 나머지 바깥 창의 열관류율을 교체 창 범위(1.3–2.7)로 바꿨습니다."
        if orig:
            details.append("서울 지역난방 411단지의 2025년 1–2월 난방 요금으로 보면 1990년대 단지는 새 단지의 약 1.5배를 "
                           "썼습니다. 모델은 원래 창이면 2배로 봅니다. 이 %는 원래 창을 기준으로 한 값이라, 이미 창을 바꾼 "
                           "집에는 맞지 않습니다.")
        cards.append(dict(
            id="windows", title="샷시(창) 바꾸면 얼마나 줄어요?",
            answer=("나머지 창도 요즘" if rest else "창이 원래 창일 때, 요즘" if orig else "창을 요즘")
                   + f" 복층 창으로 바꾸면 약 {n0(e['median'])}% 줄어요.",
            stat=dict(value=n0(e["median"]), unit="% 감소", range=f"범위 {span(e, unit='%')}",
                      note="원래 창일 때 · 겨울 전체" if orig else "겨울 전체"),
            bars=[bar(e, 0, nice_ceil(e["p95"]), label="창 교체", unit="%")], chips=evidence_chips(wd["evidence"]),
            details=details,
            caveat="비용 회수 기간은 요금 환산이 아직 없어 말할 수 없어요.",
            **short("창(샷시) 바꾸기", "겨울 난방 · 원래 창일 때" if orig else "겨울 난방", e["median"])))
        ranking.append(("windows", "나머지 창 교체" if rest else "창 교체(원래 창일 때)" if orig else "창 교체", e))
    else:
        cards.append(dict(id="windows", title="샷시(창) 바꾸면 얼마나 줄어요?", applicable=False,
                          reason=wd.get("reason", "계산할 수 없어요"), **short("창(샷시) 바꾸기", "해당 없음")))

    cm = c["compare"]["vs_mid"]
    pos = out["home"]["position"]
    rows = []
    for p in ("mid", "top", "low_ground"):
        q = cm.get(p)
        if ok(q):
            rows.append(dict(name=POSITION[p], value=f"{n1(q['median'])}배", range=span(q, n1, "배"), me=p == pos,
                             bar=bar(q, 0.5, nice_ceil(max(x["p95"] for x in cm.values() if ok(x)), 0.5), fmt=n1,
                                     unit="배", label=POSITION[p])))
    compare = dict(
        id="compare", title="우리 집은 왜 이렇게 많이 나와요?",
        answer="같은 동, 같은 생활에서 위치만 바꾸면 중간층 대비 이만큼 씁니다.", rows=rows,
        chips=[chip("model")],
        details=["최상층 비율은 마곡 실측 범위 안에 들었습니다.", "1층은 모델(약 1.1–1.3배)이 실측(1.50배)보다 낮게 냅니다."],
        caveat="1층은 실제로 더 클 수 있어요." if pos.startswith("low") else "",
        name="층에 따라 다른 난방", sub="중간층과 비교",
        value=next((r["value"] for r in rows if r["me"]), ""))
    # Biggest saving first; questions that do not apply to this home go last.
    cards.sort(key=lambda c: -c.get("effect", -1.0))

    ranking.sort(key=lambda r: -r[2]["median"])  # may be empty: a valve-only home with no other lever
    lo = nice_floor(min((r[2]["p5"] for r in ranking), default=0.0))
    hi = nice_ceil(max((r[2]["p95"] for r in ranking), default=0.0))
    rank_rows = [dict(anchor=a_, name=nm, bar=bar(q, lo, hi, label=nm, unit="%"), value=f"{n0(q['median'])}%",
                      range=span(q, unit="%")) for a_, nm, q in ranking]
    tips = []
    top = next(((a_, nm, q) for a_, nm, q in ranking if a_ != "ventilation"), None)  # the ventilator is a trade-off
    if top:
        premise = (top[0] == "windows" and out["home"]["year"] == 1990  # docs/seoul-dh-results.md D2a
                   and c["windows"].get("start") != "balcony")
        tips.append(dict(kind="heat", href=f"#{top[0]}", title="창 교체" if premise else top[1], tier=tier(top[2]["median"]),
                         detail="겨울 난방 · 원래 창일 때" if premise else "겨울 난방",  # the row shows it as the note below
                         effects=[gain("이번 겨울 난방 에너지를 지금보다", f"{n0(top[2]['median'])}%", "아껴요",
                                       "지금 창이 원래 창일 때의 값이에요" if premise else "")]))
    return dict(cards=cards, compare=compare, ranking=rank_rows, vent=vent, n=out["n"], n_low=out["n_low_base"],
                tips=tips, bill=scope.bill_note(ans),
                control=_control_view(ans))  # no total kWh/m2: out of range in the Magok check, % only (model-spec-v1 §6)


# ---------------------------------------------------------------- air (iaq_v0 metrics)
def _co2_bar(q, label, top, me=False):
    return dict(bar=bar(q, 400, top, kind="air", limit=CO2_LIMIT, label=label, unit="ppm"),
                verdict=verdict(q, CO2_LIMIT), name=label, me=me)


VENT_TEXT = {"never": "안 켬", "short": "하루 1–3시간", "long": "하루 8시간 이상", "": "평균 분포"}


def air_cards(res: dict, answers: dict) -> dict:
    m = res["metrics"]
    out: list[dict] = []
    tradeoffs: list[dict] = []
    tips: list[dict] = []
    door, vent, airing = answers.get("door", ""), answers.get("vent", ""), answers.get("airing", "")
    hood, stove, humid = answers.get("hood", ""), answers.get("stove", ""), answers.get("humidifier", "")
    who = "1p" if answers.get("master_sleepers") == "1" else "2p"
    who_txt = "1명이 잘 때" if who == "1p" else "2명 이상이 잘 때"

    # A. bedroom door at night
    qc, qo = m.get(f"wake_co2_door_closed_{who}"), m.get(f"wake_co2_door_open_{who}")
    if ok(qc) and ok(qo):
        top = nice_ceil(max(qc["p95"], qo["p95"], 1600), 500)
        rows = [_co2_bar(qc, "문 닫고 잘 때", top, door == "closed"), _co2_bar(qo, "문 열고 잘 때", top, door == "open")]
        vc, vo = rows[0]["verdict"]["key"], rows[1]["verdict"]["key"]
        if vc == "over":
            ans = "문을 닫고 자면 아침 안방 CO₂가 1,000ppm을 넘어요. "
        elif vc == "mixed":
            ans = "문을 닫고 자면 아침 안방 CO₂가 1,000ppm을 넘을 수 있어요. 집마다 달라요. "
        else:
            ans = "문을 닫고 자도 아침 안방 CO₂는 1,000ppm 아래예요. "
        ans += {"over": "문을 열어도 넘어요.", "mixed": "문을 열면 내려가지만, 1,000 아래인지는 집마다 달라요.",
                "under": "문을 열면 1,000 아래로 내려가요."}[vo]
        if door != "open" and vc != "under" and qo["median"] < qc["median"]:
            pct = down(qc["median"], qo["median"])
            tips.append(dict(kind="air", href="#door", title="잘 때 안방 문 열어 두기", tier=tier(pct),
                             effects=[gain("아침 안방 CO₂가 닫을 때보다", f"{n0(pct)}%", "줄어 덜 답답해요", co2_note(qc, qo, "열"))]))
        out.append(dict(
            id="door", title="잘 때 안방 문 닫아도 되나요?", answer=ans, rows=rows,
            note=f"환기장치는 지금 습관({VENT_TEXT[vent]}) 그대로예요. 환기장치를 켜고 끈 비교는 '환기' 탭에 있어요.",
            chips=[chip("draft"), chip("assumption")],
            details=[f"안방에 {who_txt}의 아침(기상 시각) CO₂ 중앙값입니다. 환기장치는 지금 습관대로 둡니다.",
                     "닫힌 문 틈으로 오가는 공기 0–30 m³/h는 근거가 없는 값(D)입니다. 이 값이 결론을 가장 크게 좌우합니다.",
                     "1,000ppm은 다중이용시설 기준을 참고한 선입니다. 주택에는 법정 기준이 없습니다."],
            measure="CO₂ 측정기를 안방에 하루 두면 우리 집이 어느 쪽인지 바로 알 수 있어요.",
            name="잘 때 안방 문",
            sub={"over": "닫고 자면 아침 CO₂가 기준을 넘어요", "mixed": "닫고 자면 기준을 넘을 수 있어요",
                 "under": "닫고 자도 괜찮아요"}[vc]))

    # B. ventilator trade-off
    qv0, qv8, hv = m.get("wake_co2_vent_off"), m.get("wake_co2_vent_night"), m.get("heat_vent_night_vs_off")
    if res.get("mech_installed") and ok(qv0) and ok(qv8):
        top = nice_ceil(max(qv0["p95"], qv8["p95"], 1600), 500)
        heat = change(hv) if ok(hv) else None
        tradeoffs.append(dict(
            id="vent-tradeoff", title="환기장치: 난방과 공기", lever="밤 11시부터 8시간 켜기 vs 끄기",
            heat=dict(value=f"{signed(heat['median'])}%", range=span(heat, n0, "%"),
                      bar=bar(heat, nice_floor(heat["p5"], 5), nice_ceil(heat["p95"], 5), label="난방 변화", unit="%"))
            if heat else None,
            rows=[_co2_bar(qv0, "끔", top, vent == "never"), _co2_bar(qv8, "밤 8시간 켬", top, vent == "long")],
            note="아침 안방 CO₂(지금 문 습관 기준)",
            name="자는 동안 환기장치 켜기",
            sub=f"공기는 좋아지고 난방은 {signed(heat['median'])}%" if heat else "아침 안방 CO₂",
            effects=[gain("아침 안방 CO₂가 안 켤 때보다", f"{n0(down(qv0['median'], qv8['median']))}%", "줄어 덜 답답해요")]
            + ([cost("겨울 난방 에너지", f"{n0(abs(heat['median']))}%")] if heat else [])))
        if vent in ("never", "short", "") and verdict(qv0, CO2_LIMIT)["key"] != "under" and qv8["median"] < qv0["median"]:
            pct = down(qv0["median"], qv8["median"])
            # a cost in heat: only a clear case (over the line now, under it after) earns a place on the home
            clear = verdict(qv0, CO2_LIMIT)["key"] == "over" and verdict(qv8, CO2_LIMIT)["key"] == "under"
            tips.append(dict(kind="air", href="#vent-tradeoff", title="잘 때 환기장치(전열교환기) 켜기", tier=tier(pct),
                             home=clear or not heat,
                             effects=[gain("아침 안방 CO₂가 안 켤 때보다", f"{n0(pct)}%", "줄어 덜 답답해요", co2_note(qv0, qv8, "켜"))]
                             + ([cost("겨울 난방 에너지", f"{n0(abs(heat['median']))}%")] if heat else [])))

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
        ans = "구이·볶음을 할 때는 후드를 켜고, 요리 뒤 창을 여세요."
        if len(grill) > 1 and grill[0]["verdict"]["key"] == "over" and grill[1]["verdict"]["key"] == "over":
            ans = ("구이는 후드를 켜도 거실 미세먼지가 기준을 넘어요. 후드를 켜고, 요리 뒤 창을 여세요. "
                   "요리 직후 실내는 수백 µg/㎥라서 바깥이 '나쁨'이어도 여는 쪽이 나아요.")
        if len(grill) > 1 and hood != "always":
            pct = down(grill[0]["q"]["median"], grill[1]["q"]["median"])
            tips.append(dict(kind="air", href="#cooking", title="구이·볶음 때 후드 켜기", tier=tier(pct),
                             effects=[gain("요리할 때 거실 미세먼지가 안 켤 때보다", f"{n0(pct)}%", "줄어요")]))
        elif hood == "always" and mins("grill", "hood_window"):
            tips.append(dict(kind="air", href="#cooking", title="요리 뒤 창 10분 열기",
                             effects=[gain("거실 미세먼지가 높은 시간이",
                                           f"{mins('grill', 'hood_always')} → {mins('grill', 'hood_window')}", "으로 줄어요")]))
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
            sub=("구이는 후드를 켜도 기준을 넘어요. 요리 뒤 창을 여세요"
                 if len(grill) > 1 and grill[1]["verdict"]["key"] == "over" else "후드를 켜면 거실 미세먼지가 크게 줄어요")))

    # E. gas vs induction
    qg, qi = m.get("dinner_co2_peak_gas"), m.get("dinner_co2_peak_induction")
    if ok(qg) and ok(qi):
        top = nice_ceil(max(qg["p95"], qi["p95"], 1600), 500)
        rows = [_co2_bar(qg, "가스레인지", top, stove == "gas"), _co2_bar(qi, "인덕션", top, stove == "induction")]
        out.append(dict(
            id="stove", title="가스레인지는 공기에 얼마나 영향을 주나요?",
            answer=("가스레인지는 저녁 요리만으로 거실 CO₂를 1,000ppm 넘게 올려요."
                    if rows[0]["verdict"]["key"] == "over" else
                    "가스레인지는 저녁 요리 때 거실 CO₂를 인덕션보다 높여요."),
            rows=rows, chips=[chip("draft")],
            details=["저녁 18–20시 거실 CO₂ 최고값입니다. 가스 연소는 kW당 CO₂ 0.100 m³/h(도시가스 조성에서 계산).",
                     "후드가 연소 가스를 얼마나 빨아들이는지는 잰 값이 없어(D) 요리 미세먼지와 같은 범위로 뒀습니다."],
            name="가스레인지와 공기",
            sub=("저녁 요리만으로 거실 CO₂가 기준을 넘어요" if rows[0]["verdict"]["key"] == "over"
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
                    "요리 뒤에는 바깥이 나빠도 창을 여는 쪽이 나아요."),
            rows=rows, chips=[chip("draft")],
            details=["새벽 3–5시 안방(실내 발생 없음)의 실내/바깥 비율입니다.",
                     "바람과 굴뚝 효과에 따른 유입 변화는 모델에 없습니다. 고농도 날은 대개 바람이 약해 조금 과대일 수 있습니다."],
            measure="'나쁨'인 날 우리 집 실내가 기준을 넘는지는 집마다 달라요. 측정기로 확인하는 게 가장 정확해요.",
            name="미세먼지 나쁜 날", sub=f"창을 닫으면 실내는 바깥의 {n0(io['median'] * 100)}%예요"))

    # G. humidifier target
    rows = []
    for v, label in (("humid_off", "가습 안 함"), ("humid_40", "40%까지"), ("humid_50", "50%까지"),
                     ("humid_60", "60%까지")):
        rh, risk, cond = m.get(f"master_rh_{v}"), m.get(f"mould_risk_share_{v}"), m.get(f"condensation_day_share_{v}")
        if ok(rh) and isinstance(risk, (int, float)):
            rows.append(dict(name=label, rh=f"{n0(rh['median'])}%", rh_range=span(rh, unit="%"), rh_mid=rh["median"],
                             risk=f"{n0(risk * 100)}%", risk_raw=risk,
                             cond=f"{n0(cond['median'] * 100)}%" if ok(cond) else "",
                             cond_raw=cond["median"] if ok(cond) else 0.0))
    if rows:
        # safe = few samples at the mould limit AND condensation on cold spots on fewer than 1 day in 10
        safe = [r for r in rows if r["risk_raw"] < 0.05 and r["cond_raw"] < 0.1]
        old = res.get("tdr", [0, 0])[1] > 0.26
        if safe:
            ans = (f"우리 집 연식에서는 '{safe[-1]['name']}'가 한계예요. 그보다 올리면 차가운 모서리나 창에 "
                   "물이 맺히는 날이 크게 늘어요.")
        else:
            ans = "가습을 하지 않아도 차가운 모서리에 곰팡이나 결로 위험이 있는 표본이 있어요."
        # no "이번 겨울" row for humidity: the today card gives the evidenced mould limit (ISO 13788); the
        # condensation share behind "가습 안 함이 한계" rests on a D-grade threshold, so it stays in this card only
        if rows[0]["rh_mid"] < 30:
            ans += f" 가습을 안 하면 안방 평균 습도는 약 {rows[0]['rh']}로 건조한 편이에요."
        out.append(dict(
            id="humidity", title="가습은 몇 %까지 해도 되나요?", answer=ans,
            table=rows, chips=[chip("draft"), chip("assumption")],
            details=[f"모서리 표면 온도는 결로 설계기준의 온도차이비율(TDR {res['tdr'][0]}–{res['tdr'][1]})로 계산했습니다.",
                     "곰팡이 위험: 1월 평균 표면 상대습도 80% 이상(ISO 13788)인 표본 비율입니다.",
                     "결로일: 차가운 곳에 하루 10g 넘게 물이 맺히는 날의 비율(중앙값)입니다. 10g 기준은 근거 없는 값(D)입니다.",
                     "건조 기준 30%도 법정·표준 근거가 없는 참고값(D)입니다.",
                     "2014년 이전 단지의 TDR은 근거 없는 범위(D)입니다." if old else
                     "2014년 이후 500세대 이상 단지는 결로 설계기준 값을 썼습니다."],
            name="가습은 어디까지",
            sub=f"우리 집은 {safe[-1]['name']}가 안전해요" if safe else "가습하지 않아도 곰팡이 위험이 있어요"))
    return dict(cards=out, tradeoffs=tradeoffs, tips=tips)
