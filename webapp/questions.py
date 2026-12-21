"""Question catalogue: one source for the form, the defaults shown to the user and the follow-up list.

Choices, defaults and grades follow docs/model-spec-v1.md §3 (heating) and docs/iaq-spec-v0.md §3 (air).
The value "" always means "not answered": the engine then draws from the population default.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

UNKNOWN = ""


@dataclass(frozen=True)
class Option:
    value: str
    label: str
    note: str = ""


@dataclass(frozen=True)
class Question:
    key: str
    step: str  # "home" | "heat" | "air"
    title: str
    options: tuple[Option, ...]
    hint: str = ""
    default_text: str = ""  # what the engine assumes when unanswered
    grade: str = ""  # evidence grade of that default (A-D)
    why: str = ""  # what the answer changes
    priority: bool = False  # weakly supported default
    required: bool = False
    initial: str = UNKNOWN
    unknown_label: str = "모름 · 건너뛰기"
    widget: str = "choices"  # "choices" | "select" | "year"
    applies: dict = field(default_factory=dict)  # shown only when another answer matches, e.g. {"position": (...)}
    legacy: tuple[str, ...] = ()  # values no longer offered but still accepted from saved answers

    @property
    def essential(self) -> bool:
        """Shown under "꼭 필요해요": the result is not about this home without it."""
        return self.required

    @property
    def values(self) -> set[str]:
        vals = {o.value for o in self.options} | set(self.legacy)
        return vals if self.required else vals | {UNKNOWN}


NON_ROOM_TEMPERATURE = ("timer", "water", "none")  # no air setpoint to compare

STEPS = (
    ("home", "우리 집", "연식, 층, 면적은 결과를 가장 크게 가릅니다."),
    ("heat", "난방 습관", "답하지 않은 항목은 조사와 가정에 따른 기본값으로 계산합니다."),
    ("air", "공기질 습관", "잠, 요리, 환기 습관에 따라 실내 공기가 달라집니다."),
)

ERA_OPTIONS = (
    Option("1990", "1987–2000년 승인", "대략 1990–2003년 준공. 외벽 0.58, 금속 이중창"),
    Option("2003", "2001년–2006년 1월 승인", "외벽 0.47"),
    Option("2006", "2006년 2월–2008년 7월 승인", "외벽 0.47, 환기장치가 있다고 가정"),
    Option("2009", "2008년 8월–2011년 1월 승인", "대략 2011–2014년 준공. 환기장치가 있다고 가정"),
    Option("2012", "2011년 2월–2013년 8월 승인", "대략 2013–2016년 준공. 외벽 0.36"),
    Option("2015", "2013년 9월–2016년 6월 승인", "대략 2016–2019년 준공. 외벽 0.27"),
    Option("2017", "2016년 7월–2018년 8월 승인", "대략 2018–2021년 준공. 외벽 0.21"),
    Option("2020", "2018년 9월 이후 승인", "대략 2021년 이후 준공. 외벽 0.17"),
)

QUESTIONS: tuple[Question, ...] = (
    # ---------------------------------------------------------------- home
    Question(
        "built", "home", "언제 준공(입주)했나요?", (), required=True, widget="year",
        hint="연도만 알아도 돼요. 단지를 찾으면 자동으로 채워져요.",
        why="단열 기준은 사업계획승인 시기로 정해져서, 준공에서 약 3년을 빼서 추정해요.",
        grade="A",
    ),
    Question(
        "area", "home", "전용면적은요?",
        (Option("59", "59㎡", "옛 24–25평형"), Option("84", "84㎡", "옛 32–34평형")),
        required=True, hint="v1은 LH 표준평면 두 가지만 계산합니다.", grade="A",
    ),
    Question(
        "position", "home", "몇 층인가요?",
        (Option("mid", "중간층"), Option("top", "최상층", "지붕과 맞닿음"),
         Option("low_ground", "1층", "아래가 주차장·창고"), Option("low_pilotis", "1층", "아래가 필로티(빈 공간)")),
        required=True, why="지붕과 아래 공간에 따라 열이 빠져나가는 양이 달라져요.", grade="A",
    ),
    Question(
        "end_unit", "home", "옆 세대 없이 측면이 바깥에 닿는 끝 세대인가요?",
        (Option("no", "아니요", "가운데 라인"), Option("yes", "예", "측세대")),
        required=True, grade="A",
    ),
    Question(
        "extended", "home", "발코니를 확장했나요?",
        (Option("yes", "확장"), Option("no", "확장 안 함", "발코니 창 + 안쪽 창")),
        default_text="2008년 8월 이후 승인은 확장, 그 전은 비확장", grade="D",
        why="남쪽 창이 바깥에 바로 닿는지가 바뀝니다.",
    ),
    Question(
        "window_replaced", "home", "창(샷시)을 바꿨나요?",
        (Option("full", "전부 바꿨음", "방·거실·발코니 창 모두"), Option("balcony", "발코니 창만 바꿨음", "거실 발코니 샷시"),
         Option("no", "원래 창")),
        # model-spec-v1.1 §10.2 (switched on alone, 2026-12-11): "모름" for 1987.7-2000.12 approvals = the 2002
        # KIER/KICT survey mix by size (about 10 % original); "yes" = the v1.0 answer "바꿨음" (survey mix of full/balcony)
        default_text="1987–2000년 승인은 조사 비율로 섞음(원래 창 약 10%), 그 뒤는 원래 창", grade="C",
        hint="2008년 7월까지 승인된 단지에서만 결과가 달라져요. 원래 창인지 모르면 교체 효과는 참고용으로만 보여드려요.",
        why="기존 창의 종류에 따라 교체 효과와 겨울 난방 계산이 달라져요.", legacy=("yes",),
    ),
    Question(
        "heating", "home", "난방 방식은요?",
        (Option("individual", "개별난방", "집에 가스보일러"), Option("district", "지역난방", "열 공급 회사"),
         Option("central", "중앙난방", "단지 보일러실")),
        hint="단지를 찾으면 자동으로 채워져요.",
        default_text="집에서 온도를 정할 수 있다고 가정해요", grade="D",
        why="중앙난방이면 집에서 할 수 없는 카드를 빼요. 요금 설명도 방식마다 달라요. 계산 숫자는 바뀌지 않아요.",
    ),
    Question(
        "era", "home", "사업계획승인 시기를 알면 고르세요", ERA_OPTIONS, widget="select",
        unknown_label="모름 · 준공 연도로 추정",
        hint="단열 기준이 바뀐 시점이에요. 분양 공고나 건축물대장의 허가일로 알 수 있어요.",
        default_text="준공 연도에서 3년을 뺀 시기", grade="C",
        why="준공 연도가 기준이 바뀐 시점 근처면, 승인 시기를 알 때 결과가 정확해져요.",
    ),
    # ---------------------------------------------------------------- heating
    Question(
        "comfort", "heat", "평소 난방을 어떻게 설정하나요?",
        (Option("cool", "선선하게", "20–22℃"), Option("normal", "보통", "22–23.5℃"),
         Option("warm", "따뜻하게", "23.5–25℃"), Option("water", "온돌·난방수 온도"),
         Option("timer", "예약·시간 중심"), Option("none", "직접 정하지 않아요")),
        default_text="평균 22.5℃, 표준편차 1.8℃로 가정", grade="C",
        hint="온도는 조절기에 설정한 실내 온도예요. 온돌·예약 등은 기본 분포로 계산하고 실내 설정온도 비교를 빼요.",
        why="실내 온도 조절 여부에 따라 비교할 수 있는 난방 습관이 달라져요.",
    ),
    Question(
        "vent", "heat", "환기장치(전열교환기)를 켜나요?",
        (Option("absent", "장치가 없다"), Option("never", "있지만 안 켠다"),
         Option("short", "하루 1–3시간"), Option("long", "하루 8시간 이상")),
        default_text="2006년 2월부터 승인된 단지는 설치로 가정하고, 안 켬 50%, 1–3시간 30%, 8시간 이상 20%로 계산", grade="D",
        hint="설치 여부를 아시면 연식보다 이 답을 우선해요.",
        why="설치 여부와 사용 시간이 난방열과 아침 안방 CO₂ 계산에 함께 들어가요.",
    ),
    Question(
        "room_control", "heat", "방마다 난방을 따로 끌 수 있나요?",
        (Option("yes", "가능해요", "조절기나 밸브가 있어요"), Option("no", "어려워요")),
        default_text="가능하다고 가정하고 조건을 표시해요", grade="D", priority=True,
        why="같은 난방 방식에서도 방별 조절 여부가 달라요. 조절하기 어려우면 추가로 잠그는 비교를 빼요. 잠근 방 수를 모르면 0개로 둬요.",
    ),
    Question(
        "closed_rooms", "heat", "평소 난방을 끄고 지내는 방은 몇 개인가요?",
        (Option("0", "없음"), Option("1", "1개"), Option("2", "2개")),
        default_text="없음 70%, 1개 20%, 2개 10%", grade="D", priority=True,
        why="작은 방부터 순서대로 잠근다고 가정해요. 이미 두 방을 잠근 경우에는 추가 비교를 빼요.",
    ),
    Question(
        "mode", "heat", "평일 낮에 집이 비면 난방을 어떻게 하나요?",
        (Option("continuous", "그대로 둔다"), Option("weekday_day_off", "끈다"),
         Option("weekday_day_setback", "2–3℃ 낮춘다")),
        default_text="그대로 60%, 끈다 25%, 낮춘다 15%", grade="D", priority=True,
        why="이미 낮에 끄고 있다면 같은 행동을 다시 제안하지 않아요.",
    ),
    Question(
        "people", "heat", "식구는 몇 명인가요?",
        tuple(Option(str(i), f"{i}명" if i < 5 else "5명 이상") for i in range(1, 6)),
        default_text="2022 인구주택총조사 분포(평균 2.57명)", grade="A",
    ),
    Question(
        "curtain", "heat", "낮에 남쪽 창의 커튼이나 블라인드를 치나요?",
        (Option("yes", "친다"), Option("no", "안 친다")),
        default_text="일사 투과 0.75–1.0 사이", grade="D", priority=True,
        why="낮 햇볕이 얼마나 들어오는지가 바뀝니다.",
    ),
    # ---------------------------------------------------------------- air
    Question(
        "master_sleepers", "air", "안방에서 몇 명이 자나요?",
        (Option("1", "1명"), Option("2", "2명"), Option("3", "3명 이상", "아이 포함")),
        default_text="1인 가구는 1명, 그 외에는 2명", grade="D",
        why="자는 동안 안방에서 호흡하는 사람 수에 따라 아침 CO₂가 달라져요.",
    ),
    Question(
        "door", "air", "잘 때 방문을 닫나요?",
        (Option("closed", "닫는다"), Option("open", "연다", "조금 여는 것 포함")),
        default_text="닫는다(비율 근거 없음)", grade="D", priority=True,
        why="방문이 닫혔는지에 따라 아침 CO₂가 1,000ppm을 넘는지가 갈립니다.",
    ),
    Question(
        "airing", "air", "창을 하루에 몇 번, 얼마나 여나요?",
        (Option("0x0", "안 연다"), Option("1x10", "1번, 10분"), Option("2x10", "2번, 10분씩"),
         Option("1x30", "1번, 30분"), Option("2x30", "2번 이상, 30분씩")),
        default_text="1번 50%, 2번 31% … 20분 미만 43% (봄 설문)", grade="A",
        hint="설문은 겨울이 아니라서, 겨울에는 이보다 덜 열 가능성이 있습니다.",
    ),
    Question(
        "stove", "air", "가스레인지인가요, 인덕션인가요?",
        (Option("gas", "가스레인지"), Option("induction", "인덕션·전기")),
        default_text="가스 64% (2016)", grade="A",
        why="가스 연소와 사람의 호흡이 저녁 거실 CO₂에 함께 영향을 줘요.",
    ),
    Question(
        "hood", "air", "요리할 때 후드를 켜나요?",
        (Option("always", "항상"), Option("sometimes", "가끔"), Option("never", "안 켠다")),
        default_text="항상 67%, 가끔 29%, 안 켬 4%", grade="A",
    ),
    Question(
        "grill", "air", "집에서 생선이나 고기를 굽는 날은 일주일에 며칠인가요?",
        (Option("0", "거의 안 함"), Option("1", "주 1–2일"), Option("3", "주 3일 이상")),
        default_text="주 0–3일 사이(근거 없음)", grade="D", priority=True,
        why="구이는 다른 요리보다 미세먼지를 수 배 더 냅니다.",
    ),
    Question(
        "laundry", "air", "빨래를 집 안에서 말리나요?",
        (Option("yes", "예"), Option("no", "아니요", "건조기 사용 등")),
        default_text="예 58% (건조기 없는 비율)", grade="C",
    ),
    Question(
        "humidifier", "air", "가습기를 쓰나요?",
        (Option("yes", "예"), Option("no", "아니요")),
        default_text="예 33% (2011)", grade="A",
    ),
    # ---------------------------------------------------------------- plan (docs/model-spec-v1.1.md §2): answered on
    # the result page's drawing, not in the wizard. They draw the home and pick the windows to open; the heating and
    # air numbers do not use them yet.
    Question(
        "facing", "plan", "거실 창이 어느 쪽을 보나요?",
        tuple(Option(k, v) for k, v in (("S", "남"), ("SE", "남동"), ("SW", "남서"), ("E", "동"), ("W", "서"),
                                        ("NE", "북동"), ("NW", "북서"), ("N", "북"))),
        default_text="남향", grade="D",
    ),
    Question(
        "bays", "plan", "거실 창과 같은 쪽에 방이 몇 개 있나요?",
        (Option("2", "1개", "거실 + 방 1개"), Option("3", "2개", "거실 + 방 2개"), Option("4", "3개", "거실 + 방 3개")),
        default_text="3개(LH 표준평면)", grade="C",
    ),
    Question(
        "master", "plan", "안방은 대략 몇 평인가요?",
        (Option("3", "3평"), Option("4", "4평"), Option("5", "5평 이상")),
        default_text="LH 표준평면 비율", grade="C",
    ),
    # ---------------------------------------------------------------- asked on the result page, central heating only
    # (webapp/scope.py). Decides which heating cards apply; the numbers do not use it.
    Question(
        "control", "result", "집에서 난방 온도를 정할 수 있나요?",
        (Option("thermostat", "온도조절기가 있어요"), Option("valve", "밸브만 있어요", "온도는 단지가 정함")),
        default_text="온도조절기가 있다고 보고, 카드에 참고를 달아요", grade="D",
    ),
)
PLAN_KEYS = tuple(q.key for q in QUESTIONS if q.step == "plan")
RESULT_KEYS = tuple(q.key for q in QUESTIONS if q.step == "result")

BY_KEY = {q.key: q for q in QUESTIONS}


def for_step(step: str) -> list[Question]:
    return [q for q in QUESTIONS if q.step == step]


def label_of(key: str, value: str) -> str:
    q = BY_KEY[key]
    for o in q.options:
        if o.value == value:
            return o.label + (f" ({o.note})" if o.note and key == "position" else "")
    return "모름"


# ---------------------------------------------------------------- completion year → approval era
GRADE_TEXT = {"A": "통계·법령 근거", "B": "해외 문헌", "C": "근거 값에서 계산", "D": "근거 없는 가정"}
ERA_START = (  # (first approval date of the era, era key); docs/model-spec-v1.md §2.1
    (dt.date(2018, 9, 1), "2020"), (dt.date(2016, 7, 1), "2017"), (dt.date(2013, 9, 1), "2015"),
    (dt.date(2011, 2, 1), "2012"), (dt.date(2008, 8, 1), "2009"), (dt.date(2006, 2, 1), "2006"),
    (dt.date(2001, 1, 1), "2003"),
)
APPROVAL_LAG_DAYS = 3 * 365  # completion − approval: typically 2.5–3.5 years (assumption, grade C)
EDGE_DAYS = 183  # an approval estimate this close to a rule change could be either era
BUILT_RE = re.compile(r"^(\d{4})(?:-(\d{1,2}))?$")


def parse_built(v: str) -> dt.date | None:
    """"2014" or "2014-03" → a date (mid-year when only the year is known). None if malformed."""
    m = BUILT_RE.match(v.strip())
    if not m:
        return None
    year, month = int(m[1]), int(m[2] or 7)
    if not (1960 <= year <= dt.date.today().year + 3 and 1 <= month <= 12):
        return None
    return dt.date(year, month, 1)


def era_of_approval(d: dt.date) -> str:
    for start, key in ERA_START:
        if d >= start:
            return key
    return "1990"


def era_from_built(built: dt.date) -> dict:
    """Estimated approval era, and whether the estimate sits within half a year of a rule change."""
    approval = built - dt.timedelta(days=APPROVAL_LAG_DAYS)
    era = era_of_approval(approval)
    edge = {era_of_approval(approval - dt.timedelta(days=EDGE_DAYS)),
            era_of_approval(approval + dt.timedelta(days=EDGE_DAYS))} != {era}
    return dict(era=era, approval_year=approval.year, edge=edge, pre_1987=approval.year < 1987)


def era_label(era: str) -> str:
    return next(o.label for o in ERA_OPTIONS if o.value == era)
