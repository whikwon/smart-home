"""Where the v1 numbers do not fit a home: heating systems the household cannot control, and homes unlike the
reference plan. The engines do not change; this only decides which cards apply and what the page says about fit.

Rules: docs/webapp-design.md "2026-12-07 범위 제한". The reference plan is docs/model-spec-v1.md §6 item 6 (LH standard
plan, slab block, stair-core access, south facing, 4 bays).
"""

from __future__ import annotations

from .questions import NON_ROOM_TEMPERATURE, UNKNOWN, era_from_built, label_of, parse_built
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
VALVE_AWAY = "지역난방 단지의 관찰값으로 밸브 조작 효과는 알 수 없어요."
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
    if a.get("comfort") in NON_ROOM_TEMPERATURE:
        notes.append("실내 설정온도를 직접 쓰지 않는 집이에요. 예약 시간이나 난방수 온도를 재현할 수 없어 "
                     "실내 설정온도 기본 분포로 계산하고 온도 조절 비교는 뺐어요.")
    built = parse_built(a.get("built", "")) if a.get("built") else None
    if a.get("area_m2"):
        area = float(a["area_m2"])
        plan, inside = plan_of(area)
        if not inside or plan != a.get("area"):
            notes.append(f"전용 {area:.1f}㎡예요. 계산은 {a.get('area') or plan}㎡ 표준평면으로 했어요.")
    if a.get("era_from") == "built" and built and era_from_built(built)["pre_1987"]:
        notes.append("1987년 이전 승인 단지예요. 그 전 단열 기준은 없어서 1987–2000년 기준으로 계산했어요.")
    if template == "corridor" or (hall == "복도식" and not template):  # a drawn slab plan overrides the K-apt type
        notes.append("복도식이에요. 계산은 계단식 평면이라 복도 쪽 벽과 창이 달라요.")
    if template == "tower_corner" or (a.get("shape") == "tower" and not template):
        notes.append("탑상형이에요. 계산은 판상형 평면 기준이에요.")
    if a.get("facing", UNKNOWN) in OFF_SOUTH:
        notes.append(f"거실 창이 {label_of('facing', a['facing'])}쪽이에요. 계산은 남향 기준이라 햇볕 효과가 달라요.")
    bays = TEMPLATE_BAYS.get(template) or (int(a["bays"]) if not template and a.get("bays") in ("2", "3") else 0)
    if bays:
        notes.append(f"앞쪽 방이 {bays - 1}개({bays}베이)예요. 계산은 4베이 평면 기준이에요.")
    return notes
