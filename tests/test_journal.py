import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import context
import health as H
import invest
import load
import reading
import training
import vitals
import week


class LocalData(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for obj, name, path in [(H, "DB_PATH", self.root / 'health.db'),
                                (reading, "PATH", self.root / 'reading.db'), (invest, "DIR", str(self.root))]:
            ptr = patch.object(obj, name, path)
            ptr.start()
            self.addCleanup(ptr.stop)


class Training(LocalData):
    def setUp(self):
        super().setUp()
        self.day = dt.date(2026, 1, 21)
        self.now = dt.datetime.combine(self.day, dt.time(18), H.tz())
        self.db = H.connect()
        self.addCleanup(self.db.close)
        self.entry = dict(day=str(self.day), kind="crossCountrySkiing", action="save")
        calendar = patch.object(load, "calendar", return_value=[])
        self.calendar = calendar.start()
        self.addCleanup(calendar.stop)

    def watch(self, days_ago, kind, minutes=30, meters=5000, hr=140, uid=None, **extra):
        start = self.now - dt.timedelta(days=days_ago, hours=2)
        item = dict(id=uid or f"{kind}-{days_ago}", workoutType=kind,
                    start=H.iso(start), end=H.iso(start + dt.timedelta(minutes=minutes)),
                    durationMinutes=minutes, distanceMeters=meters, averageHeartRate=hr, **extra)
        H.ingest("workouts", {"items": [item]})

    def test_attendance_windows_and_unrecorded_days(self):
        for n in (0, 6, 7, 27, 28):
            training.update(self.db, dict(self.entry, kind="tennis", day=str(self.day-dt.timedelta(days=n))), self.day)
        self.watch(0, "HKWorkoutActivityType(rawValue: 48)")
        self.watch(1, "tennis", minutes=4)
        self.watch(2, "tableTennis")
        self.watch(3, "snowSports")
        self.watch(4, "downhillSkiing")
        training.update(self.db, dict(self.entry, kind="tennis", day=str(self.day-dt.timedelta(days=2)),
                                      action="skip"), self.day)
        journal = training.journal(self.db, now=self.now)
        self.assertEqual(journal["sports"]["tennis"], {"last": str(self.day), "n7": 2, "n28": 4})
        self.assertEqual(journal["sports"]["crossCountrySkiing"]["n7"], 1)
        self.assertNotIn("measured", journal["sports"]["tennis"])
        self.assertIn("теннис 2/4", H.last_sports(self.db, self.day))
        json.dumps(journal)

    def test_only_similar_prior_days_in_pulse_comparison(self):
        for n, hr in [(0, 130), (1, 150), (2, 142), (4, 140)]:
            self.watch(n, "running", hr=hr, indoor=False)
        self.watch(3, "running", hr=175, indoor=True)
        self.watch(5, "running", minutes=40, indoor=False)
        self.watch(6, "running", minutes=60, meters=10000, indoor=False)
        self.watch(7, "running", hr=None, indoor=False)
        self.watch(90, "running", indoor=False)
        self.watch(-1, "running", indoor=False)
        f = vitals.form(self.db, self.day)["running"]
        self.assertEqual(f["n"], 8)
        self.assertEqual(f["pulse"], {"days": 3, "hr": 142})
        text = training.journal(self.db, now=self.now)["sports"]["running"]["measured"]
        for term in ("6:00/км", "130 уд/мин", "142 уд/мин"):
            self.assertIn(term, text)
        self.assertIn(text, vitals.digest(self.db, self.day))
        self.watch(1, "running", uid="also-day-1", indoor=False)
        H.ingest("workouts", {"deleted": [{"id": "running-4"}]})
        self.assertIsNone(vitals.form(self.db, self.day)["running"]["pulse"])
        self.assertNotIn("обычно", training.journal(self.db, now=self.now)["sports"]["running"]["measured"])

    def test_pool_open_water_cycling_and_missing_hr(self):
        for n in range(4):
            self.watch(n, "swimming", meters=1500, swimLocation="pool" if n < 3 else "openWater")
            self.watch(n, "cycling", minutes=50, meters=20000, hr=125 if n else None)
        fm = vitals.form(self.db, self.day)
        self.assertIsNone(fm["swimming"]["pulse"])
        self.assertIn("2:00/100м", vitals.measured_text(fm["swimming"]))
        self.assertIsNone(fm["cycling"]["pulse"])
        self.assertNotIn("пульс", vitals.measured_text(fm["cycling"]))
        self.assertIn("24,0 км/ч", vitals.measured_text(fm["cycling"]))
        self.assertEqual(H.pace("running", 29.999, 5000), "6:00/км")

    def test_calendar_is_a_question(self):
        self.calendar.return_value = [dict(date=self.day, kind="tennis", allday=False,
                                           start=self.now-dt.timedelta(hours=1), end=self.now)]
        self.assertEqual(len(training.journal(self.db, now=self.now)["pending"]), 1)
        self.assertEqual(load.summary(self.db, self.now)["acute"]["n"], 0)
        training.update(self.db, dict(self.entry, kind="tennis", action="skip"), self.day)
        self.assertFalse(training.journal(self.db, now=self.now)["pending"])
        self.assertEqual(load.kind_of("лыжный марафон"), "crossCountrySkiing")
        self.assertEqual(load.kind_of("Горные лыжи"), "downhillSkiing")

    def test_confirmation_and_edit(self):
        training.update(self.db, self.entry, self.day)
        w, = H.real_workouts(H.daily(self.db, 1, self.day)[0])
        self.assertIsNone(w["min"])
        self.assertIsNone(w["kcal"])
        self.assertNotIn("None", H.workout_text(w))
        self.assertTrue(load.summary(self.db, self.now)["partial"])
        training.update(self.db, dict(self.entry, minutes=47, tip="подсказка"), self.day)
        journal = training.journal(self.db, now=self.now)
        self.assertEqual(journal["count"], 1)
        self.assertEqual(journal["tips"][self.entry["kind"]]["tip"], "подсказка")
        training.update(self.db, dict(self.entry, action="remove"), self.day)
        self.assertEqual(H.real_workouts(H.daily(self.db, 1, self.day)[0]), [])
        for bad in [dict(minutes=0), dict(minutes=True), dict(kind=""), dict(day="2027-01-21")]:
            with self.assertRaises(ValueError):
                training.update(self.db, dict(self.entry, **bad), self.day)

    def test_late_watch_and_separate_session(self):
        training.update(self.db, self.entry, self.day)
        for kind, m in [("HKWorkoutActivityType(rawValue: 60)", 46), ("walking", 30), ("tennis", 2)]:
            H.ingest("workouts", {"items": [dict(id=kind, workoutType=kind, start="2026-01-21T11:00:00Z",
                    end="2026-01-21T11:46:00Z", durationMinutes=m, calories=211)]})
        w, = H.real_workouts(H.daily(self.db, 1, self.day)[0])
        self.assertEqual(w["min"], 46)
        self.assertEqual(load.summary(self.db, self.now)["acute"]["kcal"], 211)
        self.assertEqual(training.journal(self.db, now=self.now)["count"], 1)
        self.assertIn("тренировок 1 (46 мин)", "\n".join(week.health_part(self.db, self.day, self.day)))
        training.update(self.db, dict(self.entry, separate=True), self.day)
        self.assertEqual(load.summary(self.db, self.now)["acute"]["n"], 2)
        H.ingest("workouts", {"deleted": [{"id":"HKWorkoutActivityType(rawValue: 60)"}]})
        self.assertEqual(len(H.real_workouts(H.daily(self.db, 1, self.day)[0])), 1)


class Reading(LocalData):
    def setUp(self):
        super().setUp()
        self.db = reading.connect()
        self.addCleanup(self.db.close)
        self.data = {"id":"a", "title":"Test", "text":[{}, {}, {}], "fr":[{}, {}]}
        with self.db:
            self.db.execute("INSERT INTO lessons(id,created,content) VALUES (?,?,?)",
                            ("a", "2026-01-01", json.dumps(self.data)))

    def act(self, action, n=0, part="text"):
        return reading.update(self.db, dict(id="a", action=action, part=part, n=n))

    def test_bookmark_is_private_and_independent_of_lesson(self):
        self.assertEqual(reading.guide(self.db), {})
        step = dict(label="One", time="1 min", title="Title", where="p. 10", body="Text", ask="Why?", hint="Hint")
        data = dict(id="g", title="Example", focus="Short scenes.", steps=[step, dict(step, ask="How?")])
        reading.install_guide(self.db, data)
        change = dict(id="g", action="position", n=1)
        self.assertEqual(reading.update_guide(self.db, change)["pos"], 1)
        self.assertIn("How?", reading.guide_focus()[0])
        reading.install_guide(self.db, data)
        self.assertEqual(reading.guide(self.db)["pos"], 1)
        for bad in [dict(n=True), dict(n=-1), dict(n=2), dict(id="a"), dict(action="finished")]:
            with self.assertRaises(ValueError):
                reading.update_guide(self.db, dict(change, **bad))
        with self.assertRaises(ValueError):
            reading.install_guide(self.db, dict(data, steps=[dict(step, link="Link", url="javascript:alert()")]))
        reading.update_guide(self.db, dict(id="g", action="pause"))
        self.assertEqual(reading.guide_focus(), [])
        self.assertEqual(reading.update_guide(self.db, dict(id="g", action="resume"))["pos"], 1)
        self.assertEqual(reading.summary(self.db)["marks"], [])
        self.assertEqual(reading.summary(self.db)["pos"], 0)
        reading.install_guide(self.db, dict(data, id="g2"))
        with self.assertRaises(ValueError):
            reading.update_guide(self.db, change)
        with self.db:
            self.db.execute("DELETE FROM lessons")
        self.assertEqual(reading.summary(self.db), {})
        self.assertEqual(reading.guide(self.db)["id"], "g2")

    def test_progress_and_return(self):
        with patch.object(reading, "today", return_value=dt.date(2026,1,1)):
            self.act("view")
            self.act("view")
            self.assertEqual(len(reading.summary(self.db)["marks"]), 1)
            self.act("position", 1)
            self.act("fragment", 1)
            self.assertEqual(self.act("later")["status"], "later")
        data = self.act("start")
        self.assertEqual((data["pos"], data["status"]), (1, ""))
        self.assertIn("return-text-0", data["marks"])
        self.assertNotIn("finished-text-0", data["marks"])
        self.assertIn("used-fr-1", self.act("used", 1, "fr")["marks"])
        self.assertTrue(reading.report(dt.date(2026,1,1), reading.today()))
        with self.assertRaises(ValueError):
            self.act("position", -1)
        self.assertEqual(self.act("dismiss")["status"], "dismiss")
        self.assertEqual(self.act("restore")["status"], "")

    def test_whole_article_requires_explicit_mark(self):
        def sample():
            return dict(history=[], items=[], saved=[{"id": "a"}])
        with patch.object(reading.RD, "load", side_effect=sample):
            self.act("fragment")
            self.assertTrue(reading.catalog()["saved"])
            self.act("finished")
            self.assertFalse(reading.catalog()["saved"])
            self.assertEqual(reading.catalog()["history"][0]["verdict"], "read")

    def test_actual_text_only(self):
        bits = [dict(n=i, ru="перевод", ask="вопрос", original="made up") for i in range(3)]
        data = dict(article=0, hook="h", bridge="b", text=bits, fr=bits[:2])
        choices = [(self.data, ["a", "b", "c"])]
        self.assertEqual(reading.validate(data, choices)["text"][0]["original"], "a")
        bits[2]["n"] = 10
        with self.assertRaises(ValueError):
            reading.validate(data, choices)

    def test_queued_is_not_always_unstarted(self):
        self.assertTrue(context.in_progress(dict(status="queued", position=15, duration=60)))
        self.assertFalse(context.in_progress(dict(status="queued", position=0, duration=60)))
        self.assertFalse(context.in_progress(dict(status="listened", position=15, duration=60)))


class Investment(LocalData):
    def test_time_account_and_flows(self):
        data = self.root / "data"
        data.mkdir()
        (data / "state-real.json").write_text('{"account":"A"}')
        (data / "forward.csv").write_text("time,account,value,phase\n2026-01-01 09:00,A,1000,all\n"
              "2026-01-02 09:00,A,1800,all\n2026-01-03 09:00,A,1200,all\n")
        (data / "flows.csv").write_text("time,account,amount\n2026-01-01 09:00:00,A,1000\n"
              "2026-01-01 12:00:00,A,500\n2026-01-01 13:00:00,B,100\n2026-01-02 18:00:00,A,-200\n")
        title = "Инвест (РЕАЛЬНЫЙ), утро"
        body = "Счёт 1 800 ₽ (+30.0% с начала)"
        at = dt.datetime.fromisoformat('2026-01-02T06:00:48Z')
        self.assertIn("+300 ₽", invest.with_profit(title, body, at))
        later = at + dt.timedelta(days=1)
        self.assertIn("−100 ₽", invest.with_profit(title, "Счёт 1 200 ₽ (-1% с начала)", later))
        self.assertEqual(invest.with_profit(title, body, later), body)
        self.assertEqual(invest.with_profit("Инвест, утро", body, at), body)
        self.assertEqual(invest.with_profit(title, "Сбой", at), "Сбой")
