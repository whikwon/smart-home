"""FastAPI app: question flow, background runs, server-rendered result cards.

    uv run uvicorn webapp.main:app --reload     # http://127.0.0.1:8000

Design: docs/webapp-design.md. Engines: airlab.answers_v1 (heating v1.0), airlab.iaq_v0 (air, draft).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt

from . import assets, cards, complexes, learn, today
from .engine import Engine, InputError, form_values, parse, unanswered_priority
from .questions import (
    BY_KEY,
    GRADE_TEXT,
    QUESTIONS,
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
                             SOURCE=complexes.SOURCE, BASIS="2024–25년 겨울 서울 강서 날씨(Open-Meteo 기록)")
engine = Engine()
LAST_RUN, LAST_RUN_AGE = "last_run", 365 * 24 * 3600

NOT_ANSWERED = (  # docs/answer-cards-v1.md "v1에서 답하지 않는 질문"
    ("이번 달 몇 원 나와요? 샷시 본전은 몇 년?", "요금 환산(보일러 효율, 요금표, 급탕 분리)이 아직 없어요."),
    ("보일러 온수 온도나 모드는?", "보일러 제어가 모델에 없어요."),
    ("뽁뽁이, 문풍지, 밤에 커튼 효과는?", "밤 단열과 틈새를 따로 다루지 않아요."),
    ("윗집이 비어서 추운 걸까요?", "계산은 되지만 크기가 문헌보다 크게 나와 검증 뒤에 보여드릴게요."),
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


def _start_page(request: Request, values: dict, error: str = "", query: str = "", results=None) -> HTMLResponse:
    return _page(request, "start.html", steps=[(k, t, d, for_step(k)) for k, t, d in STEPS], values=values,
                 error=error, query=query, results=results, picked=complexes.get(values.get("complex", "")),
                 era_hint=era_hint(values.get("built", ""), values.get("era", "")))


@app.get("/start", response_class=HTMLResponse)
def start(request: Request):
    params = request.query_params
    values = {q.key: q.initial for q in QUESTIONS} | {"complex": ""}
    src = params.get("from")  # "change answers" from a result page
    if src and (run := engine.get(src)):
        values.update(form_values(run.answers))
    for key in values:  # the complex search re-renders this page with GET, carrying the answers so far
        if key in params:
            values[key] = params[key]
    picked = complexes.get(values["complex"])
    if "complex" in params and picked and picked.built:
        values["built"] = picked.built
    query = params.get("q", "").strip()
    return _start_page(request, values, query=query, results=complexes.search(query) if query else None)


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
        values = {q.key: str(form.get(q.key, q.initial)) for q in QUESTIONS} | {"complex": str(form.get("complex", ""))}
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
    "window_replaced": {"yes": "창 교체함", "no": "원래 창", UNKNOWN: "창 교체: 모름"},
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
    return dict(heat=cards.heat_cards(run.heat.result)) if run.heat.state == "done" else {}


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
    answered = sum(1 for q in QUESTIONS if not q.required and shown[q.key] != UNKNOWN)
    total = sum(1 for q in QUESTIONS if not q.required)
    ctx = _heat_ctx(run) | _air_ctx(run)
    name, spec = _home(run.answers)
    response = _page(request, "result.html", run=run, home=name, spec=spec, answered=answered, total=total,
                     narrow=unanswered_priority(run.answers), tips=_tips(ctx), tab=tab, result_tabs=RESULT_TABS, **ctx)
    # The "우리 집" tab and the today page reopen this result. Only the run id (an input hash) is kept.
    response.set_cookie(LAST_RUN, run.id, max_age=LAST_RUN_AGE, httponly=True, samesite="lax")
    return response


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
    tips = _tips(_heat_ctx(run) | _air_ctx(run)) if run else []
    strip = _strip(run.answers.get("complex", ""), run.answers.get("era", ""), fetch=False) if run else _strip(fetch=False)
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
    raise HTTPException(404)


@app.get("/api/runs/{run_id}")
def run_status(run_id: str):
    run = _run_or_404(run_id)
    st = run.status()
    st["errors"] = {k: getattr(run, k).error for k in ("heat", "air") if getattr(run, k).error}
    return JSONResponse(st)


def _strip(complex: str = "", era: str = "", *, fetch: bool = True) -> dict:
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
    return dict(t=t, place=place, scope=scope, loading=not known)


@app.get("/today/strip", response_class=HTMLResponse)
def today_strip(request: Request, complex: str = "", era: str = "", compact: bool = False):
    """Live fragment for a page that had no cached forecast when it was rendered."""
    return _page(request, "partials/today.html", compact=compact, **_strip(complex, era))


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
    md = MarkdownIt("commonmark").enable("table")
    html = md.render((ROOT / "docs" / "logic-overview.md").read_text())
    return _page(request, "evidence.html", body=html, not_answered=NOT_ANSWERED)


@app.get("/design", response_class=HTMLResponse)
def design(request: Request):
    demo_q = dict(p5=10.0, median=20.0, p95=40.0)
    demo_air = dict(p5=1216.0, median=2173.0, p95=3011.0)
    return _page(request, "design.html", demo=cards.bar(demo_q, 0, 50, label="예시", unit="%"),
                 demo_air=cards.bar(demo_air, 400, 3500, kind="air", limit=1000, label="예시", unit="ppm"),
                 verdicts=[cards.verdict(demo_air, 1000), cards.verdict(dict(p5=800, median=1100, p95=1500), 1000),
                           cards.verdict(dict(p5=500, median=700, p95=900), 1000)],
                 spaces=range(10), sizes=("xs", "sm", "md", "lg", "xl", "2xl", "3xl"))
