import calendar
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest import mock

import open_shifts
import operations
import data_continuity
from storage import SCHEMA_VERSION, Store


class OpenShiftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "data.sqlite3")
        operations.initialize(self.store.connection)
        self.first, self.second = [person["id"] for person in self.store.add_people(["Ada", "Bora"])]
        self.day = (date.today() + timedelta(days=10)).isoformat()
        self.month = self.day[:7]
        self.offer = open_shifts.create(self.store, {
            "date": self.day, "section": "MARKET", "start": "09:00", "end": "17:00",
        })

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def respond(self, person, decision="volunteer"):
        self.store.connection.execute("BEGIN IMMEDIATE")
        with self.store.connection:
            open_shifts.respond(self.store, person, self.offer["id"], decision)

    def test_open_shift_creation_and_cancel_stop_on_backup_failure(self):
        backup = self.store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
        with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
            self.assertEqual(saved.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(json.loads(saved.execute(
                "SELECT payload FROM app_settings WHERE name='open_shift_offers'").fetchone()[0]), [])
        before = self.store._setting("open_shift_offers", [])
        attempts = [
            lambda: open_shifts.create(self.store, {
                "date": self.day, "section": "MARKET", "start": "18:00", "end": "20:00"}),
            lambda: open_shifts.cancel(self.store, self.offer["id"]),
        ]
        for attempt in attempts:
            with self.subTest(operation=attempt):
                with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    with self.assertRaisesRegex(OSError, "yedek hatası"):
                        attempt()
                self.assertEqual(self.store._setting("open_shift_offers", []), before)
        with mock.patch.object(self.store, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki"):
                open_shifts.cancel(self.store, self.offer["id"], authorize=mock.Mock(side_effect=ValueError("yetki")))
            backup.assert_not_called()
        authorization = mock.Mock(side_effect=[None, ValueError("yetki değişti")])
        with mock.patch.object(self.store, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki değişti"):
                open_shifts.cancel(self.store, self.offer["id"], authorize=authorization)
            backup.assert_called_once()
        self.assertEqual(self.store._setting("open_shift_offers", []), before)

    def test_approval_rejects_unsafe_numeric_person_ids_without_changing_offer(self):
        before = self.store.schedule_month(self.month)
        offers = open_shifts.manager_offers(self.store, self.month)
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(employee_id=unsafe), self.assertRaisesRegex(ValueError, "onayı geçersiz"):
                open_shifts.approve(self.store, self.offer["id"], unsafe, before["revision"], [])
        self.assertEqual(self.store.schedule_month(self.month), before)
        self.assertEqual(open_shifts.manager_offers(self.store, self.month), offers)

    def test_only_own_response_is_visible_and_approval_saves_schedule(self):
        self.respond(self.first)
        self.respond(self.second)
        mine = open_shifts.employee_offers(self.store, self.first)
        self.assertEqual(mine[0]["status"], "pending")
        self.assertNotIn("applicants", mine[0])
        applicants = open_shifts.manager_offers(self.store, self.month)[0]["applicants"]
        first = next(item for item in applicants if item["employee_id"] == self.first)
        revision = self.store.schedule_month(self.month)["revision"]
        result = open_shifts.approve(self.store, self.offer["id"], self.first, revision, first["advisories"])
        saved = self.store.schedule_month(self.month)
        self.assertEqual(saved["revision"], result)
        row = next(item for item in saved["entries"] if item["employee_id"] == self.first)
        self.assertEqual(row["days"][self.day], {"kind": "work", "start": "09:00", "end": "17:00"})
        self.assertEqual(open_shifts.employee_offers(self.store, self.first)[0]["status"], "selected")
        self.assertEqual(open_shifts.employee_offers(self.store, self.second)[0]["status"], "not_selected")
        self.assertFalse(self.store._setting("published_plans", {}).get(self.month))
        history = self.store.change_history(action="schedule.open_shift.")
        details = {entry["action"]: entry["details"] for entry in history}
        self.assertEqual((details["schedule.open_shift.create"]["previous_status"],
                          details["schedule.open_shift.create"]["status"]), (None, "open"))
        self.assertEqual((details["schedule.open_shift.response"]["previous_status"],
                          details["schedule.open_shift.response"]["status"]), ("none", "volunteered"))
        self.assertEqual((details["schedule.open_shift.approve"]["previous_status"],
                          details["schedule.open_shift.approve"]["status"]), ("open", "approved"))

    def test_withdrawal_and_cancellation_have_before_after_history(self):
        self.respond(self.first)
        self.respond(self.first, "withdraw")
        open_shifts.cancel(self.store, self.offer["id"])
        history = self.store.change_history(action="schedule.open_shift.")
        response = next(item for item in history if item["action"] == "schedule.open_shift.response")
        cancelled = next(item for item in history if item["action"] == "schedule.open_shift.cancel")
        self.assertEqual((response["details"]["previous_status"], response["details"]["status"]),
                         ("volunteered", "none"))
        self.assertEqual((cancelled["details"]["previous_status"], cancelled["details"]["status"]),
                         ("open", "cancelled"))

    def test_stale_revision_and_changed_eligibility_leave_offer_and_plan_unchanged(self):
        self.respond(self.first)
        revision = self.store.schedule_month(self.month)["revision"]
        self.store.save_schedule_month(self.month, [], revision)
        with self.assertRaisesRegex(ValueError, "Çizelge değişti"):
            open_shifts.approve(self.store, self.offer["id"], self.first, revision, [])
        current = self.store.schedule_month(self.month)
        self.store.set_person_active(self.first, False)
        with self.assertRaisesRegex(ValueError, "artık uygun"):
            open_shifts.approve(self.store, self.offer["id"], self.first, current["revision"], [])
        self.assertEqual(self.store.schedule_month(self.month), current)
        self.assertEqual(open_shifts.manager_offers(self.store, self.month)[0]["status"], "open")
        self.assertEqual(open_shifts.employee_offers(self.store, self.first)[0]["status"], "ineligible")
        self.respond(self.first, "withdraw")
        self.assertEqual(open_shifts.employee_offers(self.store, self.first), [])

    def test_ineligible_person_cannot_see_or_submit_and_duplicates_are_rejected(self):
        self.store.set_person_active(self.second, False)
        self.assertEqual(open_shifts.employee_offers(self.store, self.second), [])
        with self.assertRaisesRegex(ValueError, "uygunluk değişti"):
            self.respond(self.second)
        self.respond(self.first)
        with self.assertRaisesRegex(ValueError, "zaten başvurdunuz"):
            self.respond(self.first)

    def test_failure_after_writes_rolls_back_both_offer_and_schedule(self):
        self.respond(self.first)
        before = self.store.schedule_month(self.month)
        with mock.patch.object(self.store, "record_change", side_effect=ValueError("test history error")):
            with self.assertRaisesRegex(ValueError, "test history error"):
                open_shifts.approve(self.store, self.offer["id"], self.first, before["revision"], [])
        self.assertEqual(self.store.schedule_month(self.month), before)
        self.assertEqual(open_shifts.manager_offers(self.store, self.month)[0]["status"], "open")

    def test_malformed_offers_fail_without_overwrite(self):
        with self.store.connection:
            self.store._write_setting("open_shift_offers", [{"id": "bad"}])
        with self.assertRaisesRegex(ValueError, "okunamıyor"):
            open_shifts.employee_offers(self.store, self.first)
        with self.assertRaisesRegex(ValueError, "okunamıyor"):
            open_shifts.create(self.store, {"date": self.day, "section": "MARKET", "start": "09:00", "end": "17:00"})
        with self.assertRaisesRegex(ValueError, "okunamıyor"):
            Store(self.store.path)
        self.assertEqual(self.store._setting("open_shift_offers", []), [{"id": "bad"}])

    def test_started_shift_is_not_open_to_new_applications(self):
        today = date.today().isoformat()
        with self.store.connection:
            offer = dict(self.offer, date=today)
            self.store._write_setting("open_shift_offers", [offer])
        with mock.patch.object(open_shifts, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.combine(date.today(), time(10))
            self.assertEqual(open_shifts.employee_offers(self.store, self.first), [])
            item = open_shifts.manager_offers(self.store, today[:7])[0]
            self.assertEqual(item["display_status"], "expired")
            self.assertFalse(item["accepting"])
            with self.assertRaisesRegex(ValueError, "artık"):
                self.respond(self.first)

    def test_locked_next_month_blocks_overnight_but_not_midnight_endpoint(self):
        next_month = (date.today().replace(day=1) + timedelta(days=32)).replace(day=1)
        last = next_month.replace(day=calendar.monthrange(next_month.year, next_month.month)[1])
        following = (last + timedelta(days=1)).strftime("%Y-%m")
        self.store.set_period_locked(following, True)
        fields = {"date": last.isoformat(), "section": "MARKET", "start": "23:00", "end": "01:00"}
        with self.assertRaises(ValueError):
            open_shifts.create(self.store, fields)
        result = open_shifts.create(self.store, {**fields, "end": "00:00"})
        self.assertEqual(result["end"], "00:00")

    def test_concurrent_manager_approvals_do_not_double_assign(self):
        self.respond(self.first)
        self.respond(self.second)
        revision = self.store.schedule_month(self.month)["revision"]
        path = self.store.path
        barrier = threading.Barrier(2)
        outcomes = []
        def approve(person):
            try:
                with Store(path) as store:
                    barrier.wait(timeout=10)
                    outcomes.append(("ok", open_shifts.approve(store, self.offer["id"], person, revision, [])))
            except ValueError as exc:
                outcomes.append(("rejected", str(exc)))
        threads = [threading.Thread(target=approve, args=(person,)) for person in (self.first, self.second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(kind for kind, _ in outcomes), ["ok", "rejected"])
        self.assertEqual(len(self.store.schedule_month(self.month)["entries"]), 1)

    def test_advisory_change_and_history_protect_person_from_deletion(self):
        self.respond(self.first)
        before = self.store.schedule_month(self.month)
        with mock.patch.object(open_shifts, "_eligibility", return_value=([], ["Yeni uyarı"])):
            with self.assertRaisesRegex(ValueError, "uyarıları değişti"):
                open_shifts.approve(self.store, self.offer["id"], self.first, before["revision"], [])
        self.assertEqual(self.store.schedule_month(self.month), before)
        with self.assertRaisesRegex(ValueError, "açık vardiya başvurusu"):
            self.store.delete_person(self.first)

    def test_manager_authorization_failure_rolls_back_every_action(self):
        self.respond(self.first)
        before = self.store.schedule_month(self.month)
        def reject():
            raise ValueError("Oturum değişti")
        with self.assertRaisesRegex(ValueError, "Oturum değişti"):
            open_shifts.create(self.store, {
                "date": self.day, "section": "MARKET", "start": "10:00", "end": "18:00",
            }, authorize=reject)
        with self.assertRaisesRegex(ValueError, "Oturum değişti"):
            open_shifts.cancel(self.store, self.offer["id"], authorize=reject)
        with self.assertRaisesRegex(ValueError, "Oturum değişti"):
            open_shifts.approve(self.store, self.offer["id"], self.first, before["revision"], [], authorize=reject)
        offers = open_shifts.manager_offers(self.store, self.month)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["status"], "open")
        self.assertEqual(self.store.schedule_month(self.month), before)

    def test_schema_upgrade_and_old_version_refusal_preserve_offer(self):
        self.respond(self.first)
        with mock.patch("storage.SCHEMA_VERSION", 7), self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(self.store.path)
        self.assertEqual(open_shifts.manager_offers(self.store, self.month)[0]["applicants"][0]["employee_id"],
                         self.first)
        legacy = Path(self.temp.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy)) as db, db:
            self.store.connection.backup(db)
            db.execute("DELETE FROM app_settings WHERE name='open_shift_offers'")
            db.execute("PRAGMA user_version=7")
        with Store(legacy) as upgraded:
            self.assertEqual(upgraded.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(open_shifts.manager_offers(upgraded, self.month), [])

    def test_legacy_migration_inserts_empty_marker_and_undo_preserves_target(self):
        legacy = Path(self.temp.name) / "legacy-transfer.sqlite3"
        with closing(sqlite3.connect(legacy)) as db, db:
            self.store.connection.backup(db)
            db.execute("DELETE FROM app_settings WHERE name='open_shift_offers'")
            db.execute("PRAGMA user_version=7")
        with Store(Path(self.temp.name) / "target.sqlite3") as target:
            preview = data_continuity.migration_preview(target, str(legacy))
            result = data_continuity.apply_migration(target, preview["preview_id"], True)
            self.assertEqual(open_shifts.manager_offers(target, self.month), [])
            self.assertEqual(len(target.people()), 2)
            data_continuity.undo_migration(target, result["action_id"], True)
            self.assertEqual(target.people(), [])
            self.assertEqual(open_shifts.manager_offers(target, self.month), [])

    def test_migration_and_undo_preserve_applicant_identity(self):
        self.respond(self.first)
        with Store(Path(self.temp.name) / "target-with-offers.sqlite3") as target:
            preview = data_continuity.migration_preview(target, str(self.store.path))
            result = data_continuity.apply_migration(target, preview["preview_id"], True)
            self.assertEqual(open_shifts.manager_offers(target, self.month)[0]["applicants"][0]["employee_id"],
                             self.first)
            data_continuity.undo_migration(target, result["action_id"], True)
            self.assertEqual(open_shifts.manager_offers(target, self.month), [])
            self.assertEqual(target.people(), [])
            self.assertEqual(open_shifts.employee_offers(self.store, self.first)[0]["status"], "pending")

    def test_transfer_refuses_source_schema_changed_after_preview(self):
        source = Path(self.temp.name) / "source.sqlite3"
        with closing(sqlite3.connect(source)) as db:
            self.store.connection.backup(db)
        with Store(Path(self.temp.name) / "target.sqlite3") as target:
            preview = data_continuity.migration_preview(target, str(source))
            with closing(sqlite3.connect(source)) as db, db:
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
            with self.assertRaisesRegex(ValueError, "önizlemeden sonra değişti"):
                data_continuity.apply_migration(target, preview["preview_id"], True)
            self.assertEqual(target.people(), [])

    def test_withdrawal_and_approval_race_has_one_consistent_outcome(self):
        self.respond(self.first)
        revision = self.store.schedule_month(self.month)["revision"]
        barrier = threading.Barrier(2)
        outcomes = []
        def action(decision):
            try:
                with Store(self.store.path) as store:
                    barrier.wait(timeout=10)
                    if decision == "withdraw":
                        store.connection.execute("BEGIN IMMEDIATE")
                        with store.connection:
                            open_shifts.respond(store, self.first, self.offer["id"], "withdraw")
                    else:
                        open_shifts.approve(store, self.offer["id"], self.first, revision, [])
                outcomes.append((decision, True))
            except ValueError:
                outcomes.append((decision, False))
        threads = [threading.Thread(target=action, args=(decision,)) for decision in ("withdraw", "approve")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sum(success for _, success in outcomes), 1)
        offer = open_shifts.manager_offers(self.store, self.month)[0]
        entries = self.store.schedule_month(self.month)["entries"]
        if dict(outcomes)["approve"]:
            self.assertEqual(offer["status"], "approved")
            self.assertEqual(offer["selected"], self.first)
            self.assertEqual(len(entries), 1)
        else:
            self.assertEqual(offer["status"], "open")
            self.assertEqual(offer["applicants"], [])
            self.assertEqual(entries, [])

    def test_missing_or_orphaned_offer_data_rejected_by_open_backup_and_transfer(self):
        self.respond(self.first)
        invalid = Path(self.temp.name) / "invalid.sqlite3"
        with closing(sqlite3.connect(invalid)) as db, db:
            self.store.connection.backup(db)
            db.execute("DELETE FROM app_settings WHERE name='open_shift_offers'")
        with self.assertRaisesRegex(ValueError, "Açık vardiya"):
            Store(invalid)
        with self.assertRaisesRegex(ValueError, "Açık vardiya"):
            self.store._verify_backup_file(invalid)
        with self.assertRaisesRegex(ValueError, "Açık vardiya"):
            data_continuity._validate_database_file(invalid)
        with self.assertRaisesRegex(ValueError, "açık vardiya"):
            data_continuity.migration_preview(self.store, str(invalid))
        with closing(sqlite3.connect(invalid)) as db, db:
            offers = [dict(self.offer, applicants=[999999])]
            db.execute("INSERT INTO app_settings(name,payload) VALUES (?,?)",
                       ("open_shift_offers", json.dumps(offers)))
        with self.assertRaisesRegex(ValueError, "Açık vardiya"):
            self.store._verify_backup_file(invalid)
        with self.assertRaisesRegex(ValueError, "Açık vardiya"):
            data_continuity.migration_preview(self.store, str(invalid))

    def test_bad_offer_data_is_rejected_before_schema_setup_changes_file(self):
        broken = Path(self.temp.name) / "broken.sqlite3"
        with closing(sqlite3.connect(broken)) as db, db:
            self.store.connection.backup(db)
            db.execute("DROP TABLE form_templates")
            db.execute("UPDATE app_settings SET payload='invalid' WHERE name='open_shift_offers'")
        before = hashlib.sha256(broken.read_bytes()).digest()
        with self.assertRaisesRegex(ValueError, "Açık vardiya"):
            Store(broken)
        self.assertEqual(hashlib.sha256(broken.read_bytes()).digest(), before)
