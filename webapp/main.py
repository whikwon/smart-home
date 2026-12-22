"""FastAPI app: question flow, background runs, server-rendered result cards.

    uv run uvicorn webapp.main:app --reload     # http://127.0.0.1:8000

Design: docs/webapp-design.md. Engines: airlab.answers_v1 (heating v1.0), airlab.iaq_v0 (air, draft).
"""

from __future__ import annotations

import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt

from . import assets, cards, chevrons, complexes, floorplan, icons, korea, learn, mapflow, plan, scope, today
from . import registry as reg
from .engine import Engine, InputError, form_values, parse, unanswered_priority
from .questions import (
    BY_KEY,
    GRADE_TEXT,
    PLAN_KEYS,
    QUESTIONS,
    RESULT_KEYS,
    STEPS,
    UNKNOWN,
    era_from_built,
    era_label,
    for_step,
    label_of,
    parse_built,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent



@asynccontextmanager
async def lifespan(_app: FastAPI):
    reference()  # start the reference run now so the knowledge pages have numbers on first visit
    yield


app = FastAPI(title="우리 집 겨울 가이드", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=assets.STATIC), name="static")


@app.middleware("http")
async def cache_versioned_assets(request: Request, call_next):
    """A ?v=<hash> URL never changes content, so phones may keep it; plain /static URLs revalidate as before."""
    response = await call_next(request)
    if request.url.path.startswith(assets.PREFIX) and "v" in request.query_params and response.status_code == 200:
        response.headers["Cache-Control"] = assets.CACHE_FOREVER
    return response


templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(asset=assets.url, import_map=assets.import_map, sky=today.sky_phase,
                             EVIDENCE=cards.EVIDENCE, VERDICT=cards.VERDICT, GRADE_TEXT=GRADE_TEXT,
                             SOURCE=complexes.SOURCE, BASIS="2024–25년 겨울 서울 강서 날씨(Open-Meteo 기록)",
                             heating_of=scope.heating_from_kapt, korea=korea,
                             ICONS=icons.ICONS, chevrons=chevrons.view, CHEVRON=chevrons.SPRITES)
def _euro(text: str) -> str:
    """text + 으로/로 (Korean particle by the last syllable before any closing bracket; ㄹ takes 로)."""
    last = text.rstrip(")」]").strip()[-1:] or "x"
    if "가" <= last <= "힣":
        jong = (ord(last) - 0xAC00) % 28
        return text + ("로" if jong in (0, 8) else "으로")
    return text + "로"


templates.env.filters["euro"] = _euro
engine = Engine()
def _point(code: str):
    c = complexes.get(code)
    return (c.lat, c.lon) if c and c.lat and c.lon else None


units = reg.Registry(geo=_point)  # complex -> building registry store, fetched once in the background
LAST_RUN, LAST_RUN_AGE = "last_run", 365 * 24 * 3600

NOT_ANSWERED = (  # docs/answer-cards-v1.md "v1에서 답하지 않는 질문"
    ("이번 달 몇 원 나와요? 샷시 본전은 몇 년?", "요금 환산(보일러 효율, 요금표, 급탕 분리)이 아직 없어요."),
    ("보일러 온수 온도나 모드는?", "보일러 제어가 모델에 없어요."),
    ("뽁뽁이, 문풍지, 밤에 커튼 효과는?", "밤 단열과 틈새를 따로 다루지 않아요."),
    ("윗집이 비어서 추운 걸까요?", "마곡 실측에서 윗집 쪽은 모델과 맞았지만 아랫집 쪽이 어긋나서, 아직 보여드리지 않아요."),
)


def _page(request: Request, name: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx)


def reference():
    """The reference home behind the knowledge pages (computed once, then cached on disk)."""
    run = engine.submit(parse(learn.REFERENCE))
    ctx = _heat_ctx(run) | _air_ctx(run)
    return run, ctx.get("heat"), ctx.get("air")


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    _, heat, air = reference()
    f = learn.facts(heat, air)
    topics = [(t, learn.fact_line(t, f)) for t in learn.TOPICS]
    return _page(request, "index.html", topics=topics, run=_last_run(request))


@app.get("/learn/{slug}", response_class=HTMLResponse)
def learn_topic(request: Request, slug: str):
    t = learn.BY_SLUG.get(slug)
    if t is None:
        raise HTTPException(404, "없는 주제예요.")
    run, heat, air = reference()
    return _page(request, "learn.html", topic=t, cards=learn.pick_cards(t, heat, air), run=run, mine=_last_run(request),
                 fact=learn.fact_line(t, learn.facts(heat, air)),
                 reference=learn.REFERENCE_TEXT, others=[o for o in learn.TOPICS if o.slug != slug])


def era_hint(built: str, era: str = UNKNOWN) -> str:
    """One line under the completion-year field: which insulation rules the calculation will use."""
    if era:
        return f"승인 시기를 골랐어요: '{era_label(era)}' 기준으로 계산해요."
    d = parse_built(built) if built else None
    if d is None:
        return "준공 연도에서 약 3년을 빼서 단열 기준(사업계획승인 시기)을 정해요."
    e = era_from_built(d)
    text = f"승인은 {e['approval_year']}년쯤 → '{era_label(e['era'])}' 기준으로 계산해요."
    if e["pre_1987"]:
        text += " 1987년 이전 기준은 아직 계산하지 않아서, 실제보다 적게 나올 수 있어요."
    elif e["edge"]:
        text += " 기준이 바뀐 시점과 가까워요. 승인 시기를 알면 '알면 더 정확해요'에서 고르세요."
    return text


def _start_page(request: Request, values: dict, error: str = "", query: str = "", results=None,
                unit: dict | None = None) -> HTMLResponse:
    # plan answers are edited on the result page's drawing; the wizard carries them through unchanged
    return _page(request, "start.html", steps=[(k, t, d, for_step(k)) for k, t, d in STEPS], values=values,
                 error=error, query=query, results=results, picked=complexes.get(values.get("complex", "")),
                 era_hint=era_hint(values.get("built", ""), values.get("era", "")),
                 carry=(*PLAN_KEYS, *RESULT_KEYS, "windows", "plan", "area_m2", "shape"), unit=unit,
                 ask_label=ASK_LABEL)


def _forget_home(values: dict) -> None:
    """Another complex, or none: drop what the previous one filled in (wizard.js forgetHome does the same in place).
    Only a home from the registry has an exact area, and then the registry answered the other home questions too."""
    filled = ["built", "heating"]
    if values["area_m2"]:
        filled += ["era", "area", "position", "end_unit", "facing", "area_m2", "shape"]
    for key in filled:
        values[key] = UNKNOWN


@app.get("/start", response_class=HTMLResponse)
def start(request: Request):
    return _start(request, request.query_params)


@app.post("/start", response_class=HTMLResponse)
async def start_again(request: Request):
    """The complex search and the 동·호 lookup without JS: the page again, with the answers so far. A POST, so that
    the 동·호 stay out of the address, which the browser history and the server's access log keep."""
    form = await request.form()
    return _start(request, form, dong=str(form.get("dong", "")).strip(), ho=str(form.get("ho", "")).strip())


def _start(request: Request, params, dong: str = "", ho: str = "") -> HTMLResponse:
    values = {q.key: q.initial for q in QUESTIONS} | {"complex": "", "windows": "", "plan": "", "area_m2": "",
                                                       "shape": ""}
    src = params.get("from")  # "change answers" from a result page
    if src and (run := engine.get(src)):
        values.update(form_values(run.answers))
    for key in values:  # the complex search re-renders this page, carrying the answers so far
        if key in params:
            values[key] = params[key]
    picked = complexes.get(values["complex"])
    before = params.getlist("complex")[:1]  # the form's own complex comes before the pressed finder button's
    if before and before[0] and before[0] != values["complex"]:
        _forget_home(values)
        dong = ho = ""
    if "complex" in params and picked:
        if picked.built:
            values["built"] = picked.built
        if heating := scope.heating_from_kapt(picked.heat):
            values["heating"] = heating
    unit = None
    if picked:  # the first visit with a complex starts its registry fetch; 동·호 then fill the home questions
        state, store, err = units.get(picked.code)
        unit = dict(state=state, error=err, dong=dong, ho=ho)
        if state == "ready" and dong and ho:
            unit |= reg.lookup(store, dong, ho)
            if unit["found"]:
                values.update(unit["fill"])
    query = params.get("q", "").strip()
    return _start_page(request, values, query=query, results=complexes.search(query) if query else None, unit=unit)


ASK_LABEL = {"position": "몇 층인지(1층 아래가 무엇인지)", "end_unit": "끝 세대인지"}


@app.post("/api/unit")
def api_unit(complex: str = Form(""), dong: str = Form(""), ho: str = Form("")):  # noqa: A002 - the field's name
    """Registry auto-fill for wizard.js: the state of the complex's store, its 동 names, and with 동·호 the answers.
    The 동·호 are used for this lookup only and are not stored; a POST keeps them out of the access log."""
    c = complexes.get(complex)
    if c is None:
        raise HTTPException(404, "없는 단지예요.")
    state, store, err = units.get(c.code)
    out: dict = dict(state=state, error=err)
    if state == "ready":
        out["dongs"] = sorted((d["name"] for d in store["dongs"].values()), key=lambda n: (len(n), n))
        if dong.strip() and ho.strip():
            out |= reg.lookup(store, dong, ho)
            out["ask"] = [ASK_LABEL[k] for k in out.get("ask", [])]
    return JSONResponse(out)


@app.get("/start/finder", response_class=HTMLResponse)
def finder(request: Request, q: str = ""):
    """Search results fragment for wizard.js."""
    q = q.strip()
    return _page(request, "partials/finder.html", query=q, results=complexes.search(q) if q else None, picked=None)


@app.get("/api/era")
def api_era(built: str = "", era: str = ""):
    return JSONResponse({"hint": era_hint(built, era if era in BY_KEY["era"].values else UNKNOWN)})


@app.post("/runs")
async def create_run(request: Request):
    form = dict(await request.form())
    try:
        answers = parse(form)
    except InputError as e:
        values = {q.key: str(form.get(q.key, q.initial)) for q in QUESTIONS} | {
            "complex": str(form.get("complex", "")), "windows": str(form.get("windows", "")),
            "plan": str(form.get("plan", "")), "area_m2": str(form.get("area_m2", "")),
            "shape": str(form.get("shape", ""))}
        return _start_page(request, values, error=str(e))
    run = engine.submit(answers)
    return RedirectResponse(f"/runs/{run.id}", status_code=303)


def _run_or_404(run_id: str):
    run = engine.get(run_id)
    if run is None:
        raise HTTPException(404, "결과를 찾을 수 없어요. 질문부터 다시 시작해 주세요.")
    return run


PROFILE = {
    "extended": {"yes": "발코니 확장", "no": "발코니 비확장", UNKNOWN: "발코니: 모름(연식으로 추정)"},
    "window_replaced": {"full": "창 전부 교체", "balcony": "발코니 창만 교체", "yes": "창 교체함", "no": "원래 창",
                        UNKNOWN: "창 교체: 모름"},
}


def _profile(a: dict) -> list[str]:
    out = []
    if c := complexes.get(a.get("complex", "")):
        out.append(c.name)
    out.append(label_of("area", a["area"]))
    if a.get("era_from") == "built":
        out.append(f"{a['built'][:4]}년 준공 → {era_label(a['era'])}(추정)")
    else:
        out.append(era_label(a["era"]))
    out.append(label_of("position", a["position"]))
    if a["end_unit"] == "yes":
        out.append("측세대")
    out.append(PROFILE["extended"][a["extended"]])
    out.append(PROFILE["window_replaced"][a["window_replaced"]])
    return out


def _home(a: dict) -> tuple[str, str]:
    """Result header: the complex name (or "우리 집") and one short line, e.g. "84㎡ · 중간층 · 2013년 준공"."""
    c = complexes.get(a.get("complex", ""))
    pos = next((o.label for o in BY_KEY["position"].options if o.value == a["position"]), "")
    year = f"{a['built'][:4]}년 준공" if a.get("built") else era_label(a["era"])
    return (c.name if c else "우리 집"), " · ".join(x for x in (label_of("area", a["area"]), pos, year) if x)


def _heat_ctx(run) -> dict:
    return dict(heat=cards.heat_cards(run.heat.result, run.answers)) if run.heat.state == "done" else {}


def _air_ctx(run) -> dict:
    return dict(air=cards.air_cards(run.air.result, run.answers)) if run.air.state == "done" else {}


def _tips(ctx: dict) -> list[dict]:
    return [*(ctx["heat"]["tips"] if "heat" in ctx else []), *(ctx["air"]["tips"] if "air" in ctx else [])]


RESULT_TABS = {"heat": "난방", "air": "공기", "trade": "환기"}


@app.get("/runs/{run_id}", response_class=HTMLResponse)
def result(request: Request, run_id: str, tab: str = "heat"):
    """tab: which list the segmented switch shows (heat | air | trade). In the URL so back and reload keep it."""
    run = _run_or_404(run_id)
    tab = tab if tab in RESULT_TABS else "heat"
    shown = form_values(run.answers)  # an estimated era is not an answer
    asked = [q for q in QUESTIONS if not q.required and q.step not in ("plan", "result")]
    answered = sum(1 for q in asked if shown[q.key] != UNKNOWN)
    total = len(asked)
    ctx = _heat_ctx(run) | _air_ctx(run)
    name, spec = _home(run.answers)
    fit = _fit(run.answers)
    # A saved run gets a new input hash when re-parsed with the expanded question catalogue.
    if run_id != run.id:
        if shown["era"] == "2003":
            fit.append("이전 답변의 승인 구간이 둘로 나뉘었어요. 2006년 2월부터 2008년 7월까지 승인된 집은 "
                       "수정에서 승인 시기를 다시 골라 주세요.")
        if shown["vent"] == "never":
            fit.append("예전 ‘안 켠다’ 답은 장치가 있지만 쓰지 않는 경우로 계산했어요. "
                       "환기장치가 없다면 수정에서 ‘장치가 없다’를 골라 주세요.")
    response = _page(request, "result.html", run=run, home=name, spec=spec, answered=answered, total=total,
                     narrow=unanswered_priority(run.answers), tips=_tips(ctx), tab=tab, result_tabs=RESULT_TABS,
                     plan=_plan_ctx(run, fetch=False), fit=fit, **ctx)
    # The "우리 집" tab and the today page reopen this result. Only the run id (an input hash) is kept.
    response.set_cookie(LAST_RUN, run.id, max_age=LAST_RUN_AGE, httponly=True, samesite="lax")
    return response


def _fit(a: dict) -> list[str]:
    """How this home differs from the plan the numbers were computed on (webapp/scope.py)."""
    c = complexes.get(a.get("complex", ""))
    fp = plan.floor_of(a)
    return scope.fit_notes(a, hall=c.hall if c else "", template=fp.template if fp is not None else "")


@app.post("/runs/{run_id}/answer")
async def save_answer(request: Request, run_id: str):
    """An answer asked on the result page (RESULT_KEYS: central heating's thermostat question)."""
    run = _run_or_404(run_id)
    form = await request.form()
    values = form_values(run.answers)
    for k in RESULT_KEYS:
        if k in form:
            values[k] = str(form[k])
    try:
        answers = parse(values)
    except InputError as e:
        raise HTTPException(400, str(e)) from e
    new = engine.submit(answers)
    return RedirectResponse(f"/runs/{new.id}?tab=heat", status_code=303)


def _last_run(request: Request):
    run_id = request.cookies.get(LAST_RUN, "")
    return engine.get(run_id) if run_id else None


@app.get("/me")
def my_home(request: Request):
    """"우리 집" tab: the last result on this device, or the questions when there is none."""
    run = _last_run(request)
    return RedirectResponse(f"/runs/{run.id}" if run else "/start", status_code=303)


@app.get("/today", response_class=HTMLResponse)
def today_page(request: Request):
    """"오늘" tab: today's outside for the last result's complex and era (default location otherwise)."""
    run = _last_run(request)
    # the home's list keeps only clear calls; a trade-off that isn't clear stays on the result page
    tips = [t for t in _tips(_heat_ctx(run) | _air_ctx(run)) if t.get("home", True)] if run else []
    preview = _preview(request)
    strip = (_strip(run.answers.get("complex", ""), run.answers.get("era", ""), fetch=False, answers=run.answers,
                    preview=preview) if run else _strip(fetch=False, preview=preview))
    return _page(request, "today.html", run=run, tips=tips, strip=strip)


@app.get("/runs/{run_id}/part/{part}", response_class=HTMLResponse)
def result_part(request: Request, run_id: str, part: str):
    run = _run_or_404(run_id)
    if part == "heat":
        return _page(request, "partials/heat.html", run=run, **_heat_ctx(run))
    if part == "air":
        return _page(request, "partials/air.html", run=run, **_air_ctx(run))
    if part == "top":
        ctx = _heat_ctx(run) | _air_ctx(run)
        return _page(request, "partials/tips.html", run=run, tips=_tips(ctx), **ctx)
    if part == "plan":
        return _page(request, "partials/plan.html", run=run, plan=_plan_ctx(run, fetch=True))
    raise HTTPException(404)


def _forecast(complex: str = "", *, fetch: bool) -> tuple[bool, dict | None]:
    """(known, today.advice view or None) for the complex's location (default location otherwise)."""
    lat, lon, _ = today.DEFAULT
    if (c := complexes.get(complex)) and c.lat and c.lon:
        lat, lon = c.lat, c.lon
    if fetch:
        known, raw = True, today.get(lat, lon)
    else:
        known, raw = today.peek(lat, lon)
    tdr = (0.25, 0.26)  # the cold-corner limit is not used here
    return known, (today.advice(raw, tdr) if raw else None)


def _plan_ctx(run, *, fetch: bool) -> dict:
    """The drawing and window advice. Without a cached forecast it still draws the home (advice for typical wind)
    and marks itself loading, so plan.js swaps in the forecast version."""
    known, t = _forecast(run.answers.get("complex", ""), fetch=fetch)
    best = t["best"] if t and t.get("best") else None
    view = plan.advice(run.answers, best)
    cand = plan.candidates(run.answers)
    keys = ("facing",) if cand["floor"] else PLAN_KEYS  # a drawn plan fixes the rooms; only the facing is asked
    return dict(view=view, loading=not known, answers=run.answers, cand=cand, questions=[BY_KEY[k] for k in keys])


@app.get("/runs/{run_id}/plan/edit", response_class=HTMLResponse)
def edit_plan(request: Request, run_id: str, start: str = ""):
    """The plan editor: the home's drawn plan, or a starting shape, over the household's own plan image."""
    run = _run_or_404(run_id)
    saved = plan.floor_of(run.answers)
    c = complexes.get(run.answers.get("complex", ""))
    order = floorplan.suggest(run.answers, c.hall if c else "")
    name = start if start in floorplan.TEMPLATES else ""
    fp = floorplan.template(name or order[0]) if saved is None or name else saved
    gallery = [dict(key=k, label=floorplan.TEMPLATES[k]["label"], note=floorplan.TEMPLATES[k]["note"],
                    thumb=floorplan.thumb(floorplan.template(k)), best=i == 0, current=k == fp.template)
               for i, k in enumerate(order)]
    extended = {"yes": True, "no": False}.get(run.answers.get("extended", ""), int(run.answers["era"]) >= 2009)
    return _page(request, "plan_edit.html", run=run, plan_json=floorplan.to_json(fp), gallery=gallery,
                 fresh=saved is None and not name, hall=c.hall if c else "",
                 kinds={k: v[0] for k, v in floorplan.KINDS.items()}, exposure=floorplan.EXPOSURE,
                 area=float(run.answers["area"]), extended=extended, home=_home(run.answers)[0])


@app.post("/runs/{run_id}/plan/edit")
async def save_floorplan(request: Request, run_id: str):
    """Store the drawn plan (JSON from the editor) and open the result with it."""
    import json as _json

    run = _run_or_404(run_id)
    form = await request.form()
    if form.get("clear"):  # back to the simple drawing from the answers
        values = form_values(run.answers) | {"plan": ""}
    else:
        try:
            fp = floorplan.parse(_json.loads(str(form.get("plan", ""))))
        except (ValueError, floorplan.PlanError) as e:
            raise HTTPException(400, f"평면을 저장하지 못했어요: {e}") from e
        values = form_values(run.answers) | {"plan": floorplan.save(fp)}
    new = engine.submit(parse(values))
    return RedirectResponse(f"/runs/{new.id}?tab=trade#plan", status_code=303)


@app.get("/runs/{run_id}/airflow")
def airflow(run_id: str, open: str | None = None, shut: str = "", at: float | None = None):  # noqa: A002 - the query parameter's name
    """Room-by-room airflow for the windows in `open` and the rooms in `shut` (door closed), as JSON for airflow.js.
    Without `open`, the recommended windows; `at`: the minutes the card recommends, for the rooms still old then.
    Uses the cached forecast only (never waits on the network)."""
    run = _run_or_404(run_id)
    _, t = _forecast(run.answers.get("complex", ""), fetch=False)
    best = t["best"] if t and t.get("best") else None
    ids = None if open is None else [x for x in open.split(",") if x]
    return JSONResponse(plan.airflow_view(run.answers, best, ids, {x for x in shut.split(",") if x}, at=at))


@app.post("/runs/{run_id}/plan")
async def save_plan(request: Request, run_id: str):
    """Plan answers and the windows the household can open, from the result page's drawing."""
    run = _run_or_404(run_id)
    form = await request.form()
    values = form_values(run.answers)
    for k in PLAN_KEYS:
        if k in form:
            values[k] = str(form[k])
    wins = [str(w) for w in form.getlist("win")]
    fp = plan.floor_of(run.answers)
    if fp is not None:  # a drawn plan keeps its own open flags
        ids = {o["id"] for o in floorplan.openings(fp, plan.facing_az(run.answers))}
        data = floorplan.to_json(fp)
        for i, w in enumerate(data["windows"]):
            if f"w{i}" in ids:
                w["open"] = f"w{i}" in wins
        values["plan"] = floorplan.save(floorplan.parse(data))
    else:
        values["windows"] = ",".join(wins) if wins else "none"
    try:
        answers = parse(values)
    except InputError as e:
        raise HTTPException(400, str(e)) from e
    new = engine.submit(answers)
    return RedirectResponse(f"/runs/{new.id}?tab=trade#plan", status_code=303)


@app.get("/api/runs/{run_id}")
def run_status(run_id: str):
    run = _run_or_404(run_id)
    st = run.status()
    st["errors"] = {k: getattr(run, k).error for k in ("heat", "air") if getattr(run, k).error}
    return JSONResponse(st)


PREVIEW_SKY = {"clear": 0, "cloud": 3, "rain": 61, "snow": 73}


def _preview(request: Request) -> dict:
    """?pm=60&wx=snow: show the today map in another air grade or weather (design review, like ?sky=)."""
    q, out = request.query_params, {}
    if q.get("pm", "").isdigit():
        out["pm"] = int(q["pm"])
    if q.get("wx") in PREVIEW_SKY:
        out["sky"] = today.sky_now(PREVIEW_SKY[q["wx"]], 1)
    return out


def _compare(t: dict | None) -> dict | None:
    """Why that hour: fine dust and temperature now beside the recommended hour (the window card)."""
    if not t or not t.get("best"):
        return None
    b = t["best"]

    def side(title: str, pm, temp: float, other: float) -> dict:
        word = "따뜻" if temp > other else "쌀쌀" if temp < other else ""
        return dict(title=title, pm="–" if pm is None else pm, grade=mapflow.grade(pm)[0],
                    pm_word="" if pm is None else today.pm_band(pm)[0], temp=f"{temp:.1f}", temp_word=word,
                    tone="warm" if temp >= other else "cool")

    now_is_best = bool(t["hourly"]) and t["hourly"][0]["best"]
    # one decimal: the hour is picked on unrounded temperatures, so 5.4° beside 5.8° shows why
    now_t, best_t = t.get("temp1", t["temp"]), b.get("temp1", b["temp"])
    return dict(single=now_is_best, now=side("지금 열면", t.get("pm"), now_t, best_t),
                best=side("지금" if now_is_best else f"{b['day']} {b['hour']}시", b["pm"], best_t, now_t))


def _strip(complex: str = "", era: str = "", *, fetch: bool = True, answers: dict | None = None,
           preview: dict | None = None) -> dict:
    """Context for partials/today.html. A picked complex sets the location; the era sets the cold-corner range.
    fetch=False (whole pages) never waits on the forecast service: without a cached forecast it returns
    loading=True, a placeholder of the same size that today.js fills in."""
    from airlab import iaq_v0  # pure helpers only; safe outside the engine worker

    lat, lon, place = today.DEFAULT
    if (c := complexes.get(complex)) and c.lat and c.lon:
        lat, lon, place = c.lat, c.lon, c.name
    if era in BY_KEY["era"].values and era:
        tdr, scope = iaq_v0.tdr_range(int(era)), "우리 집 연식 범위"
    else:
        tdr, scope = (iaq_v0.R["tdr_ok"][0], iaq_v0.R["tdr_old"][1]), "집에 따라"
    if fetch:
        known, raw = True, today.get(lat, lon)
    else:
        known, raw = today.peek(lat, lon)
    t = today.advice(raw, tdr) if raw else None
    if t and preview:
        t = t | preview
        if "pm" in preview:
            t["pm_band"] = today.pm_band(preview["pm"])[0]
    win = None
    if answers and t and t.get("best"):  # which windows to open at the airing hour (webapp/plan.py)
        win = plan.advice(answers, t["best"])
    compare = _compare(t)
    pin = korea.point(lat, lon)
    flow = mapflow.view(pin, t.get("sky"), t.get("pm")) if t else None
    _, regions = today.regions(fetch=False)  # the map sheet; filled in by today.js when not cached yet
    return dict(t=t, place=place, pin=pin, flow=flow, compare=compare, scope=scope, loading=not known, win=win,
                regions=_region_view(regions), drawn=int(time.time() * 1000))


def _region_view(rows: list[dict] | None) -> list[dict] | None:
    """Map-sheet rows with their place on the map."""
    if rows is None:
        return None
    return [r | dict(xy=korea.point(r["lat"], r["lon"])) for r in rows]


@app.get("/today/regions", response_class=HTMLResponse)
def today_regions(request: Request, complex: str = ""):
    """The map sheet's body: every region's fine dust and weather now (fetched once for all, cached 30 min)."""
    lat, lon, place = today.DEFAULT
    if (c := complexes.get(complex)) and c.lat and c.lon:
        lat, lon, place = c.lat, c.lon, c.name
    _, rows = today.regions()
    return _page(request, "partials/regions.html", regions=_region_view(rows) or [], pin=korea.point(lat, lon), place=place)


@app.get("/today/strip", response_class=HTMLResponse)
def today_strip(request: Request, complex: str = "", era: str = "", run: str = ""):
    """Live fragment for a page that had no cached forecast when it was rendered, or was drawn a while ago."""
    r = engine.get(run) if run else None
    return _page(request, "partials/today.html", run=r,
                 **_strip(complex, era, answers=r.answers if r else None, preview=_preview(request)))


# ---------------------------------------------------------------- installable app (PWA)
MANIFEST = dict(
    name="우리 집 겨울 가이드", short_name="겨울 가이드", lang="ko", start_url="/today", scope="/", display="standalone",
    description="서울 아파트의 겨울 난방과 실내 공기를, 우리 집 조건에서 범위와 근거로 알려드려요.",
    background_color="#2f64b8", theme_color="#2f64b8",
)


@app.get("/manifest.webmanifest")
def manifest():
    icons = [dict(src=assets.url("icons/icon-192.png"), sizes="192x192", type="image/png"),
             dict(src=assets.url("icons/icon-512.png"), sizes="512x512", type="image/png"),
             dict(src=assets.url("icons/maskable-512.png"), sizes="512x512", type="image/png", purpose="maskable")]
    return JSONResponse(MANIFEST | dict(icons=icons), media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker(request: Request):
    """At the site root so it controls every page. no-cache: the browser checks for a new one on each visit."""
    response = templates.TemplateResponse(
        request, "pwa/sw.js", dict(version=assets.bundle_version(), precache=["/offline", *assets.precache()]),
        media_type="text/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/offline", response_class=HTMLResponse)
def offline(request: Request):
    return _page(request, "offline.html")


@app.get("/evidence", response_class=HTMLResponse)
def evidence(request: Request):
    md = MarkdownIt("commonmark", {"html": False}).enable("table")

    def note(filename):
        body = (ROOT / "docs" / filename).read_text()
        # Only external source links resolve in the app. Keep repository cross-references as plain text.
        body = re.sub(r"\[([^\]]+)\]\((?!https?://)[^)]*\)", r"\1", body)
        return md.render(body)

    checks = [("단지별 오차와 표본 수에 따른 차이", note("guide-validation.md")),
              ("난방 조절과 생활 습관에 관한 국내 연구", note("heating-control-research.md"))]
    return _page(request, "evidence.html", body=note("logic-overview.md"), checks=checks, not_answered=NOT_ANSWERED)


@app.get("/design", response_class=HTMLResponse)
def design(request: Request):
    demo_q = dict(p5=10.0, median=20.0, p95=40.0)
    demo_air = dict(p5=1216.0, median=2173.0, p95=3011.0)
    return _page(request, "design.html", demo=cards.bar(demo_q, 0, 50, label="예시", unit="%"),
                 demo_air=cards.bar(demo_air, 400, 3500, kind="air", limit=1000, label="예시", unit="ppm"),
                 verdicts=[cards.verdict(demo_air, 1000), cards.verdict(dict(p5=800, median=1100, p95=1500), 1000),
                           cards.verdict(dict(p5=500, median=700, p95=900), 1000)],
                 spaces=range(10), sizes=("xs", "sm", "md", "lg", "xl", "2xl", "3xl"))
