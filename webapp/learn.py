"""Knowledge pages: why each winter habit matters, with the numbers of one reference home.

The reference home is a run with only the four required answers (habits drawn from the population defaults), so
the pages show the same cards, ranges and evidence chips as a personal result. Explanations stay qualitative; every
number on the page comes from the engine run or from the spec documents the cards already cite.
"""

from __future__ import annotations

from dataclasses import dataclass

REFERENCE = {"era": "2009", "area": "84", "position": "mid", "end_unit": "no"}
REFERENCE_TEXT = "2008년 8월–2011년 1월 승인(대략 2011–2014년 준공) · 84㎡ · 중간층, 생활 습관은 조사와 가정에 따른 기본값"


@dataclass(frozen=True)
class Topic:
    slug: str
    title: str
    lead: str  # one line on the topic list
    body: tuple[str, ...]  # short paragraphs, plain words
    cards: tuple[str, ...]  # card ids from the reference run, in order
    ask: str  # question key to jump to in the form
    fact: str = ""  # template for the list, filled from the reference run (see facts())


TOPICS: tuple[Topic, ...] = (
    Topic(
        "ventilation", "겨울에도 환기해야 하나요?",
        "사람이 내쉬는 CO₂는 창을 닫으면 쌓여요. 환기는 공기를 좋게 하고 난방을 늘려요.",
        (("사람은 숨 쉴 때마다 CO₂를 내요. 겨울에 장치를 끄고 창을 닫으면 틈새로 들어오는 공기만으로는 "
         "환기가 부족할 수 있어요. 식구가 많거나 방이 작을수록 CO₂가 빨리 쌓여요."),
         ("여기서는 사람이 내쉰 공기가 얼마나 쌓이는지 살펴보기 위해 "
         "1,000ppm을 참고선으로 써요. 이 값만으로 다른 오염물질의 농도를 알 수는 없어요."),
         ("환기 방법은 두 가지예요. 열교환형 환기장치가 있는 집은 열을 일부 회수하면서 "
         "바깥 공기를 계속 들여요. 창 열기는 짧은 시간에 많이 바꾸지만 그만큼 열도 많이 나가요."),
         ("그래서 환기는 '난방 몇 % 더'와 'CO₂ 얼마나 덜'을 같이 보고 정해야 해요. 아래 카드는 같은 집에서 두 숫자를 "
         "나란히 계산한 결과예요.")),
        ("vent-tradeoff", "airing-tradeoff", "ventilation"), "vent",
        fact="환기장치를 끄고 자면 아침 안방 CO₂ {vent_off}, 밤에 켜면 {vent_on}",
    ),
    Topic(
        "bedroom", "잘 때 방문을 닫으면 공기는?",
        "밤새 두 사람이 숨 쉬는 작은 방은 CO₂가 가장 빨리 오르는 곳이에요.",
        (("안방은 집에서 작은 편인데, 밤에는 7–8시간 동안 사람이 계속 CO₂를 내요. 문을 닫으면 거실 공기와 섞이지 "
         "않아 아침에 가장 높아져요."),
         ("문을 조금만 열어도 거실의 큰 공기와 섞여서 많이 내려가요. 다만 닫힌 문 틈으로 공기가 얼마나 오가는지는 "
         "잰 값이 없어서(근거 없는 가정), 결과 범위가 넓어요."),
         "그래서 이 질문은 집마다 다를 수 있어요. CO₂ 측정기를 안방에 하루 두면 우리 집이 어느 쪽인지 바로 알 수 있어요."),
        ("door",), "door",
        fact="문 닫고 자면 아침 안방 CO₂ {door_closed}, 열면 {door_open}",
    ),
    Topic(
        "cooking", "요리할 때 미세먼지가 얼마나 생기나요?",
        "굽고 볶을 때 실내 미세먼지는 바깥 '나쁨'의 수십 배까지 올라가요.",
        (("고기나 생선을 구우면 기름 연기에서 아주 작은 입자가 많이 나와요. 국내 시험에서도 요리 직후 실내 미세먼지가 "
         "1,000µg/㎥를 넘었어요. 바깥 '나쁨' 기준(36µg/㎥ 이상)과 비교하면 수십 배예요."),
         ("후드는 연기가 퍼지기 전에 빨아들여서 최고값을 크게 낮춰요. 구이는 후드를 켜도 참고선을 넘을 수 있어요. "
         "아래 표에서 요리 뒤 창을 열었을 때 농도가 높은 시간이 어떻게 변하는지 볼 수 있어요."),
         "가스레인지는 불꽃에서 CO₂와 수증기도 나와요. 그래서 저녁 요리 시간에는 인덕션보다 거실 CO₂가 높아요."),
        ("cooking", "stove"), "hood",
        fact="구이 때 후드를 안 켜면 거실 미세먼지 최고 {grill_peak} (기준 35µg/㎥)",
    ),
    Topic(
        "dust", "미세먼지 나쁜 날 창문은?",
        "창을 닫아도 바깥 미세먼지는 틈으로 조금씩 들어와요. 요리 연기는 그보다 훨씬 진해요.",
        (("창을 닫아 두면 바깥 미세먼지는 틈을 지나며 일부 걸러져서, 실내는 바깥보다 낮게 유지돼요. 아래 카드의 비율이 "
         "그 크기예요."),
         "여기서 비교한 시간은 요리를 하지 않는 새벽이에요. 요리 뒤 창을 열 때는 실내외 농도를 함께 확인하세요.",
         "환기장치 필터도 바깥 미세먼지를 줄여요. 필터 성능과 교체 시기에 따라 효과가 달라요."),
        ("bad-air",), "airing",
        fact="창을 닫으면 실내 미세먼지는 바깥의 약 {pm_io}",
    ),
    Topic(
        "humidity", "가습은 몇 %까지 괜찮나요?",
        "겨울 실내는 건조하지만, 너무 올리면 차가운 모서리에 물이 맺혀요.",
        (("공기가 품을 수 있는 수증기 양은 온도에 따라 달라요. 방 공기는 따뜻해도 바깥에 닿은 벽 모서리나 창틀은 훨씬 "
         "차가워서, 같은 수증기가 그곳에서는 습도 100%가 되어 물로 맺혀요(결로)."),
         ("모서리 표면 습도가 오래 80%를 넘으면 곰팡이가 생기기 쉬워요(ISO 13788). 단열이 약한 오래된 집일수록 모서리가 "
         "차가워서 같은 가습에도 위험이 커요."),
         ("바깥이 추울수록 같은 실내 습도에서도 차가운 표면에 물이 맺히기 쉬워요. "
         "집마다 창틀과 벽의 온도가 달라서 연식만으로 가습 상한을 정하기 어려워요.")),
        ("humidity",), "humidifier",
        fact="가습하지 않을 때 안방 평균 습도 추정값 {humid_off}",
    ),
    Topic(
        "heating", "난방을 줄이려면 무엇부터?",
        "설정온도, 안 쓰는 방, 외출 때 끄기. 효과는 집 연식과 층에 따라 달라요.",
        (("아파트는 위아래 옆집과 벽을 나눠 써서, 우리 집 열의 상당 부분이 이웃에게서 오고 이웃에게로 가요. 그래서 "
         "우리 집만 온도를 낮출 때와 건물 전체가 낮출 때 효과가 달라요."),
         "마곡에서 하루 이상 집을 비운 날에는 난방량이 평소 예상보다 적었어요. 당시 난방 조작은 기록되지 않았어요.",
         "최상층과 1층은 지붕과 바닥으로 열이 더 나가서, 같은 생활에서도 중간층보다 많이 써요."),
        ("setpoint", "day-away", "away-days", "close-room", "compare"), "comfort",
        fact="건물 전체가 설정온도를 1도 낮춘 경우 겨울 난방열 약 {setpoint}% 감소 추정",
    ),
)
BY_SLUG = {t.slug: t for t in TOPICS}


def facts(heat: dict | None, air: dict | None) -> dict[str, str]:
    """Numbers for the topic list, taken from the reference run's view models (missing → no fact line)."""
    f: dict[str, str] = {}
    cards = {c["id"]: c for c in (air or {}).get("cards", [])} | {t["id"]: t for t in (air or {}).get("tradeoffs", [])}
    if heat:
        sp = next((c for c in heat["cards"] if c["id"] == "setpoint"), None)
        if sp and sp.get("stat"):  # a valve-only home has no setpoint numbers
            f["setpoint"] = sp["stat"]["value"]
    if (v := cards.get("vent-tradeoff")) and len(v.get("rows", [])) == 2:
        f["vent_off"], f["vent_on"] = (r["bar"]["value"] for r in v["rows"])
    if (d := cards.get("door")) and len(d.get("rows", [])) == 2:
        f["door_closed"], f["door_open"] = (r["bar"]["value"] for r in d["rows"])
    if (c := cards.get("cooking")) and c["groups"].get("구이"):
        f["grill_peak"] = c["groups"]["구이"][0]["bar"]["value"]
    if b := cards.get("bad-air"):
        f["pm_io"] = b.get("ratio", "")
    if h := cards.get("humidity"):
        f["humid_off"] = next((r["rh"] for r in h["table"] if r["key"] == "humid_off"), "")
    return {k: v for k, v in f.items() if v}


def fact_line(t: Topic, f: dict[str, str]) -> str:
    try:
        return t.fact.format(**f)
    except KeyError:
        return ""


def pick_cards(t: Topic, heat: dict | None, air: dict | None) -> list[tuple[str, dict]]:
    """(kind, view model) for the topic's card ids; kind picks the macro."""
    pool: dict[str, tuple[str, dict]] = {}
    if heat:
        pool |= {c["id"]: ("heat", c) for c in heat["cards"]} | {"compare": ("compare", heat["compare"])}
    if air:
        pool |= {c["id"]: ("air", c) for c in air["cards"]} | {c["id"]: ("tradeoff", c) for c in air["tradeoffs"]}
    return [pool[i] for i in t.cards if i in pool]
