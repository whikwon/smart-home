"""Where the v1 numbers do not fit a home: heating systems the household cannot control, and homes unlike the
reference plan. The engines do not change; this only decides which cards apply and what the page says about fit.

Rules: docs/webapp-design.md "2026-12-07 범위 제한". The reference plan is docs/model-spec-v1.md §6 item 6 (LH standard
plan, slab block, stair-core access, south facing, 4 bays).
"""

from __future__ import annotations

from .questions import UNKNOWN, era_from_built, label_of, parse_built
from .registry import plan_of

HEATING_OF_KAPT = {"개별난방": "individual", "지역난방": "district", "중앙난방": "central"}  # K-apt codeHeatNm; 기타 → unknown

# Cards that assume the household sets its own temperature (thermostat). Valve-only homes cannot do these.
NEEDS_THERMOSTAT = ("setpoint", "day-away")
OFF_SOUTH = ("E", "W", "NE", "NW", "N")  # more than 45° away from the south-facing reference plan
TEMPLATE_BAYS = {"slab59_3bay": 3, "slab59_2bay": 2}  # drawn plans (webapp/floorplan.py) with fewer than 4 bays


def heating_from_kapt(text: str) -> str:
    return HEATING_OF_KAPT.get(text, UNKNOWN)


def control(a: dict) -> str:
    """How the household controls heat: "own" (individual, district, unknown system, or a central home with a
    thermostat), "valve" (central, valves only) or "ask" (central, not answered yet)."""
    if a.get("heating") != "central":
        return "own"
    return {"thermostat": "own", "valve": "valve"}.get(a.get("control", UNKNOWN), "ask")


CENTRAL_ASK = "중앙난방은 단지가 공급 시간과 온도를 정해요. 집에 온도조절기가 있을 때의 숫자예요."
VALVE_AWAY = "밸브를 잠가 끄는 경우예요. 실측은 온도조절기가 있는 지역난방 단지 값이에요."
VALVE_NA = "밸브만 있어 해당 없어요"

BILL = {
    "individual": "방에 들어간 난방열 기준이에요. 가스 요금에는 온수와 요리도 들어 있어서, 요금은 이보다 덜 줄어요.",
    "district": "방에 들어간 난방열 기준이에요. 단지가 난방비 일부를 면적으로 나누면, 우리 집 요금은 이보다 덜 줄어요.",
    "central": "방에 들어간 난방열 기준이에요. 단지가 난방비 일부를 면적으로 나누면, 우리 집 요금은 이보다 덜 줄어요.",
}
BILL_DEFAULT = "요금이 아니라 방에 들어간 난방열 기준이에요."


def bill_note(a: dict) -> str:
    return BILL.get(a.get("heating", UNKNOWN), BILL_DEFAULT)


def fit_notes(a: dict, hall: str = "", template: str = "") -> list[str]:
    """Ways this home differs from the plan the numbers were computed on. hall: K-apt 복도유형 of the picked complex;
    template: the starting shape of the household's drawn plan ("" when not drawn)."""
    notes = []
    built = parse_built(a.get("built", "")) if a.get("built") else None
    if a.get("area_m2"):
        area = float(a["area_m2"])
        plan, inside = plan_of(area)
        if not inside or plan != a.get("area"):
            notes.append(f"전용 {area:.1f}㎡인데, {a.get('area') or plan}㎡ 집으로 계산했어요.")
    if a.get("era_from") == "built" and built and era_from_built(built)["pre_1987"]:
        notes.append("1987년 이전 단지라 그 뒤 기준(1987–2000년)으로 계산했어요.")
    if template == "corridor" or (hall == "복도식" and not template):  # a drawn slab plan overrides the K-apt type
        notes.append("복도식 아파트라 복도 쪽 벽과 창이 계산과 달라요.")
    if template == "tower_corner" or (a.get("shape") == "tower" and not template):
        notes.append("탑상형(타워형) 아파트라 모양이 계산과 달라요.")
    if a.get("facing", UNKNOWN) in OFF_SOUTH:
        notes.append(f"거실 창이 {label_of('facing', a['facing'])}쪽이라 햇볕 효과가 계산(남향)과 달라요.")
    bays = TEMPLATE_BAYS.get(template) or (int(a["bays"]) if not template and a.get("bays") in ("2", "3") else 0)
    if bays:
        notes.append(f"거실 쪽 방이 {bays - 1}개라 계산(3개)과 달라요.")
    return notes
