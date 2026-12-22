"""The home's drawing and the window advice (webapp/plan.py, airlab/airing.py; model spec v1.1 §2, §5, §6)."""

import datetime as dt
import json
import re
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from airlab import airing
from webapp import main, plan, today
from webapp.engine import HEAT_KEYS, Engine, key_of, parse

ART = Path(__file__).resolve().parents[1] / "artifacts"
HOME = {"built": "2013", "area": "84", "position": "mid", "end_unit": "no"}
WINTER = {"hour": 14, "day": "오늘", "temp": -2.0}


def test_airing_physics():
    sides = {"living": "front", "kitchen": "back"}
    d = airing.draw(sides)
    one = airing.flow({"living": "front"}, d, 180.0, 4.0, 0.0, 24.0)
    pair = airing.flow(sides, d, 180.0, 4.0, 0.0, 24.0)
    along = airing.flow(sides, d, 180.0, 4.0, 90.0, 24.0)
    assert np.all(pair >= one) and np.median(pair) > 2 * np.median(one)  # wind across the unit
    assert np.median(along) < np.median(pair)  # wind along the facade: little pressure difference
    assert np.all(airing.flow({}, d, 180.0, 4.0, 0.0, 24.0) == 0)
    assert airing.windward(180.0, 180.0) == "front" and airing.windward(180.0, 0.0) == "back"
    assert airing.windward(180.0, 90.0) is None
    m = airing.minutes(pair, 84 * 2.3)
    assert m["p5"] < m["median"] < m["p95"]


def test_window_catalogue_follows_the_plan():
    a = parse(HOME)
    assert plan.window_sides(a) == {"living": "front", "master": "front", "kitchen": "back", "bed2": "front",
                                    "bed3": "front"}
    assert plan.window_sides(a | {"bays": "2"})["bed2"] == "back"
    assert "side" in plan.window_sides(a | {"end_unit": "yes"})
    assert plan.selected(a) == ["living", "master", "kitchen"]  # default
    assert plan.selected(a | {"windows": "none"}) == []
    assert plan.clean_windows(["kitchen", "living", "bogus"]) == "living,kitchen"
    assert plan.clean_windows("none") == "none" and plan.clean_windows("") == ""


def test_advice_picks_a_front_back_pair_and_says_where_the_wind_enters():
    a = parse(HOME | {"facing": "S"})
    v = plan.advice(a, WINTER | {"wind": 4.0, "wind_dir": 0.0})  # from the north: in through the kitchen
    assert v["pick"] == ["living", "kitchen"] and v["in_side"] == "back" and "같이 여세요" in v["headline"]
    best, single = v["rows"][0], v["rows"][1]
    assert best["best"] and int(best["value"].split("–")[0]) < int(single["value"].split("–")[0])
    arrows = {w["id"]: w["arrow"]["dir"] for w in v["drawing"]["windows"] if w["arrow"]}
    assert arrows == {"kitchen": "in", "living": "out"}
    assert v["through"] == "주방 창으로 들어와 거실 창으로 나가요"  # the wind line tells the indoor way
    assert v["open_min"] == int(v["minutes"].removesuffix("분").split("–")[-1])  # the airflow picture stops at the top
    from webapp.main import templates  # today's card: the drawing in place of the window scene, dots kitchen → living
    from webapp import chevrons
    marks = chevrons.view(v["drawing"], v["pick"])
    assert marks and all(m["rot"] in (0, 90, 180, 270) for m in marks)  # quarter turns keep the pixels square
    # a side window to a bottom one: across, a 45° cut at the turn, then down
    way = chevrons.octilinear([(80, 25), (35, 25), (35, 50)])
    assert way == [(80, 25), (39.0, 25.0), (35.0, 29.0), (35, 50)]
    turn = chevrons.place(way)
    assert {m["sprite"] for m in turn} == {"straight", "corner"} and {m["rot"] for m in turn} == {180, 90}
    spacing = [((p["x"] - q["x"]) ** 2 + (p["y"] - q["y"]) ** 2) ** .5 for p, q in zip(turn, turn[1:])]
    assert max(spacing) < chevrons.GAP + 0.01  # close together, the turn included
    html = templates.env.from_string('{% from "macros.html" import plan_mini %}{{ plan_mini(d, p) }}').render(
        d=v["drawing"], p=v["pick"])
    assert html.count("plan__glass--pick") == 2 and "plan__chev" in html
    calm = plan.advice(a, WINTER | {"wind": 0.8, "wind_dir": 0.0})
    assert calm["in_side"] is None and "온도 차" in calm["note"]
    along = plan.advice(a, WINTER | {"wind": 4.0, "wind_dir": 90.0})
    assert "나란히" in along["note"]
    front_only = plan.advice(a | {"windows": "living,master"}, WINTER | {"wind": 4.0, "wind_dir": 0.0})
    assert front_only["pick"] == ["living", "master"] and "반대쪽 창" in front_only["note"]
    assert plan.advice(a | {"windows": "none"}, None)["empty"]


def test_drawing_turns_with_the_facing():
    a = parse(HOME)
    south = plan.drawing(a | {"facing": "S"})["compass"]
    east = plan.drawing(a | {"facing": "E"})["compass"]
    assert south["nx"] == pytest.approx(south["cx"]) and south["ny"] < south["cy"]  # north up
    assert east["nx"] > east["cx"]  # front (east) down the screen puts north to the right
    three = plan.drawing(a | {"bays": "3"})
    assert {r["id"] for r in three["rooms"]} >= {"master", "living", "bed2", "bed3", "kitchen"}


def _fake_heat(_a):
    return json.loads((ART / "answer-cards-v1.json").read_text())[0]


def _fake_air(_a):
    m = json.loads((ART / "iaq-v0.json").read_text())["runs"][0]["metrics"]
    return dict(metrics=m, mech_installed=True, tdr=[0.25, 0.26])


def _raw():
    day0 = dt.datetime.now(today.KST).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    hours = [(day0 + dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(48)]
    return dict(wx=dict(current=dict(temperature_2m=-3.0, relative_humidity_2m=40),
                        hourly=dict(time=hours, temperature_2m=[-2.0] * 48, wind_speed_10m=[4.0] * 48,
                                    wind_direction_10m=[0.0] * 48)),
                aq=dict(current=dict(pm2_5=20.0, pm10=30.0), hourly=dict(time=hours, pm2_5=[20.0] * 48)),
                fetched=time.time())


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists() or not (ART / "iaq-v0.json").exists(),
                    reason="reference outputs missing")
def test_plan_page_saves_windows_without_recomputing(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "engine", Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air))
    monkeypatch.setattr(main.today, "get", lambda *_a, **_k: _raw())
    monkeypatch.setattr(main.today, "peek", lambda *_: (True, _raw()))
    client = TestClient(main.app)
    r = client.post("/runs", data=HOME, follow_redirects=False)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    page = client.get(f"/runs/{run_id}", params={"tab": "trade"}).text
    assert "data-plan" in page and "data-loading" not in page and "분</span> 여세요" in page
    # the card reads first; fixing the home's windows is a sheet with its own form ("다시 계산")
    assert 'href="#plan-edit"' in page and 'id="plan-edit"' in page and "다시 계산" in page
    assert "기본 모양으로 계산 중" in page and "분</span> 여세요" in page and "저장하고 다시 보기" not in page
    assert "가장 따뜻하고 미세먼지가 낮은 때" in page or "미세먼지가 가장 낮은 때" in page  # why that hour
    sheet = page.split('id="plan-edit"')[1].split("</form>")[0]
    assert "베이" not in sheet and "남향으로 계산" in sheet and "다시 계산하면 고른 내용이 저장돼요" in sheet
    r = client.post(f"/runs/{run_id}/plan", data={"win": ["living", "kitchen"], "facing": "E", "bays": "3",
                                                   "master": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("?tab=trade#plan")
    new_id = r.headers["location"].split("?")[0].rsplit("/", 1)[1]
    new = main.engine.get(new_id).answers
    assert new["windows"] == "living,kitchen" and new["facing"] == "E" and new["bays"] == "3"
    assert key_of(new, HEAT_KEYS) == key_of(main.engine.get(run_id).answers, HEAT_KEYS)  # no new engine run
    # the wizard carries the plan answers through an edit of the other answers
    start = client.get("/start", params={"from": new_id}).text
    assert 'name="windows" value="living,kitchen"' in start and 'name="facing" value="E"' in start
    assert client.get(f"/runs/{new_id}/part/plan").status_code == 200
    # no forecast cached yet: the drawing still renders (any wind direction) and JS swaps in the forecast version
    monkeypatch.setattr(main.today, "peek", lambda *_: (False, None))
    waiting = client.get(f"/runs/{new_id}", params={"tab": "trade"}).text
    assert "data-loading" in waiting
    monkeypatch.setattr(main.today, "peek", lambda *_: (True, _raw()))
    # today names the windows and links to the drawing
    client.get(f"/runs/{new_id}")
    now = client.get("/today").text
    assert "같이 여세요" in now and "추정한 범위예요" in now and "딱 " not in now
    said = r">약 \d+(–\d+)?분</span> 여세요"
    assert re.search(said, now) and re.search(said, page)
