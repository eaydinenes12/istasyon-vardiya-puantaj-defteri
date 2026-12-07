import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest import mock

import data_continuity
import operations
import scheduling
import task_points
from storage import SCHEMA_VERSION, Store


class TaskPointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "data.sqlite3")
        self.person = self.store.add_person("Ada Görev")["id"]
        self.day = "2026-10-01"
        self.month = "2026-10"
        previous = [{
            "row_id": "ada", "employee_id": self.person, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        previous = scheduling.normalize_schedule_entries("2026-09", previous, self.store.people())
        self.store.save_schedule_month("2026-09", previous, "")
        self.point = task_points.create_point(self.store, "Kasa", "MARKET")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def payload(self, **changes):
        result = {
            "point_id": self.point["id"], "employee_id": self.person, "date": self.day,
            "start": "00:30", "end": "02:00",
            "revisions": task_points.list_day(self.store, self.day)["revisions"],
        }
        return {**result, **changes}

    def rotation_payload(self, second_point):
        return {
            "date": self.day, "first_id": self.point["id"], "second_id": second_point,
            "employee_id": self.person, "start": "00:30", "switch": "01:00", "end": "02:00",
            "first_skill": "", "second_skill": "",
            "revisions": task_points.list_day(self.store, self.day)["revisions"],
        }

    def test_task_point_mutations_stop_when_daily_backup_fails(self):
        spare = task_points.create_point(self.store, "Pompa", "MARKET")
        assignment = task_points.assign(self.store, self.payload())
        outage = task_points.create_equipment_outage(self.store, {
            "date": self.day, "point_id": self.point["id"], "start": "03:00", "end": "04:00",
            "reason": "Bakım",
        })["item"]
        before = self.store._setting(task_points.KEY, {})
        before_outages = self.store._setting(task_points.OUTAGES_KEY, [])
        attempts = [
            lambda: task_points.create_point(self.store, "Yeni", "MARKET"),
            lambda: task_points.remove_unused_point(self.store, spare["id"]),
            lambda: task_points.assign(self.store, self.payload()),
            lambda: task_points.assign_rotation(self.store, self.rotation_payload(spare["id"])),
            lambda: task_points.cancel(self.store, assignment["id"], self.day),
            lambda: task_points.create_equipment_outage(self.store, {
                "date": self.day, "point_id": spare["id"], "start": "03:00", "end": "04:00", "reason": "Bakım",
            }),
            lambda: task_points.cancel_equipment_outage(self.store, outage["id"], self.day),
        ]
        for attempt in attempts:
            with self.subTest(operation=attempt):
                with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    with self.assertRaisesRegex(OSError, "yedek hatası"):
                        attempt()
                self.assertEqual(self.store._setting(task_points.KEY, {}), before)
                self.assertEqual(self.store._setting(task_points.OUTAGES_KEY, []), before_outages)

    def test_task_point_backup_precedes_first_write_and_authorization_is_rechecked(self):
        backup = self.store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
        with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
            self.assertEqual(saved.execute("PRAGMA quick_check").fetchone()[0], "ok")
            value = json.loads(saved.execute(
                "SELECT payload FROM app_settings WHERE name=?", (task_points.KEY,)).fetchone()[0])
            self.assertEqual(value["points"], [])
        with mock.patch.object(self.store, "_backup_before_change") as backup_call:
            with self.assertRaisesRegex(ValueError, "yetki"):
                task_points.create_point(self.store, "Yetkisiz", "MARKET",
                                         authorize=mock.Mock(side_effect=ValueError("yetki")))
            backup_call.assert_not_called()
        authorization = mock.Mock(side_effect=[None, ValueError("yetki değişti")])
        with mock.patch.object(self.store, "_backup_before_change") as backup_call:
            with self.assertRaisesRegex(ValueError, "yetki değişti"):
                task_points.create_point(self.store, "Yetkisiz", "MARKET", authorize=authorization)
            backup_call.assert_called_once()
        self.assertEqual(authorization.call_count, 2)
        self.assertNotIn("Yetkisiz", [point["name"] for point in self.store._setting(task_points.KEY, {})["points"]])

    def test_assignment_and_rotation_reject_unsafe_numeric_person_ids(self):
        second = task_points.create_point(self.store, "Pompa", "MARKET")
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(employee_id=unsafe):
                with self.assertRaises(ValueError):
                    task_points.assign(self.store, self.payload(employee_id=unsafe))
                with self.assertRaises(ValueError):
                    task_points.assign_rotation(self.store, {
                        **self.rotation_payload(second["id"]), "employee_id": unsafe})
        self.assertEqual(task_points.list_day(self.store, self.day)["items"], [])

    def test_assignment_checks_previous_month_and_warns_when_schedule_changes(self):
        item = task_points.assign(self.store, self.payload())
        report = task_points.list_day(self.store, self.day)
        self.assertEqual(report["items"][0]["id"], item["id"])
        self.assertEqual(report["items"][0]["reasons"], [])
        before = self.store.schedule_month("2026-09")
        self.store.save_schedule_month("2026-09", [], before["revision"])
        self.assertIn("vardiya değişti", task_points.list_day(self.store, self.day)["items"][0]["reasons"][0])

    def test_break_distribution_avoids_new_task_point_gap(self):
        other = self.store.add_person("Bora Görev")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {
            "row_id": "bora", "employee_id": other, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        self.store.save_schedule_month("2026-09", scheduling.normalize_schedule_entries(
            "2026-09", entries, self.store.people()), previous["revision"])
        task_points.assign(self.store, self.payload())
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "00:30", "end": "02:30", "minimum": 1},
        ]})
        payload = {"action": "break-distribution-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_ids": [self.person],
                   "start": "00:30", "end": "02:30", "duration": 30}
        before = self.store.connection.total_changes
        result = operations.preview_break_distribution(self.store, payload)
        self.assertEqual([(item["start"], item["end"]) for item in result["proposals"]], [("02:00", "02:30")])
        self.assertEqual(self.store.connection.total_changes, before)

    def test_break_distribution_prefers_larger_staffing_reserve(self):
        second = self.store.add_person("Bora Görev")["id"]
        third = self.store.add_person("Cem Görev")["id"]
        previous = self.store.schedule_month("2026-09")
        previous_entries = [*previous["entries"], {
            "row_id": "bora", "employee_id": second, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        previous_entries = scheduling.normalize_schedule_entries("2026-09", previous_entries, self.store.people())
        self.store.save_schedule_month("2026-09", previous_entries, previous["revision"])
        current = self.store.schedule_month(self.month)
        current_entries = [{
            "row_id": "cem", "employee_id": third, "section": "MARKET",
            "days": {self.day: {"kind": "work", "start": "01:00", "end": "06:00"}},
        }]
        current_entries = scheduling.normalize_schedule_entries(self.month, current_entries, self.store.people())
        self.store.save_schedule_month(self.month, current_entries, current["revision"])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "00:30", "end": "01:30", "minimum": 1},
        ]})
        payload = {"action": "break-distribution-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_ids": [self.person],
                   "start": "00:30", "end": "01:30", "duration": 30}
        before = self.store.connection.total_changes
        result = operations.preview_break_distribution(self.store, payload)
        self.assertEqual([(item["start"], item["end"]) for item in result["proposals"]], [("01:00", "01:30")])
        self.assertEqual(self.store.connection.total_changes, before)

    def test_training_preview_compares_night_shift_breaks_tasks_and_staffing_without_writes(self):
        task_points.assign(self.store, self.payload())
        operations.save_shift_activity(self.store, {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "01:00", "end": "01:15", "employee_id": self.person, "recipient_id": None,
        })
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "00:00", "end": "03:00", "minimum": 1},
        ]})
        before = self.store._setting("shift_activities", {})
        history = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "00:45", "end": "01:30"}
        result = operations.preview_training(self.store, payload)
        self.assertIn("mola veya devriyle çakışıyor", " ".join(result["findings"]))
        self.assertEqual(result["task_conflicts"][0]["point"], "Kasa")
        self.assertTrue(any(row["status"] == "break_gap" for row in result["coverage"]))
        self.assertIn("eğitim veya mola kaydedilmez", result["notice"])
        self.assertEqual(self.store._setting("shift_activities", {}), before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
        self.assertEqual((result["coverage"][0]["start"], result["coverage"][-1]["end"]), ("00:45", "01:30"))
        outside = operations.preview_training(self.store, {**payload, "start": "05:45", "end": "06:15"})
        self.assertIn("vardiyasının dışında", " ".join(outside["findings"]))
        self.assertEqual(outside["task_conflicts"], [])
        self.assertFalse(self.store.connection.in_transaction)

    def test_training_plan_requires_current_preview_and_cancellation_preserves_history(self):
        preview_payload = {
            "action": "training-preview", "month": self.month, "date": self.day,
            "section": "MARKET", "employee_id": self.person, "start": "00:30", "end": "00:45",
        }
        stale = operations.preview_training(self.store, preview_payload)
        month_data = self.store.schedule_month(self.month)
        self.store.save_schedule_month(self.month, month_data["entries"], month_data["revision"])
        stale_payload = {
            **preview_payload, "action": "training-plan-save", "title": "Kasa eğitimi",
            "preview_fingerprint": stale["preview_fingerprint"],
        }
        with self.assertRaisesRegex(ValueError, "yeniden önizleyin"):
            operations.save_training_plan(self.store, stale_payload)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans"
        ).fetchone()[0], 0)

        fresh = operations.preview_training(self.store, preview_payload)
        payload = {**stale_payload, "preview_fingerprint": fresh["preview_fingerprint"]}
        approved = []
        before_activities = self.store._setting("shift_activities", {})
        before_attendance = self.store.attendance_month(self.month)
        saved = operations.save_training_plan(self.store, payload, authorize=lambda: approved.append(True))
        self.assertEqual(approved, [True])
        self.assertEqual(saved["plan"]["status"], "planned")
        self.assertEqual(saved["plan"]["title"], "Kasa eğitimi")
        self.assertEqual(self.store._setting("shift_activities", {}), before_activities)
        self.assertEqual(self.store.attendance_month(self.month), before_attendance)
        with self.assertRaisesRegex(ValueError, "eğitim planı geçmişi"):
            self.store.delete_person(self.person, force=True)

        cancelled = operations.cancel_training_plan(
            self.store, {"action": "training-plan-cancel", "id": saved["plan"]["id"]},
        )
        self.assertEqual(cancelled["training_plans"][0]["status"], "cancelled")
        self.assertTrue(cancelled["training_plans"][0]["cancelled_at"])
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans"
        ).fetchone()[0], 1)
        with self.assertRaisesRegex(ValueError, "eğitim planı geçmişi"):
            self.store.delete_person(self.person, force=True)
        with self.assertRaisesRegex(ValueError, "daha önce iptal edilmiş"):
            operations.cancel_training_plan(
                self.store, {"action": "training-plan-cancel", "id": saved["plan"]["id"]},
            )

    def test_training_plan_save_and_cancel_obey_period_lock_and_live_authorization(self):
        preview_payload = {
            "action": "training-preview", "month": self.month, "date": self.day,
            "section": "MARKET", "employee_id": self.person, "start": "00:30", "end": "00:45",
        }
        preview = operations.preview_training(self.store, preview_payload)
        payload = {**preview_payload, "action": "training-plan-save", "title": "Eğitim",
                   "preview_fingerprint": preview["preview_fingerprint"]}
        self.store.set_period_locked(self.month, True)
        with self.assertRaisesRegex(ValueError, "Dönem kilitli"):
            operations.save_training_plan(self.store, payload)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans").fetchone()[0], 0)
        self.store.set_period_locked(self.month, False)

        def verify_authorization():
            self.assertTrue(self.store.connection.in_transaction)

        fresh = operations.preview_training(self.store, preview_payload)
        payload["preview_fingerprint"] = fresh["preview_fingerprint"]
        saved = operations.save_training_plan(self.store, payload, authorize=verify_authorization)
        cancel = {"action": "training-plan-cancel", "id": saved["plan"]["id"]}
        self.store.set_period_locked(self.month, True)
        with self.assertRaisesRegex(ValueError, "Dönem kilitli"):
            operations.cancel_training_plan(self.store, cancel, authorize=verify_authorization)
        self.assertEqual(self.store.connection.execute(
            "SELECT status FROM operations_training_plans").fetchone()[0], "planned")
        self.store.set_period_locked(self.month, False)
        with self.assertRaisesRegex(ValueError, "Yetki değişti"):
            operations.cancel_training_plan(
                self.store, cancel, authorize=lambda: (_ for _ in ()).throw(ValueError("Yetki değişti")))
        self.assertEqual(self.store.connection.execute(
            "SELECT status FROM operations_training_plans").fetchone()[0], "planned")
        operations.cancel_training_plan(self.store, cancel, authorize=verify_authorization)
        self.assertEqual(self.store.connection.execute(
            "SELECT status FROM operations_training_plans").fetchone()[0], "cancelled")

    def test_training_plan_save_and_cancel_back_up_before_mutation(self):
        preview_payload = {
            "action": "training-preview", "month": self.month, "date": self.day,
            "section": "MARKET", "employee_id": self.person, "start": "00:30", "end": "00:45",
        }
        preview = operations.preview_training(self.store, preview_payload)
        payload = {**preview_payload, "action": "training-plan-save", "title": "Eğitim",
                   "preview_fingerprint": preview["preview_fingerprint"]}

        class SaveDate(date):
            @classmethod
            def today(cls):
                return cls(2031, 1, 1)

        class CancelDate(date):
            @classmethod
            def today(cls):
                return cls(2031, 1, 2)

        with mock.patch("storage.date", SaveDate):
            saved = operations.save_training_plan(self.store, payload)
        save_backup = self.store.backup_directory / "automatic-2031-01-01.sqlite3"
        with closing(sqlite3.connect(save_backup.as_uri() + "?mode=ro", uri=True)) as backup:
            self.assertEqual(backup.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(backup.execute("SELECT COUNT(*) FROM operations_training_plans").fetchone()[0], 0)

        cancel = {"action": "training-plan-cancel", "id": saved["plan"]["id"]}
        with mock.patch("storage.date", CancelDate):
            operations.cancel_training_plan(self.store, cancel)
        cancel_backup = self.store.backup_directory / "automatic-2031-01-02.sqlite3"
        with closing(sqlite3.connect(cancel_backup.as_uri() + "?mode=ro", uri=True)) as backup:
            self.assertEqual(backup.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(backup.execute("SELECT status FROM operations_training_plans").fetchone()[0], "planned")

    def test_training_plan_backup_failure_stops_save_and_cancel(self):
        preview_payload = {
            "action": "training-preview", "month": self.month, "date": self.day,
            "section": "MARKET", "employee_id": self.person, "start": "00:30", "end": "00:45",
        }
        preview = operations.preview_training(self.store, preview_payload)
        payload = {**preview_payload, "action": "training-plan-save", "title": "Eğitim",
                   "preview_fingerprint": preview["preview_fingerprint"]}
        with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            with self.assertRaisesRegex(OSError, "yedek hatası"):
                operations.save_training_plan(self.store, payload)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans").fetchone()[0], 0)
        saved = operations.save_training_plan(self.store, payload)
        cancel = {"action": "training-plan-cancel", "id": saved["plan"]["id"]}
        with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            with self.assertRaisesRegex(OSError, "yedek hatası"):
                operations.cancel_training_plan(self.store, cancel)
        self.assertEqual(self.store.connection.execute(
            "SELECT status FROM operations_training_plans").fetchone()[0], "planned")

    def test_training_preview_separates_parallel_break_and_day_end(self):
        other = self.store.add_person("Bora Eğitim")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {"row_id": "bora", "employee_id": other, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}}}]
        self.store.save_schedule_month("2026-09", scheduling.normalize_schedule_entries(
            "2026-09", entries, self.store.people()), previous["revision"])
        operations.save_shift_activity(self.store, {"month": self.month, "date": self.day,
            "section": "MARKET", "kind": "break", "start": "01:00", "end": "01:30",
            "employee_id": other, "recipient_id": None})
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "01:00", "end": "01:15"}
        self.assertIn("eğitim", " ".join(operations.preview_training(self.store, payload)["findings"]).lower())
        self.assertIn("başka bir molayla", " ".join(operations.preview_training(self.store, payload)["findings"]))
        late = operations.preview_training(self.store, {**payload, "start": "23:00", "end": "24:00"})
        self.assertIn("vardiyasının dışında", " ".join(late["findings"]))

    def test_training_preview_compares_point_coverage_with_existing_break_and_replacement(self):
        other = self.store.add_person("Bora Eğitim")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {"row_id": "bora", "employee_id": other, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}}}]
        self.store.save_schedule_month("2026-09", scheduling.normalize_schedule_entries(
            "2026-09", entries, self.store.people()), previous["revision"])
        task_points.assign(self.store, self.payload())
        task_points.assign(self.store, self.payload(employee_id=other, start="00:45", end="01:00"))
        operations.save_shift_activity(self.store, {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "01:00", "end": "01:15", "employee_id": self.person, "recipient_id": None,
        })
        changes = self.store.connection.total_changes
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "00:30", "end": "01:30"}
        result = operations.preview_training(self.store, payload)
        self.assertEqual([(item["start"], item["end"], item["before"], item["during"])
                          for item in result["point_coverage"]], [
            ("00:30", "00:45", "covered", "break_gap"),
            ("00:45", "01:00", "covered", "covered"),
            ("01:00", "01:15", "break_gap", "break_gap"),
            ("01:15", "01:30", "covered", "break_gap"),
        ])
        self.assertTrue(all(item["point"] == "Kasa" and item["section"] == "MARKET"
                            for item in result["point_coverage"]))
        self.assertEqual(self.store.connection.total_changes, changes)
        self.assertEqual(operations.preview_training(
            self.store, {**payload, "start": "02:00", "end": "02:30"})["point_coverage"], [])

    def test_training_preview_warns_about_recorded_leave_without_writes(self):
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "00:00", "end": "01:00"}
        other = self.store.add_person("Başka personel")["id"]
        with self.store.connection:
            self.store._write_setting("leave_requests", [
                {"employee_id": self.person, "start": self.day, "end": self.day, "code": "S", "status": "approved"},
                {"employee_id": other, "start": self.day, "end": self.day, "code": "S", "status": "pending"},
                {"employee_id": self.person, "start": self.day, "end": self.day, "code": "S", "status": "rejected"},
            ])
            self.store.connection.execute(
                "INSERT INTO linked_leave_requests(id,employee_id,pattern,start_date,end_date,weekdays,kind,status,note,revision,created_at,updated_at) "
                "VALUES(?,?,'continuous',?,?,'[]','annual_leave','pending','',1,'2026-01-01','2026-01-01')",
                ("request-test", self.person, "2026-09-30", "2026-10-02"))
            self.store.connection.execute(
                "INSERT INTO attendance_events(id,employee_id,kind,start_date,end_date,document,notes,created_at) "
                "VALUES(?,?,'sick_leave',?,?,'','','2026-01-01')",
                ("event-test", self.person, self.day, self.day))
            self.store.connection.executemany(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) VALUES(?,'leave',?,?,'',?,1)",
                [(self.person, self.day, self.day, "accepted"), (self.person, self.day, self.day, "rejected")])
        before = self.store.connection.total_changes
        result = operations.preview_training(self.store, payload)
        text = " ".join(result["findings"])
        self.assertIn("Onaylı izin talebi", text)
        self.assertIn("Bekleyen bağlı izin", text)
        self.assertIn("Kayıtlı puantaj olay kaydı", text)
        self.assertIn("İncelenip kabul edilen personel izin talebi", text)
        self.assertNotIn("Bekleyen izin talebi", text)
        self.assertNotIn("Bekleyen personel izin talebi", text)
        self.assertIn("puantaja uygulanmış olduğu varsayılmaz", text)
        self.assertEqual(self.store.connection.total_changes, before)
        with self.store.connection:
            self.store._write_setting("leave_requests", "bozuk")
        with self.assertRaisesRegex(ValueError, "İzin talepleri okunamıyor"):
            operations.preview_training(self.store, payload)
        with self.store.connection:
            self.store._write_setting("leave_requests", [{"employee_id": str(self.person)}])
        with self.assertRaisesRegex(ValueError, "İzin talepleri okunamıyor"):
            operations.preview_training(self.store, payload)

    def test_training_preview_rejects_bad_data_and_never_treats_missing_rules_as_coverage(self):
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "00:00", "end": "01:00"}
        result = operations.preview_training(self.store, payload)
        self.assertEqual(result["coverage"], [])
        self.assertIn("diğer saatler doğrulanmaz", result["notice"])
        for changes in ({"employee_id": 999999}, {"end": "00:00"}, {"start": "24:00"},
                        {"date": "2026-09-30"}, {"section": "Geçersiz"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                operations.preview_training(self.store, {**payload, **changes})
        self.store.set_person_active(self.person, False)
        with self.assertRaisesRegex(ValueError, "etkin değil"):
            operations.preview_training(self.store, payload)
        self.store.set_person_active(self.person, True)
        with self.store.connection:
            self.store._write_setting("employee_profiles", {str(self.person): "bozuk"})
        with self.assertRaisesRegex(ValueError, "profili okunamıyor"):
            operations.preview_training(self.store, payload)
        with self.store.connection:
            self.store._write_setting("employee_profiles", {})
            self.store._write_setting("shift_activities", {self.day: [{
                "kind": "break", "start": "00:00", "end": "00:15", "employee_id": self.person,
            }]})
        with self.assertRaisesRegex(ValueError, "kayıtları okunamıyor"):
            operations.preview_training(self.store, payload)
        self.assertFalse(self.store.connection.in_transaction)

    def test_training_preview_distinguishes_availability_preference_and_constraint(self):
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "00:00", "end": "01:00"}
        availability = {"employee_id": self.person, "start_date": "2026-09-01", "end_date": "2026-10-31",
                        "unavailable_weekdays": [3], "preference": True}
        with self.store.connection:
            operations.save_availability(self.store.connection, availability, self.store.people())
        self.assertIn("uygunluk tercihi", " ".join(operations.preview_training(self.store, payload)["findings"]))
        with self.store.connection:
            operations.save_availability(self.store.connection, {**availability, "preference": False}, self.store.people())
        self.assertIn("uygunluk kesin kısıtı", " ".join(operations.preview_training(self.store, payload)["findings"]))
        with self.store.connection:
            operations.save_availability(self.store.connection, {**availability, "start_date": "2026-10-02"}, self.store.people())
        self.assertNotIn("uygunluk tercihi", " ".join(operations.preview_training(self.store, payload)["findings"]))
        with self.store.connection:
            self.store.connection.execute("UPDATE operations_availability SET payload='{' WHERE employee_id=?", (self.person,))
        with self.assertRaisesRegex(ValueError, "uygunluk kaydı okunamıyor"):
            operations.preview_training(self.store, payload)

    def test_training_preview_checks_profile_and_night_boundaries(self):
        payload = {"action": "training-preview", "month": self.month, "date": self.day,
                   "section": "MARKET", "employee_id": self.person, "start": "05:30", "end": "06:00"}
        with self.store.connection:
            self.store._write_setting("employee_profiles", {str(self.person): {"preferences": {"no_night": True}}})
            operations.save_availability(self.store.connection, {
                "employee_id": self.person, "start_date": "2026-10-01", "end_date": "2026-10-31",
                "no_night": True, "preference": False,
            }, self.store.people())
        text = " ".join(operations.preview_training(self.store, payload)["findings"])
        self.assertIn("Personel kartındaki uygunluk tercihi", text)
        self.assertIn("uygunluk kesin kısıtı", text)
        daytime = operations.preview_training(self.store, {**payload, "start": "06:00", "end": "20:00"})
        self.assertNotIn("uygunluk", " ".join(daytime["findings"]).lower())
        evening = operations.preview_training(self.store, {**payload, "start": "20:00", "end": "24:00"})
        self.assertIn("Personel kartındaki uygunluk tercihi", " ".join(evening["findings"]))
        with self.store.connection:
            self.store._write_setting("employee_profiles", {str(self.person): {"preferences": {"unavailable_weekdays": [8]}}})
        with self.assertRaisesRegex(ValueError, "Personel tercihleri okunamıyor"):
            operations.preview_training(self.store, payload)
        with self.store.connection:
            self.store._write_setting("employee_profiles", {str(self.person): {"preferences": {"no_night": "false"}}})
        with self.assertRaisesRegex(ValueError, "Personel tercihleri okunamıyor"):
            operations.preview_training(self.store, payload)

    def test_stale_previous_month_overlap_and_break_rejected(self):
        old = self.payload()
        current = self.store.schedule_month("2026-09")
        self.store.save_schedule_month("2026-09", current["entries"], current["revision"])
        with self.assertRaisesRegex(ValueError, "çizelgesi değişti"):
            task_points.assign(self.store, old)
        task_points.assign(self.store, self.payload())
        with self.assertRaisesRegex(ValueError, "başka bir görev noktası"):
            task_points.assign(self.store, self.payload(start="01:00", end="03:00"))
        operations.save_shift_activity(self.store, {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "03:00", "end": "03:30", "employee_id": self.person, "recipient_id": None,
        })
        with self.assertRaisesRegex(ValueError, "molasıyla çakışıyor"):
            task_points.assign(self.store, self.payload(start="03:00", end="04:00"))
        self.assertEqual(len(task_points.list_day(self.store, self.day)["items"]), 1)

    def test_cancel_history_locked_period_and_person_deletion(self):
        item = task_points.assign(self.store, self.payload())
        with self.assertRaisesRegex(ValueError, "görev noktası"):
            self.store.delete_person(self.person, True)
        with self.assertRaisesRegex(ValueError, "Atama geçmişi"):
            task_points.remove_unused_point(self.store, self.point["id"])
        self.store.set_period_locked(self.month, True)
        with self.assertRaises(ValueError):
            task_points.cancel(self.store, item["id"], self.day)
        self.store.set_period_locked(self.month, False)
        task_points.cancel(self.store, item["id"], self.day)
        self.assertEqual(task_points.list_day(self.store, self.day)["items"][0]["status"], "cancelled")
        history = self.store.change_history(action="schedule.task_point.")
        created = next(record["details"] for record in history if record["action"] == "schedule.task_point.assign")
        cancelled = next(record["details"] for record in history if record["action"] == "schedule.task_point.cancel")
        for details in (created, cancelled):
            self.assertEqual((details["assignment_id"], details["point_id"], details["employee_id"],
                              details["date"], details["start"], details["end"]),
                             (item["id"], self.point["id"], self.person, self.day, "00:30", "02:00"))
        self.assertEqual((created["previous_status"], created["status"]), (None, "assigned"))
        self.assertEqual((cancelled["previous_status"], cancelled["status"]), ("assigned", "cancelled"))
        with self.assertRaisesRegex(ValueError, "görev noktası"):
            self.store.delete_person(self.person, True)

    def test_manager_revalidation_and_history_failure_roll_back(self):
        def reject():
            raise ValueError("Oturum değişti")
        with self.assertRaisesRegex(ValueError, "Oturum değişti"):
            task_points.create_point(self.store, "Pompa", "MARKET", authorize=reject)
        with self.assertRaisesRegex(ValueError, "Oturum değişti"):
            task_points.assign(self.store, self.payload(), authorize=reject)
        with mock.patch.object(self.store, "record_change", side_effect=ValueError("geçmiş hatası")):
            with self.assertRaisesRegex(ValueError, "geçmiş hatası"):
                task_points.assign(self.store, self.payload())
        self.assertEqual(task_points.list_day(self.store, self.day)["items"], [])

    def test_concurrent_assignments_do_not_overlap(self):
        payload = self.payload()
        barrier = threading.Barrier(2)
        outcomes = []
        def assign():
            try:
                with Store(self.store.path) as store:
                    barrier.wait(timeout=10)
                    task_points.assign(store, payload)
                outcomes.append("ok")
            except ValueError:
                outcomes.append("rejected")
        threads = [threading.Thread(target=assign) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(outcomes), ["ok", "rejected"])
        self.assertEqual(len(task_points.list_day(self.store, self.day)["items"]), 1)

    def test_coverage_preview_distinguishes_existing_and_break_gaps_without_writes(self):
        second = self.store.add_person("Bora Görev")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {
            "row_id": "bora", "employee_id": second, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        entries = scheduling.normalize_schedule_entries("2026-09", entries, self.store.people())
        self.store.save_schedule_month("2026-09", entries, previous["revision"])
        task_points.assign(self.store, self.payload(start="00:30", end="02:00"))
        task_points.assign(self.store, self.payload(employee_id=second, start="01:00", end="02:00"))
        operations.save_shift_activity(self.store, {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "00:45", "end": "01:15", "employee_id": self.person, "recipient_id": None,
        })
        before = self.store._setting(task_points.KEY, None)
        report = task_points.preview_coverage(self.store, self.day, self.point["id"], "00:00", "02:30")
        self.assertEqual([(row["start"], row["end"], row["status"]) for row in report["rows"]], [
            ("00:00", "00:30", "existing_gap"), ("00:30", "00:45", "covered"),
            ("00:45", "01:00", "break_gap"), ("01:00", "01:15", "covered"),
            ("01:15", "02:00", "covered"), ("02:00", "02:30", "existing_gap"),
        ])
        self.assertEqual(report["rows"][3]["available"], 1)
        self.assertEqual(self.store._setting(task_points.KEY, None), before)
        self.store.set_person_active(second, False)
        report = task_points.preview_coverage(self.store, self.day, self.point["id"], "01:00", "01:15")
        self.assertEqual(report["rows"][0]["status"], "break_gap")

    def test_rotation_preview_checks_skills_shifts_breaks_and_existing_tasks_without_writes(self):
        second_point = task_points.create_point(self.store, "Reyon", "MARKET")
        self.store.save_employee_profile(self.person, {"skills": ["Kasa", "Reyon"]})
        args = (self.day, self.point["id"], second_point["id"], "00:30", "01:00", "02:00", "kasa", "Reyon")
        before = self.store._setting(task_points.KEY, None)
        history = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        result = task_points.preview_rotation(self.store, *args)
        self.assertTrue(result["candidates"][0]["eligible"])
        self.assertEqual(self.store._setting(task_points.KEY, None), before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
        result = task_points.preview_rotation(self.store, *args[:-1], "Eksik")
        self.assertIn("yetkinliği kayıtlı değil", result["candidates"][0]["reasons"][0])
        task_points.assign(self.store, self.payload(start="01:30", end="02:00"))
        result = task_points.preview_rotation(self.store, *args)
        self.assertIn("kayıtlı görev var", result["candidates"][0]["reasons"][0])
        operations.save_shift_activity(self.store, {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "00:30", "end": "00:45", "employee_id": self.person, "recipient_id": None,
        })
        result = task_points.preview_rotation(self.store, *args)
        self.assertTrue(any("molayla çakışıyor" in reason for reason in result["candidates"][0]["reasons"]))
        current = self.store.schedule_month("2026-09")
        self.store.save_schedule_month("2026-09", [], current["revision"])
        result = task_points.preview_rotation(self.store, *args)
        self.assertTrue(any("vardiya yok" in reason for reason in result["candidates"][0]["reasons"]))
        with self.assertRaises(ValueError):
            task_points.preview_rotation(self.store, self.day, self.point["id"], self.point["id"],
                                         "00:30", "01:00", "02:00", "", "")
        with self.assertRaises(ValueError):
            task_points.preview_rotation(self.store, self.day, self.point["id"], second_point["id"],
                                         "00:30", "00:30", "02:00", "", "")
        with mock.patch.object(scheduling, "section_names", return_value=()):
            with self.assertRaisesRegex(ValueError, "bölümü artık tanımlı değil"):
                task_points.preview_rotation(self.store, *args)
        with self.store.connection:
            self.store._write_setting("employee_profiles", {str(self.person): {"skills": "Kasa"}})
        with self.assertRaisesRegex(ValueError, "yetkinlikleri okunamıyor"):
            task_points.preview_rotation(self.store, *args)
        with self.store.connection:
            self.store._write_setting("employee_profiles", [])
        with self.assertRaisesRegex(ValueError, "kartları okunamıyor"):
            task_points.preview_rotation(self.store, *args)

    def test_rotation_preview_proposes_sequence_only_when_person_is_available_for_both_segments(self):
        second = self.store.add_person("Bora Görev")["id"]
        second_point = task_points.create_point(self.store, "Reyon", "MARKET")
        for employee_id in (self.person, second):
            self.store.save_employee_profile(employee_id, {"skills": ["Kasa", "Reyon"]})
        current = self.store.schedule_month(self.month)
        entries = scheduling.normalize_schedule_entries(self.month, [
            {"row_id": "ada-part", "employee_id": self.person, "section": "MARKET",
             "days": {self.day: {"kind": "work", "start": "08:00", "end": "10:00"}}},
            {"row_id": "bora-full", "employee_id": second, "section": "MARKET",
             "days": {self.day: {"kind": "work", "start": "08:00", "end": "12:00"}}},
        ], self.store.people())
        self.store.save_schedule_month(self.month, entries, current["revision"])
        before = self.store._setting(task_points.KEY, None)
        changes = self.store.connection.total_changes

        result = task_points.preview_rotation(
            self.store, self.day, self.point["id"], second_point["id"],
            "08:00", "10:00", "12:00", "Kasa", "Reyon",
        )

        ada = next(item for item in result["candidates"] if item["employee_id"] == self.person)
        bora = next(item for item in result["candidates"] if item["employee_id"] == second)
        self.assertFalse(ada["eligible"])
        self.assertEqual([segment["eligible"] for segment in ada["segments"]], [True, False])
        self.assertIsNone(ada["rotation"])
        self.assertTrue(bora["eligible"])
        self.assertEqual(bora["rotation"], [
            {"point_id": self.point["id"], "point_name": "Kasa", "start": "08:00", "end": "10:00"},
            {"point_id": second_point["id"], "point_name": "Reyon", "start": "10:00", "end": "12:00"},
        ])
        self.assertEqual(self.store._setting(task_points.KEY, None), before)
        self.assertEqual(self.store.connection.total_changes, changes)

    def test_rotation_assignment_saves_both_segments_as_one_approved_change(self):
        second_point = task_points.create_point(self.store, "Reyon", "MARKET")
        payload = self.rotation_payload(second_point["id"])
        before_history = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]

        items = task_points.assign_rotation(self.store, payload)

        self.assertEqual([(item["point_id"], item["start"], item["end"]) for item in items], [
            (self.point["id"], "00:30", "01:00"),
            (second_point["id"], "01:00", "02:00"),
        ])
        self.assertEqual([item["employee_id"] for item in items], [self.person, self.person])
        self.assertEqual(len(task_points.list_day(self.store, self.day)["items"]), 2)
        history = self.store.connection.execute(
            "SELECT action, details FROM change_history ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(history["action"], "schedule.task_point.rotation_assign")
        details = json.loads(history["details"])
        self.assertEqual(details["assignment_ids"], [item["id"] for item in items])
        self.assertEqual(details["segments"], [
            {key: item[key] for key in ("id", "point_id", "date", "start", "end")} for item in items
        ])
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0],
            before_history + 1,
        )

    def test_rotation_assignment_rechecks_revision_and_rolls_back_partial_failure(self):
        second_point = task_points.create_point(self.store, "Reyon", "MARKET")
        payload = self.rotation_payload(second_point["id"])
        before = self.store._setting(task_points.KEY, None)
        history_count = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]

        stale = {**payload, "revisions": {**payload["revisions"], self.month: "stale"}}
        with self.assertRaisesRegex(ValueError, "önizlemesini yenileyin"):
            task_points.assign_rotation(self.store, stale)
        self.assertEqual(self.store._setting(task_points.KEY, None), before)

        append = task_points._append_assignment
        calls = 0

        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValueError("İkinci bölüm doğrulama hatası.")
            return append(*args, **kwargs)

        with mock.patch.object(task_points, "_append_assignment", side_effect=fail_second):
            with self.assertRaisesRegex(ValueError, "İkinci bölüm doğrulama hatası"):
                task_points.assign_rotation(self.store, payload)
        self.assertEqual(self.store._setting(task_points.KEY, None), before)
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0],
            history_count,
        )

        task_points.assign(self.store, self.payload(start="00:30", end="00:45"))
        with self.assertRaisesRegex(ValueError, "artık iki rotasyon aralığına da uygun değil"):
            task_points.assign_rotation(self.store, payload)
        self.assertEqual(len(task_points.list_day(self.store, self.day)["items"]), 1)

    def test_equipment_outage_preview_is_clipped_and_does_not_change_records(self):
        task_points.assign(self.store, self.payload())
        cancelled = task_points.assign(self.store, self.payload(start="02:00", end="03:00"))
        task_points.cancel(self.store, cancelled["id"], self.day)
        before = self.store._setting(task_points.KEY, None)
        history = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        result = task_points.preview_equipment_outage(self.store, self.day, self.point["id"], "01:00", "02:30")
        self.assertEqual([(item["employee_name"], item["start"], item["end"]) for item in result["affected"]],
                         [("Ada Görev", "01:00", "02:00")])
        self.assertEqual(task_points.preview_equipment_outage(
            self.store, self.day, self.point["id"], "02:00", "03:00")["affected"], [])
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
        current = self.store.schedule_month("2026-09")
        self.store.save_schedule_month("2026-09", [], current["revision"])
        self.assertIn("vardiya değişti", task_points.preview_equipment_outage(
            self.store, self.day, self.point["id"], "01:00", "02:00")["affected"][0]["reasons"][0])
        self.assertEqual(self.store._setting(task_points.KEY, None), before)
        with self.assertRaises(ValueError):
            task_points.preview_equipment_outage(self.store, self.day, self.point["id"], "02:00", "01:00")
        with self.assertRaisesRegex(ValueError, "bulunamadı"):
            task_points.preview_equipment_outage(self.store, self.day, "missing", "01:00", "02:00")

    def test_manager_reported_outage_blocks_new_tasks_and_preserves_cancellable_history(self):
        second = self.store.add_person("Bora Görev")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {
            "row_id": "bora", "employee_id": second, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        self.store.save_schedule_month(
            "2026-09", scheduling.normalize_schedule_entries("2026-09", entries, self.store.people()),
            previous["revision"],
        )
        task_points.assign(self.store, self.payload())
        second_point = task_points.create_point(self.store, "Reyon", "MARKET")

        outage = task_points.create_equipment_outage(self.store, {
            "date": self.day, "point_id": self.point["id"],
            "start": "01:00", "end": "01:30", "reason": "Motor kontrolü",
        })

        self.assertEqual(len(outage["affected"]), 1)
        self.assertEqual(outage["affected"][0]["employee_name"], "Ada Görev")
        self.store.close()
        self.store = Store(Path(self.temp.name) / "data.sqlite3")
        listed = task_points.list_day(self.store, self.day)
        self.assertEqual(listed["outages"][0]["status"], "active")
        assigned = next(item for item in listed["items"] if item["employee_id"] == self.person)
        self.assertTrue(any("Motor kontrolü" in reason for reason in assigned["reasons"]))
        with self.assertRaisesRegex(ValueError, "yönetici bildirimiyle kullanım dışı"):
            task_points.assign(self.store, self.payload(employee_id=second, start="01:00", end="01:15"))
        rotation = task_points.preview_rotation(
            self.store, self.day, self.point["id"], second_point["id"],
            "01:00", "01:15", "01:30", "", "",
        )
        candidate = next(item for item in rotation["candidates"] if item["employee_id"] == second)
        self.assertFalse(candidate["eligible"])
        self.assertTrue(any("kullanım dışı" in reason for reason in candidate["reasons"]))

        task_points.cancel_equipment_outage(self.store, outage["item"]["id"], self.day)
        cancelled = task_points.list_day(self.store, self.day)
        self.assertEqual(cancelled["outages"][0]["status"], "cancelled")
        history = self.store.change_history(action="schedule.task_point.equipment_outage")
        created = next(record["details"] for record in history if record["action"] == "schedule.task_point.equipment_outage")
        removed = next(record["details"] for record in history if record["action"] == "schedule.task_point.equipment_outage_cancel")
        self.assertEqual((created["previous_status"], created["status"]), (None, "active"))
        self.assertEqual((removed["previous_status"], removed["status"]), ("active", "cancelled"))
        self.assertEqual((removed["outage_id"], removed["start"], removed["end"]),
                         (outage["item"]["id"], "01:00", "01:30"))
        self.assertFalse(any("Motor kontrolü" in reason for item in cancelled["items"] for reason in item["reasons"]))
        task_points.assign(self.store, self.payload(employee_id=second, start="01:00", end="01:15"))

    def test_optional_break_protection_rejects_new_gap_but_allows_cover_and_legacy_behavior(self):
        task_points.assign(self.store, self.payload())
        activity = {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "00:45", "end": "01:15", "employee_id": self.person, "recipient_id": None,
            "protect_task_coverage": True,
        }
        before_history = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        with self.assertRaisesRegex(ValueError, "görev noktasında yeni personel boşluğu"):
            operations.save_shift_activity(self.store, activity)
        self.assertEqual(self.store._setting("shift_activities", {}), {})
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], before_history)

        second = self.store.add_person("Bora Görev")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {
            "row_id": "bora", "employee_id": second, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        entries = scheduling.normalize_schedule_entries("2026-09", entries, self.store.people())
        self.store.save_schedule_month("2026-09", entries, previous["revision"])
        task_points.assign(self.store, self.payload(employee_id=second))
        operations.save_shift_activity(self.store, activity)
        with self.assertRaisesRegex(ValueError, "görev noktasında yeni personel boşluğu"):
            operations.save_shift_activity(self.store, {**activity, "employee_id": second})
        self.assertEqual(len(self.store._setting("shift_activities", {})[self.day]), 1)
        operations.save_shift_activity(self.store, {**activity, "employee_id": second, "protect_task_coverage": False})
        self.assertEqual(len(self.store._setting("shift_activities", {})[self.day]), 2)

    def test_protected_break_handles_existing_gap_and_rejects_invalid_flag_or_auth(self):
        task_points.assign(self.store, self.payload())
        activity = {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "00:45", "end": "01:00", "employee_id": self.person, "recipient_id": None,
        }
        operations.save_shift_activity(self.store, activity)
        operations.save_shift_activity(self.store, {**activity, "start": "00:50", "end": "00:55",
                                                     "protect_task_coverage": True})
        with self.assertRaisesRegex(ValueError, "koruması seçimi"):
            operations.save_shift_activity(self.store, {**activity, "start": "01:15", "end": "01:30",
                                                         "protect_task_coverage": "true"})
        def reject():
            raise ValueError("Oturum değişti")
        with self.assertRaisesRegex(ValueError, "Oturum değişti"):
            operations.save_shift_activity(self.store, {**activity, "start": "01:15", "end": "01:30"},
                                           authorize=reject)
        self.assertEqual(len(self.store._setting("shift_activities", {})[self.day]), 2)

    def test_simultaneous_protected_breaks_cannot_remove_last_coverage(self):
        second = self.store.add_person("Bora Görev")["id"]
        previous = self.store.schedule_month("2026-09")
        entries = [*previous["entries"], {
            "row_id": "bora", "employee_id": second, "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        entries = scheduling.normalize_schedule_entries("2026-09", entries, self.store.people())
        self.store.save_schedule_month("2026-09", entries, previous["revision"])
        task_points.assign(self.store, self.payload())
        task_points.assign(self.store, self.payload(employee_id=second))
        barrier = threading.Barrier(2)
        outcomes = []
        def add_break(person):
            try:
                with Store(self.store.path) as store:
                    barrier.wait(timeout=10)
                    operations.save_shift_activity(store, {
                        "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
                        "start": "00:45", "end": "01:15", "employee_id": person, "recipient_id": None,
                        "protect_task_coverage": True,
                    })
                outcomes.append("ok")
            except ValueError as exc:
                outcomes.append(str(exc))
        threads = [threading.Thread(target=add_break, args=(person,)) for person in (self.person, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes.count("ok"), 1)
        self.assertEqual(sum("yeni personel boşluğu" in outcome for outcome in outcomes), 1)
        self.assertEqual(len(self.store._setting("shift_activities", {})[self.day]), 1)

    def test_bad_activity_records_cannot_produce_false_coverage_or_be_overwritten(self):
        task_points.assign(self.store, self.payload())
        activity = {
            "month": self.month, "date": self.day, "section": "MARKET", "kind": "break",
            "start": "00:45", "end": "01:15", "employee_id": self.person, "recipient_id": None,
            "protect_task_coverage": True,
        }
        for invalid in ([], {self.day: [{"kind": "unexpected", "employee_id": self.person,
                                        "start": "00:45", "end": "01:15"}]},
                        {self.day: [{"kind": "break", "employee_id": self.person,
                                     "start": "00:45", "end": "invalid"}]}):
            with self.store.connection:
                self.store._write_setting("shift_activities", invalid)
            with self.assertRaisesRegex(ValueError, "kapsaması değerlendirilemedi"):
                task_points.preview_coverage(self.store, self.day, self.point["id"], "00:30", "02:00")
            with self.assertRaisesRegex(ValueError, "kapsaması değerlendirilemedi"):
                operations.save_shift_activity(self.store, activity)
            self.assertEqual(self.store._setting("shift_activities", {}), invalid)

    def test_schema_upgrade_old_version_refusal_and_transfer_undo(self):
        task_points.assign(self.store, self.payload())
        with mock.patch("storage.SCHEMA_VERSION", 8), self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(self.store.path)
        legacy = Path(self.temp.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy)) as db, db:
            self.store.connection.backup(db)
            db.execute("DELETE FROM app_settings WHERE name=?", (task_points.KEY,))
            db.execute("PRAGMA user_version=8")
        with Store(legacy) as upgraded:
            self.assertEqual(upgraded.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(task_points.list_day(upgraded, self.day)["items"], [])
        with Store(Path(self.temp.name) / "target.sqlite3") as target:
            preview = data_continuity.migration_preview(target, str(self.store.path))
            receipt = data_continuity.apply_migration(target, preview["preview_id"], True)
            self.assertEqual(task_points.list_day(target, self.day)["items"][0]["employee_id"], self.person)
            data_continuity.undo_migration(target, receipt["action_id"], True)
            self.assertEqual(task_points.list_day(target, self.day)["items"], [])

    def test_missing_and_orphaned_records_rejected_before_modifying_database(self):
        invalid = Path(self.temp.name) / "invalid.sqlite3"
        with closing(sqlite3.connect(invalid)) as db, db:
            self.store.connection.backup(db)
            db.execute("DROP TABLE form_templates")
            db.execute("DELETE FROM app_settings WHERE name=?", (task_points.KEY,))
        before = hashlib.sha256(invalid.read_bytes()).digest()
        with self.assertRaisesRegex(ValueError, "Görev noktası"):
            Store(invalid)
        self.assertEqual(hashlib.sha256(invalid.read_bytes()).digest(), before)
        with self.assertRaisesRegex(ValueError, "Görev noktası"):
            self.store._verify_backup_file(invalid)
        with self.assertRaisesRegex(ValueError, "Görev noktası"):
            data_continuity._validate_database_file(invalid)
        with self.assertRaisesRegex(ValueError, "görev noktası"):
            data_continuity.migration_preview(self.store, str(invalid))
        value = {"points": [self.point], "assignments": [{
            "id": "a" * 24, "point_id": self.point["id"], "employee_id": 999999, "date": self.day,
            "start": "00:30", "end": "02:00", "status": "assigned",
        }]}
        with closing(sqlite3.connect(invalid)) as db, db:
            db.execute("INSERT INTO app_settings(name,payload) VALUES (?,?)", (task_points.KEY, json.dumps(value)))
        with self.assertRaisesRegex(ValueError, "Görev noktası"):
            self.store._verify_backup_file(invalid)
        with self.assertRaisesRegex(ValueError, "Görev noktası"):
            data_continuity.migration_preview(self.store, str(invalid))

    def test_existing_invalid_legacy_setting_is_rejected_before_upgrade(self):
        legacy = Path(self.temp.name) / "legacy-invalid.sqlite3"
        with closing(sqlite3.connect(legacy)) as db, db:
            self.store.connection.backup(db)
            db.execute("PRAGMA user_version=8")
            db.execute("DROP TABLE form_templates")
            db.execute("UPDATE app_settings SET payload='invalid' WHERE name=?", (task_points.KEY,))
        before = hashlib.sha256(legacy.read_bytes()).digest()
        with self.assertRaisesRegex(ValueError, "Görev noktası"):
            Store(legacy)
        self.assertEqual(hashlib.sha256(legacy.read_bytes()).digest(), before)


if __name__ == "__main__":
    unittest.main()
