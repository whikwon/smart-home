"""IAQ v0: star solver, analytic single-zone limits, mass conservation, helper physics against the hand calcs."""
import datetime as dt
import unittest

import numpy as np

from airlab import iaq_v0 as q
from airlab import spec_v1 as s


def bare(S=1, days=3, vol=(70.0, 33.0, 23.0, 21.0, 42.0)):
    """A sample with no sources, flows or cooking; tests switch on one thing at a time."""
    z = lambda *shape: np.zeros(shape)  # noqa: E731
    return q.Sample(
        vol=np.tile(np.array(vol), (S, 1)), q_inf=z(S, q.NZ), q_mech=z(S, q.NZ), mech_on=np.zeros((S, 1440), bool),
        q_door=z(S, 1440, q.NZ), win_area=z(S, q.NZ), back_area=z(S), cross_k=np.ones(S), win_mult=np.ones(S), win_open=np.zeros((S, 1440, q.NZ), bool),
        gen_co2=z(S, 1440, q.NZ), gen_h2o=z(S, 1440, q.NZ), humid_gh=z(S), humid_target=np.full(S, 50.0), cook_class=np.zeros((S, days), int),
        hood_dinner=np.zeros((S, days), bool), hood_breakfast=np.zeros((S, days), bool), pm_rate=z(S, 3),
        gas_kw_dinner=z(S), gas_kw_breakfast=z(S), hood_flow=z(S), hood_capture=z(S),
        after_cook_window=np.zeros(S, bool), co2_out=np.full(S, 450.0), co2_leak=z(S), moist_recovery=z(S),
        penetration=np.ones(S), deposition=z(S), filter_eff=z(S), tdr=np.full(S, 0.26), t_set=np.full(S, 22.0),
        meta=[dict(day_home=1.0)] * S)


def flat_outdoor(days=3, t=0.0, rh=50.0, wind=2.0, pm=40.0):
    hours = [q.START + dt.timedelta(hours=k + 1) for k in range(24 * days)]
    n = len(hours)
    return q.Outdoor(hours, np.full(n, t), np.full(n, rh), np.full(n, wind), np.full(n, pm))


class StarSolve(unittest.TestCase):
    def test_matches_dense_solve(self):
        rng = np.random.default_rng(0)
        for _ in range(20):
            door = np.r_[0, rng.uniform(0, 500, 4)]
            out = rng.uniform(1, 50, 5)
            vdt = rng.uniform(1000, 5000, 5)
            diag = vdt + out + np.r_[door[1:].sum(), door[1:]]
            rhs = rng.uniform(0, 1e6, 5)
            A = np.diag(diag)
            A[0, 1:] -= door[1:]
            A[1:, 0] -= door[1:]
            np.testing.assert_allclose(q.star_solve(diag, door, rhs), np.linalg.solve(A, rhs), rtol=1e-10)


class Analytic(unittest.TestCase):
    def test_single_zone_co2_approaches_steady_state(self):
        """Isolated bedroom with constant generation: C(t) = C_out + G/Q (1 - exp(-Q t / V)) from C_out."""
        smp = bare()
        smp.q_inf[0, 1] = 6.6  # 0.2 ach of 33 m3
        smp.gen_co2[0, :, 1] = 0.024  # m3/h, two sleeping adults
        smp.meta = [dict(day_home=1.0)]
        res = q.simulate(smp, flat_outdoor(days=2))
        for h in (6, 47):
            t = h + 1
            want = 450 + 0.024e6 / 6.6 * (1 - np.exp(-6.6 * t / 33.0))
            self.assertAlmostEqual(float(res.peak[0, h, 1, 0]), want, delta=0.01 * want)

    def test_pm_indoor_outdoor_ratio(self):
        """No source, infiltration only: steady I/O = P a / (a + k)."""
        smp = bare()
        smp.q_inf[:] = 0.3 * smp.vol
        smp.penetration[:] = 0.9
        smp.deposition[:] = 0.2
        res = q.simulate(smp, flat_outdoor(days=3, pm=40.0))
        self.assertAlmostEqual(float(res.mean[0, -1, 1, 2]) / 40.0, 0.9 * 0.3 / 0.5, places=3)

    def test_mass_conserved_without_exchange(self):
        """Doors open, no outdoor exchange: added CO2 spreads but the total equals what was generated."""
        smp = bare()
        smp.q_door[:, :, 1:] = 300.0
        smp.gen_co2[0, :, 1] = 0.03
        res = q.simulate(smp, flat_outdoor(days=1))
        total = float((res.mean[0, -1, :, 0].astype(float) - 450) @ smp.vol[0])  # ppm * m3, mean of the last hour
        self.assertAlmostEqual(total / 1e6, 0.03 * 23.5, delta=0.03 * 0.6)

    def test_ventilator_recovers_moisture_not_co2(self):
        smp = bare()
        smp.mech_on[:] = True
        smp.q_mech[:] = 0.5 * smp.vol
        smp.moist_recovery[:] = 0.6
        smp.gen_co2[0, :, 1] = 0.02
        smp.gen_h2o[0, :, 1] = 40.0
        res = q.simulate(smp, flat_outdoor(days=3, rh=50.0, t=0.0))
        v_out = q.vapour_density(0.0, 50.0)
        co2_ex = float(res.mean[0, -1, 1, 0]) - 450
        h2o_ex = float(res.mean[0, -1, 1, 1]) - v_out
        self.assertAlmostEqual(co2_ex, 0.02e6 / 16.5, delta=0.02 * co2_ex)  # full outdoor air for CO2
        self.assertAlmostEqual(h2o_ex, 40.0 / (16.5 * 0.4), delta=0.02 * h2o_ex)  # 60% of the moisture returned


class Moisture(unittest.TestCase):
    def test_condensation_caps_room_vapour_at_the_cold_spot(self):
        """A large source in a sealed bedroom: vapour stops at saturation of the TDR cold spot, the rest condenses."""
        smp = bare()
        smp.q_inf[0, 1] = 3.3
        smp.gen_h2o[0, :, 1] = 500.0
        res = q.simulate(smp, flat_outdoor(days=2, t=-5.0))
        v = float(res.mean[0, -1, 1, 1])
        self.assertAlmostEqual(float(q.surface_rh(22.0, -5.0, v, 0.26)), 100.0, delta=0.5)
        self.assertGreater(float(res.condensed[0, 1]), 1000.0)

    def test_humidifier_stops_at_target(self):
        smp = bare()
        smp.q_inf[0, 1] = 6.6
        smp.humid_gh[:] = 400.0
        smp.humid_target[:] = 45.0
        res = q.simulate(smp, flat_outdoor(days=2, t=0.0, rh=40.0))
        rh_night = q.rel_humidity(22.0, res.mean[0, 24 + 5, 1, 1])  # 04-05 h of the second night
        self.assertAlmostEqual(float(rh_night), 45.0, delta=1.5)


class Trace(unittest.TestCase):
    def test_trace_matches_hourly_mean(self):
        smp = bare()
        smp.q_inf[0, 1] = 6.6
        smp.gen_co2[0, :, 1] = 0.024
        res = q.simulate(smp, flat_outdoor(days=1), trace=True)
        self.assertEqual(res.trace.shape, (1440, 3, 1, q.NZ))
        np.testing.assert_allclose(res.trace[60:120, 0, 0, 1].mean(), res.mean[0, 1, 1, 0], rtol=1e-5)


class WakeCO2(unittest.TestCase):
    def test_recorded_before_the_bedroom_door_opens(self):
        """Closed door until 07:00, wide open after: the wake value is the last minute asleep, not a diluted one."""
        smp = bare()
        smp.q_inf[0, 1] = 6.6
        smp.gen_co2[0, q._in(np.arange(1440), q.SLEEP, q.WAKE), 1] = 0.024
        smp.q_door[0, q.WAKE:q.SLEEP, 1] = 500.0
        res = q.simulate(smp, flat_outdoor(days=2), trace=True)
        bedroom = res.trace[:, 0, 0, 1]
        end_of_night = 1440 + q.WAKE - 1
        self.assertAlmostEqual(float(res.wake_co2[0, 1]), float(bedroom[end_of_night]), places=6)
        self.assertEqual(int(np.argmax(bedroom[1440:])), q.WAKE - 1)  # the night's peak
        self.assertLess(float(bedroom[end_of_night + 1]), 0.95 * float(res.wake_co2[0, 1]))


class Draws(unittest.TestCase):
    """An answer changes what it is about and nothing else in the random sample."""

    HOME = s.Home(84.0, 2012, "mid")
    N = 40

    def draw(self, hh=s.Household(), habits=q.Habits()):
        rng, irng = np.random.default_rng(s.SEED), np.random.default_rng(s.SEED + 1)
        bld = [s.draw_building(rng, self.HOME) for _ in range(self.N)]
        user = [q.draw_home_household(rng, (s.SEED, i), hh, habits, self.HOME.area) for i in range(self.N)]
        return user, [q.draw_iaq(irng, self.HOME, b, h, habits) for b, h in zip(bld, user)]

    def changed(self, **kw):
        out = set()
        for a, b in zip(self.draw(), self.draw(**kw)):
            out |= {k for x, y in zip(a, b) for k in x if not np.array_equal(x[k], y[k])}
        return out

    def test_unanswered_household_is_the_heating_models(self):
        rng = np.random.default_rng(s.SEED)
        for _ in range(self.N):
            s.draw_building(rng, self.HOME)
        for got in self.draw()[0]:
            want = s.draw_household(rng, s.Household(), self.HOME.area)
            self.assertEqual({k: got[k] for k in want}, want)

    def test_air_answers_move_only_themselves(self):
        for name, value, key in (("door", "open", "door"), ("airing", (1, 30), "airing"), ("airing_cross", True, "cross"),
                                 ("stove", "induction", "gas"), ("hood", "never", "hood"), ("grill_per_week", 2, "grill"),
                                 ("fry_per_week", 2, "fry"), ("laundry_indoor", True, "laundry"),
                                 ("humidifier", False, "humid")):
            self.assertEqual(self.changed(habits=q.Habits(**{name: value})), {key}, name)

    def test_household_answers_move_only_themselves(self):
        people = {"people", "q_int", "sexes", "kids", "sleepers"}
        for name, value, keys in (("comfort", "cool", {"t_set"}), ("closed_rooms", 2, {"closed"}),
                                  ("mode", "continuous", {"mode"}), ("vent_use", 8 / 24, {"vent"}),
                                  ("curtain", True, {"curtain"}), ("people", 5, people), ("people", 1, people)):
            self.assertEqual(self.changed(hh=s.Household(**{name: value})), keys, name)

    def test_sleepers_answer_is_used_in_every_sample(self):
        for n in (1, 2, 3):
            user, rows = self.draw(habits=q.Habits(master_sleepers=n))
            self.assertEqual({r["sleepers"] for r in rows}, {n})
            self.assertGreaterEqual(min(h["people"] for h in user), n)
            for h, r in zip(user, rows):
                self.assertEqual(len(r["sexes"]) + len(r["kids"]), h["people"])

    def test_answered_household_size(self):
        for n in range(1, 6):
            user, rows = self.draw(hh=s.Household(people=n))
            self.assertEqual({h["people"] for h in user}, {n})
            self.assertEqual({(len(r["sexes"]), len(r["kids"]), r["sleepers"]) for r in rows},
                             {(min(n, 2), max(n - 2, 0), min(n, 2))})
            for h in user:
                gain = h["q_int"] - n * s.DEFAULT["person_w"] / self.HOME.area
                self.assertTrue(2.5 <= gain <= 4.3)  # what is left is the appliance range


class Helpers(unittest.TestCase):
    def test_cross_flow_series_openings(self):
        """Two equal openings in series act as one of A/sqrt(2): Q = Cd A/sqrt2 U sqrt(dCp)."""
        want = 0.61 * 0.6 / np.sqrt(2) * 3.0 * np.sqrt(0.4) * 3600
        self.assertAlmostEqual(float(q.cross_flow(0.6, 0.6, 3.0, 1.0, 0.4, cd=0.61)), want, places=6)

    def test_window_flow_hand_value(self):
        self.assertAlmostEqual(float(q.window_flow(0.9, 1.0, 20.0)), 552, delta=2)  # iaq_v0_hand [B]

    def test_mould_limit_matches_hand_table(self):
        """22 C in, -5 C out, TDR 0.26: room RH 52% puts the cold spot at the 80% mould criterion."""
        v = q.vapour_density(22.0, 51.6)
        self.assertAlmostEqual(float(q.surface_rh(22.0, -5.0, v, 0.26)), 80.0, delta=0.5)

    def test_humidity_round_trip(self):
        self.assertAlmostEqual(float(q.rel_humidity(21.0, q.vapour_density(21.0, 37.0))), 37.0, places=6)


if __name__ == "__main__":
    unittest.main()
