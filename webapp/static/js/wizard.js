// Question wizard, phone-first: one question per screen, a pinned bar (이전 / 결과 보기 / 다음),
// a checkpoint after the required four, and the back button stepping through questions.
// Without JS every step is visible and the form still submits.
const form = document.querySelector("[data-wizard]");
const stepper = document.querySelector("[data-stepper]");
const bar = document.querySelector("[data-wizard-bar]");
const AUTO_NEXT_MS = 250;

if (form && stepper && bar) {
  const steps = [...form.querySelectorAll("[data-step]")];
  const pages = [...form.querySelectorAll("[data-page]")];
  const labels = [...stepper.querySelectorAll("[data-step-label]")];
  const count = stepper.querySelector("[data-count]");
  const prevButton = bar.querySelector("[data-prev]");
  const nextButton = bar.querySelector("[data-next]");
  const submitButton = bar.querySelector("[data-submit]");
  const checkpoint = pages.findIndex((p) => p.hasAttribute("data-checkpoint"));
  const eraHintText = () => document.querySelector("[data-era-hint]")?.textContent ?? "";
  const intro = document.querySelector("[data-intro]");
  let current = 0;
  let depth = 0; // pages pushed onto history since load: "이전" goes back through them

  const isCheckpoint = (page) => page.hasAttribute("data-checkpoint");

  const show = (index, { push = false, focus = true } = {}) => {
    current = Math.max(0, Math.min(index, pages.length - 1));
    const page = pages[current];
    const stepIndex = steps.findIndex((step) => step.contains(page));
    pages.forEach((p, i) => {
      p.hidden = i !== current;
    });
    steps.forEach((step, i) => {
      step.hidden = i !== stepIndex;
    });
    labels.forEach((label, i) => {
      label.classList.toggle("stepper__item--current", i === stepIndex);
      label.classList.toggle("stepper__item--done", i < stepIndex);
      label.toggleAttribute("aria-current", i === stepIndex);
    });
    // one progress line: the required four first ("필수 2 / 4"), then each habits step on its own
    const essential = current < checkpoint;
    const inStep = essential
      ? pages.slice(0, checkpoint)
      : pages.filter((p, i) => i > checkpoint && needed(p)); // after the four: one count to the end
    count.textContent = isCheckpoint(page)
      ? "필수 4개 완료"
      : essential
        ? `필수 ${inStep.indexOf(page) + 1} / 4`
        : `더 알려주기 ${inStep.indexOf(page) + 1} / ${inStep.length} · 언제든 결과 보기로 끝낼 수 있어요`;
    stepper.dataset.phase = essential || isCheckpoint(page) ? "essential" : "habits";
    const fill = stepper.querySelector("[data-progress]");
    if (fill) {
      // one bar for the whole flow, so it never jumps back to empty after the required four
      const all = pages.filter((p, i) => i !== checkpoint && needed(p));
      const done = isCheckpoint(page) ? 4 / all.length : (all.indexOf(page) + 1) / all.length;
      fill.style.width = `${Math.round(done * 100)}%`;
    }
    intro?.toggleAttribute("hidden", current !== 0); // the big title only on the first screen
    const last = current === pages.length - 1;
    prevButton.hidden = current === 0;
    nextButton.hidden = last || isCheckpoint(page);
    submitButton.hidden = essential || isCheckpoint(page); // no "결과 보기" before the required four
    // on the last question 결과 보기 takes 다음's place as the wide button
    submitButton.classList.toggle("button", last);
    submitButton.classList.toggle("button--primary", last);
    submitButton.textContent = last ? "결과 보기" : "여기까지 답하고 결과 보기";
    if (push) {
      history.pushState({ page: current }, "", `#${page.dataset.page}`);
      depth += 1;
    }
    if (focus) {
      window.scrollTo({ top: 0 });
      const heading = page.querySelector("legend, h2");
      heading?.setAttribute("tabindex", "-1");
      heading?.focus({ preventScroll: true });
    }
  };

  const pageValid = () => {
    const required = [...pages[current].querySelectorAll("input[required]")];
    const invalid = required.find((input) => !input.checkValidity());
    if (invalid) {
      invalid.reportValidity();
      return false;
    }
    return true;
  };

  // The approval-period page only helps when the completion year sits near a rule change (the hint says so);
  // otherwise the year already decides it, so the paged flow steps over it.
  // A page is stepped over when its answer is already known: the approval period unless the year sits near a
  // rule change, and the heating system when the picked complex filled it.
  const needed = (page) => {
    if (page?.dataset.page === "q-era") return /기준이 바뀐/.test(eraHintText());
    if (page?.dataset.page === "q-heating")
      return !(form.querySelector("[data-complex]")?.value && page.querySelector("input:checked"));
    return true;
  };

  const next = () => {
    if (!pageValid()) return;
    let to = current + 1;
    while (to < pages.length - 1 && !needed(pages[to])) to += 1;
    show(to, { push: true });
  };

  const prev = () => {
    if (depth > 0) history.back();
    else show(current - 1);
  };

  form.addEventListener("click", (event) => {
    const target = event.target instanceof HTMLElement ? event.target : null;
    if (target?.closest("[data-next]")) next();
    if (target?.closest("[data-prev]")) prev();
    // "결과 보기" with a required answer missing: open that question ourselves, before the browser
    // validates (it cannot point at answers on hidden pages).
    const submit = target?.closest('button[type="submit"]');
    if (submit instanceof HTMLButtonElement && !submit.formNoValidate) {
      const missing = [...form.querySelectorAll("input[required]")].find(
        (input) => !input.checkValidity(),
      );
      if (missing) {
        event.preventDefault();
        const index = pages.findIndex((page) => page.contains(missing));
        if (index >= 0 && index !== current) show(index, { push: true, focus: false });
        missing.reportValidity();
      }
    }
  });

  // Picking an answer moves on, like an app. The year page needs typing, so it waits for "다음".
  form.addEventListener("change", (event) => {
    const input = event.target;
    if (!(input instanceof HTMLInputElement) || input.type !== "radio") return;
    const index = current;
    if (index >= pages.length - 1 || !pages[index].contains(input)) return;
    setTimeout(() => {
      if (current === index) next();
    }, AUTO_NEXT_MS);
  });

  window.addEventListener("popstate", (event) => {
    if (typeof event.state?.page !== "number") return;
    depth = Math.max(0, depth - 1);
    show(event.state.page);
  });

  // A required answer missing on another page: open the first such page so the browser can point at it.
  // One submit fires "invalid" for every missing answer; only the first one moves the page.
  let jumped = false;
  form.addEventListener(
    "invalid",
    (event) => {
      if (jumped) return;
      jumped = true;
      setTimeout(() => {
        jumped = false;
      });
      const index = pages.findIndex((page) => page.contains(event.target));
      if (index >= 0 && index !== current) show(index, { focus: false });
    },
    true,
  );

  // Open the page that holds a linked question (#q-door from "narrow the range").
  const linked = location.hash ? document.getElementById(location.hash.slice(1)) : null;
  const start = linked ? pages.findIndex((page) => page.contains(linked)) : 0;
  for (const group of form.querySelectorAll("details.group")) group.open = true;
  form.classList.add("wizard--paged");
  stepper.hidden = false;
  bar.hidden = false;
  show(start < 0 ? 0 : start, { focus: false });
  history.replaceState({ page: current }, "");
}

// Complex finder: live results while typing; picking one fills the completion year in place.
const finderInput = document.querySelector("[data-finder-input]");
const finderResults = document.querySelector("[data-finder-results]");
const complexInput = document.querySelector("[data-complex]");
const builtInput = document.querySelector("[data-built]");
const eraHint = document.querySelector("[data-era-hint]");
const unitBox = document.querySelector("[data-unit]");
const unitDong = document.querySelector("[data-unit-dong]");
const unitHo = document.querySelector("[data-unit-ho]");
const unitResult = document.querySelector("[data-unit-result]");
const UNIT_POLL_MS = 1500;
const UNIT_POLLS = 60;

const debounce = (fn, ms) => {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
};

const updateEraHint = async () => {
  if (!eraHint || !builtInput) return;
  const era = form?.querySelector('[name="era"]:checked, select[name="era"]')?.value ?? "";
  const params = new URLSearchParams({ built: builtInput.value.trim(), era });
  try {
    const response = await fetch(`/api/era?${params}`);
    if (response.ok) eraHint.textContent = (await response.json()).hint;
  } catch {
    // keep the server-rendered hint
  }
};

if (finderInput && finderResults) {
  const search = debounce(async () => {
    const q = finderInput.value.trim();
    if (q.length < 2) return;
    const response = await fetch(`/start/finder?${new URLSearchParams({ q })}`);
    if (response.ok) finderResults.innerHTML = await response.text();
  }, 250);

  finderInput.addEventListener("input", search);
  finderInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      search();
    }
  });

  finderResults.addEventListener("click", (event) => {
    const target = event.target instanceof HTMLElement ? event.target : null;
    const pick = target?.closest("[data-pick]");
    const unpick = target?.closest("[data-unpick]");
    if (pick instanceof HTMLButtonElement) {
      event.preventDefault();
      complexInput.value = pick.dataset.pick;
      if (pick.dataset.built) builtInput.value = pick.dataset.built;
      // the complex's heating system (K-apt), when known, fills the "난방 방식" answer
      const heating = form?.querySelector(`[name="heating"][value="${pick.dataset.heating}"]`);
      if (pick.dataset.heating && heating instanceof HTMLInputElement) heating.checked = true;
      const picked = document.createElement("div");
      picked.className = "picked";
      const label = document.createElement("span");
      label.className = "stack stack--tight";
      label.innerHTML = pick.innerHTML;
      picked.append(label);
      const clear = document.createElement("button");
      clear.type = "button";
      clear.className = "button button--ghost";
      clear.dataset.unpick = "";
      clear.textContent = "지우기";
      picked.append(clear);
      finderResults.replaceChildren(picked);
      finderInput.value = "";
      updateEraHint();
      if (unitBox) {
        unitBox.hidden = false;
        unitResult?.replaceChildren();
        fetch(`/api/unit?${new URLSearchParams({ complex: complexInput.value })}`); // start the registry fetch early
      } else {
        builtInput.focus();
      }
    } else if (unpick) {
      event.preventDefault();
      complexInput.value = "";
      finderResults.replaceChildren();
      if (unitBox) unitBox.hidden = true;
      unitResult?.replaceChildren();
      const exact = form?.querySelector('[name="area_m2"]');
      if (exact instanceof HTMLInputElement) exact.value = "";
    }
  });
}

if (builtInput) {
  builtInput.addEventListener("input", debounce(updateEraHint, 300));
  builtInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") event.preventDefault();
  });
  form?.addEventListener("change", (event) => {
    if (event.target instanceof HTMLElement && event.target.getAttribute("name") === "era")
      updateEraHint();
  });
}

// 동·호 → the home questions from the building registry (/api/unit). The page keeps working without it.
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
};

const renderUnit = (data) => {
  if (!unitResult) return;
  if (data.state === "loading") {
    unitResult.replaceChildren(
      el("p", "small muted", "단지 건축물대장을 불러오고 있어요. 처음 한 번만 수십 초 걸려요."),
    );
  } else if (data.state !== "ready") {
    unitResult.replaceChildren(
      el(
        "p",
        "small muted",
        `자동으로 채우지 못했어요(${data.error}). 아래 질문에 직접 답해 주세요.`,
      ),
    );
  } else if (data.found) {
    const box = el("div", "callout callout--info");
    box.append(el("span", "callout__title", "이렇게 알아냈어요"));
    const list = el("ul", "fit-notes");
    for (const note of data.notes) list.append(el("li", "", note));
    box.append(list);
    for (const warn of data.warn) box.append(el("p", "small", warn));
    const credit = {
      vworld: "건물 외곽선: 국토교통부 V-World(공공누리 제1유형)",
      osm: "건물 외곽선 © OpenStreetMap contributors",
    }[data.fp_src];
    if (credit) box.append(el("p", "small muted", credit));
    box.append(
      el(
        "p",
        "small",
        data.ask.length
          ? `${data.ask.join(", ")}는 다음 화면에서 골라 주세요.`
          : "틀린 건 다음 화면에서 고칠 수 있어요.",
      ),
    );
    unitResult.replaceChildren(box);
  } else if (data.found === false) {
    const dongs = data.dongs?.length ? ` (이 단지: ${data.dongs.join(", ")})` : "";
    unitResult.replaceChildren(el("p", "small muted", `${data.reason}${dongs}`));
  }
};

const setAnswer = (name, value) => {
  const input = form?.querySelector(`[name="${name}"][value="${value}"]`);
  if (input instanceof HTMLInputElement) input.checked = true;
};

const applyFill = (fill) => {
  if (fill.built) builtInput.value = fill.built;
  for (const name of ["era", "area", "position", "end_unit", "heating"]) {
    if (fill[name]) setAnswer(name, fill[name]);
  }
  for (const name of ["area_m2", "shape", "facing"]) {
    const hidden = form?.querySelector(`input[type="hidden"][name="${name}"]`);
    if (hidden instanceof HTMLInputElement && (fill[name] || name !== "facing"))
      hidden.value = fill[name] ?? "";
  }
  updateEraHint();
};

let unitToken = 0;
const lookUpUnit = async () => {
  const dong = unitDong?.value.trim();
  const ho = unitHo?.value.trim();
  if (!complexInput?.value || !dong || !ho) return;
  unitToken += 1;
  const mine = unitToken;
  const params = new URLSearchParams({ complex: complexInput.value, dong, ho });
  for (let i = 0; i < UNIT_POLLS && mine === unitToken; i += 1) {
    const response = await fetch(`/api/unit?${params}`);
    if (!response.ok || mine !== unitToken) return;
    const data = await response.json();
    renderUnit(data);
    if (data.state !== "loading") {
      if (data.found) applyFill(data.fill);
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, UNIT_POLL_MS));
  }
};

if (unitDong && unitHo) {
  const later = debounce(lookUpUnit, 600);
  unitDong.addEventListener("input", later);
  unitHo.addEventListener("input", later);
  for (const input of [unitDong, unitHo]) {
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        lookUpUnit();
      }
    });
  }
  document.querySelector("[data-unit-go]")?.addEventListener("click", (event) => {
    event.preventDefault();
    lookUpUnit();
  });
}
