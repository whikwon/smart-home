"""One self-contained HTML file of the web app, for sharing and feedback without a server.

    uv run python scripts/export_preview.py            # writes artifacts/preview.html
    uv run python scripts/export_preview.py -o x.html

Renders the real pages (home, the six topics, questions, one sample result, today, evidence) through the app itself,
inlines the CSS, and puts every page in one document. Links between pages become #p-<page> anchors and a small script
shows one page at a time, so the back button, sheets (:target) and the result tabs still work. Nothing is computed in
the file: answering the questions opens the same sample result. Today's weather is fetched once, at export time.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from webapp import assets, learn, main, today  # noqa: E402

SAMPLE = {"built": "2013", "area": "84", "position": "mid", "end_unit": "no", "complex": "A10044002"}
OUT = ROOT / "artifacts" / "preview.html"
CSS = ["css/tokens.css", "css/base.css", "css/components.css"]
REF_ATTRS = ("id", "for", "aria-labelledby", "aria-describedby", "aria-controls")


def route(path: str, run_id: str) -> str | None:
    """App URL path → preview page id (None: not in the preview)."""
    if path in ("", "/"):
        return "p-home"
    if path.startswith("/learn/") and path.removeprefix("/learn/") in learn.BY_SLUG:
        return "p-learn-" + path.removeprefix("/learn/")
    if path == "/start":
        return "p-start"
    if path in (f"/runs/{run_id}", "/me"):
        return "p-result"
    return {"/today": "p-today", "/evidence": "p-evidence"}.get(path)


def href(value: str, pid: str, run_id: str) -> str:
    if value.startswith(("http://", "https://", "mailto:")):
        return value
    if value.startswith("#"):
        return f"#{pid}--{value[1:]}" if len(value) > 1 else f"#{pid}"
    if value.startswith("?"):  # result tabs (?tab=air): the preview script switches them in place
        return f"#{pid}"
    parts = urlsplit(value)
    target = route(parts.path, run_id) or "p-missing"
    return f"#{target}--{parts.fragment}" if parts.fragment else f"#{target}"


def flatten(page_html: str, pid: str, run_id: str) -> tuple[str, str]:
    """(title, body) with ids prefixed by the page id and links pointing at preview anchors."""
    title = html.unescape(re.search(r"<title>(.*?)</title>", page_html, re.S).group(1).strip())
    body = re.search(r"<body[^>]*>(.*)</body>", page_html, re.S).group(1)
    body = re.sub(r"<script\b.*?</script>", "", body, flags=re.S)
    for attr in REF_ATTRS:
        body = re.sub(rf'(\s{attr}=")([^"]+)(")',
                      lambda m: m[1] + " ".join(f"{pid}--{v}" for v in m[2].split()) + m[3], body)
    body = re.sub(r'(\shref=")([^"]*)(")', lambda m: m[1] + href(html.unescape(m[2]), pid, run_id) + m[3], body)
    body = body.replace("<form ", "<form novalidate ")
    return title, body


def snapshot() -> tuple[dict[str, tuple[str, str]], dict]:
    # Pages normally never wait on the forecast service; the export does, once, so the strip is filled in.
    main.today.peek = lambda lat, lon: (True, today.get(lat, lon))
    client = TestClient(main.app)
    r = client.post("/runs", data=SAMPLE, follow_redirects=False)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    for _ in range(600):  # the air model takes about a minute when it is not cached yet
        st = client.get(f"/api/runs/{run_id}").json()
        if st["done"]:
            break
        time.sleep(0.5)
    for _ in range(600):  # the reference home behind the topic pages
        if "ppm" in client.get("/").text:  # reference numbers are in the topic rows
            break
        time.sleep(0.5)
    paths = {"p-home": "/", **{f"p-learn-{t.slug}": f"/learn/{t.slug}" for t in learn.TOPICS},
             "p-start": f"/start?from={run_id}", "p-result": f"/runs/{run_id}", "p-today": "/today",
             "p-evidence": "/evidence"}
    pages = {}
    for pid, path in paths.items():
        resp = client.get(path)
        resp.raise_for_status()
        pages[pid] = flatten(resp.text, pid, run_id)
    run = main.engine.get(run_id)
    return pages, run.answers


PREVIEW_CSS = """
.preview-note { padding: var(--space-2) var(--space-4); background: var(--color-surface-sunken);
  color: var(--color-text-muted); font-size: var(--font-size-xs); text-align: center; }
.preview-note strong { color: var(--color-text); }
"""

PREVIEW_JS = """
(() => {
  const pages = [...document.querySelectorAll("[data-preview-page]")];
  let current = null;
  const show = () => {
    const hash = decodeURIComponent(location.hash.slice(1)) || "p-home";
    const page = document.getElementById(hash.split("--")[0]) ?? document.getElementById("p-missing");
    const changed = page !== current;
    if (changed) {
      for (const p of pages) p.hidden = p !== page;
      current = page;
      document.title = page.dataset.title;
    }
    const target = hash.includes("--") ? document.getElementById(hash) : null;
    if (target && !target.classList.contains("sheet")) target.scrollIntoView();
    else if (changed && !target) window.scrollTo(0, 0);
  };
  addEventListener("hashchange", show);
  show();
  // Result lists: 난방 / 공기질 / 맞교환 switch in place.
  document.addEventListener("click", (event) => {
    const tab = event.target.closest?.("[data-tabs] [data-tab]");
    if (!tab) return;
    event.preventDefault();
    tab.closest("[data-show]").dataset.show = tab.dataset.tab;
    for (const t of tab.parentElement.querySelectorAll("[data-tab]")) {
      if (t === tab) t.setAttribute("aria-current", "true");
      else t.removeAttribute("aria-current");
    }
  });
  // Sheets close with Escape, like the app.
  addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.querySelector(".sheet:target")) history.back();
  });
  // Nothing is computed here: answering the questions opens the sample result.
  document.addEventListener("submit", (event) => {
    event.preventDefault();
    if (event.target.matches("[data-wizard]")) location.hash = "p-result";
  });
})();
"""


def build(pages: dict[str, tuple[str, str]], answers: dict) -> str:
    css = "\n".join((assets.STATIC / f).read_text() for f in CSS) + PREVIEW_CSS
    icon = base64.b64encode((assets.STATIC / "icon.svg").read_bytes()).decode()
    home = " · ".join(main._profile(answers)[:2])
    note = (f'<p class="preview-note" title="예시 집: {html.escape(home)}"><strong>미리보기</strong> · '
            f"{dt.date.today():%m월 %d일} 스냅샷 · 결과는 예시 집 하나로 고정</p>")
    sections = [f'<div id="{pid}" data-preview-page data-title="{html.escape(title)}" hidden>{note}{body}</div>'
                for pid, (title, body) in pages.items()]
    missing = ('<div id="p-missing" data-preview-page data-title="미리보기에 없는 화면" hidden>'
               '<main class="page"><div class="container container--narrow stack">'
               '<h1 class="large-title">미리보기에 없는 화면이에요</h1>'
               '<p class="muted">이 파일에는 주요 화면만 들어 있어요.</p>'
               '<p><a class="button" href="javascript:history.back()">돌아가기</a></p></div></main></div>')
    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<title>우리 집 겨울 가이드 · 미리보기</title>
<link rel="icon" href="data:image/svg+xml;base64,{icon}" />
<meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)" />
<meta name="theme-color" content="#1a2029" media="(prefers-color-scheme: dark)" />
<style>
{css}
</style>
</head>
<body>
{"".join(sections)}
{missing}
<script>{PREVIEW_JS}</script>
</body>
</html>
"""


def main_cli():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--out", type=Path, default=OUT)
    args = ap.parse_args()
    pages, answers = snapshot()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(build(pages, answers))
    print(f"wrote {args.out} ({args.out.stat().st_size // 1024} KB, {len(pages)} pages)")


if __name__ == "__main__":
    main_cli()
