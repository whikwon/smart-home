import copy
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webapp import cards, complexes, learn, main, scope, today
from webapp import registry as rg
from webapp.engine import AIR_KEYS, HEAT_KEYS, Engine, InputError, form_values, key_of, parse, to_engine
from webapp.questions import QUESTIONS, era_from_built, parse_built

ART = Path(__file__).resolve().parents[1] / "artifacts"
HOME = {"built": "2013", "area": "84", "position": "mid", "end_unit": "no"}  # the four required answers


def test_parse_requires_home_and_rejects_unknown_values():
    a = parse(HOME)
    assert a["era"] == "2009" and a["era_from"] == "built" and a["comfort"] == ""
    with pytest.raises(InputError, match="몇 층"):
        parse({k: v for k, v in HOME.items() if k != "position"})
    with pytest.raises(InputError):
        parse(HOME | {"comfort": "hot"})
    with pytest.raises(InputError):
        parse(HOME | {"built": "13"})
    assert parse({k: v for k, v in HOME.items() if k != "built"} | {"era": "2015"})["era_from"] == "chosen"


def test_chosen_era_wins_and_round_trips():
    a = parse(HOME | {"era": "2012"})
    assert a["era"] == "2012" and a["era_from"] == "chosen"
    b = parse(HOME)
    assert form_values(b)["era"] == "" and parse(form_values(b)) == b  # an estimate is not shown as a choice


def test_era_from_completion_year():
    assert era_from_built(parse_built("1998"))["era"] == "1990"
    assert era_from_built(parse_built("2013"))["era"] == "2009"  # approval about 2010
    assert era_from_built(parse_built("2024"))["era"] == "2020"
    assert era_from_built(parse_built("2014-03"))["edge"]  # approval near the 2011.2 rule change
    assert parse_built("2014-13") is None and parse_built("abcd") is None


def test_complex_search():
    hits = complexes.search("마곡엠밸리")
    assert hits and all("마곡엠밸리" in c.name for c in hits)
    assert complexes.search("x") == []
    c = hits[0]
    assert complexes.get(c.code) is c and len(c.built) == 7


def _raw(fetched=None):
    hours = [f"2026-01-10T{h:02d}:00" for h in range(24)] + [f"2026-01-11T{h:02d}:00" for h in range(24)]
    temps = [-8 + abs(12 - h % 24) * -0.3 + (6 if 13 <= h % 24 <= 15 else 0) for h in range(48)]
    pm = [50 if h % 24 < 12 else 20 for h in range(48)]
    return dict(wx=dict(current=dict(temperature_2m=-3.0, relative_humidity_2m=40), hourly=dict(time=hours, temperature_2m=temps)),
                aq=dict(current=dict(pm2_5=48.0, pm10=60.0), hourly=dict(time=hours, pm2_5=pm)),
                fetched=fetched if fetched is not None else time.time())


def test_today_advice():
    # the spec's table (iaq-spec-v0 §4 E): −5℃ outside, TDR 0.26 → 52% mould / 64% condensation; 0.40 → 40% / 50%
    assert round(today.cold_spot_limit(-5, 0.26, 80)) == 52 and round(today.cold_spot_limit(-5, 0.40, 100)) == 50
    now = dt.datetime(2026, 1, 10, 8, 0, tzinfo=today.KST)
    t = today.advice(_raw(), (0.26, 0.40), now=now)
    assert t["pm_band"] == "나쁨" and t["pm_verdict"] == "over"
    assert t["mould"][0] < t["mould"][1] and t["mould"][0] < t["cond"][0]
    assert t["best"]["ok"] and t["best"]["hour"] in range(13, 16) and t["best"]["day"] == "오늘"  # warm, clean hours
    assert today.advice(_raw(fetched=time.time() - 4 * 3600), (0.25, 0.26), now=now)["stale"]
    # the 24-hour sheet: the next 24 hours, the best hour marked once, the five PM2.5 grades
    assert len(t["hourly"]) == 24 and [h["hour"] for h in t["hourly"] if h["best"]] == [t["best"]["hour"]]
    assert {h["grade"] for h in t["hourly"]} <= set(today.PM_KEYS) and t["t_high"] >= t["t_low"]
    assert [today.pm_grade(v) for v in (15, 16, 50, 75, 76)] == ["good", "ok", "bad", "vbad", "worst"]


def test_sky_phase():
    at = lambda h: dt.datetime(2026, 1, 10, h, tzinfo=today.KST)  # noqa: E731
    assert [today.sky_phase(at(h)) for h in (5, 6, 9, 15, 16, 19, 23)] == \
        ["night", "dawn", "day", "day", "dusk", "night", "night"]


def test_today_keeps_last_value_when_fetch_fails():
    today._cache.clear()
    assert today.get(1.0, 2.0, fetcher=lambda *_: _raw())
    today._cache[(1.0, 2.0)].value["fetched"] -= today.TTL_S + 1  # expire it

    def fail(*_):
        raise OSError("offline")
    assert today.get(1.0, 2.0, fetcher=fail) is not None  # stale value, not an error
    today._cache.clear()
    assert today.get(3.0, 4.0, fetcher=fail) is None


def _holes(raw: dict) -> dict[str, dict]:
    """The forecast with one part missing or null at a time."""
    out = {}
    for path in (("wx", "current"), ("wx", "current", "temperature_2m"), ("wx", "hourly"), ("wx", "hourly", "temperature_2m"),
                 ("aq", "current"), ("aq", "current", "pm2_5"), ("aq", "hourly"), ("aq", "hourly", "pm2_5")):
        for gone in (True, False):
            r = copy.deepcopy(raw)
            block = r
            for k in path[:-1]:
                block = block[k]
            if gone:
                del block[path[-1]]
            else:
                block[path[-1]] = None
            out[f"{'.'.join(path)} {'missing' if gone else 'null'}"] = r
    return out


def test_today_reads_a_missing_current_value_from_this_hour():
    now = dt.datetime(2026, 1, 10, 8, 20, tzinfo=today.KST)
    raw = _raw()
    hour = raw["wx"]["hourly"]["time"].index("2026-01-10T08:00")
    raw["wx"]["current"] = {"temperature_2m": None}
    del raw["aq"]["current"]
    t = today.advice(raw, (0.25, 0.26), now=now)
    assert t["temp"] == round(raw["wx"]["hourly"]["temperature_2m"][hour]) and t["pm"] == 50 and t["best"]
    del raw["aq"]["hourly"]
    t = today.advice(raw, (0.25, 0.26), now=now)
    assert t["pm"] is None and t["pm_band"] == "정보 없음" and t["best"] is None  # not "없음": that reads as no dust
    del raw["wx"]["hourly"]
    assert today.advice(raw, (0.25, 0.26), now=now) is None  # no temperature at all


def test_an_unusable_forecast_counts_as_a_failed_fetch():
    today._cache.clear()
    good = today.get(1.0, 2.0, fetcher=lambda *_: _raw())
    today._cache[(1.0, 2.0)].value["fetched"] -= today.TTL_S + 1
    broken = dict(wx={"error": True}, aq={"error": True}, fetched=time.time())
    assert today.get(1.0, 2.0, fetcher=lambda *_: broken) is good  # the last good value stays
    assert today.get(3.0, 4.0, fetcher=lambda *_: broken) is None
    today._cache.clear()
    rows = today.region_rows(dict(wx=[{"current": None}], aq=[{"current": None}]))
    assert rows[0]["temp"] is None and rows[0]["band"] == "–"


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists() or not (ART / "iaq-v0.json").exists(),
                    reason="reference outputs missing")
def test_pages_open_with_holes_in_the_forecast(tmp_path, monkeypatch):
    from tests.test_plan import _raw as now_raw  # today's hours, so the airing advice is drawn too
    monkeypatch.setattr(main, "engine", Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air))
    client = TestClient(main.app)
    run = client.post("/runs", data=HOME, follow_redirects=False).headers["location"]
    for name, raw in _holes(now_raw()).items():
        monkeypatch.setattr(main.today, "get", lambda *_a, _r=raw, **_k: _r)
        monkeypatch.setattr(main.today, "peek", lambda *_a, _r=raw, **_k: (True, _r))
        for url in ("/today", f"/today/strip?run={run.rsplit('/', 1)[1]}", f"{run}?tab=trade", f"{run}/airflow"):
            assert client.get(url).status_code == 200, (name, url)


def test_a_cut_off_result_file_is_computed_again(tmp_path):
    e = Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air)
    text = json.dumps({"a": "창"}, ensure_ascii=False).encode()
    for cut in (4, text.index("창".encode()) + 1):  # between characters, and inside a Korean one
        (tmp_path / "heat-x.json").write_bytes(text[:cut])
        assert e._load("heat", "x") is None


def test_today_peek_never_fetches():
    today._cache.clear()
    assert today.peek(5.0, 6.0) == (False, None)
    raw = today.get(5.0, 6.0, fetcher=lambda *_: _raw())
    assert today.peek(5.0, 6.0) == (True, raw)
    today._cache[(5.0, 6.0)].value["fetched"] -= today.TTL_S + 1
    assert today.peek(5.0, 6.0)[0] is False  # expired: the page shows the placeholder and JS refreshes it
    today._cache.clear()


def test_learn_topics_point_at_real_cards():
    ids = {"vent-tradeoff", "airing-tradeoff", "ventilation", "door", "cooking", "stove", "bad-air", "humidity",
           "setpoint", "day-away", "away-days", "close-room", "compare"}
    for t in learn.TOPICS:
        assert set(t.cards) <= ids and t.ask in {q.key for q in QUESTIONS}


def test_to_engine_maps_answers():
    a = parse(HOME | {"era": "1990", "extended": "", "vent": "long", "airing": "2x10", "closed_rooms": "1",
                      "door": "open"})
    home, hh, habits = to_engine(a)
    assert home.year == 1990 and home.extended is False  # pre-2009 default: not extended
    assert hh.vent_use == pytest.approx(8 / 24) and hh.closed_rooms == 1 and hh.comfort is None
    assert habits.airing == (2, 10) and habits.door == "open" and habits.stove is None


def test_heat_key_ignores_air_answers():
    a, b = parse(HOME), parse(HOME | {"door": "open"})
    assert key_of(a, HEAT_KEYS) == key_of(b, HEAT_KEYS)
    assert key_of(a, AIR_KEYS) != key_of(b, AIR_KEYS)


def test_verdict_rule():
    assert cards.verdict(dict(p5=1100, median=1500, p95=2000), 1000)["key"] == "over"
    assert cards.verdict(dict(p5=800, median=1100, p95=1500), 1000)["key"] == "mixed"
    assert cards.verdict(dict(p5=500, median=700, p95=900), 1000)["key"] == "under"


def test_bar_positions_clamped():
    b = cards.bar(dict(p5=-5, median=20, p95=80), 0, 50, limit=25)
    assert b["lo"] == 0 and b["hi"] == 100 and b["mid"] == 40 and b["thr"] == 50


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists(), reason="run airlab.answers_v1 first")
def test_heat_cards_from_reference_output():
    for out in json.loads((ART / "answer-cards-v1.json").read_text()):
        vm = cards.heat_cards(out)
        meds = [float(r["value"].rstrip("%")) for r in vm["ranking"]]
        assert meds == sorted(meds, reverse=True)
        assert {c["id"] for c in vm["cards"]} >= {"away-days", "setpoint", "ventilation", "windows"}
        sp = next(c for c in vm["cards"] if c["id"] == "setpoint")  # leads with the whole-building saving
        building = -out["cards"]["setpoint"]["building"]["median"] * 100
        assert sp["stat"]["value"] == cards.n0(building) and sp["bars"][0]["label"] == "건물 전체"
        assert next(r for r in vm["ranking"] if r["anchor"] == "setpoint")["value"] == f"{cards.n0(building)}%"


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists(), reason="run airlab.answers_v1 first")
def test_window_card_states_original_window_premise_for_1990_era_only():
    # docs/seoul-dh-results.md D2a: 1990 era key only; 2003 (D2b in range) keeps the plain wording
    old = next(o for o in json.loads((ART / "answer-cards-v1.json").read_text()) if o["home"]["year"] == 1990)
    for year, premise in ((1990, True), (2003, False)):
        out = old | {"home": old["home"] | {"year": year}}
        vm = cards.heat_cards(out)
        win = next(c for c in vm["cards"] if c["id"] == "windows")
        assert win["answer"].startswith("창이 원래 창일 때") is premise
        rank = next(r for r in vm["ranking"] if r["anchor"] == "windows")
        assert ("원래 창일 때" in rank["name"]) is premise
        tip = vm["tips"][0]
        if tip["href"] == "#windows":
            assert ("원래 창일 때" in tip["detail"]) is premise
        assert ("원래 창일 때" in win["stat"]["note"]) is premise
        assert any("1.5배" in d for d in win["details"]) is premise


@pytest.mark.skipif(not (ART / "iaq-v0.json").exists(), reason="run airlab.iaq_v0 first")
def test_air_cards_from_reference_output():
    run = json.loads((ART / "iaq-v0.json").read_text())["runs"][0]
    vm = cards.air_cards(dict(metrics=run["metrics"], mech_installed=False, tdr=[0.26, 0.40]),
                         parse(HOME | {"door": "closed", "hood": "never"}))
    ids = {c["id"] for c in vm["cards"]}
    assert {"door", "cooking"} <= ids
    door = next(c for c in vm["cards"] if c["id"] == "door")
    assert [r["me"] for r in door["rows"]] == [True, False]
    assert all(t["href"].startswith("#") for t in vm["tips"])


def test_heating_system_and_control():
    assert [scope.heating_from_kapt(t) for t in ("개별난방", "지역난방", "중앙난방", "기타", "")] == [
        "individual", "district", "central", "", ""]
    assert scope.control(parse(HOME)) == "own"  # unknown system: like the 94% of Seoul complexes
    assert scope.control(parse(HOME | {"heating": "district", "control": "valve"})) == "own"  # only central asks
    assert scope.control(parse(HOME | {"heating": "central"})) == "ask"
    assert scope.control(parse(HOME | {"heating": "central", "control": "thermostat"})) == "own"
    assert scope.control(parse(HOME | {"heating": "central", "control": "valve"})) == "valve"
    with pytest.raises(InputError):
        parse(HOME | {"control": "remote"})
    a, b = parse(HOME), parse(HOME | {"heating": "central", "control": "valve"})
    assert key_of(a, AIR_KEYS) == key_of(b, AIR_KEYS)  # no engine rerun for scope answers


def test_fit_notes():
    assert scope.fit_notes(parse(HOME)) == []
    old = scope.fit_notes(parse(HOME | {"built": "1984"}))
    assert len(old) == 1 and "1987년 이전" in old[0]
    assert scope.fit_notes(parse(HOME | {"built": "1984", "era": "1990"})) == []  # a chosen era is not estimated
    assert "복도식" in scope.fit_notes(parse(HOME), hall="복도식")[0]
    assert scope.fit_notes(parse(HOME), hall="복도식", template="slab84_4bay") == []  # the drawn plan wins
    assert "탑상형" in scope.fit_notes(parse(HOME), template="tower_corner")[0]
    assert "동쪽" in scope.fit_notes(parse(HOME | {"facing": "E"}))[0]
    assert scope.fit_notes(parse(HOME | {"facing": "SE"})) == []  # within 45° of south
    assert "3베이" in scope.fit_notes(parse(HOME | {"bays": "3"}))[0]
    assert "2베이" in scope.fit_notes(parse(HOME | {"bays": "4"}), template="slab59_2bay")[0]


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists(), reason="run airlab.answers_v1 first")
def test_heat_cards_follow_heating_control():
    out = json.loads((ART / "answer-cards-v1.json").read_text())[0]
    base = cards.heat_cards(out, parse(HOME))
    assert base["control"] is None and base["bill"] == scope.BILL_DEFAULT
    assert "setpoint" in {r["anchor"] for r in base["ranking"]}

    valve = cards.heat_cards(out, parse(HOME | {"heating": "central", "control": "valve"}))
    by_id = {c["id"]: c for c in valve["cards"]}
    for id_ in scope.NEEDS_THERMOSTAT:
        assert by_id[id_]["applicable"] is False and by_id[id_]["na"] == scope.VALVE_NA
    assert not {r["anchor"] for r in valve["ranking"]} & set(scope.NEEDS_THERMOSTAT)
    assert all(t["href"].lstrip("#") not in scope.NEEDS_THERMOSTAT for t in valve["tips"])
    assert scope.VALVE_AWAY in by_id["away-days"]["caveat"]
    assert [c.get("applicable", True) for c in valve["cards"]][-1] is False  # not-applicable rows go last
    assert next(o for o in valve["control"]["options"] if o["value"] == "valve")["current"]

    ask = cards.heat_cards(out, parse(HOME | {"heating": "central"}))
    by_id = {c["id"]: c for c in ask["cards"]}
    assert scope.CENTRAL_ASK in by_id["setpoint"]["caveat"]
    assert not ask["control"]["answered"] and "중앙난방" in ask["control"]["title"]

    assert "가스 요금" in cards.heat_cards(out, parse(HOME | {"heating": "individual"}))["bill"]
    assert "면적" in cards.heat_cards(out, parse(HOME | {"heating": "district"}))["bill"]


def _fake_heat(_a):
    return json.loads((ART / "answer-cards-v1.json").read_text())[0]


def _fake_air(_a):
    m = json.loads((ART / "iaq-v0.json").read_text())["runs"][0]["metrics"]
    return dict(metrics=m, mech_installed=True, tdr=[0.25, 0.26])


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists() or not (ART / "iaq-v0.json").exists(),
                    reason="reference outputs missing")
def test_pages_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "engine", Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air))
    from tests.test_registry import magok_raw  # the stored 마곡엠밸리2단지 registry rows, whatever complex is asked
    monkeypatch.setattr(main, "units", rg.Registry(cache=tmp_path / "registry", fetch=magok_raw, key="test", vw_key=""))
    monkeypatch.setattr(main.today, "get", lambda *_a, **_k: _raw())
    client = TestClient(main.app)
    for path in ("/", "/start", "/today", "/offline", "/evidence", "/design",
                 *(f"/learn/{t.slug}" for t in learn.TOPICS)):
        assert client.get(path).status_code == 200, path
    assert client.get("/me", follow_redirects=False).headers["location"] == "/start"  # no result yet
    assert "우리 집으로 계산하기" in client.get("/today").text
    assert "finder__item" in client.get("/start", params={"q": "마곡엠밸리"}).text
    assert "finder__item" in client.get("/start/finder", params={"q": "마곡엠밸리"}).text
    assert "승인은" in client.get("/api/era", params={"built": "2014"}).json()["hint"]
    code = complexes.search("마곡엠밸리")[0].code
    assert complexes.get(code).built in client.get("/start", params={"complex": code}).text
    picked = client.get("/start", params={"complex": code}).text  # 마곡엠밸리: 지역난방 in K-apt
    assert re.search(r'name="heating" value="district"\s+checked', picked)
    assert 'data-heating="district"' in client.get("/start/finder", params={"q": "마곡엠밸리"}).text
    # 동·호 auto-fill: the registry store loads in the background, then the lookup answers the home questions
    for _ in range(100):
        u = client.post("/api/unit", data={"complex": code, "dong": "201", "ho": "404"}).json()
        if u["state"] == "ready":
            break
        time.sleep(0.05)
    assert u["found"] and u["fill"]["position"] == "mid" and "201동" in u["dongs"]
    filled = client.post("/start", data={"complex": code, "dong": "201", "ho": "404"}).text
    assert "이렇게 알아냈어요" in filled and 'name="area_m2" value="114.86"' in filled
    assert re.search(r'name="position" value="mid"\s+checked', filled)
    assert client.post("/api/unit", data={"complex": "nope"}).status_code == 404
    # 동·호 never travel in an address: those end up in the access log
    assert client.get("/api/unit", params={"complex": code, "dong": "201", "ho": "404"}).status_code == 405
    assert "이렇게 알아냈어요" not in client.get("/start", params={"complex": code, "dong": "201", "ho": "404"}).text
    other = client.post("/start", data={"complex": [code, complexes.search("목동")[0].code], "dong": "201", "ho": "404"}).text
    assert re.search(r'name="dong" value=""', other) and re.search(r'name="ho" value=""', other)  # another complex
    for page in (filled, client.post("/start", data={"complex": code, "q": "마곡엠밸리"}).text):
        assert 'formmethod="post"' in page and 'formmethod="get"' not in page
    assert "꼭 필요한" in client.post("/runs", data={"area": "84"}).text  # missing required answers
    r = client.post("/runs", data=HOME | {"complex": code, "dong": "2019", "ho": "4048"}, follow_redirects=False)
    assert r.status_code == 303
    url = r.headers["location"]
    run_id = url.rsplit("/", 1)[1]
    for _ in range(100):
        st = client.get(f"/api/runs/{run_id}").json()
        if st["done"]:
            break
        time.sleep(0.05)
    assert st["heat"] == "done" and st["air"] == "done"
    saved = json.loads((tmp_path / f"answers-{run_id}.json").read_text())
    assert not {"dong", "ho"} & saved.keys() and not {"2019", "4048"} & set(saved.values())
    page = client.get(url).text
    assert client.cookies.get(main.LAST_RUN) == run_id  # the "우리 집" tab now reopens this result
    assert client.get("/me", follow_redirects=False).headers["location"] == url
    assert f"/runs/{run_id}#" in client.get("/today").text  # today's first moves link into this result
    assert "설정온도 1도 낮추기" in page and "잘 때 안방 문" in page and "더 알려주세요" in page
    assert "이번 겨울, 이것부터" in page and complexes.get(code).name in page
    assert 'class="pixel pixel--row" data-pixel="thermo"' in page  # the heating tip row carries its scene
    assert client.get(f"/runs/{run_id}/part/top").status_code == 200
    # The chosen result list is drawn by the server, so back and reload come back to it without moving.
    assert 'data-show="heat"' in page
    air_tab = client.get(url, params={"tab": "air"}).text
    assert 'data-show="air"' in air_tab and 'data-tab="air" aria-current="true"' in air_tab
    assert 'data-show="heat"' in client.get(url, params={"tab": "nope"}).text
    # Weather (today tab only): in place when the forecast is cached, otherwise a same-shape placeholder JS fills.
    monkeypatch.setattr(main.today, "peek", lambda *_: (True, _raw()))
    html = client.get("/today").text
    assert "data-loading" not in html and "까지 추워져서" in html and "today__headline" in html
    # what today.js needs to redraw the strip later: when this one was drawn, and the sky of the hour with each strip
    assert abs(int(re.search(r'data-drawn="(\d+)"', html)[1]) / 1000 - time.time()) < 60
    sky = re.search(r'<html lang="ko" data-sky="(\w+)"', html)[1]
    assert f'data-phase="{sky}"' in client.get("/today/strip").text
    # dot-art slots: the window, the humidifier and the fine dust scene that matches today's reading
    assert 'data-pixel="win"' in html and 'data-pixel="humid"' in html and 'data-pixel="dust-' not in html
    assert "미세먼지 · 앞으로 24시간" not in html  # the 24 hours moved into the window card's sheet
    assert "today__map" in html and "today__pin" in html  # the peninsula with the home's dot
    monkeypatch.setattr(main.today, "peek", lambda *_: (False, None))
    html = client.get("/today").text
    assert "data-loading" in html and "불러오는 중" in html
    assert "까지 추워져서" in client.get("/today/strip", params={"complex": code, "era": "2009"}).text
    assert client.get("/learn/nothing").status_code == 404
    for _ in range(100):  # the reference run behind the knowledge pages
        if "ppm" in (home := client.get("/").text):  # the reference numbers under the topic rows
            break
        time.sleep(0.05)
    assert "ppm" in home and "card--air" in client.get("/learn/bedroom").text
    assert "아직 답하지 않는 질문" in client.get("/evidence").text  # method notes moved off the main screens
    assert client.get(f"/runs/{run_id}/part/air").status_code == 200
    # Central heating: the result page asks about the thermostat once; "valves only" drops the setpoint card.
    r = client.post("/runs", data=HOME | {"heating": "central", "built": "1984"}, follow_redirects=False)
    central = r.headers["location"]
    page = client.get(central).text
    assert "중앙난방 단지예요" in page and "계산 기준과 다른 점" in page and "1987년 이전" in page
    r = client.post(f"{central}/answer", data={"control": "valve"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("?tab=heat")
    valve_url = r.headers["location"].split("?")[0]
    for _ in range(100):
        if client.get(f"/api/runs/{valve_url.rsplit('/', 1)[1]}").json()["done"]:
            break
        time.sleep(0.05)
    page = client.get(valve_url).text
    assert scope.VALVE_NA in page and 'aria-pressed="true">밸브만 있어요' in page
    assert client.post(f"{central}/answer", data={"control": "remote"}).status_code == 400
    assert client.post("/runs", data={"comfort": "hot"}).status_code == 200  # re-renders the form with an error
    assert client.get("/runs/doesnotexist").status_code == 404


def test_every_question_has_a_step():
    # plan: answered on the drawing; result: central heating's thermostat question on the result page
    assert {q.step for q in QUESTIONS} == {"home", "heat", "air", "plan", "result"}


def test_static_urls_are_versioned(tmp_path, monkeypatch):
    from webapp import assets

    monkeypatch.setattr(assets, "STATIC", tmp_path)
    monkeypatch.setattr(assets, "_versions", {})
    (tmp_path / "js").mkdir()
    f = tmp_path / "js" / "a.js"
    f.write_text("one")
    first = assets.url("js/a.js")
    assert first.startswith("/static/js/a.js?v=")
    f.write_text("two")
    os.utime(f, (time.time() + 5, time.time() + 5))  # a new mtime, as an editor save gives
    assert assets.url("js/a.js") != first
    assert json.loads(assets.import_map())["imports"] == {"/static/js/a.js": assets.url("js/a.js")}


def test_pages_use_versioned_assets():
    client = TestClient(main.app)
    page = client.get("/start").text
    assert '<script type="importmap">' in page and "/static/js/wizard.js?v=" in page
    assert "/static/css/components.css?v=" in page
    versioned = client.get(main.assets.url("js/sheet.js"))
    assert versioned.headers["cache-control"] == main.assets.CACHE_FOREVER
    assert "immutable" not in client.get("/static/js/sheet.js").headers.get("cache-control", "")


def test_app_shell_and_pwa():
    client = TestClient(main.app)
    home, start = client.get("/").text, client.get("/start").text
    assert 'class="tabbar"' in home and 'href="/" aria-current="page"' in home
    assert 'class="tabbar"' not in start  # the question flow hides the tab bar
    assert 'data-sky="' in home and 'data-sky="dusk"' in client.get("/", params={"sky": "dusk"}).text
    assert 'data-sky="nope"' not in client.get("/", params={"sky": "nope"}).text
    m = client.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    icons = m.json()["icons"]
    assert {i["sizes"] for i in icons} == {"192x192", "512x512"} and any(i.get("purpose") == "maskable" for i in icons)
    for i in icons:
        assert client.get(i["src"]).status_code == 200, i["src"]
    sw = client.get("/sw.js")
    assert sw.headers["cache-control"] == "no-cache" and sw.headers["content-type"].startswith("text/javascript")
    assert '"/offline"' in sw.text and main.assets.url("css/components.css") in sw.text



def test_window_answer_maps_to_v11_window_state():
    # model-spec-v1.1 §10 switched on alone: four choices on screen, the v1.0 "바꿨음" still accepted from saved answers
    q = next(q for q in QUESTIONS if q.key == "window_replaced")
    assert [o.value for o in q.options] == ["full", "balcony", "no"]
    old = HOME | {"built": "1995"}
    want = {"full": "full", "balcony": "balcony", "no": "original", "yes": "replaced", "": "unknown"}
    for answer, state in want.items():
        home, _, _ = to_engine(parse(old | ({"window_replaced": answer} if answer else {})))
        assert home.window_state == state and home.window_replaced is False
    with pytest.raises(InputError):
        parse(old | {"window_replaced": "half"})


NODE = shutil.which("node")
JS = Path(main.__file__).parent / "static" / "js"


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_fills_take_back_only_what_they_filled():
    """fills.js: another complex must not inherit the previous home's registry answers."""
    script = f"""
      import {{ createFills }} from {json.dumps((JS / "fills.js").as_uri())};
      const form = {{ era: "", area: "", position: "mid", built: "" }};
      const fills = createFills((k) => form[k], (k, v) => {{ form[k] = v; }});
      fills.fill({{ era: "1990", area: "59", built: "1996-05", facing: undefined }});
      form.area = "84"; // corrected by hand afterwards
      fills.takeBack();
      const first = {{ ...form }};
      form.era = "1990"; // answered by hand: nothing left to take back
      fills.takeBack();
      console.log(JSON.stringify([first, form.era]));
    """
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [{"era": "", "area": "84", "position": "mid", "built": ""}, "1990"]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_forecast_screen_is_redrawn_when_seen_in_a_later_half_hour():
    """fresh.js with a hand-set clock: when does it load again?"""
    script = f"""
      const on = {{}}; // event → listener
      const listen = {{ addEventListener: (type, fn) => {{ on[type] = fn; }} }};
      globalThis.document = {{ ...listen, visibilityState: "visible" }};
      globalThis.window = listen;
      let tick; // the check that runs every minute
      globalThis.setInterval = (fn) => {{ tick = fn; }};
      const at = (h, m) => Date.UTC(2026, 0, 10, h, m);
      let now = at(8, 10);
      Date.now = () => now;
      const {{ keepFresh }} = await import({json.dumps((JS / "fresh.js").as_uri())});
      let loads = 0, works = true, sheet = false;
      const log = [];
      const load = async () => {{ loads += 1; return works; }};
      const step = async (name, fire) => {{ await fire(); await null; log.push([name, loads]); }};
      keepFresh(at(8, 5), load, () => !sheet);
      await step("just drawn", tick);
      now = at(8, 29); await step("same half hour", on.visibilitychange);
      document.visibilityState = "hidden"; now = at(9, 1); await step("not looked at", tick);
      document.visibilityState = "visible"; sheet = true; await step("a sheet is open", on.visibilitychange);
      sheet = false; await step("the sheet closed", on.hashchange);
      await step("already redrawn", tick);
      works = false; now = at(9, 30); await step("left on, no connection", tick);
      works = true; now = at(9, 31); await step("tried again", tick);
      now = at(9, 32); await step("worked", tick);
      now = at(18, 0); await step("back button", on.pageshow);
      document.visibilityState = "hidden"; loads = 0;
      keepFresh(0, load, () => true); await step("placeholder in a background tab", async () => {{}});
      console.log(JSON.stringify(log));
    """
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [
        ["just drawn", 0], ["same half hour", 0], ["not looked at", 0], ["a sheet is open", 0], ["the sheet closed", 1],
        ["already redrawn", 1], ["left on, no connection", 2], ["tried again", 3], ["worked", 3], ["back button", 4],
        ["placeholder in a background tab", 1]]


def test_another_complex_forgets_the_previous_home(monkeypatch):
    """The same without JS: the finder button re-renders /start with the form's old answers and both complexes."""
    monkeypatch.setattr(main, "units", type("Units", (), {"get": lambda *_: ("loading", None, "")})())
    client = TestClient(main.app)
    old, new = complexes.search("마곡엠밸리")[0], next(c for c in complexes.search("목동") if c.built)
    filled = {"built": "1996-05", "era": "1990", "area": "59", "position": "top", "end_unit": "yes", "facing": "S",
              "heating": "central", "area_m2": "59.40", "shape": "slab", "stove": "gas"}

    def shown(**params):
        html = client.post("/start", data=params).text
        hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', html))
        checked = dict(re.findall(r'name="(\w+)" value="([^"]*)"\s+checked', html))
        built = re.search(r'name="built" value="([^"]*)"', html)[1]
        return hidden | checked | {"built": built}

    kept = shown(**filled, complex=old.code)  # a plain re-render, such as a search, keeps everything
    assert {k: kept[k] for k in ("era", "area", "position", "area_m2")} == {k: filled[k] for k in
                                                                           ("era", "area", "position", "area_m2")}
    for code in (new.code, ""):
        got = shown(**filled, complex=[old.code, code])
        assert got["built"] == (new.built if code else "")
        assert not any(got.get(k) for k in ("era", "area", "position", "end_unit", "facing", "area_m2", "shape")), got
        assert got["stove"] == "gas"  # a habit, not the home
    by_hand = {k: v for k, v in filled.items() if k not in ("area_m2", "shape")}  # no registry lookup had filled these
    got = shown(**by_hand, complex=[old.code, new.code])
    assert got["area"] == "59" and got["era"] == "1990" and got["built"] == new.built


def test_airflow_windows_are_not_the_saved_ones():
    """Tapping a window in the airflow picture is a trial; plan.js ticks the saved windows by data-win."""
    assert '"data-win"' not in (JS / "airflow.js").read_text()
    assert '"[data-win]"' in (JS / "plan.js").read_text()


def test_part_cache_key_carries_the_engine_tag():
    from webapp.engine import AIR_TAG, ENGINE_TAG
    a = parse(HOME)
    assert AIR_TAG != ENGINE_TAG  # an air-only fix recomputes the air part and keeps the heating results
    assert key_of(a, HEAT_KEYS, ENGINE_TAG) != key_of(a, HEAT_KEYS)
    assert key_of(a, HEAT_KEYS, ENGINE_TAG) == key_of(dict(a), HEAT_KEYS, ENGINE_TAG)


def test_korea_map_point():
    from webapp import korea
    w, h = (float(v) for v in korea.VIEW.split()[2:])
    x, y = korea.point(37.57, 126.98)  # Seoul: South Korea only, so it sits in the top third, left of centre
    assert 0.3 * w < x < 0.55 * w and 0.1 * h < y < 0.3 * h and korea.PATH.startswith("M")
    jx, jy = korea.point(33.5, 126.53)  # Jeju near the bottom, Busan in the lower right
    bx, by = korea.point(35.18, 129.08)
    assert jy > 0.85 * h and bx > 0.75 * w and 0 < by < h


def test_regions_one_request_each_and_cached(monkeypatch):
    n = len(today.REGIONS)
    calls = []

    def fake():
        calls.append(1)
        wx = [{"current": {"temperature_2m": 4.6 + i, "weather_code": 3 if i else 0, "is_day": 1}} for i in range(n)]
        aq = [{"current": {"pm2_5": 10 + 10 * i}} for i in range(n)]
        return dict(wx=wx, aq=aq, fetched=time.time())

    monkeypatch.setattr(today, "_regions", today._Entry())
    assert today.regions(fake, fetch=False) == (False, None)  # a page never waits on it
    known, rows = today.regions(fake)
    assert known and len(rows) == n and len(calls) == 1
    assert rows[0]["name"] == "서울" and rows[0]["temp"] == 5 and rows[0]["sky"]["text"] == "맑음"
    assert rows[0]["grade"] == "good" and rows[1]["grade"] == "ok" and rows[1]["band"] == "보통"
    assert today.regions(fake)[1] == rows and len(calls) == 1  # cached for 30 minutes




def test_sky_and_map_flow():
    from webapp import mapflow
    assert today.sky_now(0, 1) == {"kind": "sun", "text": "맑음"} and today.sky_now(0, 0)["kind"] == "moon"
    assert today.sky_now(73, 1)["text"] == "눈" and today.sky_now(None, 1) is None
    assert [mapflow.grade(v)[0] for v in (10, 30, 45, 60, 90)] == ["good", "ok", "bad", "vbad", "worst"]
    assert [today.pm_band(v)[0] for v in (10, 30, 45, 60, 90)] == ["좋음", "보통", "나쁨", "매우나쁨", "최악"]
    clean = mapflow.view((50, 110), {"kind": "sun", "text": "맑음"}, 10)
    assert not clean["specks"] and not clean["clouds"] and not clean["drops"]  # good air, clear sky: just the dot
    counts = [len(mapflow.view((50, 110), None, v)["specks"]) for v in (30, 45, 60, 90)]
    assert counts == sorted(counts) and len(set(counts)) == 4  # every grade its own number of specks
    assert mapflow.view((50, 110), {"kind": "cloud", "text": "흐림"}, 30)["clouds"]
    assert mapflow.view((50, 110), {"kind": "snow", "text": "눈"}, 30)["fall"] == "snow"


def test_window_compare_and_icons():
    from webapp import icons
    assert icons.ICONS["dust"]["w"] == 17 and icons.ICONS["temp"]["h"] == 18 and icons.ICONS["dust"]["soft"]
    t = {"pm": 28, "temp": 5, "hourly": [{"best": False}], "best": {"day": "내일", "hour": 15, "pm": 12, "temp": 7, "temp1": 6.6}}
    c = main._compare(t)
    assert c["now"]["grade"] == "ok" and c["now"]["temp_word"] == "쌀쌀" and c["now"]["tone"] == "cool"
    assert c["best"]["title"] == "내일 15시" and c["best"]["pm_word"] == "좋음" and c["best"]["temp_word"] == "따뜻"
    assert c["now"]["temp"] == "5.0" and c["best"]["temp"] == "6.6"
    assert main._compare(t | {"hourly": [{"best": True}]})["single"]


def test_window_card_opens_the_24_hour_sheet():
    now = dt.datetime(2026, 1, 10, 8, 0, tzinfo=today.KST)
    t = today.advice(_raw(), (0.26, 0.40), now=now)
    html = main.templates.env.get_template("partials/today.html").render(
        t=t, place="테스트", pin=(50, 110), flow=None, compare=main._compare(t), run=None, win=None, loading=False)
    assert 'href="#next-24h"' in html and 'id="next-24h"' in html and "hours-chart__temp" in html
    assert html.count("hours-chart__best") == 1 and "best-hour" in html  # the window hour, once, as a fading column
    assert f">{t['best']['hour']}시<" in html and ">지금<" in html



def test_hero_opens_the_map_sheet(monkeypatch):
    now = dt.datetime(2026, 1, 10, 8, 0, tzinfo=today.KST)
    t = today.advice(_raw(), (0.26, 0.40), now=now)
    render = main.templates.env.get_template("partials/today.html").render
    ctx = dict(t=t, place="테스트", pin=(50, 40), flow=None, compare=main._compare(t), run=None, win=None, loading=False)
    html = render(**ctx, regions=None)
    assert 'class="today__hero" href="#now-map"' in html and 'id="now-map"' in html
    assert "data-regions data-pending" in html  # not cached: today.js fetches /today/regions
    rows = main._region_view([dict(name="서울", lat=37.57, lon=126.98, label=(0, -7, "middle"), temp=5,
                                   sky={"kind": "sun", "text": "맑음"}, pm=40, band="나쁨", grade="bad")])
    html = render(**ctx, regions=rows)
    assert "data-pending" not in html.split('id="now-map"')[1] and "regions__dot--bad" in html and ">서울<" in html
    monkeypatch.setattr(main.today, "regions", lambda **_: (True, None))  # the fetch failed
    assert "불러오지 못했어요" in TestClient(main.app).get("/today/regions").text
