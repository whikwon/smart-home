"""Drawn floor plans (webapp/floorplan.py), their window advice (webapp/plan.py) and the editor routes."""

import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from airlab import airing
from webapp import floorplan as F
from webapp import main, plan
from webapp.engine import HEAT_KEYS, Engine, key_of, parse

ART = Path(__file__).resolve().parents[1] / "artifacts"
HOME = {"built": "2013", "area": "84", "position": "mid", "end_unit": "no"}
HOUR = {"hour": 11, "day": "내일", "temp": -2.0, "wind": 4.0, "wind_dir": 0.0}


def test_templates_parse_tile_and_pass_the_area_check():
    for name, t in F.TEMPLATES.items():
        p = F.template(name)
        assert p.template == name
        s = F.summary(p, {"slab84_4bay": 84.0, "tower_corner": 84.0, "corridor": 45.0}.get(name, 59.0), True)
        assert s["check"]["ok"], name
        assert sum(s["zone_m2"]) == pytest.approx(s["area"], abs=0.2)
        assert F.openings(p, 180.0), name  # every template has windows to outdoors


def test_parse_rejects_bad_input():
    with pytest.raises(F.PlanError):
        F.parse({"rooms": []})
    with pytest.raises(F.PlanError):
        F.parse({"rooms": [dict(id="a", kind="living", x=0, y=0, w=100, h=3000)]})  # too small
    with pytest.raises(F.PlanError):
        F.parse({"rooms": [dict(id="a", kind="living", x=0, y=0, w=3000, h=3000)],
                 "windows": [dict(room="zzz", side="S", w=1)]})
    p = F.parse({"rooms": [dict(id="a", kind="weird", name="<b>", x=0, y=0, w=3000, h=3000, sides={"N": "bad"})]})
    assert p.rooms[0].kind == "other" and p.rooms[0].sides["N"] == "out" and p.rooms[0].name == "<b>"
    assert F.parse(F.to_json(p)) == p  # round trip


def test_outer_walls_and_exposure():
    p = F.parse({"rooms": [dict(id="a", kind="living", x=0, y=0, w=4000, h=3000, sides={"E": "nb"}),
                           dict(id="b", kind="kitchen", x=0, y=-2000, w=2000, h=2000, sides={"N": "core"})]})
    a = p.room("a")
    assert F.outer_segments(p, a, "N") == [(2000.0, 4000.0)]  # the kitchen covers the left half of its top
    s = F.summary(p)
    assert s["exposure_m"]["core"] == pytest.approx(2.0) and s["exposure_m"]["nb"] == pytest.approx(3.0)
    assert F.side_az("S", 180) == 180 and F.side_az("E", 180) == 90 and F.side_az("W", 90) == 180


def test_gallery_order_and_corner_unit_windows():
    assert F.suggest({"area": "59"})[0] == "slab59_3bay" and F.suggest({"area": "84"})[0] == "slab84_4bay"
    assert F.suggest({"area": "84"}, "복도식")[0] == "corridor"
    labels = [o["label"] for o in F.openings(F.template("tower_corner"), 180.0)]
    assert "안방 앞 창" in labels and "안방 옆 창" in labels  # a corner room names the wall of each window
    t = F.thumb(F.template("tower_corner"))
    assert t["rooms"] and any(w["kind"] == "core" for w in t["walls"])


def test_windows_through_a_balcony_and_onto_the_core():
    p = F.parse({"rooms": [dict(id="a", kind="living", x=0, y=0, w=4000, h=4000, sides={"N": "core"}),
                           dict(id="b", kind="balcony", x=0, y=4000, w=4000, h=1500)],
                 "windows": [dict(room="a", side="S", w=3), dict(room="a", side="N", w=1)]})
    ops = F.openings(p, 180.0)
    assert [o["label"] for o in ops] == ["거실 창 (발코니 너머)"]  # the core window is not an airing window


def test_any_wall_airing_matches_the_pair_physics():
    o = [airing.Opening("f", 3.0, 2.2, 180.0, 0.25), airing.Opening("b", 1.5, 1.2, 0.0, 0.25)]
    d = airing.draw_openings(o)
    total, q = airing.flow_openings(o, d, 4.0, 0.0, 24.0)
    assert np.all(q[:, 1] > 0) and np.all(q[:, 0] < 0)  # north wind: in at the back, out at the front
    assert np.allclose(q.sum(1), 0, atol=1e-3)  # mass balance
    along, q2 = airing.flow_openings(o, d, 4.0, 90.0, 24.0)
    assert np.allclose(q2, 0, atol=1e-6) and np.median(along) < np.median(total)
    one, _ = airing.flow_openings(o[:1], d, 4.0, 0.0, 24.0)
    assert np.median(one) < np.median(total)


def test_advice_on_a_drawn_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "STORE", tmp_path)
    k = F.save(F.template("slab84_4bay"))
    assert (tmp_path / f"plan-{k}.json").exists()
    a = parse(HOME) | {"plan": k, "facing": "S"}
    v = plan.advice(a, HOUR)
    assert "거실 창" in v["headline"] and "주방" in v["headline"] and v["in_side"] == "N"
    assert v["drawing"]["walls"] and any(w["kind"] == "core" for w in v["drawing"]["walls"])
    assert v["open_min"] >= 1 and v["minutes"].endswith(f"{v['open_min']}분")
    c = plan.candidates(a)
    assert c["floor"] and len(c["ids"]) == 6 and c["selected"] == c["ids"]


def _fake_heat(_a):
    return json.loads((ART / "answer-cards-v1.json").read_text())[0]


def _fake_air(_a):
    m = json.loads((ART / "iaq-v0.json").read_text())["runs"][0]["metrics"]
    return dict(metrics=m, mech_installed=True, tdr=[0.25, 0.26])


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists() or not (ART / "iaq-v0.json").exists(),
                    reason="reference outputs missing")
def test_editor_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "engine", Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air))
    monkeypatch.setattr(F, "STORE", tmp_path)
    monkeypatch.setattr(main.today, "peek", lambda *_: (False, None))
    client = TestClient(main.app)
    run_id = client.post("/runs", data=HOME, follow_redirects=False).headers["location"].rsplit("/", 1)[1]
    page = client.get(f"/runs/{run_id}/plan/edit")
    assert page.status_code == 200 and "plan-data" in page.text and "우리 집과 비슷한 모양" in page.text
    assert page.text.index("?start=slab84_4bay") < page.text.index("?start=slab59_3bay")  # 84 m2: 4-bay first
    tower = client.get(f"/runs/{run_id}/plan/edit", params={"start": "tower_corner"}).text
    assert '"template": "tower_corner"' in tower and "다른 모양으로 다시 시작하기" in tower
    data = F.to_json(F.template("slab59_3bay"))
    r = client.post(f"/runs/{run_id}/plan/edit", data={"plan": json.dumps(data)}, follow_redirects=False)
    assert r.status_code == 303
    new_id = r.headers["location"].split("?")[0].rsplit("/", 1)[1]
    a = main.engine.get(new_id).answers
    assert a["plan"] and key_of(a, HEAT_KEYS) == key_of(main.engine.get(run_id).answers, HEAT_KEYS)
    result = client.get(f"/runs/{new_id}", params={"tab": "trade"}).text
    assert "plan__wall--core" in result and "평면 고치기" in result
    # ticking windows on the card rewrites the drawn plan's open flags
    r = client.post(f"/runs/{new_id}/plan", data={"win": ["w1", "w4"], "facing": "SE"}, follow_redirects=False)
    after = main.engine.get(r.headers["location"].split("?")[0].rsplit("/", 1)[1]).answers
    fp = F.load(after["plan"], tmp_path)
    assert [w.open for w in fp.windows] == [False, True, False, False, True] and after["facing"] == "SE"
    assert client.post(f"/runs/{new_id}/plan/edit", data={"plan": "{nope"}).status_code == 400
    cleared = client.post(f"/runs/{new_id}/plan/edit", data={"clear": "1"}, follow_redirects=False)
    assert main.engine.get(cleared.headers["location"].split("?")[0].rsplit("/", 1)[1]).answers["plan"] == ""
