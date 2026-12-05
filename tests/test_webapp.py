import datetime as dt
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webapp import cards, complexes, learn, main, today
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
    # the hourly strip and chart: the next 24 hours, the best hour marked once, levels by the PM2.5 bands
    assert len(t["hourly"]) == 24 and [h["hour"] for h in t["hourly"] if h["best"]] == [t["best"]["hour"]]
    assert {h["level"] for h in t["hourly"]} <= {"good", "ok", "bad"} and t["t_high"] >= t["t_low"]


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


def _fake_heat(_a):
    return json.loads((ART / "answer-cards-v1.json").read_text())[0]


def _fake_air(_a):
    m = json.loads((ART / "iaq-v0.json").read_text())["runs"][0]["metrics"]
    return dict(metrics=m, mech_installed=True, tdr=[0.25, 0.26])


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists() or not (ART / "iaq-v0.json").exists(),
                    reason="reference outputs missing")
def test_pages_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "engine", Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air))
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
    assert "꼭 필요한" in client.post("/runs", data={"area": "84"}).text  # missing required answers
    r = client.post("/runs", data=HOME | {"complex": code}, follow_redirects=False)
    assert r.status_code == 303
    url = r.headers["location"]
    run_id = url.rsplit("/", 1)[1]
    for _ in range(100):
        st = client.get(f"/api/runs/{run_id}").json()
        if st["done"]:
            break
        time.sleep(0.05)
    assert st["heat"] == "done" and st["air"] == "done"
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
    assert "data-loading" not in html and "오늘 밤 최저" in html and "today__headline" in html
    # dot-art slots: the window, the humidifier and the fine dust scene that matches today's reading
    assert 'data-pixel="win"' in html and 'data-pixel="humid"' in html and 'data-pixel="dust-bad"' in html
    monkeypatch.setattr(main.today, "peek", lambda *_: (False, None))
    html = client.get("/today").text
    assert "data-loading" in html and "불러오는 중" in html
    assert "오늘 밤 최저" in client.get("/today/strip", params={"complex": code, "era": "2009"}).text
    assert client.get("/learn/nothing").status_code == 404
    for _ in range(100):  # the reference run behind the knowledge pages
        if "ppm" in (home := client.get("/").text):  # the reference numbers under the topic rows
            break
        time.sleep(0.05)
    assert "ppm" in home and "card--air" in client.get("/learn/bedroom").text
    assert "아직 답하지 않는 질문" in client.get("/evidence").text  # method notes moved off the main screens
    assert client.get(f"/runs/{run_id}/part/air").status_code == 200
    assert client.post("/runs", data={"comfort": "hot"}).status_code == 200  # re-renders the form with an error
    assert client.get("/runs/doesnotexist").status_code == 404


def test_every_question_has_a_step():
    assert {q.step for q in QUESTIONS} == {"home", "heat", "air"}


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

