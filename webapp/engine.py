"""Inputs → engine objects, a single-worker job queue and a disk cache.

The engines are not thread-safe (spec_v1.apply_constants mutates module globals), so every run goes through one
worker thread. Heating (answers_v1, ~6 s) and air (iaq_v0, ~1 min) are separate jobs with separate cache keys, so
changing only an air-quality answer does not recompute the heating cards.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import complexes
from . import floorplan
from .plan import clean_windows
from .questions import BY_KEY, NON_ROOM_TEMPERATURE, QUESTIONS, UNKNOWN, era_from_built, parse_built

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "runs" / "webapp"
HEAT_KEYS = ("era", "area", "position", "end_unit", "extended", "window_replaced",
             "comfort", "vent", "room_control", "closed_rooms", "mode", "people", "curtain")
AIR_KEYS = HEAT_KEYS + ("master_sleepers", "door", "airing", "stove", "hood", "grill", "laundry", "humidifier")
PLAN_RUN_KEYS = ("facing", "bays", "master", "windows", "plan")  # the drawing and window advice only (webapp/plan.py)
SCOPE_KEYS = ("heating", "control", "area_m2", "shape")  # cards and fit notes only (webapp/scope.py); not engine inputs
RUN_KEYS = AIR_KEYS + ("built", "complex") + PLAN_RUN_KEYS + SCOPE_KEYS  # the run id also keeps what the page shows
VENT_USE = {"never": 0.0, "short": 2 / 24, "long": 8 / 24}  # middle of 1-3 h; "8 h or more" as answers_v1
# window answer -> spec_v1.Home.window_state (model-spec-v1.1 §10, switched on alone over v1.0 on 2026-12-11)
WINDOW_STATE = {"no": "original", "full": "full", "balcony": "balcony", "yes": "replaced", UNKNOWN: "unknown"}
# part results are cached by answers; the tag makes results from an older engine recompute
ENGINE_TAG = "v1.0+v1.1§10-guide2"
AIR_TAG = ENGINE_TAG + "-air2"  # air2: bedroom CO2 before the door opens, draws that don't move with other answers


class InputError(ValueError):
    pass


def parse(form: dict) -> dict[str, str]:
    """Validate raw form values against the catalogue. Unknown keys are ignored; missing optional keys are
    "not answered".

    The engine's era key comes from the approval-era answer when given, else from the completion year
    (answers["era_from"] says which). The completion year is required unless the era is chosen directly.
    """
    out = {}
    missing = []
    for q in QUESTIONS:
        v = str(form.get(q.key, UNKNOWN)).strip()
        if q.widget == "year":
            if v and parse_built(v) is None:
                raise InputError(f"{q.title}: 네 자리 연도로 적어 주세요 (예: 2014)")
        elif q.required and v == UNKNOWN:
            missing.append(q.title)
            continue
        elif v not in q.values:
            raise InputError(f"{q.title}: 고를 수 없는 값입니다 ({v!r})")
        out[q.key] = v
    if not out.get("built") and not out.get("era"):
        missing.insert(0, BY_KEY["built"].title)
    if missing:
        raise InputError("꼭 필요한 질문에 답해 주세요: " + ", ".join(m.rstrip("?") for m in missing))
    if out["era"]:
        out["era_from"] = "chosen"
    else:
        out["era"], out["era_from"] = era_from_built(parse_built(out["built"]))["era"], "built"
    code = str(form.get("complex", "")).strip()
    out["complex"] = code if complexes.get(code) else ""
    out["windows"] = clean_windows(form.get("windows", ""))
    key = str(form.get("plan", "")).strip()
    out["plan"] = key if key and floorplan.load(key) is not None else ""
    out["area_m2"] = _area_m2(form.get("area_m2", ""))
    shape = str(form.get("shape", "")).strip()
    out["shape"] = shape if shape in ("slab", "tower") else ""  # building footprint (webapp/registry.py)
    return out


def _area_m2(v) -> str:
    """Exact private area from the registry auto-fill (webapp/registry.py); "" when absent or implausible."""
    try:
        a = float(str(v).strip())
    except ValueError:
        return ""
    return f"{a:.2f}" if 10.0 <= a <= 400.0 else ""


def form_values(a: dict[str, str]) -> dict[str, str]:
    """Answers → what the form shows again (an estimated era is shown as "not chosen")."""
    v = dict(a)
    if a.get("era_from") == "built":
        v["era"] = UNKNOWN
    return v


def _tri(v: str) -> bool | None:
    return None if v == UNKNOWN else v == "yes"


def _int(v: str) -> int | None:
    return None if v == UNKNOWN else int(v)


def to_engine(a: dict[str, str]):
    """Answers → (spec_v1.Home, spec_v1.Household, iaq_v0.Habits)."""
    from airlab import iaq_v0 as q
    from airlab import spec_v1 as s

    # The app splits the 2003 envelope era at the ventilation change (model-spec-v1 §2.5).
    year = 2003 if a["era"] == "2006" else int(a["era"])
    installed = a["vent"] != "absent" if a["vent"] else int(a["era"]) >= 2006
    extended = _tri(a["extended"])
    home = s.Home(area=float(a["area"]), year=year, position=a["position"],
                  extended=year >= 2009 if extended is None else extended,
                  end_unit=a["end_unit"] == "yes", window_state=WINDOW_STATE[a["window_replaced"]],
                  ventilator=installed)
    comfort = None if a["comfort"] in NON_ROOM_TEMPERATURE else a["comfort"] or None
    closed = _int(a["closed_rooms"])
    if closed is None and a.get("room_control") == "no":
        closed = 0
    hh = s.Household(comfort=comfort, closed_rooms=closed, mode=a["mode"] or None,
                     vent_use=VENT_USE.get(a["vent"]), people=_int(a["people"]), curtain=_tri(a["curtain"]))
    airing = None
    if a["airing"]:
        times, minutes = a["airing"].split("x")
        airing = (int(times), int(minutes))
    habits = q.Habits(master_sleepers=_int(a["master_sleepers"]), door=a["door"] or None, airing=airing,
                      stove=a["stove"] or None, hood=a["hood"] or None, grill_per_week=_int(a["grill"]),
                      laundry_indoor=_tri(a["laundry"]), humidifier=_tri(a["humidifier"]))
    return home, hh, habits


def key_of(a: dict[str, str], keys: tuple[str, ...], tag: str = "") -> str:
    d = {k: a.get(k, "") for k in keys} | ({"_engine": tag} if tag else {})
    raw = json.dumps(d, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- engine calls (worker thread only)
def run_heat(a: dict[str, str]) -> dict:
    from airlab import answers_v1

    home, hh, _ = to_engine(a)
    out = answers_v1.compute(home, hh)
    return json.loads(json.dumps(out, default=float, allow_nan=True))


def run_air(a: dict[str, str]) -> dict:
    from airlab import iaq_v0
    home, hh, habits = to_engine(a)
    m = iaq_v0.metrics(iaq_v0.run_home(home, hh=hh, habits=habits))
    return dict(metrics=m, mech_installed=home.has_ventilator,
                tdr=list(iaq_v0.tdr_range(home.year)))


# ---------------------------------------------------------------- jobs
@dataclass
class Part:
    key: str
    state: str = "queued"  # queued | running | done | error
    result: dict | None = None
    error: str = ""


@dataclass
class Run:
    id: str
    answers: dict[str, str]
    heat: Part
    air: Part
    extra: dict = field(default_factory=dict)

    def status(self) -> dict:
        return dict(id=self.id, heat=self.heat.state, air=self.air.state,
                    done=self.heat.state in ("done", "error") and self.air.state in ("done", "error"))


class Engine:
    def __init__(self, cache: Path = CACHE, heat=run_heat, air=run_air):
        self.cache = cache
        self._fns = {"heat": heat, "air": air}
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="engine")

    def _load(self, kind: str, key: str) -> dict | None:
        f = self.cache / f"{kind}-{key}.json"
        if f.exists():
            try:
                return json.loads(f.read_text())
            except ValueError:  # cut off, also inside a Korean character
                return None
        return None

    def _save(self, kind: str, key: str, value: dict) -> None:
        self.cache.mkdir(parents=True, exist_ok=True)
        (self.cache / f"{kind}-{key}.json").write_text(json.dumps(value, ensure_ascii=False))

    def submit(self, answers: dict[str, str]) -> Run:
        run_id = key_of(answers, RUN_KEYS)
        with self._lock:
            run = self._runs.get(run_id)
            if run and "error" not in (run.heat.state, run.air.state):
                return run
            run = Run(run_id, answers, Part(key_of(answers, HEAT_KEYS, ENGINE_TAG)),
                      Part(key_of(answers, AIR_KEYS, AIR_TAG)))
            self._runs[run_id] = run
        for kind in ("heat", "air"):
            part: Part = getattr(run, kind)
            cached = self._load(kind, part.key)
            if cached is not None:
                part.result, part.state = cached, "done"
            else:
                self._pool.submit(self._work, kind, run, part)
        self._save("answers", run_id, answers)
        return run

    def _work(self, kind: str, run: Run, part: Part) -> None:
        cached = self._load(kind, part.key)  # another run with the same heating inputs may have finished it
        if cached is not None:
            part.result, part.state = cached, "done"
            return
        part.state = "running"
        try:
            part.result = self._fns[kind](run.answers)
            self._save(kind, part.key, part.result)
            part.state = "done"
        except Exception as e:  # noqa: BLE001 - any engine failure is shown on the page instead of hanging
            log.error("%s run failed: %s", kind, traceback.format_exc())
            part.error, part.state = f"{type(e).__name__}: {e}", "error"

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:  # restarted server: rebuild from the cache
            answers = self._load("answers", run_id)
            if answers is None:
                return None
            try:
                answers = parse(form_values(answers))
            except InputError:
                return None
            run = self.submit(answers)
        return run


def unanswered_priority(a: dict[str, str]) -> list:
    # Order by applicability, not a promise that every answer narrows the interval.
    first = ["window_replaced", "vent"] if int(a["era"]) < 2009 else ["vent"]
    valve = a.get("heating") == "central" and a.get("control") == "valve"
    if not valve:
        first.append("comfort")
    if a.get("people") != "1":
        first.append("master_sleepers")
    keys = first + [q.key for q in QUESTIONS if q.priority]
    if valve or a.get("comfort") in NON_ROOM_TEMPERATURE:
        keys.remove("mode")
    if a.get("room_control") == "no":
        keys.remove("closed_rooms")
    return [BY_KEY[k] for k in keys if not a.get(k)]
