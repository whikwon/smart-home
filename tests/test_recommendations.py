"""Regression cases for the winter guide. No generated artifacts or network required."""
import datetime as dt

import numpy as np
import pytest

from airlab import answers_v1, cool_v1, iaq_v0, spec_v1
from webapp import cards, engine, questions

HOME = dict(era="2009", area="84", position="mid", end_unit="no")


def answers(**changes):
    return engine.parse(HOME | changes)


@pytest.mark.parametrize("year", [2009, 2012, 2015, 2017, 2020])
@pytest.mark.parametrize("extended", [True, False])
def test_new_windows_ignore_the_answer(year, extended):
    for model in (spec_v1, cool_v1):
        def draw(state):
            home = model.Home(84, year, "mid", extended=extended, window_state=state)
            return model.draw_building(np.random.default_rng(1), home)

        original = draw("original")
        for state in ("balcony", "full", "unknown", "replaced"):
            assert draw(state) == original


def test_ventilation_is_independent_of_insulation_era():
    before, after = [questions.era_of_approval(dt.date(2006, m, 1)) for m in (1, 2)]
    for era, vent, installed in [(before, "", False), (after, "", True), ("1990", "long", True),
                                 ("2009", "absent", False), ("1990", "never", True)]:
        a = answers(era=era, vent=vent)
        home, hh, habits = engine.to_engine(a)
        if era in (before, after):
            assert home.year == 2003
        rng = np.random.default_rng(4)
        b = spec_v1.draw_building(rng, home)
        h = spec_v1.draw_household(rng, hh)
        assert (b["mech_eff"] > 0) == installed
        assert iaq_v0.draw_iaq(rng, home, b, h, habits)["mech"] is installed
    assert engine.to_engine(answers(era=questions.era_of_approval(dt.date(2007, 1, 1))))[0].has_ventilator


def q(low, mid, high):
    return dict(p5=low, median=mid, p95=high)


def by_id(vm, key):
    return next(c for c in vm["cards"] if c["id"] == key)


@pytest.fixture(scope="module")
def pilotis():
    a = answers(era="2006", position="low_pilotis", vent="short", mode="continuous", closed_rooms="0")
    home, hh, _ = engine.to_engine(a)
    return a, answers_v1.compute(home, hh, n=4)


def test_pilotis_and_observed_away_are_distinct_from_savings(pilotis):
    a, out = pilotis
    vm = cards.heat_cards(out, a)
    assert "필로티" in next(r for r in vm["compare"]["rows"] if r["me"])["name"]
    assert "계량 자료 관찰" in by_id(vm, "away-days")["chips"][0]["label"]
    for key in ("away-days", "day-away"):  # neither has a number the evidence supports: say why instead
        card = by_id(vm, key)
        assert card["applicable"] if "applicable" in card else True
        assert not {"stat", "bars", "value", "effect"} & card.keys() and "숫자" in card["answer"]
        assert "%" not in str(card)
    assert not {"windows", "ventilation", "away-days", "day-away"} & {r["anchor"] for r in vm["ranking"]}
    assert all(t["href"] == "#setpoint" and "건물 전체" in t["detail"] for t in vm["tips"])
    assert "적어도" not in str(vm)
    assert "원래 창일 때" in by_id(vm, "windows")["answer"]
    assert "우리 집만" in answers_v1.render(out)
    assert "kwh_m2_saved_per_day" not in out["cards"]["away_days"]


def test_ventilator_uses_current_habit(pilotis):
    a, out = pilotis
    vm = cards.heat_cards(out, a)
    v = by_id(vm, "ventilation")
    assert v["effect"] == pytest.approx(-100 * out["cards"]["ventilation"]["current_vs_off"]["median"])
    assert "2시간" in v["sub"]
    for habit in ("never", ""):
        v = by_id(cards.heat_cards(out, a | {"vent": habit}), "ventilation")
        assert "effect" not in v
    assert "이미" in by_id(cards.heat_cards(out, a | {"vent": "never"}), "ventilation")["sub"]


def test_no_ranking_or_tip_for_missing_base_or_inapplicable_actions(pilotis):
    a, out = pilotis
    low = answers_v1._pct(np.array([1.0]), np.array([False]))
    replacements = dict(setpoint=out["cards"]["setpoint"] | {"building": low},
                        compare={"vs_mid": {"mid": low}})
    vm = cards.heat_cards(out | {"cards": out["cards"] | replacements},
                          a | {"mode": "weekday_day_off", "room_control": "no"})
    assert not vm["tips"] and not vm["ranking"]
    for key in ("setpoint", "day-away", "close-room"):
        assert not by_id(vm, key)["applicable"]
    assert vm["compare"]["value"] == "비교 어려움"


def test_low_confidence_estimates_are_not_tips(pilotis):
    a, out = pilotis
    replacements = dict(setpoint=out["cards"]["setpoint"] | {"building": q(-0.1, -0.06, 0.01)})
    assert not cards.heat_cards(out | {"cards": out["cards"] | replacements}, a)["tips"]
    assert not cards.heat_cards(out, a | {"heating": "central"})["tips"]


def test_follow_up_depends_on_era_and_equipment():
    def missing(**kw):
        return [question.key for question in engine.unanswered_priority(answers(**kw))]
    assert missing(era="1990")[0] == "window_replaced"
    assert missing(era="2006", window_replaced="full")[0] == "vent"
    assert missing()[0] == "vent" and "window_replaced" not in missing()
    assert "master_sleepers" not in missing(people="1")
    assert "mode" not in missing(heating="central", control="valve")


def test_door_keeps_one_person_homes_and_crossing_is_not_a_tip():
    m = dict(wake_co2_door_closed=q(900, 1300, 1700), wake_co2_door_open=q(500, 750, 900),
             wake_co2_door_closed_2p={}, wake_co2_door_open_2p={})
    a = answers(people="1", vent="absent", door="closed")
    vm = cards.air_cards({"metrics": m}, a)
    assert by_id(vm, "door")["rows"][0]["verdict"]["key"] == "mixed"
    assert not vm["tips"]
    m["wake_co2_door_closed"] = q(1100, 1300, 1700)
    assert cards.air_cards({"metrics": m}, a)["tips"][0]["href"] == "#door"
    assert not cards.air_cards({"metrics": m}, a | {"door": ""})["tips"]


def test_short_ventilation_compares_with_actual_schedule():
    m = dict(wake_co2_vent_off=q(1600, 2000, 2500), wake_co2_vent_night=q(600, 700, 850),
             wake_co2_base=q(1100, 1400, 1700))
    res = dict(metrics=m, mech_installed=True)
    vm = cards.air_cards(res, answers(vent="short"))
    assert vm["tips"][0]["value"] == "50%"
    assert [r["me"] for r in vm["tradeoffs"][0]["rows"]] == [False, True, False]
    m["wake_co2_base"] = q(950, 1400, 1700)
    assert not cards.air_cards(res, answers(vent="short"))["tips"]
    assert not cards.air_cards(res, answers())["tips"]


def test_condensation_range_cannot_become_a_safe_limit():
    m = dict(master_rh_humid_50=q(35, 42, 49), mould_risk_share_humid_50=0.0,
             condensation_day_share_humid_50=q(0, 0.02, 0.483))
    vm = cards.air_cards(dict(metrics=m, tdr=[0.26, 0.40]), answers(humidifier="yes"))
    h = by_id(vm, "humidity")
    assert "48%" in h["table"][0]["cond_range"]
    assert not vm["tips"] and "안전해요" not in h["sub"]


def test_pairs_exclude_different_eras_and_ties():
    from airlab.guide_validation import agreement

    era = np.array([1, 1, 1, 2, 2, 3])
    obs = np.array([1, 1, 3, 2, 3, 4])
    pred = np.array([2, 4, 3, 1, 1, 4])
    assert agreement(era, obs, pred, repeats=50)[:3] == (1, 2, 0.5)
    assert agreement(era, obs, np.ones(6)) is None


@pytest.mark.parametrize("control", ["timer", "water", "none"])
def test_non_temperature_controls_are_never_treated_as_setpoints(control, pilotis):
    from webapp import scope

    a, out = pilotis
    a = answers(comfort=control)
    assert engine.to_engine(a)[1].comfort is None
    assert "기본 분포" in scope.fit_notes(a)[0]
    vm = cards.heat_cards(out, a)
    assert not vm["tips"]
    assert all(not by_id(vm, key)["applicable"] for key in scope.NEEDS_THERMOSTAT)


def test_room_control_only_supplies_a_default_for_unanswered_room_counts():
    no_control = answers(room_control="no")
    assert engine.to_engine(no_control)[1].closed_rooms == 0
    assert engine.to_engine(answers(room_control="no", closed_rooms="1"))[1].closed_rooms == 1
    assert engine.to_engine(answers())[1].closed_rooms is None
    assert "closed_rooms" not in {q.key for q in engine.unanswered_priority(no_control)}
    assert engine.key_of(no_control, engine.HEAT_KEYS) != engine.key_of(answers(), engine.HEAT_KEYS)


def test_evidence_includes_auditable_results_and_working_source_urls():
    from fastapi.testclient import TestClient

    from webapp import main

    page = TestClient(main.app).get("/evidence")
    assert page.status_code == 200
    assert "1,834/3,526" in page.text and "1.44%" in page.text
    assert "KEER15_14-2_90.pdf" in page.text
    assert 'href="model-spec-v1.md"' not in page.text
    assert "19.9%" in page.text and "11.6%" in page.text  # the model error stands next to the guess it loses to


def test_no_model_baselines_leave_the_complex_out():
    from airlab.guide_validation import baseline_errors
    era = np.array([1, 1, 1, 2])
    obs = np.array([10.0, 10.0, 20.0, 40.0])
    # all others: 20, 20, 10, 10 -> errors 1, 1, .5, .75; same era: 15, 15, 10 and (alone) 10 -> .5, .5, .5, .75
    assert baseline_errors(era, obs) == (0.875, 0.5)


def test_previous_result_flags_ambiguous_era_and_ventilation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from webapp import main

    old = answers(era="2003", vent="never")
    del old["room_control"]
    previous_id = engine.key_of(old, tuple(k for k in engine.RUN_KEYS if k != "room_control"))
    store = engine.Engine(tmp_path)
    monkeypatch.setattr(store._pool, "submit", lambda *_: None)  # render while calculations are queued
    store._save("answers", previous_id, old)
    monkeypatch.setattr(main, "engine", store)
    client = TestClient(main.app)
    page = client.get(f"/runs/{previous_id}")
    assert "승인 구간이 둘로 나뉘었어요" in page.text and "예전 ‘안 켠다’" in page.text
    assert "승인 구간이 둘로 나뉘었어요" not in client.get(f"/runs/{client.cookies[main.LAST_RUN]}").text


def test_co2_note_describes_estimates_instead_of_daily_frequency():
    high = dict(p5=1100, p95=1400)
    mixed = dict(p5=900, p95=1100)
    low = dict(p5=700, p95=950)
    assert "추정 범위는 참고선(1,000ppm)보다 높아요" in cards.co2_note(high, mixed, "열")
    assert "추정 범위는 참고선(1,000ppm)을 포함해요" in cards.co2_note(mixed, low, "켜")
