"""Room-by-room airflow (airlab/roomflow.py) and its view on the drawn plan (webapp/plan.py airflow_view)."""

import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from airlab import roomflow as rf
from webapp import floorplan as F
from webapp import main, plan
from webapp.engine import Engine

ART = Path(__file__).resolve().parents[1] / "artifacts"
HOME = {"built": "2013", "area": "84", "position": "mid", "end_unit": "no"}


def _run(opened, shut=frozenset(), wind_dir=0.0, u10=4.0):
    p = F.template("slab84_4bay")
    ops = {o["id"]: o for o in F.openings(p, 180.0)}
    volumes, gaps = F.network(p, set(shut))
    res = rf.solve(volumes, [rf.Window(i, ops[i]["room"], ops[i]["w"], ops[i]["h"], ops[i]["az"], ops[i]["sr"])
                             for i in opened], [rf.Gap(g["a"], g["b"], g["kind"], g["length"]) for g in gaps],
                   u10, wind_dir, -2.0)
    return p, gaps, res


def test_network_doors_follow_the_plan():
    p, gaps, _ = _run([])
    names = {r.id: r.name for r in p.rooms}
    pairs = {(names[g["a"]], names[g["b"]], g["kind"]) for g in gaps}
    assert ("거실", "주방·식당", "open") in pairs  # open plan
    assert ("욕실", "안방", "door") in pairs and ("드레스룸", "안방", "door") in pairs  # en suite
    assert ("작은방1", "거실", "door") in pairs


def test_mass_balance_and_dead_ends():
    p, gaps, r = _run(["w2", "w4"])  # living (front) + kitchen (back), north wind
    assert abs(sum(r.q_window.values())) < 1.0
    assert r.q_window["w4"] > 1000 and r.q_window["w2"] < -1000  # in at the back, out at the front
    for g, q in zip(gaps, r.q_gap):
        if g["kind"] == "door":
            assert abs(q) < 1.0  # bedrooms are dead ends: no through-flow, only doorway mixing


def test_one_window_or_wind_along_the_facade_gives_no_through_flow():
    assert abs(_run(["w2"])[2].q_window["w2"]) < 1.0
    assert all(abs(q) < 1.0 for q in _run(["w2", "w4"], wind_dir=90.0)[2].q_window.values())


def test_fresh_air_fill_order():
    p, _, r = _run(["w2", "w4"])
    idx = {rid: i for i, rid in enumerate(r.rooms)}
    end = r.old[-1]
    kitchen, living, bath = (idx[x.id] for x in p.rooms if x.name in ("주방·식당", "거실", "욕실"))
    assert end[kitchen] < 0.1 and end[living] < 0.1 and end[bath] > 0.3  # the path refreshes first
    assert np.all(np.diff(r.old, axis=0) <= 1e-9)  # old air only ever leaves
    # a bedroom with its own window: closing its door barely matters, opening the window does
    bed = next(x.id for x in p.rooms if x.name == "작은방1")
    no_win = _run(["w2", "w4"])[2].old[-1][idx[bed]]
    with_win = _run(["w2", "w4", "w1"])[2].old[-1][idx[bed]]
    assert with_win < no_win


def test_airflow_view_shapes(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "STORE", tmp_path)
    a = HOME | {"facing": "S", "plan": F.save(F.template("slab84_4bay"))}
    v = plan.airflow_view(a, {"hour": 14, "day": "오늘", "temp": -2.0, "wind": 4.0, "wind_dir": 0.0})
    assert v["own"] and set(v["open"]) == {"w2", "w4"} and v["links"]
    assert all(len(r["old"]) == len(v["times"]) for r in v["rooms"]) and v["times"][-1] == pytest.approx(plan.AIRFLOW_MIN)
    assert v["summary"].endswith(("더 오래 걸려요", "모든 방 공기가 바뀌어요"))  # one plain line, no door advice
    at = plan.airflow_view(a, {"hour": 14, "day": "오늘", "temp": -2.0, "wind": 4.0, "wind_dir": 0.0}, at=12)
    names = {r["name"] for r in at["rooms"] if r["kind"] not in ("entry", "balcony")}
    assert set(at["slow_at_open"]) | set(at["fast_at_open"]) == names  # every lived-in room, by the 0.5 rule
    assert "현관·복도" not in at["slow_at_open"] + at["fast_at_open"]
    assert at["clear_min"] is None or at["clear_min"] % 5 == 0
    shut = plan.airflow_view(a, None, ["w2", "w4"], {"r2"})
    assert shut["shut"] == ["r2"] and shut["wind"]["guessed"]
    if "r2" in {r["id"] for r in shut["rooms"] if r["old"][10] >= 0.7}:
        assert "방문을 열어 두면 빨라져요" in shut["summary"]  # the door is the lever only when it is shut
    assert plan._topic(["드레스"]) == "드레스는" and plan._topic(["거실", "욕실"]) == "거실 · 욕실은"


def _fake_heat(_a):
    return json.loads((ART / "answer-cards-v1.json").read_text())[0]


def _fake_air(_a):
    m = json.loads((ART / "iaq-v0.json").read_text())["runs"][0]["metrics"]
    return dict(metrics=m, mech_installed=True, tdr=[0.25, 0.26])


@pytest.mark.skipif(not (ART / "answer-cards-v1.json").exists() or not (ART / "iaq-v0.json").exists(),
                    reason="reference outputs missing")
def test_airflow_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "engine", Engine(cache=tmp_path, heat=_fake_heat, air=_fake_air))
    monkeypatch.setattr(main.today, "peek", lambda *_: (False, None))
    client = TestClient(main.app)
    run_id = client.post("/runs", data=HOME, follow_redirects=False).headers["location"].rsplit("/", 1)[1]
    r = client.get(f"/runs/{run_id}/airflow")
    assert r.status_code == 200 and not r.json()["own"]  # no drawn plan yet: the closest starting shape
    r = client.get(f"/runs/{run_id}/airflow", params={"open": "w2,w4,bogus", "shut": "r1,nope"}).json()
    assert r["open"] == ["w2", "w4"] and r["shut"] == ["r1"]
    page = client.get(f"/runs/{run_id}", params={"tab": "trade"}).text
    assert "data-airflow" in page and "data-af-fallback" in page
