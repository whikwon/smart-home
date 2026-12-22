"""Post-hoc diagnostics on existing development data. See docs/guide-validation.md.
Run: python -m airlab.guide_validation [stability|gas|district]
"""

import datetime as dt
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import cache

import numpy as np

from airlab import apt_rc as rc
from airlab import seoul_apt_monthly as gas
from airlab import seoul_dh as dh
from airlab import seoul_dh_cost as cost
from airlab import spec_v1 as s
from webapp.questions import era_from_built


@cache
def _winter():
    return s.weather()


def _block(job):
    home, seed = job
    hh = s.Household(mode="continuous", closed_rooms=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = s.run_home(home, 40, hh, seed=seed, w=_winter())
    keep = np.asarray(r["base_kwh_m2"]) >= s.MIN_BASE
    mirror = np.asarray(r["base_mirror_kwh_m2"]) >= s.MIN_BASE
    return np.stack([np.where(mask, np.array(r[key]) * -100, np.nan) for mask, key in (
        (mirror, "all_setpoint_minus1"), (keep, "close_one_more_room"), (keep, "weekday_day_off"))])


def stability():
    """Independent blocks allow changing the sample size without changing the first draws."""
    with ProcessPoolExecutor(3) as pool:
        for year in (1990, 2020):
            home = s.Home(84, year, "mid", extended=year >= 2009, window_state="unknown")
            blocks = np.array(list(pool.map(_block, [(home, seed) for seed in range(25)])))
            for count in (1, 5, 25):
                groups = blocks.reshape(-1, count, 3, 40)
                stats = np.nanpercentile(groups, [5, 50, 95], axis=(1, 3))
                med = stats[1]
                print(year, count * 40, "first p5/50/95", stats[:, 0].round(2).tolist(),
                      "median min/max", med.min(0).round(2), med.max(0).round(2),
                      "room > day", sum(med[:, 1] > med[:, 2]), "/", len(med), flush=True)


def _weather_2023():
    raw = json.loads(s.WEATHER.with_name("openmeteo_jangan_2023_hourly.json").read_text())
    h = raw["hourly"]
    start = dt.datetime(2023, 1, 1)
    if h["time"] != [(start + dt.timedelta(hours=i)).isoformat(timespec="minutes") for i in range(8760)]:
        raise ValueError("Expected a contiguous 2023 local hourly series")
    # Wrap one week for warmup and one midnight to finish Dec 31.
    hours = range(1 - 7 * 24, 8761)
    times = [start + dt.timedelta(hours=i) for i in hours]
    arr = {k: np.asarray(v, float)[np.asarray(hours) % 8760] for k, v in h.items() if k != "time"}
    return s.hourly_weather(times, arr, raw["latitude"], raw["longitude"])


def reference_slope(era, w, days, hdd, n=40):
    """A fixed reference plan with mirrored neighbours. No boiler or hot water model."""
    rng = np.random.default_rng(0)
    home = s.Home(84, 2003 if era == 2006 else era, "mid", extended=era >= 2009,
                  ventilator=era >= 2006, window_state="unknown")
    b = [s.draw_building(rng, home) for _ in range(n)]
    hh = [s.draw_household(rng, s.Household(), home.area) for _ in range(n)]
    t = np.array([s.setpoint_series(w.time, h["t_set"], h["mode"]) for h in hh])
    old = s.apply_constants()
    try:
        r = rc.simulate(s.envelope(home), home.position, s.params_for(home, list(zip(b, hh))), w, t_set_h=t)
    finally:
        for key, val in old.items():
            setattr(rc, key, val)
    months = np.array([d.month if d.year == 2023 else 0 for d in r.days])
    if not np.array_equal(np.bincount(months)[1:], days):
        raise ValueError("Daily heat and HDD calendars disagree")
    y = np.bincount(months, weights=r.heat_kwh_m2.mean(axis=0))[1:]
    return gas.fit_signature(y, days, hdd)[1]


def gas_slopes():
    w = _weather_2023()
    days, hdd = gas.monthly_weather()
    units = gas.load_clean_units()
    groups = {}
    for u in units:
        built = dt.date(u["year"], 7, 1)
        era = int(era_from_built(built)["era"]) if built.year >= 1990 else 0
        groups.setdefault(era, []).append(gas.fit_signature(u["y"], days, hdd)[1])
    refs = {e: reference_slope(e, w, days, hdd) for e in sorted(groups) if e}
    for e in sorted(groups):
        q = np.percentile(groups[e], [25, 50, 75])
        print(e, len(groups[e]), q.round(5), round(q[1] / np.median(groups[2009]), 3),
              round(refs[e] / refs[2009], 3) if e else "outside")


def agreement(era, obs, pred, repeats=3000):
    """Strict order only. Bootstrap complexes within each era, keeping each pair's dependence."""
    i, j = np.triu_indices(len(obs), 1)
    take = (era[i] == era[j]) & (obs[i] != obs[j]) & (pred[i] != pred[j])
    i, j = i[take], j[take]
    if not len(i):
        return None
    hit = (obs[i] > obs[j]) == (pred[i] > pred[j])
    rng = np.random.default_rng(0)
    weights = np.zeros((repeats, len(obs)), dtype=np.int32)
    for key in np.unique(era):
        ix = np.flatnonzero(era == key)
        weights[:, ix] = rng.multinomial(len(ix), np.full(len(ix), 1 / len(ix)), size=repeats)
    numerator = np.zeros(repeats)
    denominator = np.zeros(repeats)
    for a, b, correct in zip(i, j, hit):
        counts = weights[:, a] * weights[:, b]
        denominator += counts
        if correct:
            numerator += counts
    valid = denominator > 0
    ci = np.percentile(numerator[valid] / denominator[valid], [5, 95]) if valid.any() else None
    return int(hit.sum()), len(hit), float(hit.mean()), ci


def baseline_errors(era, obs):
    """Median absolute error of two guesses that use no model, each complex left out of its own guess: the median of all
    other complexes, and of the other complexes of the same era (all others when it is the only one)."""
    n = np.arange(len(obs))
    everyone = np.array([np.median(obs[n != i]) for i in n])
    same_era = np.array([np.median(obs[(era == era[i]) & (n != i)]) if np.sum(era == era[i]) > 1 else everyone[i]
                         for i in n])
    return tuple(float(np.median(abs(guess / obs - 1))) for guess in (everyone, same_era))


def district():
    saved = json.loads((dh.ART / "seoul-dh-model.json").read_text())["types"]
    survey = json.loads((dh.ART / "seoul-dh-whatif-survey.json").read_text())
    mixed = dict(saved)
    for key, full in survey["full_types"].items():
        era, plan, *_ = key.split("|")
        if int(era) in s.WINDOW_UNKNOWN:
            a, b, c = s.WINDOW_UNKNOWN[int(era)][int(float(plan))]
            mixed[key] = a * np.array(saved[key]) + b * np.array(full) + c * np.array(survey["inner_types"][key])
    for source in (dh, cost):
        complexes = source.judged(source.complexes())
        era = np.array([c["comp"]["era"] for c in complexes])
        obs = np.array([c["q"] for c in complexes])
        print(source.__name__, "no model, MdAPE: all others %.3f, same era %.3f" % baseline_errors(era, obs))
        for label, types in (("original", saved), ("mixed", mixed)):
            draws = [dh.complex_model(c["comp"], types) for c in complexes]
            lo, p, hi = np.percentile(draws, [5, 50, 95], axis=1)
            error = p / obs - 1
            print(source.__name__, label, len(obs), "MdAPE", np.median(abs(error)),
                  "coverage", np.mean((lo <= obs) & (obs <= hi)), "pairs", agreement(era, obs, p))
            for key in np.unique(era):
                x = error[era == key]
                print(key, len(x), "bias", round(np.median(x) * 100, 1), "over", sum(x > 0))


if __name__ == "__main__":
    jobs = {"district": district, "gas": gas_slopes, "stability": stability}
    for name in sys.argv[1:] or jobs:
        jobs[name]()
