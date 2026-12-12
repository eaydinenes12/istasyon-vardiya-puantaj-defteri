import copy
import hashlib
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

import attendance_snapshot
import analytics
import linked_leave
import operations
import scheduling
from storage import SCHEMA_VERSION, Store


class DesktopWorkRulesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "synthetic.sqlite3")
        operations.initialize(self.store.connection)
        self.person = self.store.add_people(["Sentetik Personel"])[0]
        self.person_id = self.person["id"]
        self.rules = {"weekly_limit_hours": 0, "week_start": 0, "daily_limit_hours": 7.5, "break_rules": []}
        self.store.save_overtime_settings(self.rules)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def entry(self, days, **metadata):
        return {"row_id": "synthetic", "employee_id": self.person_id,
                "section": "MARKET", "slot": 1, "days": days, **metadata}

    def test_night_shift_does_not_generate_exit_code_or_hide_next_shift(self):
        entries = [self.entry({
            "2026-11-30": {"kind": "work", "start": "23:00", "end": "07:00"},
            "2026-12-01": {"kind": "work", "start": "23:00", "end": "07:00"},
        })]
        november = scheduling.calculate_attendance(
            "2026-11", entries, {}, [self.person], overtime_settings=self.rules)["rows"][0]
        december = scheduling.calculate_attendance(
            "2026-12", entries, {}, [self.person], overtime_settings=self.rules)["rows"][0]
        self.assertEqual(november["codes"], {"2026-11-30": "X"})
        self.assertEqual(december["codes"], {"2026-12-01": "X"})
        self.assertEqual(november["worked_hours"] + december["worked_hours"], 16)
        manual = scheduling.calculate_attendance(
            "2026-12", entries, {"2026-12-02": {str(self.person_id): "G.Ç"}},
            [self.person])["rows"][0]
        self.assertEqual(manual["codes"]["2026-12-02"], "G.Ç")

    def test_daily_overtime_zero_replaces_calculation_and_survives_shift_change(self):
        day = "2026-11-16"
        entries = scheduling.normalize_schedule_entries("2026-11", [self.entry({
            day: {"kind": "work", "start": "08:00", "end": "18:00", "overtime_hours": 0},
        })], [self.person])
        self.store.save_schedule_month("2026-11", entries, "")
        entries = self.store.schedule_month("2026-11")["entries"]
        self.assertEqual(entries[0]["days"][day]["overtime_hours"], 0)
        row = scheduling.calculate_attendance(
            "2026-11", entries, {}, [self.person], overtime_settings=self.rules)["rows"][0]
        self.assertEqual(row["overtime_hours"], 0)
        self.assertEqual(row["overtime_computed_hours"], 2.5)
        self.assertTrue(row["overtime_manual"])
        self.assertFalse(row["overtime_review_days"])
        entries[0]["days"][day]["end"] = "19:00"
        entries = scheduling.normalize_schedule_entries("2026-11", entries, [self.person])
        row = scheduling.calculate_attendance(
            "2026-11", entries, {}, [self.person], overtime_settings=self.rules)["rows"][0]
        self.assertEqual(row["overtime_hours"], 0)
        self.assertEqual(row["overtime_review_days"], [day])
        totals = scheduling.schedule_week_totals(
            entries, scheduling.week_starts("2026-11"), self.rules)
        self.assertEqual(totals[self.person_id]["2026-11-16"][0], 0)
        entries[0]["days"][day].pop("overtime_hours")
        entries[0]["days"][day].pop("overtime_basis")
        row = scheduling.calculate_attendance(
            "2026-11", entries, {}, [self.person], overtime_settings=self.rules)["rows"][0]
        self.assertEqual(row["overtime_hours"], 3.5)
        self.assertFalse(row["overtime_manual"])

    def test_weekly_rule_zero_replaces_daily_share_and_fractional_manual_is_exact(self):
        days = {f"2026-11-{day}": {"kind": "work", "start": "08:00", "end": "18:00"}
                for day in range(16, 21)}
        rules = {**self.rules, "daily_limit_hours": 0, "weekly_limit_hours": 45}
        entries = [self.entry(days)]
        automatic = scheduling.calculate_attendance("2026-11", entries, {}, [self.person], overtime_settings=rules)["rows"][0]
        self.assertEqual(automatic["overtime_hours"], 5)
        days["2026-11-20"]["overtime_hours"] = 0
        entries = scheduling.normalize_schedule_entries("2026-11", entries, [self.person])
        manual = scheduling.calculate_attendance("2026-11", entries, {}, [self.person], overtime_settings=rules)["rows"][0]
        self.assertEqual(manual["overtime_hours"], 0)
        self.assertEqual(scheduling.schedule_week_totals(entries, scheduling.week_starts("2026-11"), rules)
                         [self.person_id]["2026-11-16"][0], 0)
        entries[0]["days"]["2026-11-20"]["overtime_hours"] = 0.01
        manual = scheduling.calculate_attendance("2026-11", entries, {}, [self.person], overtime_settings=rules)["rows"][0]
        self.assertEqual(manual["overtime_hours"], 0.01)
        monthly = scheduling.calculate_attendance("2026-11", entries, {}, [self.person],
                                                  overtime_overrides={str(self.person_id): 0.01})["rows"][0]
        self.assertEqual(monthly["overtime_hours"], 0.01)

    def test_weekly_manual_cross_month_keeps_accounting_period_and_lock(self):
        rules = {**self.rules, "daily_limit_hours": 0, "weekly_limit_hours": 10}
        self.store.save_overtime_settings(rules)
        october = self.entry({"2026-10-31": {"kind": "work", "start": "08:00", "end": "18:00"}})
        november = self.entry({"2026-11-01": {"kind": "work", "start": "08:00", "end": "18:00"}})
        self.store.save_schedule_month("2026-10", [october], "")
        self.store.save_schedule_month("2026-11", [november], "")
        self.store.save_attendance_month("2026-10", {}, {}, "", overtime={str(self.person_id): 12})
        november["days"]["2026-11-01"]["overtime_hours"] = 0
        normalized = scheduling.normalize_schedule_entries("2026-11", [november], [self.person])
        current = self.store.schedule_month("2026-11")
        self.store.set_period_locked("2026-10", True, "Sentetik")
        with self.assertRaises(ValueError):
            self.store.save_schedule_month("2026-11", normalized, current["revision"])
        self.assertEqual(self.store.attendance_month("2026-10")["overtime"], {str(self.person_id): 12})
        self.store.set_period_locked("2026-10", False, "Sentetik")
        self.store.save_schedule_month("2026-11", normalized, current["revision"])
        self.assertEqual(self.store.attendance_month("2026-10")["overtime"], {})
        october_row = attendance_snapshot.calculate(self.store, "2026-10")[0]["rows"][0]
        november_row = attendance_snapshot.calculate(self.store, "2026-11")[0]["rows"][0]
        self.assertEqual(october_row["overtime_computed_hours"], 10)
        self.assertEqual(october_row["overtime_hours"], 0)
        self.assertEqual(november_row["overtime_hours"], 0)

    def test_week_membership_preserves_previous_week_and_excel_names(self):
        first = self.entry({"2026-11-09": {"kind": "work", "start": "08:00", "end": "16:00"}},
                           weeks=["2026-11-09"])
        other = self.store.add_people(["Sentetik Yeni"])[0]
        second = {**self.entry({"2026-11-16": {"kind": "work", "start": "08:00", "end": "16:00"}},
                               weeks=["2026-11-16"]),
                  "row_id": "replacement", "employee_id": other["id"]}
        normalized = scheduling.normalize_schedule_entries(
            "2026-11", [first, second], [self.person, other])
        self.assertEqual(normalized[0]["days"], first["days"])
        target = Path(self.temp.name) / "schedule.xlsx"
        scheduling.export_schedule_xlsx(target, "2026-11", normalized, [self.person, other])
        workbook = load_workbook(target, data_only=True)
        self.assertEqual(workbook.worksheets[2]["C6"].value, self.person["name"])
        self.assertEqual(workbook.worksheets[3]["C6"].value, other["name"])
        workbook.close()
        second["weeks"] = ["2026-11-09", "2026-11-16"]
        with self.assertRaisesRegex(ValueError, "aynı"):
            scheduling.normalize_schedule_entries("2026-11", [first, second], [self.person, other])

    def test_departure_day_is_inclusive_and_existing_night_is_unchanged(self):
        day = date.today()
        next_day = day + timedelta(days=1)
        entries = [self.entry({
            day.isoformat(): {"kind": "work", "start": "23:00", "end": "07:00"},
        })]
        self.store.save_schedule_month(day.strftime("%Y-%m"), entries, "")
        payload = {"employee_id": self.person_id, "action": "exit", "effective_date": day.isoformat()}
        preview = operations.lifecycle_preview(self.store, payload)
        self.assertEqual(preview["future_work"], [])
        result = operations.apply_lifecycle(self.store, {
            **payload, "revision": preview["revision"], "confirm": True,
        })
        self.assertTrue(result["pending"])
        self.assertTrue(self.store.people()[0]["active"])
        self.assertEqual(operations.process_due_lifecycle(self.store, day), [])
        operations.process_due_lifecycle(self.store, next_day)
        self.assertFalse(self.store.people()[0]["active"])
        self.assertEqual(self.store.schedule_month(day.strftime("%Y-%m"))["entries"], entries)
        attendance, _, _ = attendance_snapshot.calculate(self.store, day.strftime("%Y-%m"))
        self.assertEqual(attendance["rows"][0]["codes"][day.isoformat()], "X")
        self.assertEqual(attendance["movements"][0]["exit_date"], day.isoformat())

    def test_inactive_fixed_pattern_retains_employed_days_only(self):
        self.store.save_employee_profile(self.person_id, {
            "staff_type": "nonshift", "hire_date": "2026-11-10", "exit_date": "2026-11-16",
            "fixed_pattern": ["X", "X", "X", "X", "X", "H", "H"],
        })
        with self.store.connection:
            self.store.connection.execute("UPDATE employees SET active=0 WHERE id=?", (self.person_id,))
        attendance, _, _ = attendance_snapshot.calculate(self.store, "2026-11")
        self.assertEqual(len(attendance["rows"]), 1)
        self.assertEqual(sorted(attendance["rows"][0]["codes"]),
                         [f"2026-11-{day:02}" for day in range(10, 17)])
        self.assertEqual(attendance_snapshot.calculate(self.store, "2026-12")[0]["rows"], [])

    def test_manual_overtime_audit_and_monthly_precedence_are_transactional(self):
        month, day = "2026-11", "2026-11-16"
        entries = [self.entry({day: {"kind": "work", "start": "08:00", "end": "18:00"}})]
        self.store.save_schedule_month(month, entries, "")
        self.store.save_attendance_month(month, {}, {}, "", overtime={str(self.person_id): 8})
        previous = self.store.schedule_month(month)
        changed = copy.deepcopy(entries)
        changed[0]["days"][day]["overtime_hours"] = 0
        changed = scheduling.normalize_schedule_entries(month, changed, [self.person])
        self.store.save_schedule_month(month, changed, previous["revision"])
        self.assertEqual(self.store.attendance_month(month)["overtime"], {})
        history = self.store.change_history(action="schedule.overtime")
        self.assertEqual(history[0]["details"]["changes"][0]["after"], 0)
        self.assertEqual(history[0]["details"]["replaced_monthly"][str(self.person_id)], 8)
        current = self.store.schedule_month(month)
        self.store.set_period_locked(month, True, "Sentetik")
        changed[0]["days"][day]["overtime_hours"] = 2
        with self.assertRaises(ValueError):
            self.store.save_schedule_month(month, changed, current["revision"])
        self.assertEqual(self.store.schedule_month(month)["entries"], current["entries"])

    def test_departure_and_hire_dates_cannot_change_locked_attendance(self):
        self.store.save_employee_profile(self.person_id, {"hire_date": "2026-10-01"})
        self.store.set_period_locked("2026-11", True, "Sentetik")
        with self.assertRaisesRegex(ValueError, "kilitli"):
            self.store.save_employee_profile(self.person_id, {"exit_date": "2026-11-16"})
        payload = {"employee_id": self.person_id, "action": "exit", "effective_date": "2026-11-16"}
        preview = operations.lifecycle_preview(self.store, payload)
        with self.assertRaisesRegex(ValueError, "kilitli"):
            operations.apply_lifecycle(self.store, {**payload, "revision": preview["revision"], "confirm": True})
        self.assertTrue(self.store.people()[0]["active"])
        self.assertFalse(self.store.employee_profile(self.person_id).get("exit_date"))
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM operations_lifecycle_events").fetchone()[0], 0)

    def test_schema_upgrade_preserves_records_and_old_reader_cannot_open_new_format(self):
        month = "2026-11"
        self.store.save_schedule_month(month, [self.entry({
            "2026-11-16": {"kind": "work", "start": "08:00", "end": "18:00"},
        })], "")
        previous = self.store.schedule_month(month)
        path = self.store.path
        self.store.connection.execute("PRAGMA user_version=10")
        self.store.close()
        self.store = Store(path)
        self.assertEqual(self.store.schedule_month(month), previous)
        self.assertEqual(self.store.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        self.assertEqual(self.store.connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
        digest = hashlib.sha256(path.read_bytes()).digest()
        with patch("storage.SCHEMA_VERSION", 10), self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(path)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)

    def test_weekly_night_carry_can_be_zeroed_without_inventing_work_or_codes(self):
        rules = {**self.rules, "daily_limit_hours": 0, "weekly_limit_hours": 5}
        self.store.save_overtime_settings(rules)
        month = "2026-11"
        entries = [self.entry({"2026-11-20": {"kind": "work", "start": "22:00", "end": "08:00"}})]
        self.store.save_schedule_month(month, entries, "")
        automatic = attendance_snapshot.calculate(self.store, month)[0]["rows"][0]
        self.assertEqual(automatic["overtime_hours"], 5)
        current = self.store.schedule_month(month)
        current["entries"][0]["days"]["2026-11-21"] = {"kind": "", "overtime_hours": 0, "overtime_confirmed": True}
        normalized = scheduling.normalize_schedule_entries(month, current["entries"], [self.person])
        self.store.save_schedule_month(month, normalized, current["revision"])
        result = attendance_snapshot.calculate(self.store, month)[0]["rows"][0]
        self.assertEqual(result["worked_hours"], 10)
        self.assertEqual(result["overtime_hours"], 0)
        self.assertEqual(result["codes"], {"2026-11-20": "X"})
        self.assertEqual(result["overtime_review_days"], [])
        current = self.store.schedule_month(month)
        current["entries"][0]["days"]["2026-11-20"]["start"] = "21:00"
        self.store.save_schedule_month(month, current["entries"], current["revision"])
        result = attendance_snapshot.calculate(self.store, month)[0]["rows"][0]
        self.assertEqual(result["overtime_hours"], 0)
        self.assertEqual(result["overtime_review_days"], ["2026-11-21"])

    def test_same_value_confirmation_has_last_word_and_rule_changes_are_visible(self):
        month, day, key = "2026-11", "2026-11-16", str(self.person_id)
        self.store.save_schedule_month(month, [self.entry({
            day: {"kind": "work", "start": "08:00", "end": "18:00", "overtime_hours": 0},
        })], "")
        self.store.save_attendance_month(month, {}, {}, "", overtime={key: 8})
        current = self.store.schedule_month(month)
        current["entries"][0]["days"][day]["overtime_confirmed"] = True
        self.store.save_schedule_months({month: current})
        self.assertEqual(self.store.attendance_month(month)["overtime"], {})
        self.assertNotIn("overtime_confirmed", self.store.schedule_month(month)["entries"][0]["days"][day])
        self.store.save_overtime_settings({**self.rules, "daily_limit_hours": 8})
        result = attendance_snapshot.calculate(self.store, month)[0]["rows"][0]
        self.assertEqual(result["overtime_review_days"], [day])
        self.assertEqual(result["overtime_hours"], 0)
        current = self.store.attendance_month(month)
        self.store.save_attendance_month(month, {}, {}, current["revision"], overtime={key: 0})
        self.store.save_overtime_settings({**self.rules, "daily_limit_hours": 9})
        self.assertTrue(attendance_snapshot.calculate(self.store, month)[0]["rows"][0]["overtime_monthly_review"])
        current = self.store.attendance_month(month)
        self.store.save_attendance_month(month, {}, {}, current["revision"], overtime={key: 0})
        self.assertTrue(attendance_snapshot.calculate(self.store, month)[0]["rows"][0]["overtime_monthly_review"])
        current = self.store.attendance_month(month)
        self.store.save_attendance_month(month, {}, {}, current["revision"], overtime={key: 0}, overtime_confirmed=[key])
        self.assertFalse(attendance_snapshot.calculate(self.store, month)[0]["rows"][0]["overtime_monthly_review"])
        self.assertEqual(self.store.change_history(action="attendance.overtime")[0]["details"]["changes"][0]["after"], 0)

    def test_daily_manual_analytics_uses_dates_and_linked_leave_uses_selected_week(self):
        month, day = "2026-11", "2026-11-16"
        self.store.save_schedule_month(month, [self.entry({
            day: {"kind": "work", "start": "08:00", "end": "18:00", "overtime_hours": 1.25},
        }, weeks=["2026-11-16"])], "")
        attendance = attendance_snapshot.calculate(self.store, month)[0]
        details = analytics.metric_details(attendance, "overtime_hours")
        self.assertEqual([(item["date"], item["value"], item["source"]) for item in details],
                         [(day, 1.25, "manual-day")])
        entries = self.store.schedule_month(month)["entries"]
        row, created = linked_leave._slot_and_section(self.store, entries, self.person_id, "2026-11-23")
        self.assertTrue(created)
        self.assertEqual(row["weeks"], ["2026-11-23"])
        materialized = linked_leave._materialize_plan(entries, {"placements": [{
            "request_id": "synthetic-leave", "employee_id": self.person_id, "date": "2026-11-23",
            "kind": "annual_leave", "row_id": row["row_id"], "section": row["section"],
            "slot": row["slot"], "create_row": True, "weeks": row["weeks"],
        }], "conflicts": []})
        normalized = scheduling.normalize_schedule_entries(month, materialized["entries"], [self.person])
        self.assertEqual(normalized[0]["weeks"], ["2026-11-16"])
        self.assertEqual(normalized[1]["weeks"], ["2026-11-23"])
