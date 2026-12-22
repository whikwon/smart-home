"""Auto-fill from public registries (docs/model-spec-v1.1.md §1): pick a complex, type 동·호, and the home questions
are answered from the building registry instead of asked.

Per complex, once (then cached under runs/registry/): K-apt basis V5 (lot, 법정동 code, households, heating, corridor
type), 건축HUB 표제부 (per 동: permit and completion dates, floors), 전유공용면적 (every unit's floor and private area)
and 층별개요 (floor areas, for the pilotis rule). About 5-100 calls, so it runs in the background when a complex is
picked, and the lookup itself is local.

The 동·호 a household types are used for the lookup only; they are not stored in the answers.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import re
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

import numpy as np
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .questions import era_of_approval

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "runs" / "registry"
BASIS_JSONL = ROOT / "data" / "seoul_apt" / "raw" / "kapt_basis_v5.jsonl"
API = "https://apis.data.go.kr/1613000/"
BASIS = "AptBasisInfoServiceV5/getAphusBassInfoV5"
HUB = "BldRgstHubService/"
MIN_INTERVAL_S = 0.4  # data.go.kr answers bursts with HTTP 429
RETRIES = 10  # 5.3 % of calls needed a retry in the 30-complex test; none failed within 10 (spec v1.1 §1)
MAX_PAGES = 120  # a 법정동 scan reads at most 12,000 title rows
UNIT_PAGES = 400  # 전유공용면적 of the largest complexes (about 10,000 households) runs to a few hundred pages
SCOPE = {"59": (55.0, 65.0), "84": (80.0, 90.0)}  # the two plans v1 computes (magok_v1check.SCOPE)
PILOTIS_RATIO = 0.5  # 1F area below half a typical floor: pilotis (spec v1.1 §1)
HHLD_TOL = 0.02  # lot households within 2 % of K-apt counts as the same complex
RETRY_AFTER_S = 600  # a failed complex is tried again after 10 minutes
OLDEST_ERA = dt.date(1987, 1, 1)  # the first approval era v1 computes (questions.ERA_OPTIONS)


class RegistryError(RuntimeError):
    pass


def load_key() -> str | None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("DATA_GO_KR_KEY="):
                return line.split("=", 1)[1].strip() or None
    return None


# ---------------------------------------------------------------- calls
_lock = threading.Lock()
_last = [0.0]


def _pace() -> None:
    with _lock:
        wait = _last[0] + MIN_INTERVAL_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()


def call(path: str, params: dict, key: str) -> dict:
    url = API + path + "?" + urllib.parse.urlencode(dict(params, serviceKey=key, _type="json"))
    last = ""
    for attempt in range(RETRIES):
        _pace()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (smart-home)"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                text = resp.read().decode("utf-8", "replace")
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS" in text:
                raise RegistryError("공공데이터 하루 호출 한도에 닿았어요")
            data = json.loads(text) if text.strip() else None
            if data and "response" in data:
                code = data["response"]["header"]["resultCode"]
                if code in ("00", "03"):  # 03 = no data
                    return data
                if code == "22":
                    raise RegistryError("공공데이터 하루 호출 한도에 닿았어요")
                last = f"resultCode {code}"
            else:
                last = "empty"
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = type(e).__name__
        time.sleep(min(10, 1 + attempt * 1.5))
    raise RegistryError(f"{path}: {last}")


def items(data: dict | None) -> list[dict]:
    if not data:
        return []
    body = data["response"]["body"]
    it = body.get("item") or (body.get("items") or {}).get("item") or []
    return [it] if isinstance(it, dict) else list(it)


def pages(op: str, params: dict, key: str, max_pages: int = MAX_PAGES) -> list[dict]:
    rows: list[dict] = []
    for page in range(1, max_pages + 1):
        data = call(HUB + op, dict(params, numOfRows="100", pageNo=str(page)), key)
        got = items(data)
        rows += got
        total = int(data["response"]["body"].get("totalCount") or 0) if data else 0
        if not got or len(rows) >= total:
            break
    return rows


# ---------------------------------------------------------------- fetch one complex
def basis_local(code: str) -> dict | None:
    """The K-apt basis record when an earlier batch already fetched it (data/seoul_apt/raw)."""
    if BASIS_JSONL.exists():
        for line in BASIS_JSONL.read_text().splitlines():
            if f'"{code}"' in line:
                rec = json.loads(line)
                it = items(rec) if rec.get("kaptCode") == code and "response" in rec else []
                if it:
                    return it[0]
    return None


def parse_lot(addr: str) -> tuple[str, str, str] | None:
    """'서울특별시 구로구 구로동 103-6 구로오네뜨시티' -> (platGbCd, bun, ji) = ('0', '0103', '0006')."""
    for tok in addr.split()[2:]:
        m = re.fullmatch(r"(산)?(\d{1,4})(?:-(\d{1,4}))?(?:번지)?", tok)
        if m:
            return ("1" if m[1] else "0", m[2].zfill(4), (m[3] or "0").zfill(4))
    return None


def _apt_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if int(r.get("hhldCnt") or 0) > 0]


def _hhld(rows: list[dict]) -> int:
    return sum(int(r.get("hhldCnt") or 0) for r in rows)


def _core(name: str) -> str:
    return re.sub(r"(아파트|\s|\(.*?\))", "", name or "")


def find_lot(basis: dict, key: str) -> tuple[dict, list[dict]]:
    """The registry lot of a K-apt complex: its K-apt lot number first, else a scan of the 법정동 matching the road
    address or name and the household count (spec v1.1 §1)."""
    bjd = basis.get("bjdCode", "")
    want = int(float(basis.get("kaptdaCnt") or 0))
    base = dict(sigunguCd=bjd[:5], bjdongCd=bjd[5:])
    lot = parse_lot(basis.get("kaptAddr", ""))
    if lot:
        gb, bun, ji = lot
        rows = pages("getBrTitleInfo", dict(base, platGbCd=gb, bun=bun, ji=ji), key)
        if _apt_rows(rows):
            got = _hhld(_apt_rows(rows))
            return dict(platGbCd=gb, bun=bun, ji=ji, how="lot", hhld=got, hhld_kapt=want,
                        same=abs(got - want) <= HHLD_TOL * max(want, 1)), rows
    road = (basis.get("doroJuso") or "").split()[-2:]  # e.g. ['마곡서1로', '146']
    core = _core(basis.get("kaptName", ""))
    allrows = pages("getBrTitleInfo", base, key)
    by_lot = defaultdict(list)
    for r in allrows:
        by_lot[(r.get("platGbCd", "0"), r.get("bun", ""), r.get("ji", ""))].append(r)
    best = None
    for (gb, bun, ji), rows in by_lot.items():
        apt = _apt_rows(rows)
        if not apt:
            continue
        named = any(core and core in _core(r.get("bldNm", "")) for r in apt)
        addressed = len(road) == 2 and any(" ".join(road) in (r.get("newPlatPlc") or "") for r in apt)
        if not (named or addressed):
            continue
        gap = abs(_hhld(apt) - want)
        if best is None or gap < best[0]:
            best = (gap, gb, bun, ji, rows)
    if best is None:
        raise RegistryError("건축물대장에서 단지 대지를 찾지 못했어요")
    gap, gb, bun, ji, rows = best
    got = _hhld(_apt_rows(rows))
    return dict(platGbCd=gb, bun=bun, ji=ji, how="scan", hhld=got, hhld_kapt=want,
                same=gap <= HHLD_TOL * max(want, 1)), rows


def fetch_complex(code: str, key: str) -> dict:
    """Raw registry rows of one complex."""
    basis = basis_local(code)
    if basis is None:
        it = items(call(BASIS, dict(kaptCode=code), key))
        if not it:
            raise RegistryError("K-apt에 단지 기본 정보가 없어요")
        basis = it[0]
    lot, title = find_lot(basis, key)
    bjd = basis["bjdCode"]
    params = dict(sigunguCd=bjd[:5], bjdongCd=bjd[5:], platGbCd=lot["platGbCd"], bun=lot["bun"], ji=lot["ji"])
    expos = pages("getBrExposPubuseAreaInfo", params, key, UNIT_PAGES)
    flr = pages("getBrFlrOulnInfo", params, key)
    return dict(code=code, basis=basis, lot=dict(lot, bjd=bjd), title=title, expos=expos, flr=flr,
                fetched=dt.date.today().isoformat())


# ---------------------------------------------------------------- compact store
def digits(s: str) -> str:
    runs = re.findall(r"\d+", s or "")
    return runs[-1] if runs else ""


def dong_key(name: str) -> str:
    """'201동' / '201' -> '201'; 'A동' -> 'A'; other names keep their text without '동' and spaces."""
    s = re.sub(r"\s", "", name or "")
    s = re.sub(r"동$", "", s)
    return s.upper()


def _home(r: dict) -> bool:
    """An apartment unit, not a shop or office in the same lot."""
    return any(w in f"{r.get('mainPurpsCdNm', '')} {r.get('etcPurps', '')}" for w in ("아파트", "공동주택"))


def summarize(raw: dict) -> dict:
    """Per 동: permit and completion dates, every unit's floor and private area, lines, 1F area ratio."""
    b = raw["basis"]
    titles = {dong_key(r.get("dongNm", "")): r for r in _apt_rows(raw["title"])}
    units: dict[str, dict[str, list]] = defaultdict(dict)
    area: dict[tuple[str, str], float] = defaultdict(float)
    floor: dict[tuple[str, str], int] = {}
    for r in raw["expos"]:
        if str(r.get("exposPubuseGbCd")) != "1" or not _home(r):
            continue
        ho = r.get("hoNm", "")
        if not re.fullmatch(r"(\d+층)?\d{3,5}호?", re.sub(r"\s", "", ho)):
            continue  # shops, terraces ("상가211", "T103")
        k = (dong_key(r.get("dongNm", "")), digits(ho))
        area[k] += float(r.get("area") or 0)
        floor[k] = int(r.get("flrNo") or int(digits(ho)[:-2] or 0))
    for (d, ho), a in area.items():
        units[d][ho] = [floor[(d, ho)], round(a, 2)]
    flr = defaultdict(lambda: defaultdict(float))
    for r in raw.get("flr") or []:
        if r.get("flrGbCdNm") == "지상" and int(r.get("flrNo") or 0) >= 1:
            flr[dong_key(r.get("dongNm", ""))][int(r["flrNo"])] += float(r.get("area") or 0)
    dongs = {}
    for d, us in units.items():
        lines = defaultdict(list)
        for ho, (f, _) in us.items():
            lines[int(ho[-2:])].append(f)
        t = titles.get(d, {})
        fa = flr.get(d, {})
        typical = statistics.median([v for f, v in fa.items() if f >= 2]) if any(f >= 2 for f in fa) else None
        dongs[d] = dict(name=t.get("dongNm") or f"{d}동", pms=t.get("pmsDay") or "", use=t.get("useAprDay") or "",
                        floors=int(t.get("grndFlrCnt") or 0), arch=float(t.get("archArea") or 0),
                        lines={str(k): [min(v), max(v)] for k, v in sorted(lines.items())},
                        f1_ratio=round(fa[1] / typical, 3) if typical and 1 in fa else None)
    pms = [t.get("pmsDay") for t in titles.values() if t.get("pmsDay")]
    # same complex? Count the apartment units of the lot against K-apt households (title-sheet household sums can
    # include rental or other buildings on the lot: 래미안장안 580 vs 558 units, 2026-12-07)
    n, want = sum(len(u) for u in units.values()), int(raw["lot"].get("hhld_kapt") or 0)
    lot = dict(raw["lot"], units=n, same=abs(n - want) <= HHLD_TOL * max(want, 1))
    return dict(code=raw["code"], name=b.get("kaptName", ""), heat=b.get("codeHeatNm", ""),
                hall=b.get("codeHallNm", ""), kind=b.get("codeAptNm", ""), use=b.get("kaptUsedate", ""),
                pms=statistics.mode(pms) if pms else "", lot=lot, fetched=raw["fetched"],
                dongs=dongs, units=units)


FP_V = 1  # bump to recompute the footprint part of cached stores
FP_SOURCE = {"vworld": "도로명주소 건물, V-World", "osm": "OSM 건물 외곽선"}


def lot_prefix(lot: dict) -> str:
    """법정동 + 산 구분 + 본번 (15 digits): the start of the V-World management numbers on this lot."""
    bjd = lot.get("bjd", "")
    return bjd + ("2" if lot.get("platGbCd") == "1" else "1") + lot["bun"] if bjd and lot.get("bun") else ""


def add_footprints(store: dict, lat: float | None, lon: float | None, vw_key: str | None = None) -> dict:
    """Facade azimuth and plan shape per 동: V-World road-address buildings first (98 % of 동 in the 23-complex
    comparison, docs/footprint-compare-results.md), OpenStreetMap for the 동 V-World does not have (58 %)."""
    from airlab import osm_buildings as ob
    from airlab import vworld_buildings as vb

    for v in store["dongs"].values():
        v.pop("fp", None)
    counts = dict(vworld=0, osm=0)
    if lat is None or lon is None:
        store["footprints"] = dict(version=0, dongs=len(store["dongs"]), **counts)
        return store
    households = sum(len(u) for u in store["units"].values())
    if vw_key:
        try:
            half = min(vb.MAX_HALF_M, 300.0 + 6.0 * math.sqrt(max(households, 1)))
            mine = vb.complex_features(vb.box(lat, lon, half, vw_key), store.get("name", ""), lot_prefix(store["lot"]))
            for d, part in vb.dong_parts(mine).items():
                if d in store["dongs"]:
                    shape, _ = vb.shape_of(part["rings"], lat, lon)
                    store["dongs"][d]["fp"] = dict(shape, src="vworld", floors=part["floors"])
                    counts["vworld"] += 1
        except vb.VWorldError as e:  # OSM below still fills what it can
            log.warning("V-World footprints for %s failed: %s", store.get("code"), e)
    fp = ob.footprints()
    rest = {d: float(v.get("arch") or 0) for d, v in store["dongs"].items() if "fp" not in v}
    if fp is not None and rest:
        for d, idx in ob.match(fp, lat, lon, rest, households).items():
            parts = [fp.ring_xy(i, lat, lon) for i in idx]
            if len(parts) == 1:
                shape = ob.shape(parts[0])
            else:  # one 동 drawn as several ways: the hull gives the facing, the parts' total the fill
                shape = ob.shape(ob.hull(np.vstack([q[:-1] for q in parts])), sum(ob._area(q) for q in parts))
            store["dongs"][d]["fp"] = dict(shape, src="osm")
            counts["osm"] += 1
    store["footprints"] = dict(version=FP_V, dongs=len(store["dongs"]), **counts)
    return store


# ---------------------------------------------------------------- 동·호 -> answers
def _date(s: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(s[:8], "%Y%m%d").date()
    except (TypeError, ValueError):
        return None


FACING_KO = {"N": "북", "NE": "북동", "E": "동", "SE": "남동", "S": "남", "SW": "남서", "W": "서", "NW": "북서"}


def plan_of(area: float) -> tuple[str, bool]:
    """Private area -> the v1 plan ("59" | "84") and whether the area is inside that plan's range."""
    for k, (lo, hi) in SCOPE.items():
        if lo <= area <= hi:
            return k, True
    return ("59" if abs(area - 59) <= abs(area - 84) else "84"), False


def clean_lines(lines: list[int]) -> bool:
    """2-6 consecutive line numbers, a missing 4 allowed (spec v1.1 §1)."""
    if not 2 <= len(lines) <= 6:
        return False
    return set(range(min(lines), max(lines) + 1)) - {4} <= set(lines)


def lookup(store: dict, dong: str, ho: str) -> dict:
    """Answers for one unit, with a line per source; unknowns are left "" for the household to answer."""
    d, h = dong_key(dong), digits(ho)
    if d not in store["dongs"] and d.isdigit():
        d = next((k for k in store["dongs"] if digits(k) == d), d)
    if d not in store["dongs"]:
        return dict(found=False, reason=f"{dong}동을 찾지 못했어요", dongs=[v["name"] for v in store["dongs"].values()])
    unit = store["units"][d].get(h)
    if unit is None:
        return dict(found=False, reason=f"{store['dongs'][d]['name']} {ho}호를 찾지 못했어요")
    f, a = unit
    info = store["dongs"][d]
    line = int(h[-2:])
    start, top = info["lines"][str(line)]
    fill, notes, ask = {}, [], []
    # dates: completion from the 동's 표제부 (else K-apt), approval era from its permit date
    use = _date(info["use"]) or _date(store["use"])
    if use:
        fill["built"] = f"{use:%Y-%m}"
    pms = _date(info["pms"]) or _date(store["pms"])
    if pms:
        if pms >= OLDEST_ERA:  # before 1987 there is no era to choose: the completion year path notes it
            fill["era"] = era_of_approval(pms)
        notes.append(f"사업계획승인 {pms:%Y년 %m월}" + (f", 준공 {use:%Y년 %m월}" if use else "") + " (건축물대장)")
    elif use:
        notes.append(f"준공 {use:%Y년 %m월} (승인일이 없어 준공에서 추정)")
    plan, inside = plan_of(a)
    fill["area"], fill["area_m2"] = plan, f"{a:.2f}"
    notes.append(f"전용 {a:.2f}㎡ → {plan}㎡ 평면" + ("" if inside else "에 가장 가까워요"))
    # floor position within the line
    lines = info["lines"]
    if f == top:
        fill["position"] = "top"
        notes.append(f"{f}층, 이 라인 맨 위층 → 최상층")
    elif f == start and start == 1:
        fill["position"] = "low_ground"
        notes.append("1층 → 아래가 주차장·창고로 봤어요")
    elif f == start:
        all_up = all(s >= 2 for s, _ in lines.values())
        if all_up and info["f1_ratio"] is not None and info["f1_ratio"] < PILOTIS_RATIO:
            fill["position"] = "low_pilotis"
            notes.append(f"{f}층, 아래층에 세대가 없고 1층 면적이 작아요 → 필로티 위")
        else:
            ask.append("position")
            notes.append(f"{f}층이 이 라인 맨 아래층이에요. 아래가 무엇인지 골라 주세요")
    else:
        fill["position"] = "mid"
        notes.append(f"{f}층 (이 라인 {start}–{top}층) → 중간층")
    # building shape and facing from the 동's footprint (V-World, else OpenStreetMap)
    fp = info.get("fp")
    if fp and fp["shape"] in ("slab", "tower"):  # a bent footprint ("other") says nothing about the plan
        src = FP_SOURCE[fp["src"]]
        fill["shape"] = fp["shape"]
        if fp["facing"]:
            fill["facing"] = fp["facing"]
            notes.append(f"동이 {FACING_KO[fp['facing']]}쪽을 봐요 ({src})")
        elif fp["shape"] == "slab":
            notes.append("동이 동·서쪽을 봐요. 거실 방향은 결과의 평면 그림에서 골라 주세요")
        if fp["shape"] == "tower":
            notes.append(f"탑상형 동이에요 ({src})")
    # end unit: the first or last line on this floor, when the numbering is clean; a tower plan or a corridor
    # building is asked instead. Without a footprint the line rule alone is an estimate.
    here = sorted({int(x[-2:]) for x, (ff, _) in store["units"][d].items() if ff == f})
    tower = bool(fp) and fp["shape"] == "tower"
    if store.get("hall") != "복도식" and not tower and clean_lines(here):
        end = line in (min(here), max(here))
        fill["end_unit"] = "yes" if end else "no"
        notes.append(f"{line}호 라인, 이 층 라인 {min(here)}–{max(here)} → " + ("끝 세대" if end else "가운데 세대")
                     + ("" if fp and fp["shape"] == "slab" else "(추정)"))
    else:
        ask.append("end_unit")
    heat = {"개별난방": "individual", "지역난방": "district", "중앙난방": "central"}.get(store.get("heat", ""))
    if heat:
        fill["heating"] = heat
        notes.append(f"{store['heat']} (K-apt)")
    lot = store["lot"]
    warn = [] if lot.get("same", True) else [
        f"건축물대장 세대 수({lot.get('units', lot.get('hhld'))})가 K-apt({lot['hhld_kapt']})와 달라요. 확인해 주세요"]
    return dict(found=True, fill=fill, notes=notes, ask=ask, warn=warn, fp_src=fp["src"] if fp else "")


# ---------------------------------------------------------------- background fetch + cache
class Registry:
    """Per-complex store: on disk when fetched before, else fetched in one background worker (one at a time, so
    the calls stay paced)."""

    def __init__(self, cache: Path = CACHE, fetch=fetch_complex, key: str | None = None, geo=None,
                 vw_key: str | None = None):
        """geo(code) -> (lat, lon) of the complex, for the footprint step; None skips it. vw_key: V-World key
        (default from .env); "" uses OpenStreetMap only."""
        from airlab import vworld_buildings as vb

        self.cache, self._fetch, self._geo = cache, fetch, geo
        self.key = key if key is not None else load_key()
        self.vw_key = vw_key if vw_key is not None else vb.load_key()
        self._state: dict[str, tuple[str, str, float]] = {}  # code -> (state, error, since)
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="registry")

    def _path(self, code: str) -> Path:
        return self.cache / f"{re.sub(r'[^A-Za-z0-9]', '', code)}.json"

    def _read(self, code: str) -> dict | None:
        """The stored complex, or None when there is none or the file is damaged: then it is fetched again."""
        p = self._path(code)
        if not p.exists():
            return None
        try:
            store = json.loads(p.read_text())
        except ValueError:  # cut off, or not text
            store = None
        if isinstance(store, dict) and "dongs" in store:
            return store
        log.warning("registry store %s is damaged and has to be fetched again", code)
        return None

    def _write(self, code: str, store: dict) -> None:
        """All or nothing: a stop halfway leaves the old file, and a reader never sees half of a new one."""
        self.cache.mkdir(parents=True, exist_ok=True)
        p = self._path(code)
        part = p.with_suffix(f".{os.getpid()}.part")
        part.write_text(json.dumps(store, ensure_ascii=False))
        part.replace(p)

    def get(self, code: str) -> tuple[str, dict | None, str]:
        """(state, store, error): "ready", "loading", "error" or "off" (no API key). Starts a fetch if needed."""
        store = self._read(code)
        if store is not None:
            if self._geo and store.get("footprints", {}).get("version", -1) != FP_V:
                self._refresh(code)  # stored before this footprint step: redo it in the background, answer now
            return "ready", store, ""
        if not self.key:
            return "off", None, "공공데이터 키가 없어 자동 채움을 쓸 수 없어요"
        with self._lock:
            state, err, since = self._state.get(code, ("", "", 0.0))
            if state == "loading" or (state == "error" and time.monotonic() - since < RETRY_AFTER_S):
                return state, None, err
            self._state[code] = ("loading", "", time.monotonic())
        self._pool.submit(self._work, code)
        return "loading", None, ""

    def _with_footprints(self, code: str, store: dict) -> dict:
        lat, lon = self._geo(code) or (None, None)
        return add_footprints(store, lat, lon, self.vw_key)

    def _refresh(self, code: str) -> None:
        with self._lock:
            if self._state.get(code, ("",))[0] == "refresh":
                return
            self._state[code] = ("refresh", "", time.monotonic())

        def job():
            try:
                store = self._with_footprints(code, self._read(code))
                if store["footprints"]["version"] == FP_V:
                    self._write(code, store)
            except Exception as e:  # noqa: BLE001 - the stored answers stay usable without footprints
                log.warning("footprint refresh %s failed: %s", code, e)
            finally:
                with self._lock:
                    self._state.pop(code, None)

        self._pool.submit(job)

    def _work(self, code: str) -> None:
        try:
            store = summarize(self._fetch(code, self.key))
            if self._geo:
                store = self._with_footprints(code, store)
            self._write(code, store)
            with self._lock:
                self._state.pop(code, None)
        except Exception as e:  # noqa: BLE001 - shown to the household as "could not fill"; they answer by hand
            log.warning("registry fetch %s failed: %s", code, e)
            with self._lock:
                msg = str(e) if isinstance(e, RegistryError) else "건축물대장 조회에 실패했어요"
                self._state[code] = ("error", msg, time.monotonic())
