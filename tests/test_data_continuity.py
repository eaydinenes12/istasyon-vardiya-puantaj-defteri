import base64
import copy
import errno
import hashlib
import http.client
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import data_continuity as continuity
import personnel_assets
import controls
import schedule_protection
import scheduling
from server import create_server
from storage import SCHEMA_VERSION, Store


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = Store(self.root / "source" / "data.sqlite3")
        self.target = Store(self.root / "target" / "data.sqlite3")
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.source.close)
        self.addCleanup(self.target.close)
        self.person = self.source.add_person("Test Personel")
        self.month = "2026-03"

    def schedule(self, person, code="work", start="08:00", end="16:00"):
        return [{
            "row_id": "original-row", "employee_id": person, "section": scheduling.section_names()[0],
            "slot": 1, "days": {"2026-03-02": {"kind": code, "start": start, "end": end}},
        }]

    def save(self, store, entries):
        clean = scheduling.normalize_schedule_entries(self.month, entries, store.people())
        return store.save_schedule_month(self.month, clean, store.schedule_month(self.month)["revision"])

    def test_migration_preserves_more_than_100_cost_scenarios_and_undo(self):
        rows = [(f"scenario-{i}", self.month, f"Senaryo {i}", "{}", "2026-03-01T10:00:00+00:00")
                for i in range(101)]
        with self.source.connection:
            self.source.connection.executemany(
                "INSERT INTO operations_cost_scenarios(id,month,name,payload,created_at) VALUES (?,?,?,?,?)", rows
            )
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["operations_cost_scenarios"], 101)
        applied = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(
            {tuple(row) for row in self.target.connection.execute(
                "SELECT id,month,name,payload,created_at FROM operations_cost_scenarios")},
            set(rows),
        )
        continuity.undo_migration(self.target, applied["action_id"], True)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0], 0)
        self.assertEqual(self.source.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0], 101)

    def test_migration_preserves_portal_announcements_and_undo(self):
        created_at = 1_800_000_000
        row = (17, self.person["id"], "Bakım duyurusu", "İkinci satır\nSaat 10:00",
               created_at, created_at + 7 * 86400, "Admin", None)
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO portal_announcements "
                "(id,employee_id,title,message,created_at,expires_at,created_by,revoked_at) "
                "VALUES (?,?,?,?,?,?,?,?)", row,
            )

        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["portal_announcements"], 1)
        applied = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(tuple(self.target.connection.execute(
            "SELECT id,employee_id,title,message,created_at,expires_at,created_by,revoked_at "
            "FROM portal_announcements").fetchone()), row)
        continuity.undo_migration(self.target, applied["action_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM portal_announcements").fetchone()[0], 0)
        self.assertEqual(tuple(self.source.connection.execute(
            "SELECT id,employee_id,title,message,created_at,expires_at,created_by,revoked_at "
            "FROM portal_announcements").fetchone()), row)

    def test_migration_preserves_training_plans_and_undo(self):
        row = ("a" * 32, self.month, "2026-03-02", self.person["id"], "MARKET",
               "09:00", "10:00", "Kasa eğitimi", "cancelled", "b" * 64,
               '{"findings":[]}', "2026-03-01T10:00:00+00:00", "Admin",
               "2026-03-01T11:00:00+00:00", "Admin")
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO operations_training_plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row,
            )
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["operations_training_plans"], 1)
        applied = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(tuple(self.target.connection.execute(
            "SELECT * FROM operations_training_plans").fetchone()), row)
        continuity.undo_migration(self.target, applied["action_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans").fetchone()[0], 0)
        self.assertEqual(tuple(self.source.connection.execute(
            "SELECT * FROM operations_training_plans").fetchone()), row)

    def test_legacy_migration_requires_empty_target_training_history(self):
        with self.source.connection:
            self.source.connection.execute("DROP TABLE operations_training_plans")
        row = ("a" * 32, self.month, "2026-03-02", 123, "MARKET", "09:00", "10:00",
               "Geçmiş eğitim", "cancelled", "b" * 64, '{"findings":[]}',
               "2026-03-01T10:00:00+00:00", "Admin", "2026-03-01T11:00:00+00:00", "Admin")
        with self.target.connection:
            self.target.connection.execute(
                "INSERT INTO operations_training_plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row,
            )
        with self.assertRaisesRegex(ValueError, "eğitim planı geçmişi"):
            continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(tuple(self.target.connection.execute(
            "SELECT * FROM operations_training_plans").fetchone()), row)
        with self.target.connection:
            self.target.connection.execute("DELETE FROM operations_training_plans")
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["operations_training_plans"], 0)
        continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans").fetchone()[0], 0)

    def test_legacy_migration_rechecks_training_history_under_write_lock(self):
        with self.source.connection:
            self.source.connection.execute("DROP TABLE operations_training_plans")
        row = ("a" * 32, self.month, "2026-03-02", 123, "MARKET", "09:00", "10:00",
               "Geçmiş eğitim", "cancelled", "b" * 64, '{"findings":[]}',
               "2026-03-01T10:00:00+00:00", "Admin", "2026-03-01T11:00:00+00:00", "Admin")
        original_preview = continuity._preview

        def add_history_before_preview(store, *args):
            with store.connection:
                store.connection.execute(
                    "INSERT INTO operations_training_plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row,
                )
            return original_preview(store, *args)

        with patch.object(continuity, "_preview", side_effect=add_history_before_preview):
            preview = continuity.migration_preview(self.target, str(self.source.path))
        with self.assertRaisesRegex(ValueError, "eğitim planı geçmişi"):
            continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(tuple(self.target.connection.execute(
            "SELECT * FROM operations_training_plans").fetchone()), row)
        self.assertEqual(self.target.people(), [])

    def test_legacy_migration_clears_and_undoes_target_portal_announcements(self):
        created_at = 1_800_000_000
        with self.source.connection:
            self.source.connection.execute("DROP TABLE portal_announcements")
        with self.target.connection:
            self.target.connection.execute(
                "INSERT INTO portal_announcements "
                "(employee_id,title,message,created_at,expires_at,created_by) "
                "VALUES (NULL,'Eski hedef duyurusu','Temizlenmeli',?,?,'Admin')",
                (created_at, created_at + 86400),
            )

        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["portal_announcements"], 0)
        applied = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM portal_announcements").fetchone()[0], 0)
        continuity.undo_migration(self.target, applied["action_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT title FROM portal_announcements").fetchone()[0], "Eski hedef duyurusu")

    def test_snapshot_row_limit_rejects_complete_transfer_without_suggesting_parts(self):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE employees (id INTEGER)")
        connection.executemany("INSERT INTO employees VALUES (?)", ((i,) for i in range(100_000)))
        with patch.object(continuity, "TABLES", ("employees",)):
            self.assertEqual(len(continuity._snapshot(connection)["employees"]), 100_000)
            connection.execute("INSERT INTO employees VALUES (100000)")
            with self.assertRaisesRegex(ValueError, "aktarım durduruldu.*parçaları birleştirmez"):
                continuity._snapshot(connection)
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM employees").fetchone()[0], 100_001)

    def test_oversized_source_is_rejected_without_changing_target(self):
        with self.source.connection:
            self.source.connection.executemany(
                "INSERT INTO employees (name) VALUES (?)", ((f"Personel {i}",) for i in range(100_000))
            )
        before = self.target.connection.execute("SELECT COUNT(*) FROM continuity_previews").fetchone()[0]
        with self.assertRaisesRegex(ValueError, "aktarım durduruldu.*parçaları birleştirmez"):
            continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(self.target.people(), [])
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM continuity_previews").fetchone()[0], before)
        self.assertEqual(self.source.connection.execute("SELECT COUNT(*) FROM employees").fetchone()[0], 100_001)

    def test_pdks_event_review_migration_and_older_schema_rejection(self):
        legacy_path = self.root / "legacy" / "data.sqlite3"
        with Store(legacy_path) as legacy:
            legacy.add_person("Eski şema personeli")
            with legacy.connection:
                legacy.connection.execute("DROP TABLE pdks_event_reviews")
                legacy.connection.execute("PRAGMA user_version=6")
        with Store(legacy_path) as upgraded:
            self.assertEqual(upgraded.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(upgraded.people()[0]["name"], "Eski şema personeli")
            self.assertEqual(upgraded.connection.execute("SELECT COUNT(*) FROM pdks_event_reviews").fetchone()[0], 0)
        event = {"name": self.person["name"], "message": "20 dk geç"}
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO pdks_event_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("review", self.month, "2026-03-02", self.person["id"], "late", "a" * 64,
                 json.dumps(event), "Kişi bildirdi", "İncelendi", "Yönetici", "2026-03-02T10:00:00+00:00"),
            )
        before = hashlib.sha256(self.source.path.read_bytes()).hexdigest()
        with patch("storage.SCHEMA_VERSION", 6), self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(self.source.path)
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), before)
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["pdks_event_reviews"], 1)
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        row = self.target.connection.execute(
            "SELECT employee_id,event_json,reason,decision FROM pdks_event_reviews WHERE id='review'"
        ).fetchone()
        self.assertEqual((row["employee_id"], json.loads(row["event_json"]), row["reason"], row["decision"]),
                         (self.person["id"], event, "Kişi bildirdi", "İncelendi"))
        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM pdks_event_reviews").fetchone()[0], 0)
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), before)

    def test_schema7_missing_pdks_review_table_is_never_recreated_silently(self):
        broken = self.root / "broken" / "data.sqlite3"
        with Store(broken) as store:
            store.add_person("Korunan")
        connection = sqlite3.connect(broken)
        try:
            with connection:
                connection.execute("DROP TABLE pdks_event_reviews")
        finally:
            connection.close()
        before = hashlib.sha256(broken.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "inceleme tablosu eksik"):
            Store(broken)
        with self.assertRaisesRegex(ValueError, "inceleme tablosu eksik"):
            self.target._verify_backup_file(broken)
        with self.assertRaisesRegex(ValueError, "inceleme tablosu eksik"):
            continuity._validate_database_file(broken)
        with self.assertRaisesRegex(ValueError, "inceleme tablosu eksik"):
            continuity.migration_preview(self.target, str(broken))
        self.assertEqual(hashlib.sha256(broken.read_bytes()).hexdigest(), before)

    def test_newer_schema_is_not_restored_or_partially_migrated(self):
        with self.source.connection:
            self.source.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        before = hashlib.sha256(self.source.path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "yeni"):
            self.target._verify_backup_file(self.source.path)
        with self.assertRaisesRegex(ValueError, "yeni"):
            continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), before)

    def test_migration_preserves_local_views_but_excludes_account_views(self):
        prefix = "personnel_view_scope_"
        local = [{"name": "Yerel", "filters": {}, "columns": ["phone"], "widths": {"phone": 240}}]
        with self.source.connection:
            self.source._write_setting(prefix + "local", local)
            self.source._write_setting(prefix + "a" * 32, [{"name": "Hesap", "filters": {}, "columns": []}])
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertIn(prefix + "local", preview["settings"])
        self.assertNotIn(prefix + "a" * 32, preview["settings"])
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target._setting(prefix + "local", None), local)
        self.assertIsNone(self.target._setting(prefix + "a" * 32, None))
        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertIsNone(self.target._setting(prefix + "local", None))
        with self.source.connection:
            self.source._write_setting(prefix + "local", [{**local[0], "widths": {"phone": 601}}])
        with self.assertRaises(ValueError):
            continuity.migration_preview(self.target, str(self.source.path))
        self.assertIsNone(self.target._setting(prefix + "local", None))

    def test_migration_preview_source_unchanged_apply_and_undo(self):
        self.save(self.source, self.schedule(self.person["id"]))
        with self.source.connection:
            self.source._write_setting("api_token", "never-transfer")
            self.source._write_setting("users", [{"username": "not-imported", "password_hash": "private"}])
            self.source._write_setting("organization_identity", {"name": "Kaynak Kurum"})
            self.source.connection.execute(
                """INSERT INTO personal_calendar_exports
                   (id,employee_id,person_name,month,plan_version,path,filename,sha256,size_bytes,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                ("export-1", self.person["id"], "Test Personel", self.month, "schedule-r1",
                 "C:/exports/person.ics", "person.ics", "a" * 64, 128, "2026-03-01T10:00:00+00:00"),
            )
        before = hashlib.sha256(self.source.path.read_bytes()).hexdigest()
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertTrue(preview["can_apply"])
        self.assertNotIn("api_token", preview["settings"])
        self.assertEqual(self.target.people(), [])
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.people()[0]["name"], "Test Personel")
        self.assertEqual(self.target.schedule_month(self.month)["entries"][0]["days"]["2026-03-02"]["kind"], "work")
        self.assertEqual(self.target._setting("users", []), [])
        self.assertEqual(self.target._setting("api_token", ""), "")
        self.assertEqual(self.target._setting("organization_identity", {}), {"name": "Kaynak Kurum"})
        self.assertEqual(tuple(self.target.connection.execute(
            "SELECT employee_id,month,plan_version,filename,sha256 FROM personal_calendar_exports",
        ).fetchone()), (self.person["id"], self.month, "schedule-r1", "person.ics", "a" * 64))
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), before)
        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(self.target.people(), [])
        self.assertEqual(self.target.schedule_month(self.month)["revision"], "")
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM personal_calendar_exports",
        ).fetchone()[0], 0)
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), before)

    def test_migration_preserves_preference_collection_boundaries_and_undo(self):
        import access_services
        from datetime import datetime, timezone

        opened = int(datetime(2026, 1, 1, 9, tzinfo=timezone.utc).timestamp())
        deadline = int(datetime(2026, 1, 3, 9, tzinfo=timezone.utc).timestamp())
        fields = {"kind": "preference", "start_date": "2026-01-05",
                  "end_date": "2026-01-05", "details": "Önceki"}
        with patch.object(access_services, "_now", return_value=opened), self.source.connection:
            access_services.submit_portal_request(self.source, self.person["id"], fields)
        with patch.object(access_services, "_now", return_value=opened), self.source.connection:
            access_services.open_preference_window(self.source, {
                "week": "2026-01-05", "deadline": "2026-01-03T09:00:00+00:00"})
        with patch.object(access_services, "_now", return_value=opened + 1), self.source.connection:
            access_services.submit_portal_request(self.source, self.person["id"], {**fields, "details": "Zamanında"})
        with patch.object(access_services, "_now", return_value=deadline), self.source.connection:
            access_services.submit_portal_request(self.source, self.person["id"], {**fields, "details": "Geç"})
        preview = continuity.migration_preview(self.target, str(self.source.path))
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        with patch.object(access_services, "_now", return_value=deadline):
            source = access_services.preference_window_data(self.source)
            target = access_services.preference_window_data(self.target)
        self.assertEqual(source, target)
        self.assertEqual([row["details"] for row in target[0]["submissions"]], ["Zamanında"])
        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(access_services.preference_windows(self.target), [])
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM portal_requests").fetchone()[0], 0)

    def test_migration_preserves_period_reviews_and_undo(self):
        import attendance_period_reviews as reviews
        from server import ScheduleRequestHandler
        self.save(self.source, self.schedule(self.person["id"]))
        handler = object.__new__(ScheduleRequestHandler)
        self.source.connection.execute("BEGIN IMMEDIATE")
        with self.source.connection:
            preview = reviews.preview(handler, self.source, self.month)
            publication = reviews.publish(handler, self.source, {
                "month": self.month, "fingerprint": preview["fingerprint"]})
        self.source.connection.execute("BEGIN IMMEDIATE")
        with self.source.connection:
            reviews.respond(handler, self.source, self.person["id"], {
                "id": publication["id"], "kind": "object", "reason": "Kod düzeltmesi"})
        expected = reviews.publications(self.source)
        preview = continuity.migration_preview(self.target, str(self.source.path))
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(reviews.publications(self.target), expected)
        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(reviews.publications(self.target), [])

    def test_migration_preserves_balance_openings_history_person_links_and_undo(self):
        second = self.source.add_person("İkinci Bakiye Personeli")
        self.source.actor = "Test yöneticisi"
        self.source.save_balance_opening(self.person["id"], 2025, 8, 2)
        self.source.save_balance_opening(self.person["id"], 2025, 12, 4)
        self.source.save_balance_opening(second["id"], 2026, 3, 1)
        self.source.save_balance_opening(second["id"], 2026, 5.5, 2)
        source_hash = hashlib.sha256(self.source.path.read_bytes()).hexdigest()

        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["employee_balance_openings"], 2)
        self.assertEqual(preview["counts"]["balance_opening_history"], 2)
        result = continuity.apply_migration(self.target, preview["preview_id"], True)

        target_people = {person["name"]: person["id"] for person in self.target.people()}
        self.assertEqual(target_people["Test Personel"], self.person["id"])
        self.assertEqual(target_people["İkinci Bakiye Personeli"], second["id"])
        self.assertEqual(self.target.balance_openings(2025)[target_people["Test Personel"]], {
            "annual_leave_days": 12.0, "overtime_hours": 4.0,
        })
        self.assertEqual(self.target.balance_openings(2026)[target_people["İkinci Bakiye Personeli"]], {
            "annual_leave_days": 5.5, "overtime_hours": 2.0,
        })
        expected_history = [tuple(row) for row in self.source.connection.execute(
            "SELECT id,employee_id,year,previous_annual_leave_days,new_annual_leave_days,actor,occurred_at "
            "FROM balance_opening_history ORDER BY id",
        )]
        actual_history = [tuple(row) for row in self.target.connection.execute(
            "SELECT id,employee_id,year,previous_annual_leave_days,new_annual_leave_days,actor,occurred_at "
            "FROM balance_opening_history ORDER BY id",
        )]
        self.assertEqual(actual_history, expected_history)
        self.assertEqual(self.target.connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), source_hash)

        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(self.target.people(), [])
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM employee_balance_openings",
        ).fetchone()[0], 0)
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM balance_opening_history",
        ).fetchone()[0], 0)
        self.assertEqual(self.target.connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), source_hash)

    def test_migration_rejects_balance_history_without_matching_employee_year_opening(self):
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO balance_opening_history "
                "(employee_id,year,previous_annual_leave_days,new_annual_leave_days,actor,occurred_at) "
                "VALUES (?,?,?,?,?,?)",
                (self.person["id"], 2025, 8, 10, "Test", "2026-01-01T00:00:00+00:00"),
            )
        with self.assertRaisesRegex(ValueError, "bakiye hareketi"):
            continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(self.target.people(), [])

    def test_migration_preserves_temporary_assignment_and_employee_link_on_undo(self):
        assignment = (
            "assignment-test", self.person["id"], "section", scheduling.section_names()[0],
            "2026-03-10", "2026-03-12", "09:00", "17:00", "Geçici destek",
            "2026-03-01T10:00:00+00:00", "Test yöneticisi",
        )
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO operations_temporary_assignments "
                "(id,employee_id,location_type,location,start_date,end_date,start_time,end_time,note,created_at,actor) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                assignment,
            )
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["operations_temporary_assignments"], 1)
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(tuple(self.target.connection.execute(
            "SELECT id,employee_id,location_type,location,start_date,end_date,start_time,end_time,note,created_at,actor "
            "FROM operations_temporary_assignments",
        ).fetchone()), assignment)
        self.assertEqual(self.target.people()[0]["id"], assignment[1])

        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT COUNT(*) FROM operations_temporary_assignments",
        ).fetchone()[0], 0)
        self.assertEqual(self.target.people(), [])

    def test_migration_preserves_user_defined_document_retention_policy(self):
        self.save(self.source, self.schedule(self.person["id"]))
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO workflow_retention_policy VALUES (1,?,?)",
                (180, "2026-03-01T10:00:00+00:00"),
            )
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["workflow_retention_policy"], 1)
        continuity.apply_migration(self.target, preview["preview_id"], True)
        policy = self.target.connection.execute(
            "SELECT retention_days FROM workflow_retention_policy WHERE id=1",
        ).fetchone()
        self.assertEqual(policy["retention_days"], 180)

    def test_migration_preserves_version_bound_chart_notes_and_undo_keeps_source(self):
        report_version = "manager-v1-0123456789abcdef01234567"
        note_text = "Bu hafta bakım nedeniyle ek vardiya vardı."
        self.source.save_manager_chart_note(self.month, report_version, "worked_hours", note_text)

        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["manager_chart_notes"], 1)
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        expected = {"worked_hours": {
            "text": note_text,
            "updated_at": self.source.manager_chart_notes(self.month, report_version)["worked_hours"]["updated_at"],
        }}
        self.assertEqual(self.target.manager_chart_notes(self.month, report_version), expected)
        self.assertEqual(self.source.manager_chart_notes(self.month, report_version), expected)

        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(self.target.manager_chart_notes(self.month, report_version), {})
        self.assertEqual(self.source.manager_chart_notes(self.month, report_version), expected)

    def test_migration_needs_empty_target_confirmation_and_fresh_preview(self):
        preview = continuity.migration_preview(self.target, str(self.source.path))
        with self.assertRaises(ValueError):
            continuity.apply_migration(self.target, preview["preview_id"], False)
        self.target.add_person("Mevcut Kayıt")
        with self.assertRaises(ValueError):
            continuity.apply_migration(self.target, preview["preview_id"], True)
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertFalse(preview["can_apply"])
        with self.assertRaises(ValueError):
            continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.people()[0]["name"], "Mevcut Kayıt")

    def test_migration_undo_rejects_later_edits(self):
        preview = continuity.migration_preview(self.target, str(self.source.path))
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.target.add_person("Daha Sonra")
        with self.assertRaises(ValueError):
            continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(len(self.target.people()), 2)

    def test_source_changes_after_preview_and_new_schema_are_not_silently_copied(self):
        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.source.add_person("Yeni Kaynak Personel")
        with self.assertRaisesRegex(ValueError, "Kaynak"):
            continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.people(), [])
        self.source.connection.execute("ALTER TABLE employees ADD COLUMN future_data TEXT")
        self.source.connection.commit()
        with self.assertRaisesRegex(ValueError, "desteklenmeyen"):
            continuity.migration_preview(self.target, str(self.source.path))

    def test_migration_invalid_relationship_rolls_back(self):
        preview = continuity.migration_preview(self.target, str(self.source.path))
        row = self.target.connection.execute(
            "SELECT payload FROM continuity_previews WHERE id=?", (preview["preview_id"],),
        ).fetchone()
        data = json.loads(row["payload"])
        data["tables"]["employee_balance_openings"] = [
            {"employee_id": 9999, "year": 2026, "annual_leave_days": 10, "overtime_hours": 0}
        ]
        with self.target.connection:
            self.target.connection.execute(
                "UPDATE continuity_previews SET payload=? WHERE id=?", (json.dumps(data), preview["preview_id"]),
            )
        with self.assertRaises((ValueError, __import__("sqlite3").IntegrityError)):
            continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.people(), [])

    def test_migration_preserves_protected_cells_and_safe_undo_restores_empty_target(self):
        self.save(self.source, self.schedule(self.person["id"]))
        revision = self.source.schedule_month(self.month)["revision"]
        schedule_protection.set_lock(self.source, {
            "month": self.month, "row_id": "original-row", "date": "2026-03-02",
            "revision": revision, "protected": True, "reason": "Yayımlanmış vardiya",
        })
        personnel_assets.issue_asset(self.source, {
            "action": "issue", "employee_id": self.person["id"], "category": "key",
            "item": "Depo anahtarı", "note": "",
        })
        source_hash = hashlib.sha256(self.source.path.read_bytes()).hexdigest()

        preview = continuity.migration_preview(self.target, str(self.source.path))
        self.assertEqual(preview["counts"]["schedule_protection"], 1)
        self.assertEqual(preview["counts"]["employee_assets"], 1)
        result = continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(len(schedule_protection.locks(self.target, self.month)), 1)
        assets = personnel_assets.list_assets(self.target, self.person["id"])
        self.assertEqual([(item["category"], item["item"]) for item in assets], [("key", "Depo anahtarı")])
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(self.target, self.schedule(self.person["id"], start="09:00", end="17:00"))

        continuity.undo_migration(self.target, result["action_id"], True)
        self.assertEqual(self.target.people(), [])
        self.assertEqual(schedule_protection.locks(self.target, self.month), [])
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), source_hash)

    def test_migration_rejects_protection_not_attached_to_a_saved_shift(self):
        self.save(self.source, self.schedule(self.person["id"]))
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO schedule_protection "
                "(month,row_id,day,employee_id,section,protected_at,reason,protected_by) VALUES (?,?,?,?,?,?,?,?)",
                (self.month, "original-row", "2026-03-03", self.person["id"],
                 scheduling.section_names()[0], "2026-03-01T00:00:00+00:00", "Aktif", "Yerel kullanıcı"),
            )
        with self.assertRaisesRegex(ValueError, "koruması"):
            continuity.migration_preview(self.target, str(self.source.path))

    def test_template_install_failure_rolls_back_database_and_keeps_source(self):
        preview = continuity.migration_preview(self.target, str(self.source.path))
        source_hash = hashlib.sha256(self.source.path.read_bytes()).hexdigest()
        with patch("data_continuity._write_templates", side_effect=OSError("test file failure")):
            with self.assertRaises(OSError):
                continuity.apply_migration(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.people(), [])
        self.assertEqual(hashlib.sha256(self.source.path.read_bytes()).hexdigest(), source_hash)
        self.assertEqual(self.target.connection.execute("SELECT COUNT(*) FROM continuity_actions").fetchone()[0], 0)

    def test_selected_backup_recovery_identity_lock_and_stale(self):
        person = self.target.add_person("Test Personel")
        self.save(self.target, self.schedule(person["id"]))
        backup = self.target.create_backup("manual")
        self.save(self.target, self.schedule(person["id"], start="09:00", end="17:00"))
        preview = continuity.backup_preview(
            self.target, backup["id"], [{"kind": "schedule", "month": self.month}],
        )
        self.assertTrue(preview["selections"][0]["changed"])
        continuity.backup_apply(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.schedule_month(self.month)["entries"][0]["days"]["2026-03-02"]["start"], "08:00")
        self.target.set_period_locked(self.month, True)
        preview = continuity.backup_preview(
            self.target, backup["id"], [{"kind": "schedule", "month": self.month}],
        )
        with self.assertRaises(ValueError):
            continuity.backup_apply(self.target, preview["preview_id"], True)

    def test_backup_preflight_rejects_low_space_before_writing(self):
        before = hashlib.sha256(self.target.path.read_bytes()).hexdigest()
        usage = SimpleNamespace(total=1024, used=1024, free=0)
        with patch("storage.shutil.disk_usage", return_value=usage) as disk_usage:
            with self.assertRaises(OSError) as failure:
                self.target.create_backup("manual")
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        disk_usage.assert_called_once_with(self.target.backup_directory)
        self.assertEqual(self.target.backups(), [])
        self.assertEqual(list(self.target.backup_directory.iterdir()), [])
        self.assertEqual(hashlib.sha256(self.target.path.read_bytes()).hexdigest(), before)

    def test_mirror_backup_preflights_space_without_failing_local_backup(self):
        mirror = self.root / "mirror"
        with self.target.connection:
            self.target._write_setting("backup_mirror", {"folder": str(mirror)})
        checked = []

        def disk_usage(directory):
            checked.append(Path(directory))
            free = 10_000_000 if Path(directory) == self.target.backup_directory else 0
            return SimpleNamespace(total=10_000_000, used=10_000_000 - free, free=free)

        with patch("storage.shutil.disk_usage", side_effect=disk_usage):
            backup = self.target.create_backup("manual")

        self.assertEqual(backup["mirror_status"], "insufficient_space")
        self.assertTrue(self.target._backup_path(backup["id"]).is_file())
        self.assertFalse((mirror / backup["id"]).exists())
        self.assertEqual(checked, [self.target.backup_directory, mirror])
        import health
        self.assertIn("backup-mirror", {item["code"] for item in health.check(self.target)["issues"]})

    def test_mirror_backup_copies_when_preflight_has_enough_space(self):
        mirror = self.root / "mirror-available"
        with self.target.connection:
            self.target._write_setting("backup_mirror", {"folder": str(mirror)})
        with patch("storage.shutil.disk_usage", return_value=SimpleNamespace(free=10_000_000)):
            backup = self.target.create_backup("manual")

        self.assertEqual(backup["mirror_status"], "copied")
        self.assertEqual(
            hashlib.sha256(self.target._backup_path(backup["id"]).read_bytes()).digest(),
            hashlib.sha256((mirror / backup["id"]).read_bytes()).digest(),
        )
        import health
        self.assertNotIn("backup-mirror", {item["code"] for item in health.check(self.target)["issues"]})
        copy = mirror / backup["id"]
        original = copy.read_bytes()
        copy.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        issue = next(item for item in health.check(self.target)["issues"]
                     if item["code"] == "backup-mirror-unverified")
        self.assertEqual(issue["level"], "info")
        self.assertIn("içerik veya bulut eşitlemesi doğrulanmadı", issue["message"])
        with self.assertRaisesRegex(ValueError, "eşleşmiyor"):
            self.target.verify_backup_copy(backup["id"])

    def test_backup_copy_verification_detects_content_and_template_changes(self):
        import os
        mirror = self.root / "mirror-verify"
        self.target.template_directory.mkdir(exist_ok=True)
        (self.target.template_directory / "custom.xlsx").write_bytes(b"template")
        with self.target.connection:
            self.target._write_setting("backup_mirror", {"folder": str(mirror)})
        backup = self.target.create_backup("manual")
        backup_id = backup["id"]
        source = self.target._backup_path(backup_id)
        copy = mirror / backup_id
        self.assertEqual(self.target.verify_backup_copy(backup_id), {
            "id": backup_id, "local_copy_matches": True, "template_count": 1, "cloud_sync": "unknown"})
        original = copy.read_bytes()
        copy.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, "eşleşmiyor"):
            self.target.verify_backup_copy(backup_id)
        copy.write_bytes(original)
        copy_template = self.target._template_backup_path(copy) / "custom.xlsx"
        copy_template.write_bytes(b"templatE")
        with self.assertRaisesRegex(ValueError, "şablon içeriği"):
            self.target.verify_backup_copy(backup_id)
        copy_template.write_bytes(b"template")
        original_verify = self.target._verify_backup_file
        def concurrent_change(path):
            original_verify(path)
            copy.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with patch.object(self.target, "_verify_backup_file", side_effect=concurrent_change):
            with self.assertRaisesRegex(ValueError, "karşılaştırma sırasında değişti"):
                self.target.verify_backup_copy(backup_id)
        copy.unlink()
        os.link(source, copy)
        with self.assertRaisesRegex(ValueError, "aynı dosyayı"):
            self.target.verify_backup_copy(backup_id)
        self.assertTrue(source.is_file())

    def test_existing_backup_mirror_copy_reports_low_space(self):
        backup = self.target.create_backup("manual")
        mirror = self.root / "mirror-setting"
        with patch("storage.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            result = self.target.save_backup_mirror_folder(str(mirror))

        self.assertEqual(result, {"folder": str(mirror), "copied": 0, "failed": 1})
        self.assertTrue(self.target._backup_path(backup["id"]).is_file())
        self.assertFalse((mirror / backup["id"]).exists())

    def test_encrypted_backup_and_restore_preflight_temporary_disk_space(self):
        passphrase = "synthetic-backup-passphrase"
        usage = SimpleNamespace(total=1024, used=1024, free=0)
        with patch("storage.shutil.disk_usage", return_value=usage) as disk_usage:
            with self.assertRaises(OSError) as failure:
                continuity.create_encrypted_database_backup(self.source, passphrase)
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        disk_usage.assert_called_once_with(Path(tempfile.gettempdir()))

        envelope, _ = continuity.create_encrypted_database_backup(self.source, passphrase)
        output = self.root / "decrypted.sqlite3"
        with patch("storage.shutil.disk_usage", return_value=usage) as disk_usage:
            with self.assertRaises(OSError) as failure:
                continuity.decrypt_database_file(envelope, passphrase, output)
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        disk_usage.assert_called_once_with(output.parent)
        self.assertFalse(output.exists())

    def test_packages_explicit_mapping_idempotency_and_conflict_decision(self):
        person = self.target.add_person("Test Personel")
        self.save(self.source, self.schedule(self.person["id"]))
        package = continuity.export_package(self.source, self.month)
        matching = continuity.matching(self.target, package)
        self.assertEqual(matching["matching"][0]["candidates"][0]["id"], person["id"])
        with self.assertRaises(ValueError):
            continuity.package_preview(self.target, package, {})
        preview = continuity.package_preview(self.target, package, {str(self.person["id"]): person["id"]})
        continuity.package_apply(self.target, preview["preview_id"], {}, True)
        self.assertEqual(self.target.schedule_month(self.month)["entries"][0]["days"]["2026-03-02"]["start"], "08:00")
        with self.assertRaises(ValueError):
            continuity.package_preview(self.target, package, {str(self.person["id"]): person["id"]})
        returned = continuity.export_package(self.target, self.month, package["id"])
        returned["current"]["schedule"][0]["days"]["2026-03-02"]["start"] = "10:00"
        self.save(self.source, self.schedule(self.person["id"], start="09:00", end="17:00"))
        preview = continuity.package_preview(self.source, returned, {str(person["id"]): self.person["id"]})
        self.assertEqual(preview["conflicts"], 1)
        with self.assertRaises(ValueError):
            continuity.package_apply(self.source, preview["preview_id"], {}, True)
        choices = {item["key"]: "local" for item in preview["changes"] if item["conflict"]}
        continuity.package_apply(self.source, preview["preview_id"], choices, True)
        self.assertEqual(self.source.schedule_month(self.month)["entries"][0]["days"]["2026-03-02"]["start"], "09:00")

    def test_encrypted_package_round_trip_wrong_passphrase_and_tampering(self):
        package = continuity.export_package(self.source, self.month)
        encrypted = continuity.encrypt_package(package, "correct horse battery")
        self.assertNotIn(package["people"][0]["name"], repr(encrypted))
        self.assertEqual(continuity.decrypt_package(encrypted, "correct horse battery"), package)
        with self.assertRaisesRegex(ValueError, "Parola yanlış"):
            continuity.decrypt_package(encrypted, "incorrect horse battery")
        damaged = dict(encrypted)
        ciphertext = bytearray(base64.b64decode(damaged["ciphertext"]))
        ciphertext[-1] ^= 1
        damaged["ciphertext"] = base64.b64encode(ciphertext).decode("ascii")
        with self.assertRaisesRegex(ValueError, "Parola yanlış"):
            continuity.decrypt_package(damaged, "correct horse battery")
        self.assertEqual(self.source.people()[0]["name"], "Test Personel")
        with self.assertRaisesRegex(ValueError, "12–1024"):
            continuity.encrypt_package(package, "short")

    def test_encrypted_package_http_api_preserves_legacy_package_input(self):
        package = continuity.export_package(self.source, self.month)
        server = create_server(self.source.path, Path(__file__).resolve().parents[1] / "web")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(3)))
        origin = f"http://127.0.0.1:{server.server_address[1]}"

        def post(path, payload):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            try:
                body = json.dumps(payload).encode("utf-8")
                connection.request("POST", path, body, {
                    "Content-Type": "application/json", "Origin": origin, "Sec-Fetch-Site": "same-origin",
                })
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        status, protected = post("/api/continuity/package/encrypt", {
            "package": package, "passphrase": "correct horse battery",
        })
        self.assertEqual(status, 200, protected)
        status, opened = post("/api/continuity/package/decrypt", {
            "envelope": protected["envelope"], "passphrase": "correct horse battery",
        })
        self.assertEqual(status, 200, opened)
        self.assertEqual(opened["package"], package)
        status, failure = post("/api/continuity/package/decrypt", {
            "envelope": protected["envelope"], "passphrase": "incorrect horse battery",
        })
        self.assertEqual(status, 400)
        self.assertIn("Parola yanlış", failure["error"])
        self.assertEqual(continuity.matching(self.target, package)["month"], self.month)
        self.assertEqual(self.target.people(), [])

    def test_encrypted_full_database_backup_http_round_trip_and_refusal(self):
        self.source.add_person("Snapshot Personel")
        training = ("c" * 32, "2026-03", "2026-03-02", self.person["id"], "MARKET",
                    "09:00", "10:00", "Yedek eğitim", "cancelled", "d" * 64,
                    '{"findings":[]}', "2026-03-01T10:00:00+00:00", "Admin",
                    "2026-03-01T11:00:00+00:00", "Admin")
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO operations_training_plans VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", training,
            )
        import task_points
        point = task_points.create_point(self.source, "Bakım Noktası", "MARKET")
        task_points.create_equipment_outage(self.source, {
            "date": "2026-11-05", "point_id": point["id"],
            "start": "09:00", "end": "10:00", "reason": "Yedek parça bekleniyor",
        })
        import attendance_corrections
        self.source.set_period_locked("2026-10", True, "Synthetic backup test")
        late_pdks = attendance_corrections.queue_late_pdks_import(
            self.source, "2026-10", "late-pdks.csv",
            [{"name": "Snapshot Personel", "date": "2026-10-05", "in": "08:00", "out": "16:00"}],
            {},
        )
        server = create_server(self.source.path, Path(__file__).resolve().parents[1] / "web")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(3)))
        origin = f"http://127.0.0.1:{server.server_address[1]}"
        password = "synthetic-safe-backup-passphrase"

        def post_json(path, payload):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            try:
                body = json.dumps(payload).encode("utf-8")
                connection.request("POST", path, body, {
                    "Content-Type": "application/json", "Origin": origin, "Sec-Fetch-Site": "same-origin",
                })
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        def post_backup(path, content, preview_id="", passphrase=password, confirm=False):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            headers = {
                "Content-Type": "application/octet-stream", "Origin": origin,
                "Sec-Fetch-Site": "same-origin",
                "X-VP-Backup-Passphrase": base64.b64encode(passphrase.encode("utf-8")).decode("ascii"),
            }
            if preview_id:
                headers["X-VP-Backup-Preview"] = preview_id
            if confirm:
                headers["X-VP-Confirm-Restore"] = "yes"
            try:
                connection.request("POST", path, content, headers)
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        status, envelope = post_json("/api/continuity/database-backup/export", {"passphrase": password})
        self.assertEqual(status, 200)
        self.assertTrue(envelope.startswith(continuity._DATABASE_BACKUP_MAGIC))
        before_bad_restore = self.source.people()
        status, failure = post_backup(
            "/api/continuity/database-backup/preview", envelope, passphrase="incorrect-synthetic-password",
        )
        self.assertEqual(status, 400)
        self.assertIn("Parola yanlış", json.loads(failure)["error"])
        self.assertEqual(self.source.people(), before_bad_restore)

        status, preview_body = post_backup(
            "/api/continuity/database-backup/preview", envelope[:-1] + bytes([envelope[-1] ^ 1]),
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.source.people(), before_bad_restore)

        status, preview_body = post_backup("/api/continuity/database-backup/preview", envelope)
        self.assertEqual(status, 200, preview_body)
        preview = json.loads(preview_body)
        self.assertEqual(preview["metadata"]["row_counts"]["employees"], 2)
        self.assertEqual(preview["metadata"]["row_counts"]["late_pdks_imports"], 1)
        self.source.add_person("Daha Sonra Eklenen")
        current_people = self.source.people()
        status, failure = post_backup(
            "/api/continuity/database-backup/restore", envelope, preview["preview_id"], confirm=True,
        )
        self.assertEqual(status, 400)
        self.assertIn("değişti", json.loads(failure)["error"])
        self.assertEqual(self.source.people(), current_people)

        status, preview_body = post_backup("/api/continuity/database-backup/preview", envelope)
        self.assertEqual(status, 200)
        preview = json.loads(preview_body)
        status, restored_body = post_backup(
            "/api/continuity/database-backup/restore", envelope, preview["preview_id"], confirm=True,
        )
        self.assertEqual(status, 200, restored_body)
        restored = json.loads(restored_body)
        self.assertEqual(restored["restored"]["row_counts"]["employees"], 2)
        self.assertEqual(restored["restored"]["row_counts"]["late_pdks_imports"], 1)
        self.assertEqual([person["name"] for person in self.source.people()], ["Snapshot Personel", "Test Personel"])
        restored_late_pdks = attendance_corrections.late_pdks_import_details(self.source, late_pdks["queue_id"])
        self.assertEqual(restored_late_pdks["records"][0]["name"], "Snapshot Personel")
        restored_outage = task_points.list_day(self.source, "2026-11-05")["outages"][0]
        self.assertEqual(restored_outage["reason"], "Yedek parça bekleniyor")
        self.assertEqual(restored_outage["status"], "active")
        self.assertEqual(tuple(self.source.connection.execute(
            "SELECT * FROM operations_training_plans").fetchone()), training)
        self.assertTrue(restored["safety_backup"]["id"])

    def test_newer_database_schema_is_refused_without_modifying_database(self):
        path = self.root / "future-schema.sqlite3"
        connection = sqlite3.connect(path)
        try:
            connection.execute("CREATE TABLE future_schema_marker (value TEXT)")
            connection.execute("INSERT INTO future_schema_marker VALUES ('preserve')")
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(path)
        connection = sqlite3.connect(path)
        try:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION + 1)
            self.assertEqual(connection.execute("SELECT value FROM future_schema_marker").fetchone()[0], "preserve")
        finally:
            connection.close()

    def test_encrypted_legacy_schema_backup_restores_and_migrates_forward(self):
        legacy_path = self.root / "legacy-schema.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.executescript("""
                CREATE TABLE employees (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE schedule_months (
                    period TEXT PRIMARY KEY, payload TEXT NOT NULL, revision TEXT NOT NULL
                );
                CREATE TABLE attendance_months (
                    period TEXT PRIMARY KEY, payload TEXT NOT NULL, revision TEXT NOT NULL
                );
                CREATE TABLE app_settings (name TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE attendance_events (
                    id TEXT PRIMARY KEY, employee_id INTEGER NOT NULL REFERENCES employees(id),
                    kind TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
                    document TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                INSERT INTO employees(name, active) VALUES ('Test Personel', 1);
                PRAGMA user_version=0;
            """)
        finally:
            connection.close()
        envelope = continuity.encrypt_database_file(
            legacy_path, "synthetic-legacy-backup-passphrase",
        )
        snapshot = self.root / "legacy-decrypted.sqlite3"
        restored = continuity.decrypt_database_file(
            envelope, "synthetic-legacy-backup-passphrase", snapshot,
        )
        self.assertEqual(restored["schema_version"], 0)

        backup_id = "manual-20260410T080000Z-abcdef12.sqlite3"
        self.target.backup_directory.mkdir(parents=True, exist_ok=True)
        backup_path = self.target._backup_path(backup_id)
        backup_path.write_bytes(snapshot.read_bytes())
        try:
            result = self.target.restore_backup(backup_id)
        finally:
            backup_path.unlink(missing_ok=True)
        self.assertTrue(result["safety_backup"]["id"])
        self.assertEqual([person["name"] for person in self.target.people()], ["Test Personel"])
        self.assertEqual(
            self.target.connection.execute("PRAGMA user_version").fetchone()[0],
            SCHEMA_VERSION,
        )

    def test_package_attendance_remap_and_unknown_person_rejected(self):
        unused = self.target.add_person("Başka Personel")
        person = self.target.add_person("Test Personel")
        with self.source.connection:
            self.source.connection.execute(
                "INSERT INTO attendance_months VALUES (?,?,?)", (
                    self.month, json.dumps({"overrides": {"2026-03-02": {str(self.person["id"]): "R"}},
                                            "deductions": {}, "overtime": {}, "roster": {"added": [self.person["id"]]}}),
                    "attendance-source",
                ),
            )
        package = continuity.export_package(self.source, self.month)
        preview = continuity.package_preview(self.target, package, {str(self.person["id"]): person["id"]})
        continuity.package_apply(self.target, preview["preview_id"], {}, True)
        self.assertEqual(self.target.attendance_month(self.month)["overrides"], {"2026-03-02": {str(person["id"]): "R"}})
        self.assertEqual(self.target.attendance_month(self.month)["roster"]["added"], [person["id"]])
        self.assertNotEqual(person["id"], unused["id"])
        corrupt = copy.deepcopy(package)
        corrupt["current"]["attendance"]["overrides"]["2026-03-02"]["99999"] = "X"
        with self.assertRaises(ValueError):
            continuity.matching(self.target, corrupt)

    def test_package_row_deletion_is_reviewed_and_newer_target_is_preserved(self):
        person = self.target.add_person("Test Personel")
        self.save(self.source, self.schedule(self.person["id"]))
        package = continuity.export_package(self.source, self.month)
        preview = continuity.package_preview(self.target, package, {str(self.person["id"]): person["id"]})
        continuity.package_apply(self.target, preview["preview_id"], {}, True)
        returned = continuity.export_package(self.target, self.month, package["id"])
        returned["current"]["schedule"] = []
        preview = continuity.package_preview(self.source, returned, {str(person["id"]): self.person["id"]})
        self.assertTrue(any(item["cell"][0] == "row" and item["after"] is None for item in preview["changes"]))
        continuity.package_apply(self.source, preview["preview_id"], {}, True)
        self.assertEqual(self.source.schedule_month(self.month)["entries"], [])

    def test_duplicate_registry_review_never_merges_people(self):
        first = self.target.add_person("Birinci Kişi")
        second = self.target.add_person("İkinci Kişi")
        self.target.save_employee_profile(first["id"], {"payroll_code": "S-001"})
        self.target.save_employee_profile(first["id"], {"home_section": "MARKET", "skills": ["Kasa"]})
        self.target.save_employee_profile(second["id"], {
            "payroll_code": "S-001", "home_section": "MARKET", "skills": ["Kasa"],
        })
        review = continuity.duplicate_review(self.target)
        self.assertEqual(len(review["groups"]), 1)
        self.assertEqual(review["groups"][0]["kind"], "registry")
        self.assertEqual(review["groups"][0]["people"][0]["section"], "MARKET")
        decision = continuity.record_identity_decision(self.target, {
            "employee_id": first["id"], "candidate_id": second["id"],
            "decision": "same", "reason": "Sicil ve görev bilgisi doğrulandı.",
        })
        self.assertEqual(decision["decision"], "same")
        self.assertEqual(decision["employee_registry"], "S-001")
        self.assertEqual(continuity.duplicate_review(self.target)["history"][0]["reason"],
                         "Sicil ve görev bilgisi doğrulandı.")
        self.assertEqual(len(self.target.people()), 2)

    def test_pdks_invalid_source_container_rejected_by_shared_checks(self):
        for invalid in (None, [], "", 0):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "kaynak listesi geçersiz"):
                    controls.validate_pdks_source_capacity(invalid, self.month)
                with self.assertRaisesRegex(ValueError, "kaynak listesi geçersiz"):
                    controls.pdks_source_count(invalid, self.month)

    def test_pdks_requires_explicit_matching_and_never_changes_payroll(self):
        self.assertEqual(controls.pdks_source_count({"2026-03": {"records": "bozuk"}}, "2026-03"), (True, None))
        self.assertEqual(controls.pdks_source_count({}, "2026-03"), (False, None))
        person = self.target.add_person("Test Personel")
        content = base64.b64encode(
            "Ad Soyad;Tarih;Giriş;Çıkış\nCihaz Personeli;02.03.2026;08:00;16:00\n".encode("utf-8-sig")
        ).decode("ascii")
        matching = continuity.pdks_preview(self.target, self.month, "pdks.csv", content, {})
        self.assertEqual(len(matching["matching"]), 1)
        preview = continuity.pdks_preview(
            self.target, self.month, "pdks.csv", content, {"Cihaz Personeli": person["id"]},
        )
        before = self.target.attendance_month(self.month)
        continuity.pdks_apply(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.attendance_month(self.month), before)
        saved_records = self.target._setting("pdks_records", {})[self.month]["records"]
        self.assertEqual(saved_records[0]["name"], "Test Personel")
        self.assertEqual(saved_records[0]["source_name"], "Cihaz Personeli")
        details = self.target.change_history(action="pdks.matched_import")[0]["details"]
        self.assertEqual((details["previous_source"], details["previous_records"], details["records"]),
                         (False, None, 1))

        repeated = continuity.pdks_preview(
            self.target, self.month, "pdks.csv", content, {"Cihaz Personeli": person["id"]},
        )
        continuity.pdks_apply(self.target, repeated["preview_id"], True)
        self.assertEqual(self.target._setting("pdks_records", {})[self.month]["records"], saved_records)
        self.assertEqual(self.target.attendance_month(self.month), before)
        details = self.target.change_history(action="pdks.matched_import")[0]["details"]
        self.assertEqual((details["previous_source"], details["previous_records"], details["records"]),
                         (True, 1, 1))

        pending = continuity.pdks_preview(
            self.target, self.month, "pdks.csv", content, {"Cihaz Personeli": person["id"]},
        )
        with patch.object(self.target, "record_change", side_effect=RuntimeError("geçmiş yazma hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş yazma hatası"):
                continuity.pdks_apply(self.target, pending["preview_id"], True)
        self.assertEqual(self.target._setting("pdks_records", {})[self.month]["records"], saved_records)
        self.assertEqual(len(self.target.change_history(action="pdks.matched_import")), 2)

    def test_pdks_source_name_matching_javascript_prototype_key(self):
        person = self.target.add_person("Test Personel")
        content = base64.b64encode(
            "Ad Soyad;Tarih;Giriş;Çıkış\n__proto__;02.03.2026;08:00;16:00\n".encode("utf-8-sig")
        ).decode("ascii")
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content, {"__proto__": person["id"]})
        continuity.pdks_apply(self.target, preview["preview_id"], True)
        records = self.target._setting("pdks_records", {})[self.month]["records"]
        self.assertEqual(records[0]["source_name"], "__proto__")
        self.assertEqual(records[0]["employee_id"], person["id"])

    def test_pdks_workbook_read_stops_at_record_limit(self):
        closed = []

        class Sheet:
            def iter_rows(self, *, values_only):
                if values_only is not True:
                    raise AssertionError("Expected values only")
                for index in range(controls.PDKS_MAX_RECORDS + 22):
                    if index == controls.PDKS_MAX_RECORDS + 21:
                        raise AssertionError("Reader consumed more than the limit and sentinel")
                    yield (index,)

        class Workbook:
            worksheets = [Sheet()]

            def close(self):
                closed.append(True)

        with patch("controls.load_workbook", return_value=Workbook()):
            with self.assertRaisesRegex(ValueError, "satır sınırını aşıyor"):
                controls._table_rows("pdks.xlsx", b"workbook")
        self.assertEqual(closed, [True])

    def test_pdks_csv_rejects_excess_rows_instead_of_truncating(self):
        source = "".join(f"{index};value\n" for index in range(controls.PDKS_MAX_RECORDS + 20))
        rows = controls._table_rows("pdks.csv", source.encode("utf-8"))
        self.assertEqual(len(rows), controls.PDKS_MAX_RECORDS + 20)
        self.assertEqual(rows[0], ["0", "value"])
        self.assertEqual(rows[-1], [str(controls.PDKS_MAX_RECORDS + 19), "value"])
        with self.assertRaisesRegex(ValueError, "satır sınırını aşıyor"):
            controls._table_rows("pdks.csv", (source + "extra;value\n").encode("utf-8"))

    def test_pdks_rejects_unsupported_csv_encoding_without_changing_records(self):
        before = self.target._setting("pdks_records", {})
        content = base64.b64encode(b"Ad Soyad;Tarih;Giris;Cikis\n\x81;02.03.2026;08:00;16:00\n").decode("ascii")
        with self.assertRaisesRegex(ValueError, "UTF-8.*Windows-1254"):
            continuity.pdks_preview(self.target, self.month, "pdks.csv", content, {})
        self.assertEqual(self.target._setting("pdks_records", {}), before)

    def test_pdks_accepts_supported_csv_encodings(self):
        source = "Ad Soyad;Tarih;Giriş;Çıkış\nÇağla Şen;02.03.2026;08:00;16:00\n"
        for encoding in ("utf-8-sig", "cp1254"):
            with self.subTest(encoding=encoding):
                records = controls.parse_pdks("pdks.csv", source.encode(encoding))
                self.assertEqual(records[0]["name"], "Çağla Şen")

    def test_pdks_ignores_only_empty_data_rows(self):
        source = ("Ad Soyad;Tarih;Giriş;Çıkış\n"
                  "Çağla Şen;02.03.2026;08:00;16:00\n"
                  ";;;\n \n")
        records = controls.parse_pdks("pdks.csv", source.encode("utf-8"))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["name"], "Çağla Şen")

    def test_pdks_retains_source_names_per_day(self):
        person = self.target.add_person("Ayşe Yılmaz")
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\n"
            "AYŞE YILMAZ;02.03.2026;08:00;16:00\n"
            "Ayşe Yılmaz;03.03.2026;09:00;17:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content, {
            "AYŞE YILMAZ": person["id"], "Ayşe Yılmaz": person["id"],
        })
        self.assertEqual({row["date"]: row["source_name"] for row in preview["records"]}, {
            "2026-03-02": "AYŞE YILMAZ", "2026-03-03": "Ayşe Yılmaz",
        })

    def test_pdks_case_variants_in_same_day_are_not_distinct_sources(self):
        content = (
            "Ad Soyad;Tarih;Giriş;Çıkış\n"
            "DENIZ KAYA;02.03.2026;08:00;16:00\n"
            "Deniz Kaya;02.03.2026;09:00;17:00\n"
        ).encode("utf-8-sig")
        records = controls.parse_pdks("pdks.csv", content)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["name"], "Deniz Kaya")
        self.assertEqual(len(records[0]["pairings"]), 2)

    def test_pdks_explicit_mapping_distinguishes_colliding_names_and_preserves_legacy_safety(self):
        first = self.target.add_person("Ipek Kaya")
        second = self.target.add_person("İpek Kaya")
        content = base64.b64encode(
            ("Ad Soyad;Tarih;Giriş;Çıkış\n"
             "Ipek Kaya;02.03.2026;08:00;16:00\n"
             "İpek Kaya;02.03.2026;09:00;17:00\n").encode("utf-8-sig")
        ).decode("ascii")
        before = (self.target._setting("pdks_records", {}), self.target.attendance_month(self.month))
        matching = continuity.pdks_preview(self.target, self.month, "pdks.csv", content, {})
        self.assertEqual({row["name"] for row in matching["matching"]}, {"Ipek Kaya", "İpek Kaya"})
        with self.assertRaisesRegex(ValueError, "aynı kişi/gün"):
            continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                    {"Ipek Kaya": first["id"], "İpek Kaya": first["id"]})
        self.assertEqual((self.target._setting("pdks_records", {}), self.target.attendance_month(self.month)), before)
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Ipek Kaya": first["id"], "İpek Kaya": second["id"]})
        self.assertEqual({item["employee_id"] for item in preview["comparison"]["items"]},
                         {first["id"], second["id"]})
        continuity.pdks_apply(self.target, preview["preview_id"], True)
        saved = self.target._setting("pdks_records", {})[self.month]["records"]
        self.assertEqual({row["employee_id"]: row["in"] for row in saved},
                         {first["id"]: "08:00", second["id"]: "09:00"})
        self.assertEqual(self.target.attendance_month(self.month), before[1])
        with self.assertRaisesRegex(ValueError, "birden fazla personelle"):
            controls.pdks_compare(self.month, [], self.target.people(), [{
                "name": "Ipek Kaya", "date": "2026-03-02", "in": "08:00", "out": "16:00",
            }])
        with self.assertRaisesRegex(ValueError, "personel kimliği geçersiz"):
            controls.pdks_compare(self.month, [], self.target.people(), [{
                "employee_id": 999999, "name": "Ipek Kaya", "date": "2026-03-02", "in": "08:00", "out": "16:00",
            }])
        controls.pdks_compare(self.month, [], self.target.people(), [{
            "name": "Ipek Kaya", "date": "2026-04-02", "in": "08:00", "out": "16:00",
        }])

    def test_pdks_health_reads_raw_rows_before_grouping_without_changing_registers(self):
        ada = self.target.add_person("Ada Deneme")
        bora = self.target.add_person("Bora Deneme")
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\n"
            "Cihaz Ada;02.03.2026;22:00;00:00\n"
            "Cihaz Ada;02.03.2026;22:00;00:00\n"
            "Cihaz Ada;03.03.2026;08:00;\n"
            "Cihaz Bora;03.03.2026;;17:00\n"
            "Cihaz Bora;01.04.2026;08:00;\n"
        ).encode("utf-8-sig")).decode("ascii")
        before = (self.target.attendance_month(self.month), self.target.schedule_month(self.month))
        matching = continuity.pdks_preview(self.target, self.month, "pdks.csv", content, {})
        health = matching["source_health"]
        self.assertEqual(health["counts"], {"duplicate": 1, "missing": 2, "midnight": 2})
        self.assertEqual(health["missing_clusters"], [{"date": "2026-03-03", "people": 2}])
        self.assertEqual(next(row for row in health["findings"] if row["kind"] == "duplicate")["row"], 3)
        self.assertEqual(self.target._setting("pdks_records", {}), {})
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Cihaz Ada": ada["id"], "Cihaz Bora": bora["id"]})
        self.assertEqual(len(preview["records"]), 3)
        self.assertEqual(next(row for row in preview["records"] if row["name"] == "Ada Deneme"
                              and row["date"] == "2026-03-03")["out"], "")
        continuity.pdks_apply(self.target, preview["preview_id"], True)
        self.assertEqual(self.target._setting("pdks_records", {})[self.month]["source_health"], health)
        self.assertEqual((self.target.attendance_month(self.month), self.target.schedule_month(self.month)), before)

    def test_pdks_mapping_cannot_apply_or_queue_after_employee_is_deleted(self):
        for locked, month in ((False, "2026-03"), (True, "2026-04")):
            with self.subTest(locked=locked):
                person = self.target.add_person("Silinecek " + month)
                self.target.set_period_locked(month, locked)
                content = base64.b64encode(
                    f"Ad Soyad;Tarih;Giriş;Çıkış\nCihaz;{month}-02;08:00;16:00\n".encode("utf-8-sig")
                ).decode("ascii")
                preview = continuity.pdks_preview(self.target, month, "pdks.csv", content, {"Cihaz": person["id"]})
                self.target.delete_person(person["id"])
                with self.assertRaisesRegex(ValueError, "hedef kayıtlar değişti"):
                    continuity.pdks_apply(self.target, preview["preview_id"], True)
                self.assertNotIn(month, self.target._setting("pdks_records", {}))
                self.assertEqual(self.target.connection.execute(
                    "SELECT COUNT(*) FROM late_pdks_imports WHERE month=?", (month,)
                ).fetchone()[0], 0)

    def test_pdks_single_punch_health_does_not_invent_an_exit(self):
        content = base64.b64encode((
            "Ad Soyad;Tarih;Saat\n"
            "Cihaz Ada;02.03.2026;00:00\n"
            "Cihaz Bora;02.03.2026;08:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        people = self.target.add_people(["Ada Deneme", "Bora Deneme"])
        mapping = {"Cihaz Ada": people[0]["id"], "Cihaz Bora": people[1]["id"]}
        result = continuity.pdks_preview(self.target, self.month, "pdks.csv", content, mapping)
        self.assertEqual(result["source_health"]["counts"], {"duplicate": 0, "missing": 2, "midnight": 1})
        self.assertEqual([row["out"] for row in result["records"]], ["", ""])

    def test_pdks_multi_punch_timeline_keeps_all_readings_and_leaves_unpaired_exit_empty(self):
        person = self.target.add_person("Ada Deneme")
        content = base64.b64encode((
            "Ad Soyad;Tarih;Saat\n"
            "Cihaz Ada;02.03.2026;08:00\n"
            "Cihaz Ada;02.03.2026;12:00\n"
            "Cihaz Ada;02.03.2026;13:00\n"
            "Cihaz Ada;02.03.2026;17:00\n"
            "Cihaz Ada;02.03.2026;18:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        before = (self.target.attendance_month(self.month), self.target.schedule_month(self.month))
        preview = continuity.pdks_preview(
            self.target, self.month, "pdks.csv", content, {"Cihaz Ada": person["id"]},
        )
        record = preview["records"][0]
        self.assertEqual(
            [item["time"] for item in record["punches"]],
            ["08:00", "12:00", "13:00", "17:00", "18:00"],
        )
        self.assertEqual([item["row"] for item in record["punches"]], [2, 3, 4, 5, 6])
        self.assertEqual(
            [(item["in"], item["out"]) for item in record["pairings"]],
            [("08:00", "12:00"), ("13:00", "17:00"), ("18:00", "")],
        )
        self.assertEqual(record["pairings"][-1]["rows"], [6])
        self.assertEqual((self.target.attendance_month(self.month), self.target.schedule_month(self.month)), before)
        continuity.pdks_apply(self.target, preview["preview_id"], True)
        saved = self.target._setting("pdks_records", {})[self.month]["records"][0]
        self.assertEqual(saved["punches"], record["punches"])
        self.assertEqual(saved["pairings"], record["pairings"])

    def test_pdks_pair_selection_preview_preserves_source_and_invalidates_old_preview(self):
        person = self.target.add_person("Ada Deneme")
        self.save(self.target, self.schedule(person["id"]))
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\n"
            "Cihaz Ada;02.03.2026;08:00;16:00\n"
            "Cihaz Ada;02.03.2026;09:30;15:00\n"
            "Cihaz Ada;02.03.2026;12:00;\n"
        ).encode("utf-8-sig")).decode("ascii")
        before = (self.target.attendance_month(self.month), self.target.schedule_month(self.month),
                  self.target._setting("pdks_records", {}))
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Cihaz Ada": person["id"]})
        token = preview["preview_id"]
        for choices in ({}, {"0": True}, {"0": 3}, {"1": 0}):
            with self.assertRaises(ValueError):
                continuity.pdks_selection_preview(self.target, token, choices)
        selected = continuity.pdks_selection_preview(self.target, token, {"0": 1})
        self.assertNotEqual(token, selected["preview_id"])
        self.assertEqual((selected["records"][0]["in"], selected["records"][0]["out"]), ("09:30", "15:00"))
        self.assertEqual(selected["comparison"]["counts"]["late"], 1)
        self.assertEqual(selected["comparison"]["counts"]["early"], 1)
        self.assertEqual(selected["records"][0]["selected_pairing"], 1)
        self.assertEqual(selected["records"][0]["pairings"], preview["records"][0]["pairings"])
        with self.assertRaises(ValueError):
            continuity.pdks_apply(self.target, token, True)
        self.assertEqual((self.target.attendance_month(self.month), self.target.schedule_month(self.month),
                          self.target._setting("pdks_records", {})), before)
        restored = continuity.pdks_selection_preview(self.target, selected["preview_id"], {"0": "summary"})
        self.assertEqual((restored["records"][0]["in"], restored["records"][0]["out"]), ("08:00", "16:00"))
        self.assertNotIn("selected_pairing", restored["records"][0])
        selected = continuity.pdks_selection_preview(self.target, restored["preview_id"], {"0": 2})
        self.assertEqual(selected["records"][0]["out"], "")
        self.assertEqual(selected["comparison"]["counts"]["missing_exit"], 1)
        continuity.pdks_apply(self.target, selected["preview_id"], True)
        saved = self.target._setting("pdks_records", {})[self.month]["records"][0]
        self.assertEqual(saved, selected["records"][0])
        self.assertEqual((self.target.attendance_month(self.month), self.target.schedule_month(self.month)), before[:2])

    def test_pdks_matched_apply_respects_existing_six_period_limit(self):
        person = self.target.add_person("Ada Deneme")
        initial = {f"2026-{month:02d}": {"file": f"previous-{month}.csv", "records": []}
                   for month in (1, 2, 4, 5, 6, 7)}
        with self.target.connection:
            self.target._write_setting("pdks_records", initial)
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\nCihaz Ada;02.03.2026;08:00;16:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Cihaz Ada": person["id"]})
        with self.assertRaisesRegex(ValueError, "6 dönem"):
            continuity.pdks_apply(self.target, preview["preview_id"], True)
        self.assertEqual(self.target._setting("pdks_records", {}), initial)
        same_month = {**{key: value for key, value in initial.items() if key != "2026-07"},
                      self.month: {"file": "original.csv", "records": []}}
        with self.target.connection:
            self.target._write_setting("pdks_records", same_month)
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Cihaz Ada": person["id"]})
        self.assertTrue(continuity.pdks_apply(self.target, preview["preview_id"], True)["saved"])
        saved = self.target._setting("pdks_records", {})
        self.assertEqual(set(saved), set(same_month))
        self.assertEqual({key: value for key, value in saved.items() if key != self.month},
                         {key: value for key, value in same_month.items() if key != self.month})

    def test_pdks_matched_apply_requires_backup_and_live_authorization(self):
        person = self.target.add_person("Ada Deneme")
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\nCihaz Ada;02.03.2026;08:00;16:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        for locked in (False, True):
            self.target.set_period_locked(self.month, locked)
            preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                              {"Cihaz Ada": person["id"]})
            with self.subTest(locked=locked):
                with patch.object(self.target, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    with self.assertRaisesRegex(OSError, "yedek hatası"):
                        continuity.pdks_apply(self.target, preview["preview_id"], True)
                authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
                with patch.object(self.target, "_backup_before_change") as backup:
                    with self.assertRaisesRegex(ValueError, "yetki değişti"):
                        continuity.pdks_apply(self.target, preview["preview_id"], True, authorize=authorization)
                    backup.assert_called_once()
                self.assertEqual(authorization.call_count, 2)
                self.assertEqual(self.target._setting("pdks_records", {}), {})
                self.assertEqual(self.target.connection.execute(
                    "SELECT COUNT(*) FROM late_pdks_imports").fetchone()[0], 0)

    def test_pdks_pair_selection_rejects_changed_plan_before_apply(self):
        person = self.target.add_person("Ada Deneme")
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\n"
            "Cihaz Ada;02.03.2026;08:00;16:00\n"
            "Cihaz Ada;02.03.2026;10:00;15:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Cihaz Ada": person["id"]})
        selected = continuity.pdks_selection_preview(self.target, preview["preview_id"], {"0": 1})
        self.save(self.target, self.schedule(person["id"]))
        with self.assertRaisesRegex(ValueError, "hedef kayıtlar değişti"):
            continuity.pdks_apply(self.target, selected["preview_id"], True)
        self.assertEqual(self.target._setting("pdks_records", {}), {})

    def test_pdks_locked_queue_rechecks_selection_preview_under_write_lock(self):
        person = self.target.add_person("Ada Deneme")
        self.target.set_period_locked(self.month, True)
        content = base64.b64encode((
            "Ad Soyad;Tarih;Giriş;Çıkış\n"
            "Cihaz Ada;02.03.2026;08:00;16:00\n"
            "Cihaz Ada;02.03.2026;10:00;15:00\n"
        ).encode("utf-8-sig")).decode("ascii")
        preview = continuity.pdks_preview(self.target, self.month, "pdks.csv", content,
                                          {"Cihaz Ada": person["id"]})
        latest = {}
        def rotate_before_lock():
            with Store(self.target.path) as other:
                latest.update(continuity.pdks_selection_preview(other, preview["preview_id"], {"0": 1}))
            return [self.month]
        with patch.object(self.target, "locked_periods", side_effect=rotate_before_lock):
            with self.assertRaisesRegex(ValueError, "Önizleme bulunamadı"):
                continuity.pdks_apply(self.target, preview["preview_id"], True)
        self.assertEqual(self.target.connection.execute(
            "SELECT count(*) FROM late_pdks_imports"
        ).fetchone()[0], 0)
        with patch.object(self.target, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                continuity.pdks_apply(self.target, latest["preview_id"], True)
        self.assertEqual(self.target.connection.execute("SELECT count(*) FROM late_pdks_imports").fetchone()[0], 0)
        queued = continuity.pdks_apply(self.target, latest["preview_id"], True)
        self.assertTrue(queued["queued"])
        row = self.target.connection.execute("SELECT records FROM late_pdks_imports").fetchone()
        self.assertEqual(json.loads(row["records"])[0]["selected_pairing"], 1)
        details = self.target.change_history(action="pdks.late_import_queued")[0]["details"]
        self.assertEqual((details["previous_status"], details["status"], details["records"]),
                         (None, "pending", 1))
        review = {"id": queued["queue_id"], "note": "Kaynak incelendi"}
        with patch.object(self.target, "_backup_before_change", side_effect=OSError("yedek hatası")):
            with self.assertRaisesRegex(OSError, "yedek hatası"):
                continuity.attendance_corrections.review_late_pdks_import(self.target, review)
        authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
        with patch.object(self.target, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki değişti"):
                continuity.attendance_corrections.review_late_pdks_import(self.target, review, authorize=authorization)
            backup.assert_called_once()
        self.assertEqual(authorization.call_count, 2)
        with patch.object(self.target, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                continuity.attendance_corrections.review_late_pdks_import(self.target, review)
        self.assertEqual(self.target.connection.execute(
            "SELECT status FROM late_pdks_imports WHERE id=?", (queued["queue_id"],)
        ).fetchone()[0], "pending")
        continuity.attendance_corrections.review_late_pdks_import(self.target, review)
        details = self.target.change_history(action="pdks.late_import_reviewed")[0]["details"]
        self.assertEqual((details["previous_status"], details["status"]), ("pending", "reviewed"))

    def test_pdks_similar_schedule_offsets_suggest_clock_review_without_changing_punches(self):
        people = [{"id": employee_id, "name": f"Person {employee_id}"} for employee_id in range(1, 4)]
        days = ["2026-03-02", "2026-03-03", "2026-03-04"]
        entries = [
            {"employee_id": employee_id, "days": {
                day: {"kind": "work", "start": "08:00", "end": "16:00"},
            }}
            for employee_id, day in zip(range(1, 4), days)
        ]
        records = [
            {"name": f"Person {employee_id}", "date": day, "in": "08:15", "out": "16:15"}
            for employee_id, day in zip(range(1, 4), days)
        ]
        original_records = [dict(record) for record in records]
        result = controls.pdks_compare(self.month, entries, people, records)
        self.assertEqual(result["clock_drift_review"], {
            "recommended": True,
            "matching_records": 3,
            "approximate_offset_minutes": 15,
            "range_minutes": [15, 15],
        })
        self.assertEqual(records, original_records)

        mixed = [dict(record, **{"in": start, "out": end}) for record, start, end in zip(
            records, ("08:15", "08:45", "09:30"), ("16:15", "16:45", "17:30"),
        )]
        self.assertFalse(controls.pdks_compare(
            self.month, entries, people, mixed,
        )["clock_drift_review"]["recommended"])

        self.assertFalse(controls.pdks_compare(
            self.month, entries[:2], people[:2], records[:2],
        )["clock_drift_review"]["recommended"])


if __name__ == "__main__":
    unittest.main()
