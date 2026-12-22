"""Registry auto-fill (webapp/registry.py) on the stored Magok MG02 registry rows: no network."""
import json
import time
from pathlib import Path

import pytest

from webapp import registry as rg
from webapp import scope
from webapp.engine import parse

RAW = Path(__file__).resolve().parents[1] / "data" / "korea_apt" / "raw"
HOME = {"built": "2013", "area": "84", "position": "mid", "end_unit": "no"}


def magok_raw(code="A15721009", key=""):
    basis = json.loads((RAW / "magok_kapt_basis.json").read_text())["MG02"]
    return dict(code=code, basis=basis, lot=dict(how="lot", same=True, hhld=408, hhld_kapt=408),
                title=json.loads((RAW / "magok_MG02_getBrTitleInfo.json").read_text()),
                expos=json.loads((RAW / "magok_MG02_getBrExposPubuseAreaInfo.json").read_text()), flr=[],
                fetched="2026-12-07")


@pytest.fixture(scope="module")
def store():
    return rg.summarize(magok_raw())


def test_store_counts_every_home_and_no_shops(store):
    assert sum(len(u) for u in store["units"].values()) == 408  # K-apt households of 마곡엠밸리2단지
    assert "상가" not in store["dongs"] and store["heat"] == "지역난방"
    assert store["dongs"]["201"]["lines"]["4"] == [3, 13]  # line 4 of 201동 starts on the 3rd floor


def test_lookup_fills_the_home_questions(store):
    r = rg.lookup(store, "201동", " 404호")
    assert r["found"] and r["ask"] == []
    assert r["fill"] == dict(built="2014-06", era="2009", area="84", area_m2="114.86", position="mid",
                             end_unit="yes", heating="district")
    assert any("가장 가까워요" in n for n in r["notes"])  # 114.86 m2 is outside the 84 plan's range
    assert rg.lookup(store, "201", "1401")["fill"]["position"] == "top"
    assert rg.lookup(store, "201", "102")["fill"]["position"] == "low_ground"


def test_lowest_floor_above_empty_ground_is_asked_without_floor_areas(store):
    r = rg.lookup(store, "201", "304")  # line 4 starts on floor 3; no 층별개요 rows to tell pilotis
    assert r["found"] and "position" in r["ask"] and "position" not in r["fill"]


def test_permit_before_1987_leaves_the_era_to_the_completion_year(store):
    old = dict(store, dongs={k: dict(v, pms="19821123", use="19840401") for k, v in store["dongs"].items()})
    fill = rg.lookup(old, "201", "404")["fill"]
    assert "era" not in fill and fill["built"] == "1984-04"
    assert any("1987년 이전" in n for n in scope.fit_notes(parse(HOME | fill)))


def test_household_check_counts_units(store):
    assert store["lot"]["units"] == 408 and store["lot"]["same"]
    off = rg.summarize(dict(magok_raw(), lot=dict(how="lot", hhld=408, hhld_kapt=500)))
    assert not off["lot"]["same"] and "500" in rg.lookup(off, "201", "404")["warn"][0]


def test_unknown_building_or_unit(store):
    r = rg.lookup(store, "999", "101")
    assert not r["found"] and "201동" in r["dongs"]
    assert not rg.lookup(store, "201", "9999")["found"]


def test_rules():
    assert rg.parse_lot("서울특별시 구로구 구로동 103-6 구로오네뜨시티") == ("0", "0103", "0006")
    assert rg.parse_lot("서울특별시 강서구 마곡동 마곡엠밸리") is None
    assert rg.plan_of(84.97) == ("84", True) and rg.plan_of(49.8) == ("59", False)
    assert rg.clean_lines([1, 2, 3, 5]) and rg.clean_lines([1, 2])
    assert not rg.clean_lines([1, 3]) and not rg.clean_lines(list(range(1, 9))) and not rg.clean_lines([2])
    assert rg.dong_key("201동") == "201" and rg.digits("12층1202호") == "1202"


def test_pilotis_from_floor_areas():
    raw = magok_raw()
    raw["flr"] = [dict(dongNm="201동", flrGbCdNm="지상", flrNo=f, area=60.0 if f == 1 else 500.0) for f in range(1, 15)]
    store = rg.summarize(raw)
    assert store["dongs"]["201"]["f1_ratio"] == pytest.approx(0.12)
    # 201동 has lines starting on floor 1, so its floor-3 start of line 4 is still asked (not every line is up)
    assert "position" in rg.lookup(store, "201", "304")["ask"]


def test_background_fetch_and_cache(tmp_path):
    reg = rg.Registry(cache=tmp_path, fetch=magok_raw, key="test")
    state, _, _ = reg.get("A15721009")
    assert state in ("loading", "ready")
    for _ in range(100):
        state, store, _ = reg.get("A15721009")
        if state == "ready":
            break
        time.sleep(0.05)
    assert state == "ready" and store["name"] == "마곡엠밸리2단지"
    assert (tmp_path / "A15721009.json").exists()
    assert rg.Registry(cache=tmp_path / "none", key="").get("A1")[0] == "off"


def test_damaged_store_is_fetched_again(tmp_path):
    good = json.dumps(rg.summarize(magok_raw()), ensure_ascii=False).encode()
    inside = next(i for i, b in enumerate(good) if b > 127) + 1  # the cut falls inside a Korean character
    f = tmp_path / "A15721009.json"
    for damaged in (b"", good[: len(good) // 2], good[:inside], b"null", b"[]", b"{}"):
        f.write_bytes(damaged)
        reg = rg.Registry(cache=tmp_path, fetch=magok_raw, key="test")
        assert reg.get("A15721009")[0] in ("loading", "ready")
        for _ in range(200):
            state, store, _ = reg.get("A15721009")
            if state == "ready":
                break
            time.sleep(0.02)
        assert state == "ready" and store["name"] == "마곡엠밸리2단지", damaged[:20]
        assert [p.name for p in tmp_path.iterdir()] == [f.name]  # nothing half-written is left beside it
    f.write_bytes(b"")
    assert rg.Registry(cache=tmp_path, key="").get("A15721009")[0] == "off"


def test_store_is_replaced_only_when_complete(tmp_path, monkeypatch):
    reg = rg.Registry(cache=tmp_path, key="")
    reg._write("A1", {"dongs": {}, "name": "old"})

    def stop(self, target):
        raise OSError("stopped halfway")
    monkeypatch.setattr(rg.Path, "replace", stop)
    with pytest.raises(OSError):
        reg._write("A1", {"dongs": {}, "name": "new"})
    assert reg.get("A1")[1]["name"] == "old"


def test_failed_fetch_reports_and_waits(tmp_path):
    def boom(code, key):
        raise rg.RegistryError("건축물대장에서 단지 대지를 찾지 못했어요")
    reg = rg.Registry(cache=tmp_path, fetch=boom, key="test")
    reg.get("X1")
    for _ in range(100):
        state, _, err = reg.get("X1")
        if state == "error":
            break
        time.sleep(0.05)
    assert state == "error" and "대지" in err


def test_exact_area_is_kept_and_noted():
    a = parse(HOME | {"area_m2": "114.86"})
    assert a["area_m2"] == "114.86" and parse(HOME | {"area_m2": "abc"})["area_m2"] == ""
    assert any("114.9㎡" in n for n in scope.fit_notes(a))
    assert scope.fit_notes(parse(HOME | {"area_m2": "84.97"})) == []
