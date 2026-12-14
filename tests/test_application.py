from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import re
import sqlite3
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing, nullcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import BytesIO, StringIO
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch

import server as app_server

from docx import Document
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import main
import ocr_windows
from main import DesktopAPI
from scheduling import (
    ATTENDANCE_CATEGORY_COLORS,
    _css_color,
    _theme_colors,
    calculate_attendance,
)
from server import create_server
from storage import SCHEMA_VERSION, Store


ROOT = Path(__file__).resolve().parents[1]


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server(
            Path(self.temp.name) / "data.sqlite3",
            ROOT / "web",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.temp.cleanup()

    def test_period_lock_history_records_actual_transition_atomically(self):
        with Store(self.server.data_path) as store:
            store.set_period_locked("2026-10", True, "Sentetik")
            store.set_period_locked("2026-10", True)
            store.set_period_locked("2026-10", False)
            history = store.change_history(action="archive.period_lock")
            self.assertEqual(len(history), 2)
            self.assertEqual(
                [(entry["details"]["previous_locked"], entry["details"]["locked"]) for entry in history],
                [(True, False), (False, True)],
            )
            with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                with self.assertRaises(RuntimeError):
                    store.set_period_locked("2026-10", True)
            self.assertNotIn("2026-10", store.locked_periods())
            self.assertEqual(len(store.change_history(action="archive.period_lock")), 2)

    def test_pdks_trend_http_reads_consistent_snapshot_during_schedule_change(self):
        person = self.add_person("Sentetik PDKS")
        month, day = "2026-10", "2026-10-01"
        status, result = self.json_request("/api/schedule", "PUT", {"month": month, "revision": "", "entries": [{
            "row_id": "trend-person", "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
        }]})
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            store.connection.execute("PRAGMA journal_mode=WAL")
            with store.connection:
                store._write_setting("pdks_records", {month: {"file": "synthetic.csv", "records": [
                    {"name": person["name"], "date": day, "in": "08:30", "out": "16:00"},
                ]}})
        original = Store._setting
        changed = []
        def mutate_after_pdks_read(store, name, default):
            value = original(store, name, default)
            if name == "pdks_records" and store.connection.in_transaction and not changed:
                with closing(sqlite3.connect(self.server.data_path)) as other, other:
                    row = other.execute("SELECT payload FROM schedule_months WHERE period=?", (month,)).fetchone()
                    entries = json.loads(row[0])
                    entries[0]["days"][day]["start"] = "10:00"
                    other.execute("UPDATE schedule_months SET payload=?, revision=? WHERE period=?",
                                  (json.dumps(entries), "concurrent-revision", month))
                changed.append(True)
            return value
        with patch.object(Store, "_setting", mutate_after_pdks_read):
            status, report = self.json_request(f"/api/operations/trends?month={month}&months=1")
        self.assertEqual(status, 200, report)
        self.assertEqual(changed, [True])
        comparison = report["pdks_comparisons"][0]
        self.assertEqual((comparison["planned_hours"], comparison["observed_hours"]), (8, 7.5))
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month(month)["entries"][0]["days"][day]["start"], "10:00")

    def test_pdks_trend_http_reports_unreadable_source_without_hiding_other_metrics(self):
        for raw in ('{', '[]', '{"2026-10":"broken"}'):
            with self.subTest(raw=raw):
                with Store(self.server.data_path) as store, store.connection:
                    store.connection.execute(
                        "INSERT INTO app_settings(name,payload) VALUES('pdks_records',?) "
                        "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload", (raw,))
                status, result = self.json_request("/api/operations/trends?month=2026-10&months=1")
                self.assertEqual(status, 200, result)
                self.assertEqual(result["pdks_comparisons"][0]["status"], "error")
                self.assertIn("PDKS kaynak bilgisi okunamıyor", result["report_meta"]["missing_sources"])
                self.assertEqual(len(result["months"]), 1)

    def test_staffing_rule_conflicts_http_requires_admin(self):
        import operations
        self.add_person("Sentetik kontrol")
        with Store(self.server.data_path) as store:
            base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01", "minimum": 1}
            operations.save_rules(store.connection, [
                {**base, "id": "market", "section": "MARKET", "skill": "Kasa"},
                {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Kasa"},
            ])
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        path = "/api/operations/rule-conflicts?month=2026-10"
        status, result, _ = self.cookie_request(path, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual((result["active_people"], result["total"]), (1, 1))
        self.assertEqual((result["skill_total"], result["skill_conflicts"][0]["available"]), (1, 0))
        with Store(self.server.data_path) as store:
            store.add_people(["Sentetik ikinci"])
            operations.save_rules(store.connection, [
                {**base, "id": "market", "section": "MARKET"},
                {**base, "id": "clean", "section": "TEMİZLİK"},
                {**base, "id": "osse", "section": "ÖSSE"},
            ])
        status, result, _ = self.cookie_request(path, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual((result["active_people"], result["total"], result["group_total"]), (2, 0, 1))
        self.assertEqual(result["group_conflicts"][0]["required"], 3)
        with Store(self.server.data_path) as store:
            store.save_employee_profile(store.people()[0]["id"], {"skills": ["Kasa", "Teknik"]})
            operations.save_rules(store.connection, [
                {**base, "id": "market", "section": "MARKET", "skill": "Kasa"},
                {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Teknik"},
            ])
        status, result, _ = self.cookie_request(path, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual((result["total"], result["skill_total"], result["shared_skill_total"]), (0, 0, 1))
        self.assertEqual((result["shared_skill_conflicts"][0]["required"],
                          result["shared_skill_conflicts"][0]["available"]), (2, 1))
        for role in ("viewer", "operator"):
            self.assertEqual(self.cookie_request("/api/users", "PUT",
                {"username": role, "password": "parola1", "role": role}, cookie=admin)[0], 200)
            status, _, cookie = self.cookie_request("/api/auth/login", "POST",
                {"username": role, "password": "parola1"})
            self.assertEqual(status, 200)
            self.assertEqual(self.cookie_request(path, cookie=cookie)[0], 403)
        with Store(self.server.data_path) as store:
            operations.save_rules(store.connection, [{**base, "id": "market", "section": "MARKET", "skill": "Kasa"}])
            with store.connection:
                store._write_setting("employee_profiles", {"1": {"skills": "bozuk"}})
        status, result, _ = self.cookie_request(path, cookie=admin)
        self.assertEqual(status, 400, result)

    def test_disconnect_during_response_does_not_send_a_second_response(self):
        ready, release, logged = threading.Event(), threading.Event(), threading.Event()
        messages = []
        original_handler = self.server.RequestHandlerClass

        class InterruptHandler(original_handler):
            def _send(self, body, content_type, status=200, filename=""):
                ready.set()
                if not release.wait(10):
                    raise TimeoutError("Test client did not disconnect")
                return super()._send(body, content_type, status, filename)

            def log_error(self, format_string, *args):
                messages.append(format_string % args)
                logged.set()

        self.server.RequestHandlerClass = InterruptHandler
        try:
            for method, path, body in (
                ("GET", "/api/archive", b""),
                ("POST", "/api/people", b'{"name":"Synthetic"}'),
            ):
                with self.subTest(method=method):
                    ready.clear()
                    release.clear()
                    logged.clear()
                    messages.clear()
                    client = socket.create_connection(self.server.server_address, timeout=10)
                    try:
                        client.sendall(
                            f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                            + body
                        )
                        self.assertTrue(ready.wait(10), "Response was not reached")
                        client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                        client.close()
                        release.set()
                        self.assertTrue(logged.wait(10), "Disconnected response was not logged")
                        self.assertEqual(len(messages), 1)
                        self.assertIn("response delivery failed", messages[0])
                        self.assertIn("outcome must be checked before retrying", messages[0])
                    finally:
                        release.set()
                        client.close()
                    with Store(self.server.data_path) as store:
                        self.assertEqual(store.technical_error_history(), [])
                        self.assertEqual([person["name"] for person in store.people()],
                                         [] if method == "GET" else ["Synthetic"])
        finally:
            self.server.RequestHandlerClass = original_handler

    def test_internal_connection_error_remains_a_reported_server_error(self):
        with patch.object(app_server.ScheduleRequestHandler, "_dashboard",
                          side_effect=ConnectionError("Synthetic upstream failure")):
            status, failed = self.json_request("/api/dashboard?date=2026-10-01")
        self.assertEqual(status, 500)
        with Store(self.server.data_path) as store:
            event = store.technical_error_history()[0]
        self.assertEqual(event["error_type"], "ConnectionError")
        self.assertEqual(event["operation_id"], failed["operation_id"])

    def test_editing_presence_scopes_access_and_tracks_live_permissions(self):
        route = "/api/schedule/presence"
        notice = {"client": "a" * 32, "month": "2026-10", "editing": True}
        self.assertFalse(self.cookie_request(route, "POST", notice)[1]["available"])
        status, _, first = self.cookie_request("/api/users", "PUT",
            {"username": "Admin1", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        for username, role in (("Admin2", "admin"), ("Viewer", "viewer")):
            status, result, _ = self.cookie_request("/api/users", "PUT",
                {"username": username, "password": "abcdef", "role": role, "confirm_admin": True}, cookie=first)
            self.assertEqual(status, 200, result)
        _, _, second = self.cookie_request("/api/auth/login", "POST",
            {"username": "Admin2", "password": "abcdef"})
        _, _, viewer = self.cookie_request("/api/auth/login", "POST",
            {"username": "Viewer", "password": "abcdef"})
        self.assertEqual(self.cookie_request(route, "POST", notice, cookie=second)[0], 200)
        read = {**notice, "client": "b" * 32, "editing": False}
        self.assertEqual(self.cookie_request(route, "POST", read, cookie=first)[1]["names"], ["Admin2"])
        result = self.cookie_request(route, "POST", read, cookie=viewer)[1]
        self.assertEqual((result["count"], result["names"]), (1, []))
        self.assertEqual(self.cookie_request(route, "POST", {**read, "editing": True}, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(route, "POST", {**read, "month": "2026-11"}, cookie=first)[1]["count"], 0)
        self.assertEqual(self.cookie_request("/api/attendance/presence", "POST", read, cookie=first)[1]["count"], 0)
        self.assertEqual(self.cookie_request("/api/users", "PUT",
            {"username": "Admin2", "password": "", "role": "viewer"}, cookie=first)[0], 200)
        self.assertEqual(self.cookie_request(route, "POST", read, cookie=first)[1]["count"], 0)
        self.assertEqual(self.cookie_request(route, "POST", notice, cookie=second)[0], 403)
        self.assertEqual(self.cookie_request("/api/auth/logout", "POST", {}, cookie=second)[0], 200)
        self.assertEqual(self.cookie_request(route, "POST", read, cookie=second)[0], 401)

    def test_personnel_view_column_widths_are_validated_without_losing_settings(self):
        view = {"name": "Liste", "filters": {"status": "active"},
                "columns": ["phone", "title"], "widths": {"phone": 240, "title": 80}}
        status, result = self.json_request("/api/ui-settings", "PUT", {"personnel_views": [view]})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["personnel_views"], [view])
        for widths in ({"phone": 79}, {"title": 601}, {"phone": True}, {"phone": "240"}, {"unknown": 100}, []):
            with self.subTest(widths=widths):
                status, _ = self.json_request("/api/ui-settings", "PUT", {"personnel_views": [{**view, "widths": widths}]})
                self.assertEqual(status, 400)
                self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["personnel_views"], [view])
        legacy = {key: value for key, value in view.items() if key != "widths"}
        self.assertEqual(self.json_request("/api/ui-settings", "PUT", {"personnel_views": [legacy]})[1]
                         ["settings"]["personnel_views"], [legacy])

    def test_personnel_views_are_scoped_and_reject_stale_writes(self):
        legacy = {"name": "Ortak eski", "filters": {}, "columns": ["title"]}
        self.assertEqual(self.json_request("/api/ui-settings", "PUT", {"personnel_views": [legacy]})[0], 200)
        route = "/api/personnel-views"
        local = self.json_request(route)[1]
        self.assertEqual(local["views"], [legacy])
        self.assertEqual(self.json_request(route, "PUT", {"views": [], "revision": local["revision"]})[0], 200)
        self.assertEqual(self.json_request(route, "PUT", {"views": [legacy], "revision": local["revision"]})[0], 400)
        revision = self.json_request(route)[1]["revision"]
        barrier = threading.Barrier(2)
        outcomes = []
        def write_view(name):
            barrier.wait(timeout=5)
            outcomes.append(self.json_request(route, "PUT", {
                "views": [{**legacy, "name": name}], "revision": revision})[0])
        threads = [threading.Thread(target=write_view, args=(name,)) for name in ("A", "B")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(sorted(outcomes), [200, 400])
        status, _, first = self.cookie_request("/api/users", "PUT",
            {"username": "Admin1", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        status, created, _ = self.cookie_request("/api/users", "PUT",
            {"username": "Admin2", "password": "abcdef", "role": "admin", "confirm_admin": True}, cookie=first)
        self.assertEqual(status, 200, created)
        status, _, second = self.cookie_request("/api/auth/login", "POST",
            {"username": "Admin2", "password": "abcdef"})
        self.assertEqual(status, 200)
        _, before_first, _ = self.cookie_request(route, cookie=first)
        _, before_second, _ = self.cookie_request(route, cookie=second)
        self.assertEqual(before_first["views"], [legacy])
        own = {**legacy, "name": "Birinci"}
        status, saved, _ = self.cookie_request(route, "PUT",
            {"views": [own], "revision": before_first["revision"]}, cookie=first)
        self.assertEqual(status, 200, saved)
        self.assertEqual(self.cookie_request(route, cookie=second)[1]["views"], [legacy])
        self.assertEqual(self.cookie_request(route, "PUT",
            {"views": [], "revision": before_first["revision"]}, cookie=first)[0], 400)
        status, _, _ = self.cookie_request("/api/users", "PUT",
            {"username": "Admin1", "password": "newpass", "role": "admin"}, cookie=first)
        self.assertEqual(status, 200)
        self.assertEqual(self.cookie_request(route, cookie=first)[1]["views"], [own])
        second_own = {**legacy, "name": "İkinci"}
        self.assertEqual(self.cookie_request(route, "PUT",
            {"views": [second_own], "revision": before_second["revision"]}, cookie=second)[0], 200)
        old_token = second.split("=", 1)[1]
        stale_session = dict(self.server.sessions[old_token])
        self.assertEqual(self.cookie_request("/api/users/delete", "POST", {"username": "Admin2"}, cookie=first)[0], 200)
        self.assertEqual(self.cookie_request("/api/users", "PUT",
            {"username": "Admin2", "password": "abcdef", "role": "admin", "confirm_admin": True}, cookie=first)[0], 200)
        self.server.sessions[old_token] = stale_session
        self.assertIsNone(self.cookie_request("/api/auth/status", cookie=second)[1]["user"])
        self.server.sessions[old_token] = stale_session
        self.assertEqual(self.cookie_request("/api/people", cookie=second)[0], 401)
        self.server.sessions[old_token] = stale_session
        self.assertEqual(self.cookie_request(route, cookie=second)[0], 401)
        _, _, replacement = self.cookie_request("/api/auth/login", "POST",
            {"username": "Admin2", "password": "abcdef"})
        self.assertEqual(self.cookie_request(route, cookie=replacement)[1]["views"], [legacy])
        self.assertEqual(self.cookie_request(route, cookie=first)[1]["views"], [own])
        self.assertEqual(self.cookie_request("/api/users", "PUT",
            {"username": "Operator", "password": "abcdef", "role": "operator"}, cookie=first)[0], 200)
        _, _, operator = self.cookie_request("/api/auth/login", "POST",
            {"username": "Operator", "password": "abcdef"})
        self.assertEqual(self.cookie_request(route, cookie=operator)[0], 403)
        self.assertEqual(self.cookie_request("/api/access/permissions", "PUT",
            {"username": "Operator", "permissions": ["documents"], "confirm_sensitive": True}, cookie=first)[0], 200)
        operator_views = self.cookie_request(route, cookie=operator)[1]
        self.assertEqual(self.cookie_request(route, "PUT",
            {"views": [second_own], "revision": operator_views["revision"]}, cookie=operator)[0], 200)
        import personnel_views
        stale_operator = Store(self.server.data_path)
        stale_operator.actor = "Operator"
        operator_record = next(item for item in stale_operator._user_records() if item["username"] == "Operator")
        stale_operator.personnel_view_guard = personnel_views.account_guard(operator_record)
        self.assertEqual(self.cookie_request("/api/access/permissions", "PUT",
            {"username": "Operator", "permissions": [], "confirm_sensitive": False}, cookie=first)[0], 200)
        self.assertEqual(self.cookie_request(route, cookie=operator)[0], 403)
        with stale_operator:
            with self.assertRaisesRegex(ValueError, "yetkisi"):
                personnel_views.save(stale_operator, {"views": [], "revision": operator_views["revision"]})
        self.assertNotEqual(self.cookie_request(route, "PUT",
            {"views": [], "revision": saved["revision"]}, cookie=first,
            headers={"Origin": "https://invalid.example"})[0], 200)
        import data_continuity
        self.assertTrue(data_continuity._safe_setting(personnel_views.PREFIX + "local"))
        self.assertFalse(data_continuity._safe_setting(personnel_views.PREFIX + "a" * 32))
        with Store(self.server.data_path) as stale:
            stale.actor = "Admin1"
            record = next(item for item in stale._user_records() if item["username"] == "Admin1")
            stale.personnel_view_guard = personnel_views.account_guard(record)
            with Store(self.server.data_path) as concurrent:
                concurrent.save_user("Admin1", "anotherpass", "admin")
            with self.assertRaisesRegex(ValueError, "hesabı değişti"):
                personnel_views.save(stale, {"views": [], "revision": saved["revision"]})
        self.assertEqual(self.cookie_request(route, cookie=first)[0], 401)
        _, _, first = self.cookie_request("/api/auth/login", "POST",
            {"username": "Admin1", "password": "anotherpass"})
        self.assertEqual(self.cookie_request(route, cookie=first)[1]["views"], [own])
        with Store(self.server.data_path) as corrupt, corrupt.connection:
            account = next(item for item in corrupt._user_records() if item["username"] == "Admin1")
            corrupt.connection.execute("DELETE FROM app_settings WHERE name=?",
                (personnel_views.PREFIX + account["personnel_view_scope"],))
        status, failure, _ = self.cookie_request(route, cookie=first)
        self.assertEqual(status, 400)
        self.assertIn("bulunamadı", failure["error"])

    def test_history_action_filter_treats_wildcards_as_literals(self):
        with Store(self.server.data_path) as store:
            store.record_change("linked_leave.create", "İzin")
            store.record_change("linkedXleave.create", "Başka")
            store.record_change("literal%.create", "Yüzde")
            store.record_change(r"literal\path.create", "Ters eğik çizgi")
            self.assertEqual([row["action"] for row in store.change_history(action="linked_leave.")],
                             ["linked_leave.create"])
            self.assertEqual([row["action"] for row in store.change_history(action="literal%")],
                             ["literal%.create"])
            self.assertEqual([row["action"] for row in store.change_history(action="literal\\")],
                             [r"literal\path.create"])

    def test_user_role_history_records_changes_without_passwords(self):
        labels = self.json_request("/api/history?limit=1")[1]["permission_labels"]
        self.assertEqual(labels["attendance.write"], "Puantaj düzenleme")
        with Store(self.server.data_path) as store:
            store.save_user("Admin", "abcdef", "admin")
            store.save_user("Other", "abcdef", "viewer")
            store.save_user("Other", "", "operator")
            store.save_user("Other", "yeniParola", "operator")
            self.assertIsNone(store.authenticate("Other", "abcdef"))
            self.assertIsNotNone(store.authenticate("Other", "yeniParola"))
            store.delete_user("Other")
            history = store.change_history(action="settings.users")
            self.assertEqual([item["details"] for item in reversed(history)], [
                {"previous_role": None, "role": "admin"},
                {"previous_role": None, "role": "viewer"},
                {"previous_role": "viewer", "role": "operator"},
                {"previous_role": "operator", "role": "operator", "password_updated": True},
                {"previous_role": "operator", "role": None},
            ])
            self.assertNotIn("abcdef", str(history))
            self.assertNotIn("yeniParola", str(history))
            self.assertNotIn("salt", str(history))
            self.assertNotIn("hash", str(history))
            from unittest.mock import patch
            with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                with self.assertRaises(RuntimeError):
                    store.save_user("Other", "abcdef", "viewer")
            self.assertEqual([user["username"] for user in store.users()], ["Admin"])

    def test_invalid_user_changes_do_not_rollback_pending_data(self):
        with Store(self.server.data_path) as store:
            store.connection.execute("INSERT INTO app_settings(name, payload) VALUES ('pending_test', '123')")
            with self.assertRaises(ValueError):
                store.save_user("first", "abcdef", "viewer")
            with self.assertRaises(ValueError):
                store.delete_user("missing")
            self.assertTrue(store.connection.in_transaction)
            self.assertEqual(store._setting("pending_test", None), 123)
            store.connection.rollback()

    def test_custom_reports_use_saved_data_and_keep_missing_rows_distinct(self):
        person = self.add_person("Rapor kişisi")
        missing = self.add_person("Planı olmayan kişi")
        route = "/api/custom-reports"
        invalid = {"name": "Rapor", "fields": ["name", "unknown"], "active_only": True}
        self.assertEqual(self.json_request(route, "POST", invalid)[0], 400)
        payload = {"name": "Dönem raporu", "fields": ["name", "planned_hours", "annual_leave_codes",
                   "overtime_hours", "open_tasks"], "active_only": True}
        status, response = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200, response)
        report_id = response["report"]["id"]
        self.assertEqual(self.json_request(route, "POST", payload)[0], 400)
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "report", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                "days": {"2026-10-10": {"kind": "work", "start": "08:00", "end": "16:00"},
                         "2026-10-11": {"kind": "annual_leave"}}}]})
        self.assertEqual(status, 200, saved)
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Devir"}
        self.assertEqual(self.json_request("/api/handover", "POST", task)[0], 200)
        status, result = self.json_request(f"{route}/run?id={report_id}&month=2026-10")
        self.assertEqual(status, 200, result)
        rows = {row[0]: row[1:] for row in result["rows"]}
        self.assertEqual(rows[person["name"]], [8, 1, 0, 1])
        self.assertEqual(rows[missing["name"]], [None, None, None, 0])
        export = f"{route}/xlsx?id={report_id}&month=2026-10&fingerprint={result['fingerprint']}"
        status, headers, content = self.request(export)
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml", headers["Content-Type"])
        book = load_workbook(BytesIO(content), data_only=False)
        self.assertEqual(list(book["Rapor"].values), [
            tuple(result["columns"]),
            *[tuple("Puantaj kaydı yok" if value is None else value for value in row)
              for row in result["rows"]]])
        self.assertIn("gerçek giriş-çıkış", book["Açıklama"]["A4"].value)
        book.close()
        filters = f"&person_id={person['id']}&min_overtime=0&open_tasks=1"
        status, filtered = self.json_request(f"{route}/run?id={report_id}&month=2026-10{filters}")
        self.assertEqual(status, 200, filtered)
        self.assertEqual(filtered["rows"], [[person["name"], 8, 1, 0, 1]])
        filtered_export = f"{route}/xlsx?id={report_id}&month=2026-10&fingerprint={filtered['fingerprint']}{filters}"
        status, _, content = self.request(filtered_export)
        self.assertEqual(status, 200)
        book = load_workbook(BytesIO(content), data_only=False)
        self.assertEqual(len(list(book["Rapor"].values)), 2)
        explanation = [row[0].value for row in book["Açıklama"]]
        self.assertTrue(any("Filtreler:" in text and "mesai" in text for text in explanation))
        book.close()
        self.assertEqual(self.request(filtered_export.replace("&open_tasks=1", ""))[0], 400)
        status, overtime_only = self.json_request(f"{route}/run?id={report_id}&month=2026-10&min_overtime=0")
        self.assertEqual(status, 200)
        self.assertNotIn(missing["name"], [row[0] for row in overtime_only["rows"]])
        for invalid in ("min_overtime=-1", "min_overtime=nan", "min_overtime=inf", "min_overtime=",
                        "min_overtime=&min_overtime=0", "person_id=", "person_id=0",
                        "person_id=1&person_id=2", "open_tasks=0"):
            self.assertEqual(self.json_request(f"{route}/run?id={report_id}&month=2026-10&{invalid}")[0], 400)
        self.add_person("Sonradan eklenen")
        self.assertEqual(self.request(export)[0], 400)
        self.assertEqual(self.request(f"{route}/xlsx?id={report_id}&month=2026-10")[0], 400)
        self.assertEqual(self.json_request(f"{route}/run?id={report_id}&month=invalid")[0], 400)
        self.assertEqual(self.json_request(route, "POST", {"delete": report_id})[0], 200)
        self.assertEqual(self.json_request(f"{route}/run?id={report_id}&month=2026-10")[0], 400)
        self.assertEqual(len(self.json_request("/api/duty-board?date=2026-10-10")[1]["notes"]), 1)

    def test_custom_report_desktop_export_validates_and_saves(self):
        self.add_person("Rapor kişisi")
        status, created = self.json_request("/api/custom-reports", "POST", {
            "name": "Rapor", "fields": ["name"], "active_only": True,
        })
        self.assertEqual(status, 200, created)
        route = f"/api/custom-reports/xlsx?id={created['report']['id']}&month=2026-10"
        status, report = self.json_request(route.replace("/xlsx?", "/run?"))
        self.assertEqual(status, 200, report)
        export = f"{route}&fingerprint={report['fingerprint']}&save=1"
        save = Mock(return_value={"cancelled": False, "path": "rapor.xlsx"})
        self.server.save_form = save
        status, result = self.json_request(export, "POST", {})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["path"], "rapor.xlsx")
        kind, content, filename = save.call_args.args
        self.assertEqual((kind, filename), ("xlsx", "OZEL_RAPOR_2026-10.xlsx"))
        book = load_workbook(BytesIO(content))
        self.assertEqual(book["Rapor"]["A2"].value, "Rapor kişisi")
        book.close()
        save.reset_mock()
        self.assertEqual(self.json_request(export.replace("&save=1", ""), "POST", {})[0], 400)
        self.assertEqual(self.json_request(export + "&save=1", "POST", {})[0], 400)
        self.assertEqual(self.json_request(export, "POST", {"extra": 1})[0], 400)
        self.add_person("Değişen veri")
        self.assertEqual(self.json_request(export, "POST", {})[0], 400)
        save.assert_not_called()
        status, report = self.json_request(route.replace("/xlsx?", "/run?"))
        fresh = f"{route}&fingerprint={report['fingerprint']}&save=1"
        save.return_value = {"cancelled": True}
        self.assertEqual(self.json_request(fresh, "POST", {})[1], {"cancelled": True})
        self.server.save_form = None
        self.assertEqual(self.json_request(fresh, "POST", {})[0], 400)

    def test_custom_report_comparison_uses_both_periods_and_invalidates_export(self):
        person = self.add_person("Karşılaştırma kişisi")
        missing = self.add_person("Önceki dönemi olmayan")
        previous_only = self.add_person("Yalnız önceki dönem")
        route = "/api/custom-reports"
        status, response = self.json_request(route, "POST", {
            "name": "Karşılaştırma", "fields": ["name", "planned_hours", "annual_leave_codes", "overtime_hours"],
            "active_only": True,
        })
        self.assertEqual(status, 200, response)
        report_id = response["report"]["id"]
        for month, hours, leave, people in (
            ("2026-09", "14:00", False, [person, previous_only]),
            ("2026-10", "16:00", True, [person, missing]),
        ):
            entries = [{
                "row_id": f"report-{item['id']}", "employee_id": item["id"], "section": "MARKET", "slot": index + 1,
                "days": {f"{month}-10": {"kind": "work", "start": "08:00", "end": hours},
                         **({f"{month}-11": {"kind": "annual_leave"}} if leave else {})},
            } for index, item in enumerate(people)]
            status, saved = self.json_request("/api/schedule", "PUT",
                                              {"month": month, "revision": "", "entries": entries})
            self.assertEqual(status, 200, saved)
        _, previous = self.json_request("/api/schedule?month=2026-09")
        query = f"id={report_id}&month=2026-10&compare_month=2026-09"
        status, result = self.json_request(f"{route}/run?{query}")
        self.assertEqual(status, 200, result)
        rows = {row[0]: row[1:] for row in result["rows"]}
        self.assertEqual(rows[person["name"]], [8, 6, 2, 1, 0, 1, 0, 0, 0])
        self.assertEqual(rows[missing["name"]], [8, None, None, 1, None, None, 0, None, None])
        self.assertEqual(rows[previous_only["name"]], [None, 6, None, None, 0, None, None, 0, None])
        self.assertIn("2026-09", result["columns"][2])
        status, reverse = self.json_request(f"{route}/run?id={report_id}&month=2026-09&compare_month=2026-10")
        self.assertEqual(status, 200)
        self.assertEqual(next(row for row in reverse["rows"] if row[0] == person["name"])[1:4], [6, 8, -2])
        status, filtered = self.json_request(f"{route}/run?{query}&person_id={person['id']}&min_overtime=0")
        self.assertEqual(status, 200)
        self.assertEqual(filtered["rows"], [next(row for row in result["rows"] if row[0] == person["name"])])
        export = f"{route}/xlsx?{query}&fingerprint={result['fingerprint']}"
        status, _, content = self.request(export)
        self.assertEqual(status, 200)
        book = load_workbook(BytesIO(content), data_only=False)
        self.assertEqual(list(book["Rapor"].values)[1:],
                         [tuple("Puantaj kaydı yok" if value is None else value for value in row)
                          for row in result["rows"]])
        self.assertTrue(any("rapor dönemi eksi karşılaştırma" in row[0].value
                            for row in book["Açıklama"] if row[0].value))
        book.close()
        for invalid in ("compare_month=", "compare_month=invalid", "compare_month=2026-10",
                        "compare_month=2026-09&compare_month=2026-08"):
            self.assertEqual(self.json_request(f"{route}/run?id={report_id}&month=2026-10&{invalid}")[0], 400)
        status, text_only = self.json_request(route, "POST",
                                              {"name": "Metin", "fields": ["name"], "active_only": True})
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request(
            f"{route}/run?id={text_only['report']['id']}&month=2026-10&compare_month=2026-09")[0], 400)
        previous["entries"][0]["days"]["2026-09-10"]["end"] = "15:00"
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-09", "revision": previous["revision"], "entries": previous["entries"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(self.request(export)[0], 400)

    def test_custom_report_compares_night_and_ubgt_hours(self):
        import custom_reports
        from storage import Store

        person = self.add_person("Gece ve UBGT raporu")
        status, created = self.json_request("/api/custom-reports", "POST", {
            "name": "Gece-UBGT kıyas", "fields": ["name", "night_hours", "ubgt_hours"],
            "active_only": True,
        })
        self.assertEqual(status, 200, created)
        definitions = self.json_request("/api/custom-reports")[1]
        self.assertIn({"id": "night_hours", "label": "Puantaj gece saati"}, definitions["fields"])
        self.assertIn({"id": "ubgt_hours", "label": "Puantaj UBGT saati"}, definitions["fields"])
        current = {"rows": [{
            "employee_id": person["id"], "name": person["name"], "codes": {"2026-10-10": "X"},
            "worked_hours": 8, "overtime_hours": 2, "night_hours": 5, "ubgt_hours": 1,
        }]}
        previous = {"rows": [{
            "employee_id": person["id"], "name": person["name"], "codes": {"2026-09-10": "X"},
            "worked_hours": 8, "overtime_hours": 1, "night_hours": 3, "ubgt_hours": 0,
        }]}
        with Store(self.server.data_path) as store:
            result = custom_reports.run(store, created["report"]["id"], "2026-10", current,
                                        {"compare_month": "2026-09"}, previous)
        self.assertEqual(result["rows"], [[person["name"], 5, 3, 2, 1, 0, 1]])
        self.assertIn("Puantaj gece saati · fark", result["columns"])
        self.assertIn("Puantaj UBGT saati · fark", result["columns"])
        book = load_workbook(BytesIO(custom_reports.workbook(result)), data_only=True)
        sheet = book["Rapor"]
        self.assertEqual(list(next(sheet.iter_rows(values_only=True))), result["columns"])
        self.assertEqual(list(next(sheet.iter_rows(min_row=2, values_only=True))), result["rows"][0])
        notes = " ".join(row[0] for row in book["Açıklama"].iter_rows(values_only=True))
        self.assertIn("gece ve UBGT", notes)
        book.close()

    def test_custom_report_optional_code_counts_and_comparison(self):
        person = self.add_person("Kod kişisi")
        missing = self.add_person("Puantajı olmayan")
        route = "/api/custom-reports"
        status, response = self.json_request(route, "POST", {
            "name": "Kod sayısı", "fields": ["name"], "active_only": True,
        })
        self.assertEqual(status, 200, response)
        report_id = response["report"]["id"]
        for month, kinds in (("2026-09", ["sick_leave"]), ("2026-10", ["sick_leave", "sick_leave", "unpaid_leave"])):
            status, response = self.json_request("/api/schedule", "PUT", {
                "month": month, "revision": "", "entries": [{
                    "row_id": "code-test", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {f"{month}-{index + 10:02d}": {"kind": kind} for index, kind in enumerate(kinds)},
                }],
            })
            self.assertEqual(status, 200, response)
        query = urlencode({"id": report_id, "month": "2026-10", "compare_month": "2026-09", "count_code": "R"})
        status, result = self.json_request(f"{route}/run?{query}")
        self.assertEqual(status, 200, result)
        rows = {row[0]: row[1:] for row in result["rows"]}
        self.assertEqual(rows[person["name"]], [2, 1, 1])
        self.assertEqual(rows[missing["name"]], [None, None, None])
        self.assertIn("R kodu", result["columns"][1])
        export = f"{route}/xlsx?{query}&fingerprint={result['fingerprint']}"
        status, _, content = self.request(export)
        self.assertEqual(status, 200)
        book = load_workbook(BytesIO(content), data_only=True)
        self.assertIn((person["name"], 2, 1, 1), list(book["Rapor"].values))
        self.assertTrue(any("kod sayısı izin hakkı" in str(row[0].value) for row in book["Açıklama"]))
        book.close()
        other_query = urlencode({"id": report_id, "month": "2026-10", "compare_month": "2026-09", "count_code": "Ü"})
        status, other = self.json_request(f"{route}/run?{other_query}")
        self.assertEqual(status, 200, other)
        self.assertEqual(next(row for row in other["rows"] if row[0] == person["name"])[1:], [1, 0, 1])
        self.assertEqual(self.request(f"{route}/xlsx?{other_query}&fingerprint={result['fingerprint']}")[0], 400)
        single_query = urlencode({"id": report_id, "month": "2026-10", "count_code": "R"})
        status, single = self.json_request(f"{route}/run?{single_query}")
        self.assertEqual(status, 200, single)
        self.assertEqual(next(row for row in single["rows"] if row[0] == person["name"])[1:], [2])
        multi_query = urlencode({"id": report_id, "month": "2026-10", "compare_month": "2026-09",
                                 "count_codes": ["R", "Ü"]}, doseq=True)
        status, multiple = self.json_request(f"{route}/run?{multi_query}")
        self.assertEqual(status, 200, multiple)
        multiple_rows = {row[0]: row[1:] for row in multiple["rows"]}
        self.assertEqual(multiple_rows[person["name"]], [2, 1, 1, 1, 0, 1])
        self.assertEqual(multiple_rows[missing["name"]], [None] * 6)
        status, _, content = self.request(f"{route}/xlsx?{multi_query}&fingerprint={multiple['fingerprint']}")
        self.assertEqual(status, 200)
        book = load_workbook(BytesIO(content), data_only=True)
        self.assertIn((person["name"], 2, 1, 1, 1, 0, 1), list(book["Rapor"].values))
        self.assertTrue(any("R, Ü" in str(row[0].value) for row in book["Açıklama"]))
        book.close()
        self.assertEqual(self.request(f"{route}/xlsx?{other_query}&fingerprint={multiple['fingerprint']}")[0], 400)
        for value in ("count_codes=", "count_codes=invalid", "count_codes=R&count_codes=R",
                      "count_code=R&count_codes=%C3%9C"):
            self.assertEqual(self.json_request(f"{route}/run?id={report_id}&month=2026-10&{value}")[0], 400)
        for value in ("count_code=", "count_code=invalid", "count_code=R&count_code=R"):
            self.assertEqual(self.json_request(f"{route}/run?id={report_id}&month=2026-10&{value}")[0], 400)
        listing = self.json_request(route)[1]
        self.assertEqual(listing["reports"][0]["fields"], ["name"])
        self.assertIn({"code": "Ü", "label": "Ücretsiz izin · Ü"}, listing["count_codes"])

    def test_custom_report_saved_code_counts_run_and_can_be_updated(self):
        person = self.add_person("Kayıtlı kod raporu")
        route = "/api/custom-reports"
        status, created = self.json_request(route, "POST", {
            "name": "Kayıtlı kodlar", "fields": ["name"], "active_only": True, "count_codes": ["R", "Ü"],
        })
        self.assertEqual(status, 200, created)
        report = created["report"]
        self.assertEqual(report["count_codes"], ["R", "Ü"])
        for month, kinds in (("2026-09", ["sick_leave"]), ("2026-10", ["sick_leave", "unpaid_leave"])):
            status, result = self.json_request("/api/schedule", "PUT", {
                "month": month, "revision": "", "entries": [{
                    "row_id": f"saved-codes-{month}", "employee_id": person["id"],
                    "section": "MARKET", "slot": 1,
                    "days": {f"{month}-{index + 10:02d}": {"kind": kind}
                             for index, kind in enumerate(kinds)},
                }],
            })
            self.assertEqual(status, 200, result)
        status, result = self.json_request(
            f"{route}/run?id={report['id']}&month=2026-10",
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["rows"], [[person["name"], 1, 1]])
        self.assertEqual(result["filters"]["count_codes"], ["R", "Ü"])
        comparison = self.json_request(
            f"{route}/run?id={report['id']}&month=2026-10&compare_month=2026-09",
        )[1]
        self.assertEqual(comparison["rows"], [[person["name"], 1, 1, 0, 1, 0, 1]])
        status, _, content = self.request(
            f"{route}/xlsx?id={report['id']}&month=2026-10&fingerprint={result['fingerprint']}",
        )
        self.assertEqual(status, 200)
        book = load_workbook(BytesIO(content), data_only=True)
        self.assertIn((person["name"], 1, 1), list(book["Rapor"].values))
        book.close()
        updated_payload = {
            "name": report["name"], "fields": report["fields"], "active_only": report["active_only"],
            "count_codes": ["Ü"],
        }
        status, updated = self.json_request(route, "POST", {
            "id": report["id"], "expected": report, "update": updated_payload,
        })
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["report"]["count_codes"], ["Ü"])
        status, rerun = self.json_request(f"{route}/run?id={report['id']}&month=2026-10")
        self.assertEqual(status, 200, rerun)
        self.assertEqual(rerun["rows"], [[person["name"], 1]])
        self.assertEqual(self.json_request(route, "POST", {
            "name": "Yinelenen kod", "fields": ["name"], "active_only": True,
            "count_codes": ["R", "R"],
        })[0], 400)

    def test_custom_reports_require_admin_http_session(self):
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        for role in ("viewer", "operator"):
            status, _, _ = self.cookie_request("/api/users", "PUT",
                {"username": role, "password": "parola1", "role": role}, cookie=admin)
            self.assertEqual(status, 200)
            status, _, cookie = self.cookie_request("/api/auth/login", "POST",
                {"username": role, "password": "parola1"})
            self.assertEqual(status, 200)
            self.assertEqual(self.cookie_request("/api/custom-reports", cookie=cookie)[0], 403)
            self.assertEqual(self.cookie_request("/api/custom-reports/run?id=x&month=2026-10", cookie=cookie)[0], 403)
            self.assertEqual(self.cookie_request("/api/custom-reports/xlsx?id=x&month=2026-10", cookie=cookie)[0], 403)
            self.assertEqual(self.cookie_request("/api/custom-reports/xlsx?id=x&month=2026-10&save=1",
                                                 "POST", {}, cookie=cookie)[0], 403)
            self.assertEqual(self.cookie_request("/api/custom-reports", "POST",
                {"name": "Rapor", "fields": ["name"], "active_only": False}, cookie=cookie)[0], 403)
            self.assertEqual(self.cookie_request("/api/custom-reports", "POST",
                {"id": "x", "expected": {}, "update": {"name": "Rapor", "fields": ["name"], "active_only": False}},
                cookie=cookie)[0], 403)
        self.assertEqual(self.cookie_request("/api/custom-reports")[0], 401)
        self.assertEqual(self.cookie_request("/api/custom-reports", cookie=admin)[0], 200)

    def test_custom_report_export_preserves_formula_like_text_as_text(self):
        import custom_reports
        result = {"name": "=1+1", "month": "2026-10", "columns": ["Personel", "Saat"],
                  "rows": [["=HYPERLINK(\"https://example.invalid\")", 1.5], ["+metin", None]]}
        book = load_workbook(BytesIO(custom_reports.workbook(result)), data_only=False)
        self.assertEqual(book["Rapor"]["A2"].value, result["rows"][0][0])
        self.assertEqual(book["Rapor"]["A2"].data_type, "s")
        self.assertEqual(book["Rapor"]["A3"].data_type, "s")
        self.assertEqual(book["Rapor"]["B2"].value, 1.5)
        self.assertEqual(book["Rapor"]["B3"].value, "Puantaj kaydı yok")
        self.assertEqual(book["Açıklama"]["A1"].data_type, "s")
        book.close()

    def test_attendance_period_review_routes_require_admin_and_check_preview(self):
        person = self.add_person("Teyit kişisi")
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "period-review", "employee_id": person["id"], "section": "MARKET",
                "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}}}]})
        self.assertEqual(status, 200, saved)
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT",
            {"username": "viewer", "password": "parola1", "role": "viewer"}, cookie=admin)
        self.assertEqual(status, 200)
        status, _, viewer = self.cookie_request("/api/auth/login", "POST",
            {"username": "viewer", "password": "parola1"})
        self.assertEqual(status, 200)
        root = "/api/attendance-period-reviews"
        self.assertEqual(self.cookie_request(root, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(root + "/preview?month=2026-10", cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(root + "/publish", "POST",
            {"month": "2026-10", "fingerprint": "bad"}, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(root + "/decision", "POST", {}, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(root)[0], 401)
        status, preview, _ = self.cookie_request(root + "/preview?month=2026-10", cookie=admin)
        self.assertEqual(status, 200)
        self.assertEqual(preview["people"][0]["id"], person["id"])
        for route, payload in (
            ("/publish", {"month": "2026-10", "fingerprint": preview["fingerprint"]}),
            ("/decision", {"id": "a" * 32, "employee_id": person["id"], "kind": "accepted", "note": "Deneme"}),
        ):
            with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                self.assertEqual(self.cookie_request(root + route, "POST", payload, cookie=admin)[0], 500)
            authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
            with patch("operations._manager_authorizer", return_value=authorization):
                with patch.object(Store, "_backup_before_change"):
                    self.assertEqual(self.cookie_request(root + route, "POST", payload, cookie=admin)[0], 400)
            self.assertEqual(authorization.call_count, 2)
        self.assertEqual(self.cookie_request(root, cookie=admin)[1]["publications"], [])
        status, result, _ = self.cookie_request(root + "/publish", "POST",
            {"month": "2026-10", "fingerprint": preview["fingerprint"]}, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual(self.cookie_request(root, cookie=admin)[1]["publications"][0]["id"], result["id"])
        for unsafe in (2**53, 2**53 + 1):
            status, decision, _ = self.cookie_request(root + "/decision", "POST",
                {"id": result["id"], "employee_id": unsafe, "kind": "accepted", "note": "Kontrol edildi"},
                cookie=admin)
            self.assertEqual(status, 400, decision)
            self.assertIn("güvenle okunamıyor", decision["error"])
        self.assertIsNone(self.cookie_request(root, cookie=admin)[1]["publications"][0]["people"][0]["decision"])
        self.assertEqual(self.cookie_request(root + "/publish", "POST",
            {"month": "2026-10", "fingerprint": preview["fingerprint"]}, cookie=admin)[0], 400)

    def test_custom_report_definitions_roll_back_and_preserve_corrupt_data(self):
        import custom_reports
        payload = {"name": "Kayıt", "fields": ["name"], "active_only": False}
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    custom_reports.create(store, payload)
            self.assertEqual(custom_reports.definitions(store), [])
            item = custom_reports.create(store, payload)
            changed = {"name": "Değişen", "fields": ["active", "name"], "active_only": True}
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    custom_reports.update(store, item["id"], item, changed)
            self.assertEqual(custom_reports.definitions(store), [item])
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    custom_reports.delete(store, item["id"])
            self.assertEqual(custom_reports.definitions(store), [item])
            store._write_setting("custom_reports", [{"id": "bozuk"}])
            store.connection.commit()
            with self.assertRaisesRegex(ValueError, "okunamıyor"):
                custom_reports.create(store, payload)
            self.assertEqual(store._setting("custom_reports", []), [{"id": "bozuk"}])

    def test_custom_report_history_records_safe_definitions(self):
        import custom_reports
        with Store(Path(self.temp.name) / "reports.sqlite3") as store:
            item = custom_reports.create(store, {"name": "Özel bilgi", "fields": ["name"],
                                                "active_only": False, "count_codes": ["S"]})
            saved = custom_reports.update(store, item["id"], item,
                {"name": "Başka özel bilgi", "fields": ["active", "name"],
                 "active_only": True, "count_codes": ["R"]})
            with self.assertRaises(ValueError):
                custom_reports.update(store, item["id"], item,
                    {"name": "Eski", "fields": ["name"], "active_only": False})
            custom_reports.delete(store, item["id"])
            history = store.change_history(action="custom_report.")
            self.assertEqual(len(history), 3)
            before = {"fields": ["name"], "active_only": False, "count_codes": ["S"]}
            after = {"fields": ["active", "name"], "active_only": True, "count_codes": ["R"]}
            self.assertEqual(history[2]["details"], {"id": item["id"], "before": None, "after": before})
            self.assertEqual(history[1]["details"],
                             {"id": item["id"], "before": before, "after": after, "name_changed": True})
            self.assertEqual(history[0]["details"], {"id": item["id"], "before": after, "after": None})
            self.assertNotIn(saved["name"], json.dumps(history, ensure_ascii=False))

    def test_custom_report_writes_require_backup_and_live_authorization(self):
        import custom_reports
        payload = {"name": "Sentetik", "fields": ["name"], "active_only": False}
        with Store(Path(self.temp.name) / "reports.sqlite3") as store:
            item = custom_reports.create(store, payload)
            backup = next(store.backup_directory.glob("automatic-*.sqlite3"))
            with closing(sqlite3.connect(backup)) as copy:
                self.assertEqual(copy.execute("PRAGMA quick_check").fetchone()[0], "ok")
                self.assertIsNone(copy.execute(
                    "SELECT payload FROM app_settings WHERE name='custom_reports'").fetchone())
            history = store.change_history(action="custom_report.")
            actions = (
                lambda authorize=None: custom_reports.create(store, {**payload, "name": "İkinci"}, authorize),
                lambda authorize=None: custom_reports.update(store, item["id"], item,
                                                              {**payload, "name": "Yeni"}, authorize),
                lambda authorize=None: custom_reports.delete(store, item["id"], authorize),
            )
            for action in actions:
                with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    with self.assertRaisesRegex(OSError, "yedek hatası"):
                        action()
                authorize = Mock(side_effect=[None, ValueError("yetki değişti")])
                with self.assertRaisesRegex(ValueError, "yetki değişti"):
                    action(authorize)
                self.assertEqual(authorize.call_count, 2)
                self.assertEqual(custom_reports.definitions(store), [item])
                self.assertEqual(store.change_history(action="custom_report."), history)

    def test_custom_report_http_rechecks_session_after_backup(self):
        payload = {"name": "Sentetik", "fields": ["name"], "active_only": False}
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/custom-reports", "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        item = result["report"]
        backup = Store._backup_before_change
        def revoke(store):
            backup(store)
            self.server.sessions.clear()
        with patch.object(Store, "_backup_before_change", revoke):
            status, _, _ = self.cookie_request("/api/custom-reports", "POST",
                {"id": item["id"], "expected": item, "update": {**payload, "name": "Yeni"}}, cookie=admin)
        self.assertEqual(status, 400)
        with Store(self.server.data_path) as store:
            import custom_reports
            self.assertEqual(custom_reports.definitions(store), [item])
            self.assertEqual(len(store.change_history(action="custom_report.")), 1)

    def test_custom_report_update_rejects_stale_and_duplicate_changes(self):
        route = "/api/custom-reports"
        original = {"name": "İlk rapor", "fields": ["planned_hours", "name"], "active_only": True}
        status, response = self.json_request(route, "POST", original)
        self.assertEqual(status, 200, response)
        saved = response["report"]
        second = {"name": "Diğer", "fields": ["name"], "active_only": False}
        self.assertEqual(self.json_request(route, "POST", second)[0], 200)
        update = {"name": "Güncel", "fields": ["planned_hours", "name", "active"], "active_only": False}
        request = {"id": saved["id"], "expected": saved, "update": update}
        status, response = self.json_request(route, "POST", request)
        self.assertEqual(status, 200, response)
        self.assertEqual(response["report"], {"id": saved["id"], **update})
        status, result = self.json_request(f"{route}/run?id={saved['id']}&month=2026-10")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["columns"], ["Planda hesaplanan çalışma saati", "Personel", "Güncel personel durumu"])
        self.assertEqual(self.json_request(route, "POST", request)[0], 400)
        duplicate = {"id": saved["id"], "expected": response["report"], "update": second}
        self.assertEqual(self.json_request(route, "POST", duplicate)[0], 400)
        reports = self.json_request(route)[1]["reports"]
        self.assertEqual(reports[0], response["report"])
        self.assertEqual(reports[1]["name"], "Diğer")

    def test_preference_collection_http_route_enforces_manager_role(self):
        from datetime import datetime, timezone
        import access_services
        now = int(datetime(2026, 1, 1, 9, tzinfo=timezone.utc).timestamp())
        route = "/api/access/preference-windows"
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT",
            {"username": "viewer", "password": "parola1", "role": "viewer"}, cookie=admin)
        self.assertEqual(status, 200)
        status, _, viewer = self.cookie_request("/api/auth/login", "POST",
            {"username": "viewer", "password": "parola1"})
        self.assertEqual(status, 200)
        payload = {"week": "2026-01-05", "deadline": "2026-01-03T09:00:00+00:00"}
        with patch.object(access_services, "_now", return_value=now):
            self.assertEqual(self.cookie_request(route, "POST", payload, cookie=viewer)[0], 403)
            self.assertEqual(self.cookie_request(route, cookie=viewer)[0], 403)
            status, response, _ = self.cookie_request(route, "POST", payload, cookie=admin)
            self.assertEqual(status, 200, response)
            status, response, _ = self.cookie_request(route, cookie=admin)
            self.assertEqual(status, 200, response)
            self.assertTrue(response["can_open"])
            self.assertEqual(response["windows"][0]["week"], payload["week"])

    def test_handover_tasks_require_responsible_due_date_and_shift(self):
        person = self.add_person("Görevli")
        base = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-11", "text": "Sayımı tamamla"}
        for field in ("section", "shift", "assignee_id", "due_date"):
            payload = dict(base, **{field: None if field == "assignee_id" else ""})
            status, result = self.json_request("/api/handover", "POST", payload)
            self.assertEqual(status, 400, result)
            self.assertIn("bölüm, vardiya, sorumlu ve son tarih", result["error"])
        status, result = self.json_request("/api/handover", "POST", base)
        self.assertEqual(status, 200, result)
        status, data = self.json_request("/api/duty-board?date=2026-10-12")
        self.assertEqual(status, 200)
        self.assertIn("MARKET", data["available_sections"])
        self.assertEqual(data["sections"], [])
        self.assertEqual(len(data["notes"]), 1)
        note = data["notes"][0]
        self.assertEqual((note["kind"], note["assignee_id"], note["due_date"], note["shift"], note["status"]),
                         ("task", person["id"], "2026-10-11", "Sabah", "open"))
        status, result = self.json_request("/api/handover", "POST", {
            "date": "2026-10-10", "text": "Bilgi notu",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["note"]["kind"], "note")

    def test_handover_link_detects_changed_saved_shift(self):
        person = self.add_person("Vardiyalı")
        entry = {"row_id": "linked-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                 "days": {"2026-10-10": {"kind": "work", "start": "08:00", "end": "16:00"}}}
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [entry]})
        self.assertEqual(status, 200, saved)
        status, board = self.json_request("/api/duty-board?date=2026-10-10")
        self.assertEqual(status, 200)
        choice = board["shift_choices"][0]
        link = {field: choice[field] for field in ("row_id", "employee_id", "start", "end")}
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "08:00–16:00",
                "assignee_id": person["id"], "due_date": "2026-10-11", "text": "Sayım", "shift_link": link}
        for invalid in (dict(task, section="POMPA"), dict(task, shift_link={"row_id": "linked-row"}),
                        dict(task, kind="note")):
            self.assertEqual(self.json_request("/api/handover", "POST", invalid)[0], 400)
        status, created = self.json_request("/api/handover", "POST", task)
        self.assertEqual(status, 200, created)
        board = self.json_request("/api/duty-board?date=2026-10-11")[1]
        self.assertTrue(board["notes"][0]["shift_link_current"])
        revision = self.json_request("/api/schedule?month=2026-10")[1]["revision"]
        entry["days"]["2026-10-10"]["end"] = "17:00"
        status, result = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": revision, "entries": [entry]})
        self.assertEqual(status, 200, result)
        board = self.json_request("/api/duty-board?date=2026-10-11")[1]
        self.assertFalse(board["notes"][0]["shift_link_current"])
        self.assertEqual(board["notes"][0]["shift_link"], dict(link, date="2026-10-10"))
        status, result = self.json_request("/api/handover", "POST", task)
        self.assertEqual(status, 400, result)
        self.assertIn("vardiya değişmiş", result["error"])
        self.assertEqual(len(self.json_request("/api/duty-board?date=2026-10-11")[1]["notes"]), 1)
        revision = self.json_request("/api/schedule?month=2026-10")[1]["revision"]
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": revision, "entries": []})[0], 200)
        self.assertFalse(self.json_request("/api/duty-board?date=2026-10-11")[1]["notes"][0]["shift_link_current"])

    def test_handover_links_overnight_shift_across_month_and_rejects_non_overlapping_shift(self):
        person = self.add_person("Gece")
        entry = {"row_id": "night-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                 "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}}}
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-09", "revision": "", "entries": [entry]})
        self.assertEqual(status, 200, saved)
        status, board = self.json_request("/api/duty-board?date=2026-10-01")
        self.assertEqual(status, 200)
        choice = board["shift_choices"][0]
        self.assertEqual(choice["date"], "2026-09-30")
        link = {field: choice[field] for field in ("row_id", "employee_id", "start", "end", "date")}
        task = {"date": "2026-10-01", "kind": "task", "section": "MARKET", "shift": "Gece",
                "assignee_id": person["id"], "due_date": "2026-10-01", "text": "Devir", "shift_link": link}
        for invalid_date in ("2026-09-29", "2026-10-02", "bad-date"):
            invalid = dict(task, shift_link=dict(link, date=invalid_date))
            self.assertEqual(self.json_request("/api/handover", "POST", invalid)[0], 400)
        status, created = self.json_request("/api/handover", "POST", task)
        self.assertEqual(status, 200, created)
        self.assertTrue(self.json_request("/api/duty-board?date=2026-10-01")[1]["notes"][0]["shift_link_current"])
        revision = self.json_request("/api/schedule?month=2026-09")[1]["revision"]
        entry["days"]["2026-09-30"]["end"] = "00:00"
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-09", "revision": revision, "entries": [entry]})
        self.assertEqual(status, 200, saved)
        board = self.json_request("/api/duty-board?date=2026-10-01")[1]
        self.assertEqual(board["shift_choices"], [])
        self.assertFalse(board["notes"][0]["shift_link_current"])
        self.assertEqual(self.json_request("/api/handover", "POST",
                         dict(task, shift_link=dict(link, end="00:00")))[0], 400)

    def test_handover_checklist_requires_explicit_receipt_before_completion(self):
        person = self.add_person("Teslim alan")
        base = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Devir",
                "checklist": ["Kasa kontrolü", "Stok kontrolü"]}
        for invalid in ([], [" "], ["x" * 101], ["x"] * 21, "adım"):
            self.assertEqual(self.json_request("/api/handover", "POST", dict(base, checklist=invalid))[0], 400)
        self.assertEqual(self.json_request("/api/handover", "POST", dict(base, kind="note"))[0], 400)
        status, created = self.json_request("/api/handover", "POST", base)
        self.assertEqual(status, 200, created)
        note_id = created["note"]["id"]
        def post(**fields):
            return self.json_request("/api/handover", "POST", {"id": note_id, **fields})
        self.assertEqual(post(receive=True)[0], 400)
        self.assertEqual(post(status="claimed")[0], 200)
        self.assertEqual(post(receive=True)[0], 400)
        self.assertEqual(post(status="completed")[0], 400)
        self.assertEqual(post(done=True)[0], 400)
        self.assertEqual(post(checklist_index=0, checked=True, expected_checked=False)[0], 200)
        self.assertEqual(post(checklist_index=0, checked=True, expected_checked=False)[0], 400)
        self.assertEqual(post(checklist_index=True, checked=True, expected_checked=False)[0], 400)
        self.assertEqual(post(checklist_index=1, checked=True, expected_checked=False)[0], 200)
        self.assertEqual(post(done=True)[0], 400)
        self.assertEqual(post(receive=True)[0], 200)
        self.assertEqual(post(receive=True)[0], 400)
        self.assertEqual(post(checklist_index=0, checked=False, expected_checked=True)[0], 200)
        note = self.json_request("/api/duty-board?date=2026-10-10")[1]["notes"][0]
        self.assertNotIn("received_at", note)
        self.assertEqual(post(checklist_index=0, checked=True, expected_checked=False)[0], 200)
        self.assertEqual(post(status="completed")[0], 400)
        self.assertEqual(post(receive=True)[0], 200)
        self.assertEqual(post(status="completed")[0], 200)
        self.assertEqual(post(checklist_index=0, checked=False, expected_checked=True)[0], 400)
        self.assertEqual(post(done=False)[0], 200)
        self.assertEqual(post(done=True)[0], 400)
        self.assertEqual(post(status="claimed")[0], 200)
        self.assertEqual(post(receive=True)[0], 200)
        self.assertEqual(post(done=True)[0], 200)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            records = [item for item in store.change_history(action="handover.")
                       if item["details"].get("note_id") == note_id]
            created_history = next(item for item in records if item["action"] == "handover.add")
            self.assertEqual((created_history["details"]["previous_status"], created_history["details"]["status"]),
                             (None, "open"))
            completed = next(item for item in records if item["action"] == "handover.done"
                             and item["details"]["status"] == "completed")
            self.assertEqual(completed["details"]["previous_status"], "claimed")
            self.assertNotIn("text", completed["details"])

    def test_handover_checklist_templates_are_snapshotted_and_enforced(self):
        person = self.add_person("Görevli")
        route = "/api/handover-checklist-templates"
        for invalid in ({"name": "", "steps": ["A"]}, {"name": "Kasa", "steps": []},
                        {"name": "Kasa", "steps": ["x" * 101]}):
            self.assertEqual(self.json_request(route, "POST", invalid)[0], 400)
        status, created = self.json_request(route, "POST", {"name": "Kasa", "steps": ["Kontrol", "Sayım"]})
        self.assertEqual(status, 200, created)
        template = created["template"]
        self.assertEqual(self.json_request(route, "POST", {"name": "kasa", "steps": ["A"]})[0], 400)
        self.assertEqual(self.json_request("/api/duty-board?date=2026-10-10")[1]["checklist_templates"], [template])
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Devir", "template_id": template["id"]}
        self.assertEqual(self.json_request("/api/handover", "POST", dict(task, checklist=["sahte"]))[0], 400)
        status, created = self.json_request("/api/handover", "POST", task)
        self.assertEqual(status, 200, created)
        note = created["note"]
        self.assertEqual(note["template_name"], "Kasa")
        self.assertEqual(note["checklist"], [{"text": "Kontrol", "checked": False}, {"text": "Sayım", "checked": False}])
        self.assertEqual(self.json_request(route, "POST", {"delete": template["id"]})[0], 200)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            for action in ("handover.template.add", "handover.template.delete"):
                self.assertEqual(store.change_history(action=action)[0]["details"],
                                 {"id": template["id"], "name": "Kasa", "step_count": 2})
        self.assertEqual(self.json_request("/api/handover", "POST", task)[0], 400)
        self.assertEqual(self.json_request(route, "POST", {"delete": template["id"]})[0], 400)
        saved = self.json_request("/api/duty-board?date=2026-10-10")[1]["notes"][0]
        self.assertEqual(saved["checklist"], note["checklist"])
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": note["id"], "status": "claimed"})[0], 200)
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": note["id"], "done": True})[0], 400)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.add_handover_checklist_template("Hata", ["Kontrol"])
            self.assertEqual(store.handover_checklist_templates(), [])
            template = store.add_handover_checklist_template("Korunan", ["Kontrol"])
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.delete_handover_checklist_template(template["id"])
            self.assertEqual(store.handover_checklist_templates(), [template])
            store._write_setting("handover_checklist_templates", [{"id": "bozuk"}])
            store.connection.commit()
            with self.assertRaisesRegex(ValueError, "okunamıyor"):
                store.add_handover_checklist_template("Yeni", ["Kontrol"])
            self.assertEqual(store._setting("handover_checklist_templates", []), [{"id": "bozuk"}])

    def test_absence_simulation_cancels_running_http_without_changing_schedule(self):
        import planning
        person = self.add_person("Senaryo personeli")
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        entries = [{"row_id": "cancel-person", "employee_id": person["id"], "section": "MARKET",
                    "slot": 1, "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}}}]
        status, saved = self.json_request("/api/schedule-months", "PUT", {
            "months": {"2026-10": {"revision": schedule["revision"], "entries": entries}}})
        self.assertEqual(status, 200, saved)
        before = self.json_request("/api/schedule?month=2026-10")[1]
        status, started = self.json_request("/api/operations/absence-simulation/start", "POST", {})
        self.assertEqual(status, 200, started)
        job_id = started["job_id"]
        entered, release = threading.Event(), threading.Event()
        original = planning.skill_items

        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Test hesaplaması zaman aşımına uğradı.")
            return original(*args, **kwargs)

        with patch.object(planning, "skill_items", side_effect=delayed):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.json_request, "/api/operations/absence-simulation", "POST", {
                    "job_id": job_id, "scenario": {"date": "2026-10-12", "employee_ids": [person["id"]]}})
                try:
                    self.assertTrue(entered.wait(10))
                    self.assertEqual(self.json_request("/api/operations/absence-simulation/cancel",
                                                       "POST", {"job_id": job_id}), (200, {"cancel_requested": True}))
                finally:
                    release.set()
                status, result = future.result(timeout=10)
        self.assertEqual(status, 400, result)
        self.assertIn("durduruldu", result["error"])
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1], before)
        self.assertEqual(self.json_request("/api/operations/absence-simulation/cancel",
                                           "POST", {"job_id": job_id})[0], 400)
        status, started = self.json_request("/api/operations/absence-simulation/start", "POST", {})
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request("/api/operations/absence-simulation/cancel",
                                           "POST", {"job_id": started["job_id"]})[0], 200)
        status, result = self.json_request("/api/operations/absence-simulation", "POST", {
            "job_id": started["job_id"], "scenario": {"date": "2026-10-12", "employee_ids": [person["id"]]}})
        self.assertEqual(status, 400)
        self.assertIn("durduruldu", result["error"])
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1], before)

    def test_absence_simulation_job_http_requires_admin_and_same_session(self):
        status, _, first = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        status, _, second = self.cookie_request("/api/auth/login", "POST",
            {"username": "admin", "password": "parola1"})
        self.assertEqual(status, 200)
        self.assertEqual(self.cookie_request("/api/users", "PUT",
            {"username": "viewer", "password": "parola1", "role": "viewer"}, cookie=first)[0], 200)
        status, _, viewer = self.cookie_request("/api/auth/login", "POST",
            {"username": "viewer", "password": "parola1"})
        self.assertEqual(status, 200)
        path = "/api/operations/absence-simulation"
        status, job, _ = self.cookie_request(path + "/start", "POST", {}, cookie=first)
        self.assertEqual(status, 200, job)
        self.assertEqual(self.cookie_request(path + "/start", "POST", {}, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(path + "/cancel", "POST",
                                             {"job_id": job["job_id"]}, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(path + "/cancel", "POST",
                                             {"job_id": job["job_id"]}, cookie=second)[0], 400)
        self.assertEqual(self.cookie_request(path + "/cancel", "POST",
                                             {"job_id": job["job_id"]}, cookie=first)[0], 200)

    def test_absence_range_http_preserves_schedule(self):
        person = self.add_person("Senaryo personeli")
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        entries = [{"row_id": "scenario-person", "employee_id": person["id"], "section": "MARKET",
                    "slot": 1, "days": {
                        "2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"},
                        "2026-10-13": {"kind": "work", "start": "08:00", "end": "16:00"}}}]
        status, saved = self.json_request("/api/schedule-months", "PUT", {
            "months": {"2026-10": {"revision": schedule["revision"], "entries": entries}}})
        self.assertEqual(status, 200, saved)
        before = self.json_request("/api/schedule?month=2026-10")[1]
        payload = {"date": "2026-10-12", "end_date": "2026-10-13", "employee_ids": [person["id"]]}
        status, result = self.json_request("/api/operations/absence-simulation", "POST", payload)
        self.assertEqual(status, 200, result)
        self.assertEqual((result["date"], result["end_date"]), ("2026-10-12", "2026-10-13"))
        status, result = self.json_request("/api/operations/absence-simulation", "POST",
                                           {**payload, "date": "2026-10-01", "end_date": "2026-10-31"})
        self.assertEqual(status, 200, result)
        self.assertEqual((result["date"], result["end_date"]), ("2026-10-01", "2026-10-31"))
        status, result = self.json_request("/api/operations/absence-simulation", "POST",
                                           {**payload, "end_date": "2026-11-01"})
        self.assertEqual(status, 200, result)
        self.assertEqual(self.json_request("/api/operations/absence-simulation", "POST",
                                           {**payload, "end_date": "2026-11-12"})[0], 400)
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1], before)

    def test_absence_skill_http_includes_previous_month_night(self):
        night = self.add_person("Gece yetkin")
        day = self.add_person("Gündüz")
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            store.save_employee_profile(night["id"], {"skills": ["Kasa"]})
            with store.connection:
                store._write_setting("skill_requirements", [{"skill": "Kasa", "section": "MARKET"}])
            for month, person, shift_day, start, end in (
                ("2026-09", night, "2026-09-30", "22:00", "02:00"),
                ("2026-10", day, "2026-10-01", "08:00", "16:00"),
            ):
                schedule = store.schedule_month(month)
                store.save_schedule_month(month, [{
                    "row_id": f"row-{person['id']}", "employee_id": person["id"], "section": "MARKET",
                    "slot": 1, "days": {shift_day: {"kind": "work", "start": start, "end": end}},
                }], schedule["revision"])
        before = {month: self.json_request(f"/api/schedule?month={month}")[1]
                  for month in ("2026-09", "2026-10")}
        status, result = self.json_request("/api/operations/absence-simulation", "POST", {
            "date": "2026-10-01", "employee_ids": [night["id"]],
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(len([item for item in result["before"] if item["type"] == "skill_coverage"]), 1)
        self.assertEqual(len([item for item in result["after"] if item["type"] == "skill_coverage"]), 1)
        self.assertIn("her saat aralığını", result["notice"])
        self.assertEqual({month: self.json_request(f"/api/schedule?month={month}")[1] for month in before}, before)

    def test_recurring_handover_tasks_are_atomic_and_idempotent(self):
        person = self.add_person("Seri görevlisi")
        status, created = self.json_request("/api/handover-checklist-templates", "POST",
                                            {"name": "Kasa", "steps": ["Sayım"]})
        self.assertEqual(status, 200)
        task = {"date": "2026-10-25", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-26", "text": "Kontrol",
                "template_id": created["template"]["id"]}
        payload = {"request_id": "recurring-test-20261025", "task": task, "repeat": "weekly", "until": "2026-11-08"}
        route = "/api/handover/recurring"
        status, result = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200, result)
        self.assertFalse(result["replayed"])
        self.assertEqual(len(result["ids"]), 3)
        notes = self.json_request("/api/handover?from=2026-10-25&to=2026-11-08")[1]["notes"]
        self.assertEqual([(item["date"], item["due_date"]) for item in notes],
                         [("2026-10-25", "2026-10-26"), ("2026-11-01", "2026-11-02"),
                          ("2026-11-08", "2026-11-09")])
        self.assertTrue(all(item["checklist"] == [{"text": "Sayım", "checked": False}] for item in notes))
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            history = [item for item in store.change_history() if item["action"] == "handover.recurring.add"]
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["details"]["assignee_id"], person["id"])
            self.assertEqual(history[0]["details"]["recurring_request_id"], payload["request_id"])
            self.assertEqual(history[0]["details"]["tasks"], [
                {"id": item["id"], "date": item["date"], "due_date": item["due_date"]} for item in notes])
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": result["ids"][0], "status": "read"})[0], 200)
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": result["ids"][0], "delete": True})[0], 200)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            changes = store.change_history(query=payload["request_id"])
            transitions = {item["action"]: item["details"] for item in changes}
            self.assertEqual(transitions["handover.read"]["note_id"], result["ids"][0])
            self.assertEqual((transitions["handover.read"]["previous_status"], transitions["handover.read"]["status"]),
                             ("open", "read"))
            self.assertEqual((transitions["handover.delete"]["previous_status"], transitions["handover.delete"]["status"]),
                             ("read", None))
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            store.update_handover_note(result["ids"][1], status="claimed")
            store.update_handover_note(result["ids"][1], checklist_index=0, checked=True, expected_checked=False)
            store.update_handover_note(result["ids"][1], receive=True)
            store.update_handover_note(result["ids"][1], status="completed")
            transitions = {item["action"]: item["details"] for item in store.change_history(query=payload["request_id"])}
            for action in ("handover.claimed", "handover.checklist", "handover.receive", "handover.completed"):
                self.assertEqual(transitions[action]["note_id"], result["ids"][1])
            self.assertEqual((transitions["handover.completed"]["previous_status"], transitions["handover.completed"]["status"]),
                             ("claimed", "completed"))
            before = store.handover_notes()
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.update_handover_note(result["ids"][2], status="read")
            self.assertEqual(store.handover_notes(), before)
        status, replay = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["ids"], result["ids"])
        self.assertEqual(len(self.json_request("/api/handover?from=2026-10-25&to=2026-11-08")[1]["notes"]), 2)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            history_after = [item for item in store.change_history() if item["action"] == "handover.recurring.add"]
            self.assertEqual(history_after, history)
        self.assertEqual(self.json_request(route, "POST", dict(payload, until="2026-11-15"))[0], 400)
        for change in ({"until": "2027-02-01"}, {"until": "2026-10-25"}, {"repeat": "yearly"},
                       {"repeat": "daily", "until": "2026-12-01"}, {"request_id": "short"}):
            self.assertEqual(self.json_request(route, "POST", dict(payload, **change))[0], 400)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            before = store.handover_notes()
            failed = dict(payload, request_id="recurring-failure-2026")
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.add_recurring_handover_tasks(failed)
            self.assertEqual(store.handover_notes(), before)
            self.assertNotIn(failed["request_id"], store._setting("handover_recurring_requests", {}))
            store._HANDOVER_LIMIT = len(before) + 1
            with self.assertRaisesRegex(ValueError, "sınırına"):
                store.add_recurring_handover_tasks(failed)
            self.assertEqual(store.handover_notes(), before)
            self.assertNotIn(failed["request_id"], store._setting("handover_recurring_requests", {}))
        simultaneous = dict(payload, request_id="recurring-concurrent-2026")
        barrier = threading.Barrier(2)
        outputs, errors = [], []
        def create_series():
            try:
                with Store(Path(self.temp.name) / "data.sqlite3") as store:
                    barrier.wait(timeout=10)
                    outputs.append(store.add_recurring_handover_tasks(simultaneous))
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=create_series) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(outputs), 2)
        self.assertEqual(outputs[0]["ids"], outputs[1]["ids"])
        self.assertEqual(sorted(item["replayed"] for item in outputs), [False, True])
        notes = self.json_request("/api/handover?from=2026-10-25&to=2026-11-08")[1]["notes"]
        self.assertEqual(len(notes), 5)

    def test_recurring_tasks_link_each_selected_person_shift_atomically(self):
        person = self.add_person("Vardiya sorumlusu")
        other = self.add_person("Başka personel")
        path = Path(self.temp.name) / "data.sqlite3"
        night = {"kind": "work", "start": "22:00", "end": "06:00", "shift_label": "Gece"}
        with Store(path) as store:
            for month, row_id, days in (
                ("2026-10", "oct-row", {"2026-10-24": night}),
                ("2026-11", "nov-row", {"2026-11-07": night}),
            ):
                store.save_schedule_month(month, [{
                    "row_id": row_id, "employee_id": person["id"], "section": "MARKET", "days": days,
                }], store.schedule_month(month)["revision"])
        task = {"date": "2026-10-25", "kind": "task", "section": "MARKET", "shift": "Gece",
                "assignee_id": person["id"], "due_date": "2026-10-25", "text": "Sayım",
                "shift_link": {"row_id": "oct-row", "employee_id": person["id"],
                               "start": "22:00", "end": "06:00", "date": "2026-10-24"}}
        payload = {"request_id": "linked-recurring-202610", "task": task,
                   "repeat": "weekly", "until": "2026-11-08"}
        status, result = self.json_request("/api/handover/recurring", "POST", payload)
        self.assertEqual(status, 400, result)
        self.assertIn("2026-11-01", result["error"])
        with Store(path) as store:
            self.assertEqual(store.handover_notes(), [])
            october = store.schedule_month("2026-10")
            october["entries"][0]["days"]["2026-10-31"] = night
            october["entries"].append({"row_id": "duplicate", "employee_id": person["id"],
                                       "section": "MARKET", "days": {"2026-10-31": night}})
            store.save_schedule_month("2026-10", october["entries"], october["revision"])
        status, result = self.json_request("/api/handover/recurring", "POST", payload)
        self.assertEqual(status, 400, result)
        self.assertIn("2026-11-01", result["error"])
        with Store(path) as store:
            self.assertEqual(store.handover_notes(), [])
            october = store.schedule_month("2026-10")
            october["entries"] = [row for row in october["entries"] if row["row_id"] != "duplicate"]
            store.save_schedule_month("2026-10", october["entries"], october["revision"])
        wrong = {**payload, "task": {**task, "assignee_id": other["id"]}}
        status, result = self.json_request("/api/handover/recurring", "POST", wrong)
        self.assertEqual(status, 400, result)
        self.assertIn("sorumlu", result["error"])
        status, result = self.json_request("/api/handover/recurring", "POST", payload)
        self.assertEqual(status, 200, result)
        with Store(path) as store:
            notes = store.handover_notes()
            self.assertEqual([(n["date"], n["shift_link"]["date"], n["shift_link"]["row_id"]) for n in notes],
                             [("2026-10-25", "2026-10-24", "oct-row"),
                              ("2026-11-01", "2026-10-31", "oct-row"),
                              ("2026-11-08", "2026-11-07", "nov-row")])
            self.assertTrue(all(store.handover_shift_is_current(note) for note in notes))
            october = store.schedule_month("2026-10")
            del october["entries"][0]["days"]["2026-10-31"]
            store.save_schedule_month("2026-10", october["entries"], october["revision"])
        status, replay = self.json_request("/api/handover/recurring", "POST", payload)
        self.assertEqual(status, 200, replay)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["ids"], result["ids"])

    def test_recurring_shift_assignee_preview_is_read_only_and_refuses_ambiguous_matches(self):
        first = self.add_person("İlk sorumlu")
        second = self.add_person("İkinci sorumlu")
        third = self.add_person("Üçüncü sorumlu")
        path = Path(self.temp.name) / "data.sqlite3"
        night = {"kind": "work", "start": "22:00", "end": "06:00"}
        with Store(path) as store:
            store.save_schedule_month("2026-10", [
                {"row_id": "first", "employee_id": first["id"], "section": "MARKET",
                 "days": {"2026-10-24": night}},
                {"row_id": "second", "employee_id": second["id"], "section": "MARKET",
                 "days": {"2026-10-31": night}},
            ], store.schedule_month("2026-10")["revision"])
            store.save_schedule_month("2026-11", [
                {"row_id": "second-nov", "employee_id": second["id"], "section": "MARKET",
                 "days": {"2026-11-07": night}},
                {"row_id": "third-nov", "employee_id": third["id"], "section": "MARKET",
                 "days": {"2026-11-07": night}},
            ], store.schedule_month("2026-11")["revision"])
        task = {"date": "2026-10-25", "kind": "task", "section": "MARKET", "shift": "Gece",
                "assignee_id": first["id"], "due_date": "2026-10-25", "text": "Sayım",
                "shift_link": {"row_id": "first", "employee_id": first["id"],
                               "start": "22:00", "end": "06:00", "date": "2026-10-24"}}
        payload = {"task": task, "repeat": "weekly", "until": "2026-11-08"}
        status, result = self.json_request("/api/handover/recurring-assignees-preview", "POST", payload)
        self.assertEqual(status, 200, result)
        self.assertEqual([(entry["date"], entry["employee_id"], entry["matches"]) for entry in result["dates"]],
                         [("2026-10-25", first["id"], 1), ("2026-11-01", second["id"], 1),
                          ("2026-11-08", None, 2)])
        with Store(path) as store:
            self.assertEqual(store.handover_notes(), [])
            self.assertEqual(store._setting("handover_recurring_requests", {}), {})
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        route = "/api/handover/recurring-assignees-preview"
        self.assertEqual(self.cookie_request(route, "POST", payload, cookie=admin)[0], 200)
        for role in ("viewer", "operator"):
            self.assertEqual(self.cookie_request("/api/users", "PUT",
                {"username": role, "password": "parola1", "role": role}, cookie=admin)[0], 200)
            status, _, cookie = self.cookie_request("/api/auth/login", "POST",
                {"username": role, "password": "parola1"})
            self.assertEqual(status, 200)
            self.assertEqual(self.cookie_request(route, "POST", payload, cookie=cookie)[0], 403)
        with Store(path) as store:
            with store.connection:
                store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                         (2**53, "Büyük kimlik"))
            november = store.schedule_month("2026-11")
            november["entries"] = [{"row_id": "unsafe", "employee_id": 2**53, "section": "MARKET",
                                    "days": {"2026-11-07": night}}]
            store.save_schedule_month("2026-11", november["entries"], november["revision"])
        status, result, _ = self.cookie_request(route, "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual((result["dates"][-1]["matches"], result["dates"][-1]["employee_id"],
                          result["dates"][-1]["name"]), (1, None, None))
        with Store(path) as store:
            november = store.schedule_month("2026-11")
            november["entries"].append({"row_id": "safe", "employee_id": second["id"], "section": "MARKET",
                                         "days": {"2026-11-07": night}})
            store.save_schedule_month("2026-11", november["entries"], november["revision"])
        status, result, _ = self.cookie_request(route, "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual((result["dates"][-1]["matches"], result["dates"][-1]["employee_id"]), (2, None))
        with Store(path) as store:
            october = store.schedule_month("2026-10")
            del october["entries"][0]["days"]["2026-10-24"]
            store.save_schedule_month("2026-10", october["entries"], october["revision"])
        status, result, _ = self.cookie_request(route, "POST", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("vardiya değişmiş", result["error"])

    def test_handover_template_generated_id_collisions_preserve_records(self):
        with Store(self.server.data_path) as store:
            checklist = store.add_handover_checklist_template("Sayım", ["İncele"])
            payload = {"name": "Seri", "section": "MARKET", "shift": "Sabah",
                       "text": "Sayım", "repeat": "weekly", "checklist": []}
            recurring = store.save_recurring_handover_template(payload)
            before = (store.handover_checklist_templates(), store.recurring_handover_templates())
            with patch("storage.secrets.token_hex", return_value=checklist["id"]):
                with self.assertRaisesRegex(ValueError, "kimliği.*çakıştı"):
                    store.add_handover_checklist_template("Yeni", ["Kontrol"])
            with patch("storage.secrets.token_hex", return_value=recurring["id"]):
                with self.assertRaisesRegex(ValueError, "kimliği.*çakıştı"):
                    store.save_recurring_handover_template(dict(payload, name="Yeni seri"))
            self.assertEqual((store.handover_checklist_templates(),
                              store.recurring_handover_templates()), before)

    def test_handover_template_changes_recheck_session_after_backup(self):
        status, check = self.json_request("/api/handover-checklist-templates", "POST",
                                          {"name": "Mevcut", "steps": ["Sayım"]})
        self.assertEqual(status, 200, check)
        route = "/api/handover/recurring-templates"
        template = {"name": "Seri", "section": "MARKET", "shift": "Sabah",
                    "text": "Sayım", "repeat": "weekly", "checklist": []}
        status, recurring = self.json_request(route, "POST", template)
        self.assertEqual(status, 200, recurring)
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "Yönetici", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        cases = [
            ("add_handover_checklist_template", "/api/handover-checklist-templates",
             {"name": "Yeni", "steps": ["Kontrol"]}),
            ("delete_handover_checklist_template", "/api/handover-checklist-templates",
             {"delete": check["template"]["id"]}),
            ("save_recurring_handover_template", route, dict(template, name="Yeni seri")),
            ("delete_recurring_handover_template", route, {"delete": recurring["template"]["id"]}),
        ]
        with Store(self.server.data_path) as store:
            before = (store.handover_checklist_templates(), store.recurring_handover_templates())
        for index, (method, path, payload) in enumerate(cases, 2):
            with self.subTest(method=method):
                original = getattr(Store, method)
                password = f"parola{index}"
                def change_user_after_backup(store, *args, **kwargs):
                    backup = store._backup_before_change
                    def backup_then_change():
                        backup()
                        with Store(self.server.data_path) as other:
                            other.save_user("Yönetici", password, "admin")
                    with patch.object(store, "_backup_before_change", side_effect=backup_then_change):
                        return original(store, *args, **kwargs)
                with patch.object(Store, method, autospec=True, side_effect=change_user_after_backup):
                    status, result, _ = self.cookie_request(path, "POST", payload, cookie=admin)
                self.assertEqual(status, 400, result)
                self.assertIn("oturumu", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual((store.handover_checklist_templates(),
                                      store.recurring_handover_templates()), before)
                status, _, admin = self.cookie_request("/api/auth/login", "POST",
                    {"username": "Yönetici", "password": password})
                self.assertEqual(status, 200)

    def test_handover_generated_id_collision_preserves_existing_notes(self):
        person = self.add_person("Görevli")
        status, first = self.json_request("/api/handover", "POST",
                                          {"date": "2026-10-10", "text": "Mevcut not"})
        self.assertEqual(status, 200, first)
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Sayım"}
        series = {"request_id": "recurring-collision-2026", "task": task,
                  "repeat": "weekly", "until": "2026-10-17"}
        with Store(self.server.data_path) as store:
            before = store.handover_notes()
            with patch("storage.secrets.token_hex", return_value=first["note"]["id"]):
                with self.assertRaisesRegex(ValueError, "kimliği.*çakıştı"):
                    store.add_handover_note({"date": "2026-10-11", "text": "Yeni not"})
                with self.assertRaisesRegex(ValueError, "kimliği.*çakıştı"):
                    store.add_recurring_handover_tasks(series)
            with patch("storage.secrets.token_hex", side_effect=["a" * 12, "a" * 12]):
                with self.assertRaisesRegex(ValueError, "kimliği.*çakıştı"):
                    store.add_recurring_handover_tasks(series)
            self.assertEqual(store.handover_notes(), before)
            self.assertNotIn(series["request_id"], store._handover_recurring_requests())

    def test_handover_duplicate_note_id_never_updates_or_deletes_either_record(self):
        status, first = self.json_request("/api/handover", "POST",
                                          {"date": "2026-10-10", "text": "İlk not"})
        self.assertEqual(status, 200, first)
        status, second = self.json_request("/api/handover", "POST",
                                           {"date": "2026-10-11", "text": "Diğer not"})
        self.assertEqual(status, 200, second)
        with Store(self.server.data_path) as store, store.connection:
            notes = store.handover_notes()
            notes[1]["id"] = notes[0]["id"]
            store._write_setting("handover_notes", notes)
        for mutation in ({"status": "read"}, {"delete": True}):
            with self.subTest(mutation=mutation):
                status, result = self.json_request("/api/handover", "POST",
                                                   {"id": notes[0]["id"], **mutation})
                self.assertEqual(status, 400, result)
                self.assertIn("birden fazla", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store.handover_notes(), notes)

    def test_handover_changes_recheck_session_after_backup(self):
        status, initial = self.json_request("/api/handover", "POST",
                                            {"date": "2026-10-10", "text": "Mevcut not"})
        self.assertEqual(status, 200, initial)
        note_id = initial["note"]["id"]
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "Yönetici", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        cases = [
            ("add_handover_note", {"date": "2026-10-11", "text": "Yeni not"}, "parola2"),
            ("update_handover_note", {"id": note_id, "status": "read"}, "parola3"),
        ]
        for method, payload, new_password in cases:
            with self.subTest(method=method):
                original = getattr(Store, method)
                def change_user_after_backup(store, *args, **kwargs):
                    backup = store._backup_before_change
                    def backup_then_change():
                        backup()
                        with Store(self.server.data_path) as other:
                            other.save_user("Yönetici", new_password, "admin")
                    with patch.object(store, "_backup_before_change", side_effect=backup_then_change):
                        return original(store, *args, **kwargs)
                with patch.object(Store, method, autospec=True, side_effect=change_user_after_backup):
                    status, result, _ = self.cookie_request("/api/handover", "POST", payload, cookie=admin)
                self.assertEqual(status, 400, result)
                self.assertIn("oturumu", result["error"])
                with Store(self.server.data_path) as store:
                    notes = store.handover_notes()
                    self.assertEqual(len(notes), 1)
                    self.assertEqual((notes[0]["id"], notes[0]["status"]), (note_id, "open"))
                status, _, admin = self.cookie_request("/api/auth/login", "POST",
                    {"username": "Yönetici", "password": new_password})
                self.assertEqual(status, 200)

    def test_recurring_task_creation_rechecks_session_after_backup(self):
        person = self.add_person("Görevli")
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "Yönetici", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Sayım"}
        payload = {"request_id": "recurring-auth-test-2026", "task": task,
                   "repeat": "weekly", "until": "2026-10-17"}
        original = Store.add_recurring_handover_tasks
        def change_user_after_backup(store, data, authorize=None):
            backup = store._backup_before_change
            def backup_then_change():
                backup()
                with Store(self.server.data_path) as other:
                    other.save_user("Yönetici", "yeni-parola", "admin")
            with patch.object(store, "_backup_before_change", side_effect=backup_then_change):
                return original(store, data, authorize=authorize)
        with patch.object(Store, "add_recurring_handover_tasks", autospec=True, side_effect=change_user_after_backup):
            status, result, _ = self.cookie_request("/api/handover/recurring", "POST", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.handover_notes(), [])
            self.assertEqual(store._setting("handover_recurring_requests", {}), {})

    def test_recurring_tasks_allow_one_assignee_per_date_with_atomic_shift_checks(self):
        first = self.add_person("İlk sorumlu")
        second = self.add_person("Diğer sorumlu")
        path = Path(self.temp.name) / "data.sqlite3"
        shift = {"kind": "work", "start": "08:00", "end": "16:00"}
        with Store(path) as store:
            store.save_schedule_month("2026-10", [
                {"row_id": "first", "employee_id": first["id"], "section": "MARKET",
                 "days": {"2026-10-10": shift}},
                {"row_id": "second", "employee_id": second["id"], "section": "MARKET",
                 "days": {"2026-10-17": shift}},
            ], store.schedule_month("2026-10")["revision"])
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": first["id"], "due_date": "2026-10-10", "text": "Sayım",
                "shift_link": {"row_id": "first", "employee_id": first["id"],
                               "start": "08:00", "end": "16:00", "date": "2026-10-10"}}
        payload = {"request_id": "per-date-recurring-2026", "task": task,
                   "repeat": "weekly", "until": "2026-10-17",
                   "assignees_by_date": {"2026-10-10": first["id"], "2026-10-17": second["id"]}}
        route = "/api/handover/recurring"
        for invalid in (
            {"2026-10-10": first["id"]},
            {"2026-10-10": second["id"], "2026-10-17": second["id"]},
            {"2026-10-10": first["id"], "2026-10-17": 2**53},
            {"2026-10-10": first["id"], "2026-10-17": first["id"]},
        ):
            status, _ = self.json_request(route, "POST", {**payload, "assignees_by_date": invalid})
            self.assertEqual(status, 400)
        with Store(path) as store:
            self.assertEqual(store.handover_notes(), [])
            self.assertEqual(store._setting("handover_recurring_requests", {}), {})
        status, result = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200, result)
        with Store(path) as store:
            notes = store.handover_notes()
            self.assertEqual([note["assignee_id"] for note in notes], [first["id"], second["id"]])
            self.assertEqual([note["shift_link"]["employee_id"] for note in notes], [first["id"], second["id"]])
            self.assertTrue(all(store.handover_shift_is_current(note) for note in notes))
            history = next(item for item in store.change_history() if item["action"] == "handover.recurring.add")
            self.assertEqual([item["assignee_id"] for item in history["details"]["tasks"]], [first["id"], second["id"]])
        status, replay = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["ids"], result["ids"])
        changed = {**payload, "assignees_by_date": {
            "2026-10-10": first["id"], "2026-10-17": first["id"]}}
        self.assertEqual(self.json_request(route, "POST", changed)[0], 400)

    def test_recurring_date_assignees_accept_the_31_task_limit(self):
        first = self.add_person("Gündüz görevlisi")
        second = self.add_person("Akşam görevlisi")
        task = {"date": "2026-10-01", "kind": "task", "section": "MARKET", "shift": "Günlük",
                "assignee_id": first["id"], "due_date": "2026-10-01", "text": "Kontrol"}
        dates = {f"2026-10-{day:02d}": first["id"] if day % 2 else second["id"]
                 for day in range(1, 32)}
        payload = {"request_id": "per-date-limit-test-2026", "task": task,
                   "repeat": "daily", "until": "2026-10-31", "assignees_by_date": dates}
        status, result = self.json_request("/api/handover/recurring", "POST", payload)
        self.assertEqual(status, 200, result)
        self.assertEqual(len(result["ids"]), 31)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            notes = store.handover_notes()
            self.assertEqual({note["date"]: note["assignee_id"] for note in notes}, dates)
        oversized = {**payload, "request_id": "per-date-excess-test-2026", "until": "2026-11-01",
                     "assignees_by_date": {**dates, "2026-11-01": first["id"]}}
        self.assertEqual(self.json_request("/api/handover/recurring", "POST", oversized)[0], 400)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            self.assertEqual(len(store.handover_notes()), 31)

    def test_recurring_handover_tasks_require_admin(self):
        person = self.add_person("Yetki denemesi")
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "admin", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        task = {"date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "Sabah",
                "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Kontrol"}
        payload = {"request_id": "recurring-auth-test-2026", "task": task,
                   "repeat": "daily", "until": "2026-10-11"}
        for role in ("viewer", "operator"):
            self.assertEqual(self.cookie_request("/api/users", "PUT",
                {"username": role, "password": "parola1", "role": role}, cookie=admin)[0], 200)
            status, _, cookie = self.cookie_request("/api/auth/login", "POST",
                {"username": role, "password": "parola1"})
            self.assertEqual(status, 200)
            self.assertEqual(self.cookie_request("/api/handover/recurring", "POST", payload, cookie=cookie)[0], 403)
            template = {"name": "Kasa haftalık", "section": "MARKET", "shift": "Sabah",
                        "text": "Kontrol", "repeat": "weekly", "checklist": ["Sayım"]}
            self.assertEqual(self.cookie_request(
                "/api/handover/recurring-templates", "POST", template, cookie=cookie,
            )[0], 403)
        status, result, _ = self.cookie_request("/api/handover/recurring", "POST", payload, cookie=admin)
        self.assertEqual(status, 200)
        self.assertEqual(len(result["ids"]), 2)
        status, saved, _ = self.cookie_request(
            "/api/handover/recurring-templates", "POST", template, cookie=admin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["template"]["name"], "Kasa haftalık")
        self.assertEqual(self.cookie_request("/api/duty-board?date=2026-10-10", cookie=cookie)[0], 403)

    def test_recurring_handover_templates_persist_without_creating_tasks(self):
        template = {"name": "Haftalık kasa", "section": "MARKET", "shift": "Sabah",
                    "text": "Kasa kontrolü", "repeat": "weekly", "checklist": ["Sayım"]}
        status, result = self.json_request("/api/handover/recurring-templates", "POST", template)
        self.assertEqual(status, 200, result)
        saved = result["template"]
        self.assertEqual(saved["section"], template["section"])
        self.assertEqual(saved["checklist"], template["checklist"])
        self.assertEqual(self.json_request("/api/handover?from=2026-10-25&to=2026-10-25")[1]["notes"], [])
        board = self.json_request("/api/duty-board?date=2026-10-25")[1]
        self.assertEqual(board["recurring_task_templates"], [saved])
        self.assertTrue(board["can_manage_recurring_templates"])

        self.assertEqual(self.json_request("/api/handover/recurring-templates", "POST", template)[0], 400)
        for invalid in (
            dict(template, repeat="monthly"),
            dict(template, name=""),
            dict(template, checklist=[""]),
            dict(template, checklist=["x" * 101]),
        ):
            self.assertEqual(self.json_request("/api/handover/recurring-templates", "POST", invalid)[0], 400)

        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_recurring_handover_template(dict(template, name="Geri alınan"))
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.delete_recurring_handover_template(saved["id"])
            self.assertEqual(store.recurring_handover_templates(), [saved])

        self.assertEqual(self.json_request("/api/handover/recurring-templates", "POST",
                                           {"delete": saved["id"]})[0], 200)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            for action in ("handover.recurring_template.add", "handover.recurring_template.delete"):
                details = store.change_history(action=action)[0]["details"]
                self.assertEqual(details, {"id": saved["id"], "name": template["name"],
                                           "section": template["section"], "shift": template["shift"],
                                           "repeat": template["repeat"]})
        self.assertEqual(self.json_request("/api/duty-board?date=2026-10-25")[1]["recurring_task_templates"], [])
        self.assertEqual(self.json_request("/api/handover?from=2026-10-25&to=2026-10-25")[1]["notes"], [])

    def test_handover_checklist_mutations_roll_back_with_history_failure(self):
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            person = store.add_person("Kontrol sorumlusu")
            note = store.add_handover_note({"date": "2026-10-10", "kind": "task", "section": "MARKET",
                "shift": "Sabah", "assignee_id": person["id"], "due_date": "2026-10-10",
                "text": "Kontrol", "checklist": ["Kontrol et"]})
            store.update_handover_note(note["id"], status="claimed")
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.update_handover_note(note["id"], checklist_index=0, checked=True, expected_checked=False)
            self.assertFalse(store.handover_notes()[0]["checklist"][0]["checked"])
            store.update_handover_note(note["id"], checklist_index=0, checked=True, expected_checked=False)
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.update_handover_note(note["id"], receive=True)
            self.assertNotIn("received_at", store.handover_notes()[0])
            store.update_handover_note(note["id"], receive=True)
            self.assertEqual(store.change_history(action="handover.checklist")[0]["details"],
                             {"date": "2026-10-10", "note_id": note["id"], "checklist_index": 0, "checked": True,
                              "previous_status": "claimed", "status": "claimed"})
            self.assertEqual(store.change_history(action="handover.receive")[0]["details"],
                             {"date": "2026-10-10", "note_id": note["id"],
                              "previous_status": "claimed", "status": "claimed"})

    def test_exit_close_groups_people_and_rolls_back_with_history_failure(self):
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as store:
            people = [store.add_person(name) for name in ("Birinci", "İkinci", "Gelecek")]
            for person, exit_date in zip(people, ("2026-10-01", "2026-10-31", "2026-11-02")):
                store.save_employee_profile(person["id"], {"exit_date": exit_date})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.close_exited_people(date(2026, 11, 1))
            self.assertTrue(all(person["active"] for person in store.people()))
            self.assertEqual(store.change_history(action="people.exit_close"), [])
            self.assertEqual(store.close_exited_people(date(2026, 11, 1)),
                             [people[0]["id"], people[1]["id"]])
            details = store.change_history(action="people.exit_close")[0]["details"]
            self.assertEqual(details["people"], [people[0]["id"], people[1]["id"]])
            self.assertEqual(details["employees"], [
                {"employee_id": people[0]["id"], "name": "Birinci", "exit_date": "2026-10-01"},
                {"employee_id": people[1]["id"], "name": "İkinci", "exit_date": "2026-10-31"},
            ])
            self.assertTrue(next(person for person in store.people() if person["id"] == people[2]["id"])["active"])

    def test_exit_close_reads_profile_after_competing_writer_commits(self):
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as writer:
            person = writer.add_person("Eşzamanlı Çıkış")
            writer.save_employee_profile(person["id"], {"exit_date": "2026-10-01"})
            ready, proceed, attempted = threading.Event(), threading.Event(), threading.Event()
            results, failures = [], []

            def close_in_other_connection():
                try:
                    with Store(path) as store:
                        store.connection.set_trace_callback(
                            lambda sql: attempted.set() if sql.startswith("BEGIN IMMEDIATE") else None)
                        ready.set()
                        if not proceed.wait(5):
                            raise AssertionError("İkinci işlem başlatılmadı")
                        results.append(store.close_exited_people(date(2026, 11, 1)))
                except Exception as exc:
                    failures.append(exc)
                    ready.set()

            thread = threading.Thread(target=close_in_other_connection, daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(5))
                writer.connection.execute("BEGIN IMMEDIATE")
                profiles = writer.employee_profiles()
                profiles[str(person["id"])]["exit_date"] = "2026-12-01"
                writer._write_setting("employee_profiles", profiles)
                proceed.set()
                self.assertTrue(attempted.wait(5))
                writer.connection.commit()
                thread.join(10)
                self.assertFalse(thread.is_alive())
                self.assertEqual(failures, [])
                self.assertEqual(results, [[]])
                self.assertTrue(writer.people()[0]["active"])
            finally:
                writer.connection.rollback()
                proceed.set()
                thread.join(10)

    def test_balance_opening_history_records_both_values_and_rolls_back(self):
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as store:
            person = store.add_person("Bakiye Testi")
            store.save_balance_opening(person["id"], 2026, 5, 2)
            store.save_balance_opening(person["id"], 2026, 6, 3.5)
            records = store.change_history(action="balance.opening")
            self.assertEqual(
                [(entry["details"]["previous_overtime_hours"], entry["details"]["overtime_hours"])
                 for entry in records], [(2.0, 3.5), (None, 2.0)],
            )
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_balance_opening(person["id"], 2026, 7, 4)
            self.assertEqual(store.balance_openings(2026)[person["id"]],
                             {"annual_leave_days": 6.0, "overtime_hours": 3.5})
            self.assertEqual(len(store.change_history(action="balance.opening")), 2)

    def test_balance_history_reads_previous_value_after_competing_writer_commits(self):
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as writer:
            person = writer.add_person("Eşzamanlı Bakiye Testi")
            writer.save_balance_opening(person["id"], 2026, 5, 2)
            ready, proceed, attempted = threading.Event(), threading.Event(), threading.Event()
            failures = []

            def save_in_other_connection():
                try:
                    with Store(path) as store:
                        def trace(sql):
                            if sql.startswith("BEGIN IMMEDIATE") or sql.startswith("INSERT INTO employee_balance_openings"):
                                attempted.set()
                        store.connection.set_trace_callback(trace)
                        ready.set()
                        if not proceed.wait(5):
                            raise AssertionError("İkinci kayıt başlatılmadı")
                        store.save_balance_opening(person["id"], 2026, 7, 9)
                except Exception as exc:
                    failures.append(exc)
                    ready.set()

            with patch.object(Store, "_backup_before_change"):
                thread = threading.Thread(target=save_in_other_connection, daemon=True)
                thread.start()
                try:
                    self.assertTrue(ready.wait(5))
                    self.assertFalse(failures)
                    writer.connection.execute("BEGIN IMMEDIATE")
                    writer.connection.execute(
                        "UPDATE employee_balance_openings SET annual_leave_days=10, overtime_hours=8 "
                        "WHERE employee_id=? AND year=2026", (person["id"],),
                    )
                    proceed.set()
                    self.assertTrue(attempted.wait(5))
                    writer.connection.commit()
                finally:
                    writer.connection.rollback()
                    proceed.set()
                    thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertFalse(failures)
            detail = writer.change_history(action="balance.opening")[0]["details"]
            self.assertEqual((detail["previous_annual_leave_days"], detail["previous_overtime_hours"]), (10, 8))
            self.assertEqual((detail["annual_leave_days"], detail["overtime_hours"]), (7, 9))

    def test_schedule_and_attendance_empty_states_offer_accessible_recovery(self):
        status, _, html = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'id="schedule-empty" class="empty-filter" role="status" aria-live="polite"', html)
        self.assertIn(b'id="attendance-empty" class="empty-filter" role="status" aria-live="polite"', html)

        status, _, script = self.request("/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b'data-empty-action="clear-schedule-filters"', script)
        self.assertIn(b'data-empty-action="clear-filters"', script)
        self.assertIn(b"function captureViewContext", script)
        self.assertIn(b"function restoreViewContext", script)

    def test_startup_profile_is_bounded_private_and_recorded_once(self):
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as store, store.connection:
            store._write_setting("startup_performance", [{"old": index} for index in range(20)])
        ticks = iter([1.0, 1.1, 1.3, 1.4, 1.7, 2.2])
        profiler = main.StartupProfiler(clock=lambda: next(ticks))
        for stage in ("server", "interface_import", "mobile", "window"):
            profiler.mark(stage)
        profiler.record(path)
        profiler.record(path)
        status, result = self.json_request("/api/diagnostics/errors")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["startup"]), 20)
        sample = result["startup"][-1]
        self.assertEqual(sample["total_ms"], 1200)
        self.assertEqual(sample["stages_ms"], {
            "server": 100, "interface_import": 200, "mobile": 100, "window": 300, "page_loaded": 500,
        })
        self.assertEqual(set(sample), {"id", "at", "version", "stages_ms", "total_ms"})
        self.assertNotIn(str(path), json.dumps(sample))

    def test_startup_profile_includes_module_loading_in_total(self):
        path = Path(self.temp.name) / "data.sqlite3"
        ticks = iter([1.0, 2.0])
        profiler = main.StartupProfiler(clock=lambda: next(ticks), module_import_seconds=0.125)
        self.assertTrue(profiler.record(path))
        with Store(path) as store:
            sample = store._setting("startup_performance", [])[-1]
        self.assertEqual(sample["stages_ms"], {"modules": 125, "page_loaded": 1000})
        self.assertEqual(sample["total_ms"], 1125)
        self.assertGreaterEqual(main._MODULE_IMPORT_SECONDS, 0)

    def test_startup_initialization_is_recorded_before_or_after_page_load(self):
        for first in ("initialization", "page"):
            with self.subTest(first=first):
                path = Path(self.temp.name) / f"startup-{first}.sqlite3"
                ticks = iter([1.0, 2.0, 3.0])
                profiler = main.StartupProfiler(clock=lambda: next(ticks), module_import_seconds=0.125)
                if first == "initialization":
                    self.assertTrue(profiler.record_initialization(path, "complete"))
                    self.assertTrue(profiler.record(path))
                    expected = 1125
                else:
                    self.assertTrue(profiler.record(path))
                    self.assertTrue(profiler.record_initialization(path, "partial"))
                    expected = 2125
                self.assertIsNone(profiler.record_initialization(path, "complete"))
                with Store(path) as store:
                    history = store._setting("startup_performance", [])
                self.assertEqual(len(history), 1)
                self.assertEqual(history[0]["initialization"], {
                    "total_ms": expected, "outcome": "complete" if first == "initialization" else "partial",
                })
                self.assertNotIn(str(path), json.dumps(history))

    def test_startup_initialization_preserves_changed_or_invalid_history(self):
        path = Path(self.temp.name) / "startup-history.sqlite3"
        profiler = main.StartupProfiler(clock=lambda: 1)
        self.assertTrue(profiler.record(path))
        with Store(path) as store, store.connection:
            store._write_setting("startup_performance", [{"other": "preserve"}])
        with patch.object(main.sys, "stderr", StringIO()):
            self.assertFalse(profiler.record_initialization(path, "partial"))
        with Store(path) as store:
            self.assertEqual(store._setting("startup_performance", []), [{"other": "preserve"}])
        invalid = main.StartupProfiler(clock=lambda: 1)
        with Store(path) as store, store.connection:
            store._write_setting("startup_performance", {"invalid": True})
        with patch.object(main.sys, "stderr", StringIO()):
            self.assertFalse(invalid.record(path))
        with Store(path) as store:
            self.assertEqual(store._setting("startup_performance", None), {"invalid": True})
        with self.assertRaises(ValueError):
            main.StartupProfiler(clock=lambda: 1).record_initialization(path, "ready")

    def test_startup_initialization_reports_storage_failure(self):
        path = Path(self.temp.name) / "startup-failure.sqlite3"
        for early in (True, False):
            with self.subTest(early=early):
                profiler = main.StartupProfiler(clock=lambda: 1)
                output = StringIO()
                if early:
                    self.assertTrue(profiler.record_initialization(path, "partial"))
                with patch("storage.Store", side_effect=sqlite3.OperationalError("sensitive path")), \
                        patch.object(main.sys, "stderr", output):
                    self.assertFalse(profiler.record(path))
                if not early:
                    self.assertFalse(profiler.record_initialization(path, "partial"))
                self.assertIn("OperationalError", output.getvalue())
                self.assertNotIn("sensitive path", output.getvalue())
        profiler = main.StartupProfiler(clock=lambda: 1)
        self.assertTrue(profiler.record(path))
        with patch("storage.Store", side_effect=sqlite3.OperationalError("sensitive path")), \
                patch.object(main.sys, "stderr", StringIO()) as output:
            self.assertFalse(profiler.record_initialization(path, "partial"))
        self.assertIn("OperationalError", output.getvalue())
        self.assertNotIn("sensitive path", output.getvalue())

    def test_startup_initialization_targets_its_own_sample(self):
        path = Path(self.temp.name) / "startup-multiple.sqlite3"
        first = main.StartupProfiler(clock=lambda: 1)
        second = main.StartupProfiler(clock=lambda: 1)
        self.assertTrue(first.record(path))
        self.assertTrue(second.record(path))
        self.assertTrue(first.record_initialization(path, "partial"))
        self.assertTrue(second.record_initialization(path, "complete"))
        with Store(path) as store:
            history = store._setting("startup_performance", [])
        self.assertEqual([sample["id"] for sample in history], [first.sample_id, second.sample_id])
        self.assertEqual([sample["initialization"]["outcome"] for sample in history], ["partial", "complete"])

    def test_startup_profile_failure_is_not_overwritten_by_later_success(self):
        self.server.startup_profile_status_lock = threading.Lock()
        self.server.startup_profile_status = "pending"
        main._update_startup_profile_status(self.server, False)
        main._update_startup_profile_status(self.server, True)
        main._update_startup_profile_status(self.server, None)
        self.assertEqual(self.server.startup_profile_status, "failed")

    def test_startup_profile_reports_storage_failure_without_details(self):
        profiler = main.StartupProfiler(clock=lambda: 1)
        output = StringIO()
        with patch("storage.Store", side_effect=sqlite3.OperationalError("sensitive path")), \
                patch.object(main.sys, "stderr", output):
            self.assertFalse(profiler.record(Path(self.temp.name) / "data.sqlite3"))
        self.assertIn("OperationalError", output.getvalue())
        self.assertNotIn("sensitive path", output.getvalue())

    def test_startup_profile_preserves_invalid_existing_history(self):
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as store, store.connection:
            store._write_setting("startup_performance", {"unexpected": "preserve"})
        with patch.object(main.sys, "stderr", StringIO()):
            self.assertFalse(main.StartupProfiler(clock=lambda: 1).record(path))
        with Store(path) as store:
            self.assertEqual(store._setting("startup_performance", None), {"unexpected": "preserve"})

    def test_default_data_file_migrates_legacy_state_into_application_folder(self):
        root = Path(self.temp.name)
        legacy = root / "local" / "VardiyaPuantaj"
        legacy.mkdir(parents=True)
        source_db = legacy / "vardiya_puantaj.sqlite3"
        connection = sqlite3.connect(source_db)
        try:
            connection.execute("CREATE TABLE sample (value TEXT)")
            connection.execute("INSERT INTO sample VALUES ('preserved')")
            connection.commit()
        finally:
            connection.close()
        (legacy / "browser").mkdir()
        (legacy / "browser" / "profile.dat").write_text("browser state", encoding="utf-8")
        app_directory = root / "application"
        app_directory.mkdir()

        with patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}, clear=True):
            with patch.object(main, "app_root", return_value=app_directory), \
                    patch.object(main.sys, "frozen", False, create=True):
                result = main.data_file()

        expected = app_directory / "data" / "vardiya_puantaj.sqlite3"
        self.assertEqual(result, expected)
        connection = sqlite3.connect(result)
        try:
            self.assertEqual(connection.execute("SELECT value FROM sample").fetchone()[0], "preserved")
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            connection.close()
        self.assertTrue(source_db.is_file())
        self.assertEqual(
            (app_directory / "data" / "browser" / "profile.dat").read_text(encoding="utf-8"),
            "browser state",
        )

    def test_frozen_data_file_uses_executable_directory_not_environment_override(self):
        root = Path(self.temp.name)
        executable = root / "application" / "VardiyaPuantaj.exe"
        executable.parent.mkdir()
        configured = root / "configured-elsewhere"
        with patch.dict(os.environ, {
            "LOCALAPPDATA": str(root / "local"),
            "VARDIYA_PUANTAJ_DATA_DIR": str(configured),
        }, clear=True):
            with patch.object(main.sys, "frozen", True, create=True), \
                    patch.object(main.sys, "executable", str(executable)):
                result = main.data_file()

        self.assertEqual(result, executable.parent / "data" / "vardiya_puantaj.sqlite3")
        self.assertFalse(configured.exists())

    def request(self, path, method="GET", body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            status, headers, body = error.code, error.headers, error.read()
            error.close()
            return status, headers, body

    def json_request(self, path, method="GET", body=None):
        status, _, body = self.request(path, method, body)
        return status, json.loads(body.decode("utf-8"))

    def add_person(self, name="Ayşe Yılmaz"):
        status, payload = self.json_request("/api/people", "POST", {"name": name})
        self.assertEqual(status, 201)
        return payload["person"]

    def test_cost_scenarios_preserve_records_and_page_during_concurrent_saves(self):
        import operations

        scenario = {"name": "Yeni", "rates": {}, "hours_per_month": 225,
                    "overtime_multiplier": 1.5, "holiday_multiplier": 2}
        with Store(self.server.data_path) as store:
            operations.initialize(store.connection)
            with store.connection:
                store.connection.executemany(
                    "INSERT INTO operations_cost_scenarios(id,month,name,payload,created_at) VALUES (?,?,?,?,?)",
                    [(f"existing-{i}", "2026-11", f"Senaryo {i}",
                      json.dumps({key: value for key, value in scenario.items() if key != "name"}),
                      f"2026-01-01T00:00:{i % 60:02d}+00:00") for i in range(99)],
                )
        barrier = threading.Barrier(2)

        def save():
            barrier.wait(timeout=10)
            return self.json_request("/api/operations/cost", "POST", {"month": "2026-11", "scenario": scenario})

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: save(), range(2)))
        self.assertEqual(sorted(status for status, _ in results), [200, 200])
        seen = []
        cursor = ""
        while True:
            path = "/api/operations/cost?" + urlencode({"month": "2026-11", "before": cursor})
            status, listing = self.json_request(path)
            self.assertEqual(status, 200)
            self.assertLessEqual(len(listing["scenarios"]), 20)
            seen.extend(item["id"] for item in listing["scenarios"])
            cursor = listing["next_before"]
            if not cursor:
                break
        with Store(self.server.data_path) as store:
            ids = {row[0] for row in store.connection.execute("SELECT id FROM operations_cost_scenarios")}
        self.assertEqual(len(ids), 101)
        self.assertTrue({f"existing-{i}" for i in range(99)} <= ids)
        self.assertEqual(len(seen), len(ids))
        self.assertEqual(set(seen), ids)
        status, filtered = self.json_request(
            "/api/operations/cost?" + urlencode({"month": "2026-11", "scenario_month": "2026-11"}),
        )
        self.assertEqual(status, 200)
        self.assertTrue(filtered["scenarios"])
        self.assertTrue(all(item["month"] == "2026-11" for item in filtered["scenarios"]))
        status, error = self.json_request("/api/operations/cost?month=2026-11&before=missing")
        self.assertEqual(status, 400)
        self.assertIn("bulunamadı", error["error"])
        with patch("storage.SCHEMA_VERSION", 9), self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(self.server.data_path)
        with closing(sqlite3.connect(self.server.data_path)) as connection, connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual({row[0] for row in connection.execute("SELECT id FROM operations_cost_scenarios")}, ids)
            connection.execute("PRAGMA user_version=9")
        with Store(self.server.data_path) as upgraded:
            self.assertEqual(upgraded.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual({row[0] for row in upgraded.connection.execute("SELECT id FROM operations_cost_scenarios")}, ids)
        status, preview = self.json_request("/api/operations/cost", "POST", {
            "month": "2026-11", **{key: value for key, value in scenario.items() if key != "name"},
        })
        self.assertEqual(status, 200, preview)
        self.assertTrue(preview["estimate_only"])

    def test_schedule_scenarios_persist_separately_and_preserve_live_plan(self):
        person = self.add_person("Senaryo Personeli")
        entry = {"row_id": "scenario-person", "employee_id": person["id"], "section": "MARKET",
                 "slot": 1, "days": {"2026-11-02": {"kind": "work", "start": "09:00", "end": "17:00"}}}
        with Store(self.server.data_path) as store:
            live = store.schedule_month("2026-11")
        saved = []
        for name in ("İlk seçenek", "İkinci seçenek"):
            status, result = self.json_request("/api/schedule/scenarios", "POST", {
                "month": "2026-11", "name": name, "entries": [entry],
            })
            self.assertEqual(status, 201, result)
            saved.append(result["scenario"])
        self.assertNotEqual(saved[0]["id"], saved[1]["id"])
        self.assertEqual(self.json_request("/api/schedule/scenarios?month=2026-11")[1]["scenarios"], saved)
        self.assertEqual(self.json_request("/api/schedule/scenarios?month=2026-12")[1]["scenarios"], [])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-11"), live)
        status, _ = self.json_request("/api/schedule/scenarios/delete", "POST", {
            "month": "2026-11", "id": saved[0]["id"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request("/api/schedule/scenarios?month=2026-11")[1]["scenarios"], saved[1:])
        self.assertEqual(self.json_request("/api/schedule/scenarios/delete", "POST", {
            "month": "2026-11", "id": saved[0]["id"],
        })[0], 400)

    def test_user_management_rechecks_manager_session_under_write_lock(self):
        import operations
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT", {
            "username": "Operator", "password": "abcdef", "role": "operator",
        }, cookie=admin)
        self.assertEqual(status, 200)
        original_authorizer = operations._manager_authorizer
        def revoke_inside_transaction(handler, store):
            check = original_authorizer(handler, store)
            def authorize():
                if store.connection.in_transaction:
                    handler.server.sessions.clear()
                check()
            return authorize
        for path, method, payload in (
            ("/api/users", "PUT", {"username": "Operator", "password": "", "role": "viewer"}),
            ("/api/users/delete", "POST", {"username": "Operator"}),
        ):
            status, _, admin = self.cookie_request("/api/auth/login", "POST", {
                "username": "Admin", "password": "abcdef",
            })
            self.assertEqual(status, 200)
            with Store(self.server.data_path) as store:
                before, history = store._user_records(), store.change_history(action="settings.users")
            with patch("operations._manager_authorizer", side_effect=revoke_inside_transaction):
                status, result, _ = self.cookie_request(path, method, payload, cookie=admin)
            self.assertEqual(status, 400, result)
            with Store(self.server.data_path) as store:
                self.assertEqual(store._user_records(), before)
                self.assertEqual(store.change_history(action="settings.users"), history)

    def test_user_admin_confirmation_uses_current_role_under_lock(self):
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT", {
            "username": "Diğer", "password": "abcdef", "role": "admin", "confirm_admin": True,
        }, cookie=admin)
        self.assertEqual(status, 200)
        original_save_user = Store.save_user
        def concurrent_demotion(store, *args, **kwargs):
            with Store(self.server.data_path) as other:
                original_save_user(other, "Diğer", "", "viewer")
            return original_save_user(store, *args, **kwargs)
        with patch.object(Store, "save_user", concurrent_demotion):
            status, result, _ = self.cookie_request("/api/users", "PUT", {
                "username": "Diğer", "password": "", "role": "admin",
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("ayrıca onaylayın", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(next(user["role"] for user in store.users() if user["username"] == "Diğer"), "viewer")

    def test_initial_user_creation_rejects_concurrent_existing_account(self):
        original_save_user = Store.save_user
        def concurrent_initial_user(store, *args, **kwargs):
            with Store(self.server.data_path) as other:
                original_save_user(other, "İlk Yönetici", "abcdef", "admin")
            return original_save_user(store, *args, **kwargs)
        with patch.object(Store, "save_user", concurrent_initial_user):
            status, result, _ = self.cookie_request("/api/users", "PUT", {
                "username": "İkinci Yönetici", "password": "abcdef", "role": "admin",
            })
        self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store:
            self.assertEqual([user["username"] for user in store.users()], ["İlk Yönetici"])

    def test_permission_change_rechecks_manager_session_under_write_lock(self):
        import operations
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT", {
            "username": "Operator", "password": "abcdef", "role": "operator",
        }, cookie=admin)
        self.assertEqual(status, 200)
        original_authorizer = operations._manager_authorizer
        def revoke_inside_transaction(handler, store):
            check = original_authorizer(handler, store)
            def authorize():
                if store.connection.in_transaction:
                    handler.server.sessions.clear()
                check()
            return authorize
        payload = {"username": "Operator", "permissions": ["schedule.write"], "confirm_sensitive": False}
        with patch("operations._manager_authorizer", side_effect=revoke_inside_transaction):
            status, result, _ = self.cookie_request("/api/access/permissions", "PUT", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store:
            operator = next(user for user in store._user_records() if user["username"] == "Operator")
            self.assertEqual(operator.get("permissions", []), [])
            self.assertEqual(store.change_history(action="access.permissions"), [])
        status, _, admin = self.cookie_request("/api/auth/login", "POST", {
            "username": "Admin", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        self.assertEqual(self.cookie_request("/api/access/permissions", "PUT", payload, cookie=admin)[0], 200)

    def test_portal_link_rechecks_live_session_under_write_lock(self):
        import operations
        employee = self.add_person("Bağlantı testi")["id"]
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        original_authorizer = operations._session_authorizer
        def revoke_inside_transaction(handler, store, permission=None):
            check = original_authorizer(handler, store, permission)
            def authorize():
                if store.connection.in_transaction:
                    handler.server.sessions.clear()
                check()
            return authorize
        with patch("operations._session_authorizer", side_effect=revoke_inside_transaction):
            status, result, _ = self.cookie_request("/api/access/portal-links", "POST", {
                "employee_id": employee, "days": 1,
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_tokens").fetchone()[0], 0)
        status, _, admin = self.cookie_request("/api/auth/login", "POST", {
            "username": "Admin", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/access/portal-links", "POST", {
            "employee_id": employee, "days": 1,
        }, cookie=admin)
        self.assertEqual(status, 200, result)

    def test_announcement_revoked_session_after_backup_preserves_records(self):
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        payload = {"employee_id": None, "title": "Bilgi", "message": "Test", "days": 1}
        original_backup = Store._backup_before_change
        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()
        with patch.object(Store, "_backup_before_change", backup_then_revoke):
            status, result, _ = self.cookie_request("/api/access/announcements", "POST", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_announcements").fetchone()[0], 0)
            self.assertEqual(store.change_history(action="access.portal.announcement"), [])
        status, _, admin = self.cookie_request("/api/auth/login", "POST", {
            "username": "Admin", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/access/announcements", "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        status, result, _ = self.cookie_request("/api/access/announcements/revoke", "POST", {
            "id": result["id"],
        }, cookie=admin)
        self.assertEqual(status, 200, result)

    def test_schedule_scenario_writes_require_backup_and_live_permission(self):
        create = {"month": "2026-11", "name": "Yedek testi", "entries": []}
        root = "/api/schedule/scenarios"
        status, created = self.json_request(root, "POST", create)
        self.assertEqual(status, 201, created)
        delete = {"month": create["month"], "id": created["scenario"]["id"]}
        for route, payload in ((root, create), (root + "/delete", delete)):
            before = self.json_request(root + "?month=2026-11")[1]["scenarios"]
            with Store(self.server.data_path) as store:
                history_before = len(store.change_history(action="schedule.scenario"))
            with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                self.assertEqual(self.json_request(route, "POST", payload)[0], 500)
            authorization = Mock(side_effect=[None, ValueError("işlem yetkisi değişti")])
            with patch("operations._session_authorizer", return_value=authorization):
                with patch.object(Store, "_backup_before_change"):
                    self.assertEqual(self.json_request(route, "POST", payload)[0], 400)
            self.assertEqual(authorization.call_count, 2)
            self.assertEqual(self.json_request(root + "?month=2026-11")[1]["scenarios"], before)
            with Store(self.server.data_path) as store:
                self.assertEqual(len(store.change_history(action="schedule.scenario")), history_before)
        self.assertEqual(self.json_request(root + "/delete", "POST", delete)[0], 200)

    def test_schedule_scenario_rejects_revoked_session_after_backup(self):
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT", {
            "username": "Operator", "password": "abcdef", "role": "operator",
        }, cookie=admin)
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/access/permissions", "PUT", {
            "username": "Operator", "permissions": ["schedule.write"], "confirm_sensitive": True,
        }, cookie=admin)
        self.assertEqual(status, 200)
        status, _, operator = self.cookie_request("/api/auth/login", "POST", {
            "username": "Operator", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change
        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()
        payload = {"month": "2026-11", "name": "Oturum testi", "entries": []}
        with patch.object(Store, "_backup_before_change", backup_then_revoke):
            status, result, _ = self.cookie_request("/api/schedule/scenarios", "POST", payload, cookie=operator)
        self.assertEqual(status, 400, result)
        self.assertIn("oturum", result["error"].lower())
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("schedule_scenarios:2026-11", []), [])
            self.assertEqual(store.change_history(action="schedule.scenario"), [])
        status, _, operator = self.cookie_request("/api/auth/login", "POST", {
            "username": "Operator", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/schedule/scenarios", "POST", payload, cookie=operator)
        self.assertEqual(status, 201, result)
        status, result, _ = self.cookie_request("/api/schedule/scenarios/delete", "POST", {
            "month": "2026-11", "id": result["scenario"]["id"],
        }, cookie=operator)
        self.assertEqual(status, 200, result)

    def test_schedule_scenario_objectives_compare_explicit_metrics_without_writes(self):
        first = self.add_person("Düşük Ücret")
        second = self.add_person("Yüksek Ücret")
        month = "2026-11"
        def shift(row_id, person, slot, days):
            return {"row_id": row_id, "employee_id": person["id"], "section": "MARKET", "slot": slot,
                    "days": days}

        candidates = [
            ("Düşük maliyet, yüksek gece yükü", [
                shift("a-first", first, 1, {
                    "2026-11-02": {"kind": "work", "start": "22:00", "end": "06:00"},
                    "2026-11-03": {"kind": "work", "start": "22:00", "end": "06:00"},
                }),
                shift("a-second", second, 2, {
                    "2026-11-02": {"kind": "work", "start": "09:00", "end": "17:00"},
                }),
            ]),
            ("Yüksek maliyet, dengeli gece yükü", [
                shift("b-first", first, 1, {
                    "2026-11-02": {"kind": "work", "start": "22:00", "end": "06:00"},
                    "2026-11-03": {"kind": "work", "start": "09:00", "end": "17:00"},
                }),
                shift("b-second", second, 2, {
                    "2026-11-02": {"kind": "work", "start": "22:00", "end": "06:00"},
                    "2026-11-03": {"kind": "work", "start": "09:00", "end": "17:00"},
                }),
            ]),
        ]
        for name, entries in candidates:
            status, result = self.json_request("/api/schedule/scenarios", "POST", {
                "month": month, "name": name, "entries": entries,
            })
            self.assertEqual(status, 201, result)
        status, _ = self.json_request("/api/compliance-settings", "PUT", {
            "min_staffing": {"MARKET": 1},
        })
        self.assertEqual(status, 200)
        cost_input = {
            "month": month,
            "scenario": {
                "name": "Kullanıcı varsayımları",
                "rates": {
                    str(first["id"]): {"basis": "hourly", "amount": 100},
                    str(second["id"]): {"basis": "hourly", "amount": 200},
                },
                "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 2,
            },
        }
        status, _ = self.json_request("/api/operations/cost", "POST", cost_input)
        self.assertEqual(status, 200)
        with Store(self.server.data_path) as store:
            import schedule_scenarios
            live_plan = store.schedule_month(month)
            history_count = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
            scenario_count = len(schedule_scenarios.list_scenarios(store, month))
            cost_count = store.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0]
            cost_id = store.connection.execute(
                "SELECT id FROM operations_cost_scenarios WHERE month=?", (month,),
            ).fetchone()["id"]
        path = "/api/schedule/scenarios/evaluate?" + urlencode({
            "month": month, "cost_scenario_id": cost_id,
        })
        status, result = self.json_request(path)
        self.assertEqual(status, 200, result)
        self.assertTrue(result["pareto_available"])
        self.assertIn("gerçek bordro", result["notice"])
        self.assertIn("yalnız o senaryoda vardiyası olan kişileri", result["notice"])
        self.assertIn("kişiler senaryolar arasında değişebilir", result["notice"])
        scenarios = {item["name"]: item for item in result["candidates"]}
        low = scenarios["Düşük maliyet, yüksek gece yükü"]
        balanced = scenarios["Yüksek maliyet, dengeli gece yükü"]
        self.assertTrue(low["rankable"] and balanced["rankable"])
        self.assertTrue(low["pareto"] and balanced["pareto"])
        self.assertLess(low["cost_estimate"], balanced["cost_estimate"])
        self.assertGreater(low["fairness_spread"], balanced["fairness_spread"])
        self.assertTrue(all(item["coverage_configured"] for item in result["candidates"]))
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month(month), live_plan)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0],
                             history_count)
            import schedule_scenarios
            self.assertEqual(len(schedule_scenarios.list_scenarios(store, month)), scenario_count)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0],
                             cost_count)
        incomplete = {
            "month": month,
            "scenario": {
                "name": "Eksik ücret girdisi",
                "rates": {str(first["id"]): {"basis": "hourly", "amount": 100}},
                "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 2,
            },
        }
        status, _ = self.json_request("/api/operations/cost", "POST", incomplete)
        self.assertEqual(status, 200)
        with Store(self.server.data_path) as store:
            incomplete_id = store.connection.execute(
                "SELECT id FROM operations_cost_scenarios WHERE name='Eksik ücret girdisi'",
            ).fetchone()["id"]
        missing_path = "/api/schedule/scenarios/evaluate?" + urlencode({
            "month": month, "cost_scenario_id": incomplete_id,
        })
        status, missing_result = self.json_request(missing_path)
        self.assertEqual(status, 200, missing_result)
        self.assertFalse(missing_result["pareto_available"])
        self.assertTrue(any(item["missing_rates"] for item in missing_result["candidates"]))
        self.assertTrue(any("kapsamıyor" in reason for reason in missing_result["reasons"]))

    def test_scenario_objective_evaluation_is_admin_only(self):
        _, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Yönetici", "password": "gizli123", "role": "admin",
        })
        self.assertEqual(self.cookie_request("/api/users", "PUT", {
            "username": "İzleyici", "password": "gizli123", "role": "viewer",
        }, cookie=admin)[0], 200)
        _, _, viewer = self.cookie_request("/api/auth/login", "POST", {
            "username": "İzleyici", "password": "gizli123",
        })
        status, result, _ = self.cookie_request(
            "/api/schedule/scenarios/evaluate?month=2026-11&cost_scenario_id=" + ("a" * 24),
            cookie=viewer,
        )
        self.assertEqual(status, 403, result)

    def test_schedule_scenario_history_links_creation_and_deletion_without_plan_content(self):
        import schedule_scenarios

        person = self.add_person("Senaryo Kişisi")
        payload = {"month": "2026-11", "name": "Özel senaryo adı", "entries": [{
            "row_id": "row-a", "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-11-02": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }]}
        with Store(self.server.data_path) as store:
            item = schedule_scenarios.create_scenario(store, payload)
            schedule_scenarios.delete_scenario(store, {"month": "2026-11", "id": item["id"]})
            events = store.change_history(action="schedule.scenario.")
            by_action = {event["action"]: event["details"] for event in events}
            self.assertEqual(by_action["schedule.scenario.create"], {
                "month": "2026-11", "scenario_id": item["id"], "previous_rows": None, "rows": 1,
            })
            self.assertEqual(by_action["schedule.scenario.delete"], {
                "month": "2026-11", "scenario_id": item["id"], "previous_rows": 1, "rows": None,
            })
            self.assertNotIn("Özel senaryo adı", json.dumps(by_action, ensure_ascii=False))

    def test_schedule_scenarios_concurrent_limit_and_transaction_rollback(self):
        from concurrent.futures import ThreadPoolExecutor
        import schedule_scenarios

        payload = {"month": "2026-11", "name": "Eşzamanlı", "entries": []}

        def create(_):
            with Store(self.server.data_path) as store:
                return schedule_scenarios.create_scenario(store, payload)

        with ThreadPoolExecutor(max_workers=4) as executor:
            created = list(executor.map(create, range(20)))
        self.assertEqual(len({item["id"] for item in created}), 20)
        with Store(self.server.data_path) as store:
            saved = schedule_scenarios.list_scenarios(store, "2026-11")
            self.assertEqual(len(saved), 20)
            with self.assertRaisesRegex(ValueError, "en fazla 20"):
                schedule_scenarios.create_scenario(store, payload)
            self.assertEqual(schedule_scenarios.list_scenarios(store, "2026-11"), saved)
            with patch.object(store, "record_change", side_effect=sqlite3.OperationalError("audit failure")):
                with self.assertRaises(sqlite3.OperationalError):
                    schedule_scenarios.delete_scenario(store, {"month": "2026-11", "id": saved[0]["id"]})
            self.assertEqual(schedule_scenarios.list_scenarios(store, "2026-11"), saved)

    def test_schedule_scenarios_rollback_after_process_termination(self):
        import sys
        import schedule_scenarios

        payload = {"month": "2026-11", "name": "Kalan", "entries": []}
        with Store(self.server.data_path) as store:
            original = schedule_scenarios.create_scenario(store, payload)
            history_count = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        code = """
import os, sys
from storage import Store
import schedule_scenarios
with Store(sys.argv[1]) as store:
    store.record_change = lambda *args, **kwargs: os._exit(23)
    schedule_scenarios.create_scenario(store, {"month": "2026-11", "name": "Yarım", "entries": []})
"""
        child = subprocess.run([sys.executable, "-B", "-c", code, str(self.server.data_path)],
                               cwd=Path(__file__).resolve().parents[1], timeout=30)
        self.assertEqual(child.returncode, 23)
        with Store(self.server.data_path) as store:
            self.assertEqual(schedule_scenarios.list_scenarios(store, "2026-11"), [original])
            self.assertEqual(store.connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history_count)

    def test_schedule_scenarios_reject_invalid_entries_and_preserve_corrupt_history(self):
        person = self.add_person("Senaryo Doğrulama")
        invalid = {"row_id": "invalid", "employee_id": person["id"], "section": "MARKET",
                   "days": {"2026-11-02": {"kind": "work", "start": "25:00", "end": "17:00"}}}
        status, _ = self.json_request("/api/schedule/scenarios", "POST", {
            "month": "2026-11", "name": "Geçersiz", "entries": [invalid],
        })
        self.assertEqual(status, 400)
        self.assertEqual(self.json_request("/api/schedule/scenarios?month=2026-11")[1]["scenarios"], [])
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("schedule_scenarios:2026-11", {"invalid": "preserve"})
        self.assertEqual(self.json_request("/api/schedule/scenarios", "POST", {
            "month": "2026-11", "name": "Koruma", "entries": [],
        })[0], 400)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("schedule_scenarios:2026-11", None), {"invalid": "preserve"})
        for raw in ('{bad json', json.dumps([{
            "id": "a" * 32, "name": "Bozuk", "created_at": "2026-01-01",
            "entries": [{"row_id": "r", "days": {"2026-11-02": None}}],
        }])):
            with Store(self.server.data_path) as store, store.connection:
                store.connection.execute(
                    "UPDATE app_settings SET payload=? WHERE name=?", (raw, "schedule_scenarios:2026-11"))
            for path, method, payload in (
                ("/api/schedule/scenarios?month=2026-11", "GET", None),
                ("/api/schedule/scenarios", "POST", {"month": "2026-11", "name": "Yeni", "entries": []}),
                ("/api/schedule/scenarios/delete", "POST", {"month": "2026-11", "id": "a" * 32}),
            ):
                self.assertEqual(self.json_request(path, method, payload)[0], 400)
            with Store(self.server.data_path) as store:
                row = store.connection.execute(
                    "SELECT payload FROM app_settings WHERE name=?", ("schedule_scenarios:2026-11",)).fetchone()
                self.assertEqual(row["payload"], raw)

    def test_hourly_day_read_endpoints_preserve_saved_schedule_revision_and_cells(self):
        person = self.add_person("Saatlik Görünüm Personeli")
        entry = {
            "row_id": "hourly-read-only",
            "employee_id": person["id"],
            "section": "MARKET",
            "slot": 1,
            "days": {"2026-11-01": {"kind": "work", "start": "22:00", "end": "02:00"}},
        }
        with Store(self.server.data_path) as store:
            store.save_schedule_month("2026-11", [entry], "")
            before = store.schedule_month("2026-11")

        for path in (
            "/api/operations/hourly-staffing?month=2026-11&date=2026-11-02",
            "/api/operations/shift-activities?month=2026-11&date=2026-11-02",
        ):
            status, _ = self.json_request(path)
            self.assertEqual(status, 200, path)

        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-11"), before)

    def test_assistant_staffing_answer_uses_registered_report_and_revision_sources(self):
        import scheduling
        from storage import Store

        month = date.today().strftime("%Y-%m")
        person = self.add_person("Kabul Kadro Personeli")
        dates = scheduling.month_dates(month)
        missing = {dates[2].isoformat(), dates[4].isoformat(), dates[6].isoformat()}
        with Store(self.server.data_path) as store:
            entries = scheduling.normalize_schedule_entries(month, [{
                "row_id": "assistant-staffing",
                "employee_id": person["id"],
                "section": "MARKET",
                "days": {
                    day.isoformat(): {"kind": "work", "start": "08:00", "end": "16:00"}
                    for day in dates if day.isoformat() not in missing
                },
            }], store.people())
            revision = store.save_schedule_month(month, entries, store.schedule_month(month)["revision"])
            store.save_compliance_settings({"min_staffing": {"MARKET": 1}})

        with patch("server.live_assistant.chat", side_effect=AssertionError("Local report must answer directly")):
            status, answer = self.json_request("/api/assistant/chat", "POST", {
                "model": "acceptance-local",
                "messages": [{"role": "user", "content": "4 eksik vardiya var, hangi günler?"}],
                "context": {"view": "schedule", "month": month, "people": [person["name"]]},
            })

        self.assertEqual(status, 200)
        self.assertIn("İletide 4 denmiş; kayıtlı raporda 3 açık bulundu.", answer["reply"])
        self.assertEqual({source["date"] for source in answer["sources"]}, missing)
        self.assertTrue(all(
            source["kind"] == "schedule" and source["month"] == month
            and source["section"] == "MARKET" and source["revision"] == revision
            for source in answer["sources"]
        ))

    def test_assistant_constraint_answer_groups_recorded_findings_without_claiming_impossibility(self):
        month = date.today().strftime("%Y-%m")
        day = f"{month}-12"
        report = {
            "revision": "plan-revision-42",
            "findings": [
                {"type": "leave_request_conflict", "date": day, "name": "Ayşe", "message": "Onaylı izin çakışması"},
                {"type": "min_staffing", "date": day, "section": "MARKET", "message": "Kadro açığı"},
                {"type": "overlap", "date": day, "section": "MARKET", "message": "Vardiya çakışması"},
            ],
        }
        with patch("server.operations.quality_report", return_value=report), \
                patch("schedule_protection.locks", return_value=[
                    {"day": day, "section": "MARKET"},
                ]), \
                patch("server.live_assistant.chat", side_effect=AssertionError("Recorded constraints answer directly")):
            status, answer = self.json_request("/api/assistant/chat", "POST", {
                "model": "acceptance-local",
                "messages": [{"role": "user", "content": "Plan oluşturamadı, neden?"}],
                "context": {"view": "schedule", "month": month, "people": []},
            })

        self.assertEqual(status, 200)
        for expected in ("1 izin", "1 kadro", "1 koruma", "1 vardiya çakışması"):
            self.assertIn(expected, answer["reply"])
        self.assertIn("tek başına planın matematiksel olarak olanaksız olduğunu kanıtlamaz", answer["reply"])
        self.assertEqual(len(answer["sources"]), 4)
        self.assertTrue(all(source["revision"] == "plan-revision-42" for source in answer["sources"]))

    def test_assistant_calculation_answer_uses_engine_totals_and_excludes_pay_estimates(self):
        from storage import Store

        person = self.add_person("Kabul Hesap Personeli")
        month = date.today().strftime("%Y-%m")
        detail = {
            "result": {},
            "monthly_totals": {
                "worked_hours": 8.5,
                "overtime_computed_hours": 1.25,
                "overtime_manual": 0.5,
            },
            "overtime_rule_effective_date": "2026-01-01",
        }
        with Store(self.server.data_path):
            with patch("server.document_workflows.calculation_detail", return_value=detail) as calculate, \
                    patch("server.live_assistant.chat", side_effect=AssertionError("Calculation engine must answer directly")):
                status, answer = self.json_request("/api/assistant/chat", "POST", {
                    "model": "acceptance-local",
                    "messages": [{"role": "user", "content": "Kabul Hesap Personeli çalışma saati ve fazla mesai toplamı?"}],
                    "context": {
                        "view": "attendance", "month": month, "people": [person["name"]],
                    },
                })

        self.assertEqual(status, 200)
        calculate.assert_called_once()
        self.assertIn("çalışma toplamı 8.5 saat", answer["reply"])
        self.assertIn("hesaplanan fazla mesai 1.25 saat", answer["reply"])
        self.assertIn("Ücret hesabı yapılmadı.", answer["reply"])
        self.assertIn("mesai kuralı 2026-01-01", answer["reply"])
        self.assertEqual(answer["sources"][0]["employee_id"], person["id"])
        self.assertEqual(answer["sources"][0]["month"], month)

    def test_easy_interface_is_opt_in_and_keeps_real_application_assets(self):
        status, _, normal = self.request("/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"/easy-mode.js", normal)
        self.assertNotIn(b"/easy-mode.css", normal)
        self.assertNotIn(b"/easy-menu.js", normal)
        easy_scripts = (
            b"/easy-mode.js", b"/easy-hubs.js", b"/easy-menu.js", b"/easy-assistant.js", b"/linked-leave.js",
            b"/document-workflows.js", b"/data-continuity.js", b"/operations.js", b"/strip-menus.js",
        )
        self.server.easy_mode = True
        status, _, easy = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'<script src="/easy-mode.js" defer>', easy)
        self.assertIn(b'<script src="/easy-menu.js" defer>', easy)
        self.assertNotIn(b"/strip-menus.js", normal)
        self.assertLess(easy.index(b'<script src="/easy-menu.js" defer>'), easy.index(b'<script src="/strip-menus.js" defer>'))
        self.assertLess(easy.index(b'<script src="/easy-mode.js" defer>'), easy.index(b'<script src="/easy-hubs.js" defer>'))
        self.assertLess(easy.index(b'<script src="/easy-hubs.js" defer>'), easy.index(b'<script src="/easy-menu.js" defer>'))
        self.assertIn(b'href="/easy-mode.css"', easy)
        for html in (normal, easy):
            self.assertEqual(html.count(b'<script src="/easy-usability.js" defer>'), 1)
        self.assertEqual(
            re.findall(rb'<script src="([^"]+)"', normal),
            [path for path in re.findall(rb'<script src="([^"]+)"', easy)
             if path not in easy_scripts],
        )
        for path in (*[item.decode() for item in easy_scripts], "/easy-mode.css"):
            status, _, content = self.request(path)
            self.assertEqual(status, 200)
            self.assertTrue(content)
        self.add_person("Kolay Kullanım Test")
        status, result = self.json_request("/api/people")
        self.assertEqual(status, 200)
        self.assertTrue(any(person["name"] == "Kolay Kullanım Test" for person in result["people"]))

    def test_live_assistant_assets_and_api_contract(self):
        status, _, script = self.request("/live-assistant.js")
        self.assertEqual(status, 200)
        self.assertIn(b"confirm-live-assistant-action", script)

        with patch("server.live_assistant.list_models", return_value=["qwen2.5:1.5b"]):
            status, result = self.json_request("/api/assistant/models")
        self.assertEqual(status, 200)
        self.assertEqual(result, {"models": ["qwen2.5:1.5b"]})

        with patch("server.live_assistant.chat", return_value={"reply": "Merhaba"}):
            status, result = self.json_request("/api/assistant/chat", "POST", {
                "model": "qwen2.5:1.5b",
                "messages": [{"role": "user", "content": "Merhaba"}],
                "context": {"view": "schedule", "month": "2026-11", "people": ["Ayşe Yılmaz"]},
            })
        self.assertEqual(status, 200)
        self.assertEqual(result, {"reply": "Merhaba"})

        status, result = self.json_request("/api/assistant/chat", "POST", {
            "model": "qwen2.5:1.5b",
            "messages": [{"role": "user", "content": "Merhaba"}],
            "context": {},
            "unexpected": True,
        })
        self.assertEqual(status, 400)
        self.assertIn("geçersiz", result["error"])

    def test_easy_menu_preferences_persist_and_reject_invalid_updates_atomically(self):
        import ui_settings

        defaults = {
            "order": list(ui_settings.MENU_VIEWS), "hidden": [],
            "ring_enabled": True, "ring_size": 190, "ring_items": None, "labels": "show",
        }
        self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["easy_menu"], defaults)
        menu = {
            "order": ["view:attendance", "group:Personel", "tool:Personel listesi (Ctrl+Shift+P)",
                      "view:schedule", "view:templates", "view:archive"],
            "hidden": ["view:archive", "group:Diğer araçlar"],
            "ring_enabled": False, "ring_size": 300,
            "ring_items": ["view:schedule", "group:Personel", "tool:Personel listesi (Ctrl+Shift+P)"],
            "labels": "hide",
        }
        status, result = self.json_request("/api/ui-settings", "PUT", {
            "easy_menu": menu, "density": "compact",
        })
        self.assertEqual(status, 200, result)
        menu = {**menu, "order": [*menu["order"], "view:settings"]}
        self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["easy_menu"], menu)
        invalid_menus = [
            None, {}, {"order": [], "hidden": []},
            {**menu, "order": menu["order"] + ["view:schedule"]},
            {**menu, "order": menu["order"][1:]},
            {**menu, "order": [item for item in menu["order"] if item != "view:archive"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["view:unknown"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["tool:"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["tool: Personel"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["tool:Personel\nkartı"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["group:"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["group: Personel"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["group:Vardiya  planlama"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + ["group:Personel\n"]},
            {**menu, "order": menu["order"] + ["group:Personel"]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + [True]},
            {**menu, "order": [{}, *ui_settings.MENU_VIEWS[:-1]]},
            {**menu, "order": [[], *ui_settings.MENU_VIEWS[:-1]]},
            {**menu, "order": list(ui_settings.MENU_VIEWS) + [f"tool:{i}" for i in range(97)]},
            {**menu, "hidden": ["tool:Personel kartı"]},
            {**menu, "hidden": ["group: Personel"]},
            {**menu, "hidden": ["view:archive", "view:archive"]},
            {**menu, "extra": True},
            {**menu, "ring_enabled": "false"},
            {**menu, "ring_enabled": 1},
            {**menu, "ring_size": 111},
            {**menu, "ring_size": 401},
            {**menu, "ring_floating": "true"},
            {**menu, "ring_size": False},
            {**menu, "ring_items": "view:schedule"},
            {**menu, "ring_items": ["view:schedule", "view:schedule"]},
            {**menu, "ring_items": ["view:schedule", None, "view:schedule"]},
            {**menu, "ring_items": [f"tool:Araç {i}" for i in range(13)]},
            {**menu, "ring_items": ["view:unknown"]},
            {**menu, "ring_items": ["tool: Personel"]},
            {**menu, "labels": "auto"},
            {**menu, "labels": True},
        ]
        for invalid in invalid_menus:
            with self.subTest(menu=invalid):
                status, result = self.json_request("/api/ui-settings", "PUT", {
                    "easy_menu": invalid, "density": "comfortable",
                })
                self.assertEqual(status, 400, result)
                stored = self.json_request("/api/ui-settings")[1]["settings"]
                self.assertEqual(stored["easy_menu"], menu)
                self.assertEqual(stored["density"], "compact")
        legacy_menu = {"order": list(ui_settings.MENU_VIEWS), "hidden": []}
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": legacy_menu})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["easy_menu"], {
            **legacy_menu, "ring_enabled": True, "ring_size": 190, "ring_items": None, "labels": "show",
        })
        ring_with_gap = {
            **legacy_menu, "ring_enabled": True, "ring_size": 190,
            "ring_items": ["view:schedule", None, "view:attendance"], "labels": "show",
        }
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": ring_with_gap})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["easy_menu"], ring_with_gap)
        compact_ring = {**legacy_menu, "ring_enabled": True, "ring_size": 160, "labels": "show",
                        "ring_items": [f"tool:Araç {i}" for i in range(12)]}
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": compact_ring})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["easy_menu"], compact_ring)
        empty_ring = {**compact_ring, "ring_items": []}
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": empty_ring})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["easy_menu"], empty_ring)
        all_hidden = {**menu, "hidden": list(ui_settings.MENU_VIEWS)}
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": all_hidden})
        self.assertEqual(status, 200, result)
        self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["easy_menu"], all_hidden)
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": defaults})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["easy_menu"], defaults)
        self.assertEqual(result["settings"]["density"], "compact")

    def test_saved_menus_from_older_versions_gain_settings_without_losing_choices(self):
        legacy = {
            "order": ["view:attendance", "group:Personel", "view:schedule", "view:templates", "view:archive",
                      "tool:Personel listesi (Ctrl+Shift+P)"],
            "hidden": ["view:archive"], "ring_enabled": False, "ring_size": 300,
            "ring_items": ["group:Personel", None, "view:schedule"], "labels": "hide",
        }
        workspace = {"name": "Eski düzen", "menu": {**legacy, "order": [*legacy["order"][:5], "tool:Personel kartı"]},
                     "ribbons": {"schedule": False, "attendance": True}, "zoom": {"schedule": 90, "attendance": 100}}
        with Store(self.server.data_path) as store:
            store._write_setting("ui_settings", {"easy_menu": legacy, "easy_workspaces": [workspace],
                                                 "easy_active_workspace": "Eski düzen", "density": "comfortable"})
            store.connection.commit()
        status, result = self.json_request("/api/ui-settings", "PUT", {"density": "compact"})
        self.assertEqual(status, 200, result)
        settings = result["settings"]
        self.assertEqual(settings["density"], "compact")
        self.assertEqual(settings["easy_menu"], {**legacy, "order": [*legacy["order"][:5], "view:settings",
                                                                       legacy["order"][5]]})
        self.assertEqual(settings["easy_workspaces"][0]["menu"]["order"],
                         [*legacy["order"][:5], "view:settings", "tool:Personel kartı"])
        self.assertEqual(settings["easy_workspaces"][0]["ribbons"], workspace["ribbons"])
        full = {**legacy, "order": [*legacy["order"][:5], *[f"tool:Araç {index}" for index in range(95)]]}
        status, result = self.json_request("/api/ui-settings", "PUT", {"easy_menu": full})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["easy_menu"]["order"],
                         [*legacy["order"][:5], "view:settings", *full["order"][5:]])

    def test_easy_ribbon_visibility_is_independent_and_rejects_invalid_updates_atomically(self):
        defaults = {"schedule": True, "attendance": True}
        self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["easy_ribbons"], defaults)
        for ribbons in (
            {"schedule": False, "attendance": True},
            {"schedule": False, "attendance": False},
            {"schedule": True, "attendance": False},
        ):
            status, result = self.json_request("/api/ui-settings", "PUT", {
                "easy_ribbons": ribbons, "density": "compact",
            })
            self.assertEqual(status, 200, result)
            self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["easy_ribbons"], ribbons)
        for invalid in (
            None, [], True, {}, {"schedule": False},
            {**ribbons, "attendance": 0}, {**ribbons, "schedule": "false"},
            {**ribbons, "archive": False},
        ):
            with self.subTest(ribbons=invalid):
                status, result = self.json_request("/api/ui-settings", "PUT", {
                    "easy_ribbons": invalid, "density": "comfortable",
                })
                self.assertEqual(status, 400, result)
                stored = self.json_request("/api/ui-settings")[1]["settings"]
                self.assertEqual(stored["easy_ribbons"], ribbons)
                self.assertEqual(stored["density"], "compact")

    def test_planning_warnings_follow_tables_and_legends(self):
        class ViewParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.views = {}
                self.current_view = None

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                element_id = attrs.get("id")
                if element_id in ("schedule-view", "attendance-view"):
                    self.current_view = element_id
                    self.views[element_id] = []
                if self.current_view:
                    self.views[self.current_view].append(attrs)

            def handle_endtag(self, tag):
                if tag == "main":
                    self.current_view = None

        status, _, content = self.request("/")
        self.assertEqual(status, 200)
        parser = ViewParser()
        parser.feed(content.decode("utf-8"))
        for view, warning_ids in (
            ("schedule-view", ["schedule-validation-warnings"]),
            ("attendance-view", ["attendance-warnings", "leave-alerts"]),
        ):
            elements = parser.views[view]
            footer_positions = [
                i for i, attrs in enumerate(elements)
                if "table-footer" in attrs.get("class", "").split()
            ]
            for warning_id in warning_ids:
                matches = [(i, attrs) for i, attrs in enumerate(elements) if attrs.get("id") == warning_id]
                self.assertEqual(len(matches), 1)
                position, attrs = matches[0]
                self.assertGreater(position, max(footer_positions))
                self.assertEqual(attrs.get("role"), "status")
                self.assertIn("hidden", attrs)
            self.assertEqual(elements[-1]["id"], warning_ids[-1])

    def test_import_mapping_profiles_persist_and_reject_invalid_columns(self):
        mapping = {
            "mode": "rows", "start_row": 2, "person_col": 1, "section_col": None,
            "default_section": "MARKET", "date_col": 2, "status_col": 3,
            "start_col": None, "end_col": None, "header_row": 1, "first_day_col": 2,
        }
        signature = {
            "mode": "rows",
            "columns": [
                {"field": "person", "column": 1, "header": "PERSONEL"},
                {"field": "date", "column": 2, "header": "TARIH"},
                {"field": "status", "column": 3, "header": "VARDIYA"},
            ],
        }
        status, saved = self.json_request(
            "/api/import-profiles", "PUT",
            {"profiles": [{
                "id": "", "name": "Aylık çizelge", "mapping": mapping,
                "header_signature": signature,
            }]},
        )
        self.assertEqual(status, 200)
        profile = saved["profiles"][0]
        self.assertTrue(profile["id"])
        self.assertEqual(profile["mapping"], mapping)
        self.assertEqual(profile["header_signature"], signature)
        status, loaded = self.json_request("/api/import-profiles")
        self.assertEqual(status, 200)
        self.assertEqual(loaded["profiles"], [profile])

        invalid = dict(mapping, person_col=0)
        status, result = self.json_request(
            "/api/import-profiles", "PUT",
            {"profiles": [{"id": "", "name": "Geçersiz", "mapping": invalid}]},
        )
        self.assertEqual(status, 400)
        self.assertIn("numarası", result["error"])
        invalid_signature = {
            "mode": "rows",
            "columns": [{"field": ["person"], "column": 1, "header": "PERSONEL"}],
        }
        status, result = self.json_request(
            "/api/import-profiles", "PUT",
            {"profiles": [{
                "id": "", "name": "Geçersiz başlık", "mapping": mapping,
                "header_signature": invalid_signature,
            }]},
        )
        self.assertEqual(status, 400)
        self.assertIn("başlık imzası", result["error"])

    def test_import_profile_requires_reconfirmation_when_mapped_headers_change(self):
        mapping = {
            "mode": "rows", "start_row": 2, "person_col": 1, "section_col": None,
            "date_col": 2, "status_col": 3,
        }
        text = "Personel | Tarih | Vardiya\nAyşe Yılmaz | 01.10.2026 | H"
        status, baseline = self.json_request("/api/import-profile-headers", "POST", {
            "text": text, "mapping": mapping, "expected": None,
        })
        self.assertEqual(status, 200, baseline)
        self.assertTrue(baseline["needs_confirmation"])
        self.assertEqual(
            [column["header"] for column in baseline["actual"]["columns"]],
            ["PERSONEL", "TARIH", "VARDIYA"],
        )

        status, unchanged = self.json_request("/api/import-profile-headers", "POST", {
            "text": text, "mapping": mapping, "expected": baseline["actual"],
        })
        self.assertEqual(status, 200, unchanged)
        self.assertTrue(unchanged["matches"])
        self.assertFalse(unchanged["needs_confirmation"])

        changed_text = "Çalışan | Tarih | Vardiya\nAyşe Yılmaz | 01.10.2026 | H"
        status, changed = self.json_request("/api/import-profile-headers", "POST", {
            "text": changed_text, "mapping": mapping, "expected": baseline["actual"],
        })
        self.assertEqual(status, 200, changed)
        self.assertFalse(changed["matches"])
        self.assertTrue(changed["needs_confirmation"])
        self.assertEqual(changed["actual"]["columns"][0]["header"], "CALISAN")

        matrix_mapping = {
            "mode": "matrix", "header_row": 1, "first_day_col": 2, "person_col": 1,
        }
        status, matrix_baseline = self.json_request("/api/import-profile-headers", "POST", {
            "text": "Personel | 01.10.2026 | 02.10.2026\nAyşe | H | H",
            "mapping": matrix_mapping, "expected": None,
        })
        self.assertEqual(status, 200, matrix_baseline)
        status, matrix_next_month = self.json_request("/api/import-profile-headers", "POST", {
            "text": "Personel | 01.11.2026 | 02.11.2026\nAyşe | H | H",
            "mapping": matrix_mapping, "expected": matrix_baseline["actual"],
        })
        self.assertEqual(status, 200, matrix_next_month)
        self.assertTrue(matrix_next_month["matches"])

    def test_form_draft_round_trips_and_rejects_invalid_person_or_dates(self):
        person = self.add_person()
        draft = {
            "id": "absence", "person_id": person["id"], "category": "G",
            "start": "2026-10-12", "end": "2026-10-13",
            "section": "MARKET", "description": "Açıklama daha sonra tamamlanacak",
        }
        status, saved = self.json_request("/api/form-draft", "PUT", draft)
        self.assertEqual(status, 200)
        self.assertEqual(saved["draft"], draft)
        status, loaded = self.json_request("/api/form-draft")
        self.assertEqual(status, 200)
        self.assertEqual(loaded["draft"], draft)

        invalid_person = dict(draft, person_id=999)
        status, result = self.json_request("/api/form-draft", "PUT", invalid_person)
        self.assertEqual(status, 400)
        self.assertIn("personeli", result["error"])
        invalid_dates = dict(draft, start="2026-10-14", end="2026-10-13")
        status, result = self.json_request("/api/form-draft", "PUT", invalid_dates)
        self.assertEqual(status, 400)
        self.assertIn("önce", result["error"])

    def test_attendance_events_validate_dates_and_filter_overlapping_months(self):
        person = self.add_person()
        body = {
            "employee_id": person["id"], "kind": "annual_leave",
            "start": "2026-10-30", "end": "2026-11-02",
            "document": "izin-formu.docx", "notes": "Onaylı izin",
        }
        status, created = self.json_request("/api/attendance-events", "POST", body)
        self.assertEqual(status, 201)
        event = created["event"]
        self.assertEqual(event["notes"], "Onaylı izin")

        for month in ("2026-10", "2026-11"):
            status, result = self.json_request(f"/api/attendance-events?month={month}")
            self.assertEqual(status, 200)
            self.assertEqual([item["id"] for item in result["events"]], [event["id"]])
        status, result = self.json_request("/api/attendance-events?month=2026-12")
        self.assertEqual(status, 200)
        self.assertEqual(result["events"], [])

        invalid = dict(body, end="2026-10-29")
        status, result = self.json_request("/api/attendance-events", "POST", invalid)
        self.assertEqual(status, 400)
        self.assertIn("önce", result["error"])
        status, result = self.json_request(
            "/api/attendance-events/delete", "POST", {"id": event["id"]}
        )
        self.assertEqual(status, 200)
        status, result = self.json_request("/api/attendance-events?month=2026-10")
        self.assertEqual(result["events"], [])

    def test_form_samples_generate_for_person_and_date_range(self):
        person = self.add_person()
        status, result = self.json_request("/api/forms")
        self.assertEqual(status, 200)
        forms = {item["id"]: item for item in result["forms"]}
        self.assertEqual(forms["unpaid"]["category"], "Ü")
        body = {"id": "absence", "person_id": person["id"], "start": "2026-10-30",
                "end": "2026-11-02", "category": "G"}
        status, _, content = self.request("/api/forms/generate", "POST", body)
        self.assertEqual(status, 200)
        text = "\n".join(p.text for p in Document(BytesIO(content)).paragraphs)
        self.assertIn("Ayşe Yılmaz", text)
        self.assertIn("30.10.2026 - 02.11.2026", text)
        self.assertIn("tarihleri arasında", text)
        self.assertNotIn("{{", text)
        body["end"] = body["start"]
        status, _, content = self.request("/api/forms/generate", "POST", body)
        self.assertEqual(status, 200)
        self.assertIn("30.10.2026 tarihinde", "\n".join(p.text for p in Document(BytesIO(content)).paragraphs))
        body["end"] = "2026-11-02"
        body.update(id="annual", category="S")
        status, _, content = self.request("/api/forms/generate", "POST", body)
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(content)).active
        self.assertEqual(sheet["D21"].value, "Ayşe Yılmaz")
        self.assertEqual(sheet["E12"].value, "30.10.2026")
        self.assertEqual(sheet["E13"].value, "02.11.2026")
        self.assertIsNone(sheet["D23"].value)
        self.assertEqual(len(sheet.merged_cells.ranges), 4)
        body["end"] = "2026-10-01"
        self.assertEqual(self.json_request("/api/forms/preview", "POST", body)[0], 400)
        body.update(end="2026-11-02", category="G")
        self.assertEqual(self.json_request("/api/forms/preview", "POST", body)[0], 400)

    def test_organization_name_is_shared_adopted_once_and_written_into_documents(self):
        person = self.add_person()
        self.assertEqual(self.json_request("/api/organization"), (200, {"name": "", "configured": False}))
        body = {"id": "absence", "person_id": person["id"], "start": "2026-10-30", "end": "2026-10-30", "category": "G"}
        status, _, content = self.request("/api/forms/generate", "POST", body)
        self.assertEqual(status, 200)
        paragraphs = [p.text for p in Document(BytesIO(content)).paragraphs]
        self.assertEqual(paragraphs[:1], ["İşe gelmeme tutanağı"], "an unset name leaves no blank heading line")
        status, _, content = self.request("/api/forms/generate", "POST", dict(body, id="overtime"))
        self.assertEqual(load_workbook(BytesIO(content)).active["A1"].value, "FAZLA MESAİ FORMU")

        status, adopted = self.json_request("/api/organization", "PUT", {"name": "Köprü  İstasyonu", "from_device": True})
        self.assertEqual((status, adopted["name"], adopted["adopted"]), (200, "Köprü İstasyonu", True))
        status, second = self.json_request("/api/organization", "PUT", {"name": "Başka Cihaz", "from_device": True})
        self.assertEqual((status, second["name"], second["adopted"]), (200, "Köprü İstasyonu", False))
        for invalid in ({"name": "x" * 61}, {"name": 5}, {"name": "A", "logo": ""}, {"name": "A", "from_device": "evet"}, []):
            self.assertEqual(self.json_request("/api/organization", "PUT", invalid)[0], 400)
        self.assertEqual(self.json_request("/api/organization")[1], {"name": "Köprü İstasyonu", "configured": True})

        status, _, content = self.request("/api/forms/generate", "POST", body)
        paragraphs = [p.text for p in Document(BytesIO(content)).paragraphs]
        self.assertEqual(paragraphs[:2], ["Köprü İstasyonu", "İşe gelmeme tutanağı"])
        status, _, content = self.request("/api/forms/generate", "POST", dict(body, id="resignation"))
        self.assertIn("İşveren / birim: Köprü İstasyonu", [p.text for p in Document(BytesIO(content)).paragraphs])
        status, _, content = self.request("/api/forms/generate", "POST", dict(body, id="annual", category="S"))
        self.assertEqual(load_workbook(BytesIO(content)).active["C2"].value, "Köprü İstasyonu")
        status, _, content = self.request("/api/forms/generate", "POST", dict(body, id="overtime"))
        self.assertEqual(load_workbook(BytesIO(content)).active["A1"].value, "Köprü İstasyonu\nFAZLA MESAİ FORMU")
        status, preview = self.json_request("/api/forms/template-preview", "POST",
                                            {"id": "absence", "category": "G", "mode": "sample"})
        self.assertEqual(status, 200)
        self.assertIn("Köprü İstasyonu", preview["text"])
        self.assertIn("kurum_adi", preview["tokens"])
        status, editor = self.json_request("/api/forms/editor", "POST", {"id": "absence"})
        self.assertIn({"token": "kurum_adi", "label": "Kurum adı"}, editor["fields"])

        status, saved = self.json_request("/api/organization", "PUT", {"name": ""})
        self.assertEqual((status, saved["name"]), (200, ""))
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            actions = [row[0] for row in connection.execute(
                "SELECT summary FROM change_history WHERE action='settings.organization' ORDER BY id")]
        self.assertEqual(actions, ["Kurum adı bu cihazdan ortak ayara taşındı", "Kurum adı değiştirildi"])

    def test_untouched_factory_templates_gain_new_fields_but_edited_ones_are_kept(self):
        import hashlib
        import json
        import shutil
        import tempfile
        import forms
        from storage import Store

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "forms"
            shutil.copytree(forms.ROOT, root)
            with Store(Path(temp) / "db.sqlite3") as store:
                connection = store.connection
                old_absence, edited_warning = b"old-absence-bytes", b"user-edited-warning"
                connection.execute("UPDATE form_templates SET content=? WHERE id='absence'", (old_absence,))
                connection.execute("UPDATE form_templates SET content=? WHERE id='warning'", (edited_warning,))
                connection.execute("DELETE FROM app_settings WHERE name='form_templates_factory_revision'")
                connection.commit()
                manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
                for item in manifest:
                    if item["id"] == "absence":
                        item["previous_sha256"] = [hashlib.sha256(old_absence).hexdigest()]
                (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                with patch.object(forms, "ROOT", root):
                    forms.initialize(connection)
                    forms.initialize(connection)
                contents = dict(connection.execute("SELECT id, content FROM form_templates"))
                self.assertEqual(contents["absence"], (root / "absence.docx").read_bytes())
                self.assertEqual(contents["warning"], edited_warning)
                versions = connection.execute(
                    "SELECT template_id, source, content FROM form_template_versions").fetchall()
                self.assertEqual([tuple(row) for row in versions], [("absence", "factory", old_absence)])

    def test_form_template_history_and_atomic_failure(self):
        doc = Document()
        doc.add_paragraph("Sentetik içerik")
        stream = BytesIO()
        doc.save(stream)
        payload = {"id": "", "name": "Özel sentetik ad", "category": "G", "filename": "test.docx",
                   "content": base64.b64encode(stream.getvalue()).decode()}
        status, saved = self.json_request("/api/forms", "POST", payload)
        self.assertEqual(status, 200, saved)
        form_id = saved["id"]
        updated = {**payload, "id": form_id, "name": "Başka özel ad", "category": "S"}
        self.assertEqual(self.json_request("/api/forms", "POST", updated)[0], 200)
        self.assertEqual(self.json_request("/api/forms/status", "POST", {
            "id": form_id, "status": "active"})[0], 200)
        with Store(self.server.data_path) as store:
            history = store.change_history(action="form_template")
        saved_changes = [entry["details"] for entry in history if entry["action"] == "form_template.save"]
        self.assertEqual(saved_changes[1]["before"], None)
        self.assertEqual(saved_changes[1]["after"]["status"], "draft")
        self.assertEqual(saved_changes[0]["before"]["category"], "G")
        self.assertEqual(saved_changes[0]["after"]["category"], "S")
        self.assertTrue(saved_changes[0]["name_changed"])
        self.assertFalse(saved_changes[0]["content_changed"])
        status_change = next(entry["details"] for entry in history if entry["action"] == "form_template.status")
        self.assertEqual((status_change["before"]["status"], status_change["after"]["status"]),
                         ("draft", "active"))
        serialized = json.dumps(history, ensure_ascii=False)
        self.assertNotIn("Özel sentetik ad", serialized)
        self.assertNotIn("Sentetik içerik", serialized)

        with patch.object(Store, "record_change", side_effect=RuntimeError("sentetik geçmiş hatası")):
            self.assertEqual(self.json_request("/api/forms", "POST", payload)[0], 500)
            self.assertEqual(self.json_request("/api/forms", "POST", {**updated, "category": "G"})[0], 500)
            self.assertEqual(self.json_request("/api/forms/status", "POST", {
                "id": form_id, "status": "retired"})[0], 500)
            self.assertEqual(self.json_request("/api/forms/delete", "POST", {"id": form_id})[0], 500)
        with Store(self.server.data_path) as store:
            row = store.connection.execute(
                "SELECT name, category, status FROM form_templates WHERE id=?", (form_id,)).fetchone()
            self.assertEqual(tuple(row), ("Başka özel ad", "S", "active"))
            self.assertEqual(len(store.change_history(action="form_template")), len(history))
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM form_templates WHERE name=?", (payload["name"],)).fetchone()[0], 0)
        self.assertEqual(self.json_request("/api/forms/delete", "POST", {"id": form_id})[0], 200)
        with Store(self.server.data_path) as store:
            deletion = store.change_history(action="form_template.delete")[0]["details"]
        self.assertEqual(deletion["before"]["status"], "active")
        self.assertIsNone(deletion["after"])

    def test_form_template_preview_reads_saved_or_new_file_without_writing(self):
        doc = Document()
        doc.add_paragraph("Sayın {{personel}}, {{durum}} · {{donem}}")
        stream = BytesIO()
        doc.save(stream)
        new_file = {"filename": "yeni.docx", "content": base64.b64encode(stream.getvalue()).decode()}
        with Store(self.server.data_path) as store:
            before = store.connection.execute("SELECT COUNT(*), SUM(LENGTH(content)) FROM form_templates").fetchone()
            history = len(store.change_history())
        status, sample = self.json_request("/api/forms/template-preview", "POST",
                                           {**new_file, "category": "S", "mode": "sample"})
        self.assertEqual(status, 200, sample)
        self.assertIn("Örnek Personel, Yıllık izin", sample["text"])
        self.assertEqual(sample["tokens"], ["donem", "durum", "personel"])
        status, fields = self.json_request("/api/forms/template-preview", "POST",
                                           {**new_file, "category": "S", "mode": "fields"})
        self.assertEqual(status, 200)
        self.assertIn("{{personel}}", fields["text"])
        # Built-in Excel form has merged cells in its first row; its layout preview must still render.
        status, stored = self.json_request("/api/forms/template-preview", "POST",
                                           {"id": "overtime", "category": "GENEL", "mode": "sample"})
        self.assertEqual(status, 200, stored)
        self.assertIn("<table", stored["html"])
        for invalid in ({"category": "G", "mode": "sample"},
                        {"id": "overtime", **new_file, "category": "G", "mode": "sample"},
                        {**new_file, "category": "G", "mode": "draft"},
                        {"filename": "x.pdf", "content": new_file["content"], "category": "G", "mode": "sample"}):
            self.assertEqual(self.json_request("/api/forms/template-preview", "POST", invalid)[0], 400, invalid)
        with Store(self.server.data_path) as store:
            self.assertEqual(tuple(store.connection.execute(
                "SELECT COUNT(*), SUM(LENGTH(content)) FROM form_templates").fetchone()), tuple(before))
            self.assertEqual(len(store.change_history()), history)

    def test_template_content_is_edited_in_its_own_format_versioned_and_restored(self):
        import forms
        from openpyxl.xml.functions import tostring
        person = self.add_person()
        absence = (Path(forms.ROOT) / "absence.docx").read_bytes()
        status, model = self.json_request("/api/forms/editor", "POST", {"id": "absence"})
        self.assertEqual(status, 200, model)
        self.assertEqual(model["kind"], "docx")
        title = next(b for b in model["blocks"] if b.get("text") == "İşe gelmeme tutanağı")
        body = next(b for b in model["blocks"] if b["type"] == "paragraph" and "{{personel}}" in b["text"])
        edits = [
            {"op": "text", "key": title["key"], "text": "İşe gelmeme tespit tutanağı"},
            {"op": "text", "key": body["key"], "text": body["text"].replace("planlanan", "önceden planlanan")},
            {"op": "insert_after", "key": body["key"], "text": "Bölüm: {{bolum}}"},
            {"op": "format", "key": title["key"], "align": "center"},
        ]
        with Store(self.server.data_path) as store:
            before_history = len(store.change_history())
        status, preview = self.json_request("/api/forms/template-preview", "POST",
                                            {"id": "absence", "edits": edits, "category": "G", "mode": "sample"})
        self.assertEqual(status, 200, preview)
        self.assertIn("İşe gelmeme tespit tutanağı", preview["text"])
        self.assertIn("Bölüm: Örnek bölüm", preview["text"])
        self.assertEqual(preview["warnings"], [])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT content FROM form_templates WHERE id='absence'").fetchone()[0], absence, "preview never writes")
            self.assertEqual(len(store.change_history()), before_history)
        # Removing a field needs explicit confirmation, and is then saved with a version of the old file.
        dropped = [{"op": "text", "key": body["key"], "text": "Personel işe gelmedi."}]
        status, result = self.json_request("/api/forms/edit-save", "POST",
                                           {"id": "absence", "edits": dropped, "accept_warnings": False})
        self.assertEqual((status, result["saved"]), (200, False))
        self.assertTrue(any("{{personel}}" in item for item in result["warnings"]))
        status, result = self.json_request("/api/forms/edit-save", "POST",
                                           {"id": "absence", "edits": edits, "accept_warnings": False})
        self.assertEqual((status, result), (200, {"saved": True, "warnings": []}))
        status, versions = self.json_request("/api/forms/versions", "POST", {"id": "absence"})
        self.assertEqual(status, 200)
        self.assertEqual([item["source"] for item in versions["versions"]], ["edit"])
        self.assertTrue(versions["factory"])
        self.assertFalse(versions["factory_current"])
        # Generated documents use the edited template and stay valid Word files with the original styles.
        status, _, content = self.request("/api/forms/generate", "POST", {
            "id": "absence", "person_id": person["id"], "start": "2026-10-30", "end": "2026-10-30",
            "category": "G", "section": "Peron"})
        self.assertEqual(status, 200)
        generated = Document(BytesIO(content))
        texts = [p.text for p in generated.paragraphs]
        self.assertEqual(texts[0], "İşe gelmeme tespit tutanağı")
        self.assertEqual(generated.paragraphs[0].style.name, "Title")
        self.assertEqual(int(generated.paragraphs[0].alignment), 1)
        self.assertIn("Ayşe Yılmaz, 30.10.2026 tarihinde önceden planlanan çalışma yerinde bulunmadı.", texts)
        self.assertEqual(texts[texts.index("Ayşe Yılmaz, 30.10.2026 tarihinde önceden planlanan çalışma yerinde bulunmadı.") + 1],
                         "Bölüm: Peron")
        self.assertFalse(any("{{" in text for text in texts))
        # Excel: edit a text cell next to merged cells; borders, merges and widths are untouched.
        leave = (Path(forms.ROOT) / "leave.xlsx").read_bytes()
        status, model = self.json_request("/api/forms/editor", "POST", {"id": "annual"})
        self.assertEqual((status, model["kind"], model["locked"]), (200, "xlsx", False))
        sheet = model["sheets"][0]
        self.assertTrue(sheet["merges"])
        covered = sheet["covered"][0]
        status, result = self.json_request("/api/forms/edit-save", "POST", {"id": "annual", "accept_warnings": False,
            "edits": [{"op": "cell", "sheet": sheet["name"], "ref": covered, "value": "x"}]})
        self.assertEqual(status, 400, "merged child cells are not editable")
        status, result = self.json_request("/api/forms/edit-save", "POST", {"id": "annual", "accept_warnings": False,
            "edits": [{"op": "cell", "sheet": sheet["name"], "ref": "B2", "value": "ÖRNEK İSTASYON A.Ş."}]})
        self.assertEqual((status, result["saved"]), (200, True), result)
        status, _, content = self.request("/api/forms/generate", "POST", {
            "id": "annual", "person_id": person["id"], "start": "2026-10-30", "end": "2026-11-02", "category": "S"})
        self.assertEqual(status, 200)
        original, edited = load_workbook(BytesIO(leave)).active, load_workbook(BytesIO(content)).active
        self.assertEqual(edited["B2"].value, "ÖRNEK İSTASYON A.Ş.")
        self.assertEqual(edited["D21"].value, "Ayşe Yılmaz")
        self.assertEqual(set(map(str, edited.merged_cells.ranges)), set(map(str, original.merged_cells.ranges)))
        self.assertEqual({k: v.width for k, v in edited.column_dimensions.items()},
                         {k: v.width for k, v in original.column_dimensions.items()})
        for row in original.iter_rows():
            for cell in row:
                self.assertEqual(tostring(edited[cell.coordinate].border.to_tree()), tostring(cell.border.to_tree()))
                self.assertEqual(tostring(edited[cell.coordinate].font.to_tree()), tostring(cell.font.to_tree()))
        # Restore the previous version, then the factory template; each step keeps a version.
        status, versions = self.json_request("/api/forms/versions", "POST", {"id": "absence"})
        self.assertEqual(self.json_request("/api/forms/restore", "POST",
                                           {"id": "absence", "version": versions["versions"][0]["id"]})[0], 200)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT content FROM form_templates WHERE id='absence'").fetchone()[0], absence)
        status, versions = self.json_request("/api/forms/versions", "POST", {"id": "absence"})
        self.assertEqual([item["source"] for item in versions["versions"]], ["restore", "edit"])
        self.assertTrue(versions["factory_current"])
        self.assertEqual(self.json_request("/api/forms/restore", "POST", {"id": "absence", "version": "factory"})[0], 400)
        self.assertEqual(self.json_request("/api/forms/restore", "POST", {"id": "annual", "version": "factory"})[0], 200)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT content FROM form_templates WHERE id='annual'").fetchone()[0], leave)
            kinds = [item["action"] for item in store.change_history()[:4]]
        self.assertIn("form_template.content", kinds)
        self.assertEqual((Path(forms.ROOT) / "absence.docx").read_bytes(), absence, "embedded default is never written")
        for invalid in ({"id": "absence", "edits": [{"op": "text", "key": "p999", "text": "x"}], "accept_warnings": False},
                        {"id": "absence", "edits": [], "accept_warnings": False},
                        {"id": "absence", "edits": [{"op": "drop", "key": "p0"}], "accept_warnings": False},
                        {"id": "absence", "edits": edits}):
            self.assertEqual(self.json_request("/api/forms/edit-save", "POST", invalid)[0], 400, invalid)

    def test_template_office_round_trip_validates_the_saved_working_copy(self):
        import forms
        opened = []
        self.server.open_file = opened.append
        status, session = self.json_request("/api/forms/office-open", "POST", {"id": "warning"})
        self.assertEqual(status, 200, session)
        self.assertEqual(session["app"], "Word")
        working = Path(opened[0])
        self.assertEqual(working.parent, self.server.data_path.parent / "form-edit")
        payload = {"id": "warning", "office": session["office"], "accept_warnings": False}
        status, result = self.json_request("/api/forms/office-import", "POST", payload)
        self.assertEqual(status, 400)
        self.assertIn("henüz kaydedilmiş değişiklik yok", result["error"])
        working.write_bytes(b"not a document")
        status, result = self.json_request("/api/forms/office-import", "POST", payload)
        self.assertEqual(status, 400)
        self.assertIn("geçerli bir .docx", result["error"])
        doc = Document(BytesIO((Path(forms.ROOT) / "warning.docx").read_bytes()))
        doc.add_paragraph("Word'de eklenen satır {{tarih}}")
        stream = BytesIO()
        doc.save(stream)
        working.write_bytes(stream.getvalue())
        status, preview = self.json_request("/api/forms/template-preview", "POST", {
            "id": "warning", "office": session["office"], "category": "G", "mode": "fields"})
        self.assertEqual(status, 200, preview)
        self.assertIn("Word'de eklenen satır {{tarih}}", preview["text"])
        status, result = self.json_request("/api/forms/office-import", "POST", payload)
        self.assertEqual((status, result["saved"]), (200, True), result)
        self.assertFalse(working.exists(), "working copy is removed after import")
        status, versions = self.json_request("/api/forms/versions", "POST", {"id": "warning"})
        self.assertEqual(versions["versions"][0]["source"], "office")
        self.assertEqual(self.json_request("/api/forms/office-import", "POST", payload)[0], 400)
        self.server.open_file = None
        status, result = self.json_request("/api/forms/office-open", "POST", {"id": "warning"})
        self.assertEqual(status, 400)
        self.assertIn("uygulama içi düzenleyiciyi", result["error"])

    def test_form_settings_add_replace_delete_and_split_run(self):
        person = self.add_person()
        doc = Document()
        paragraph = doc.add_paragraph()
        paragraph.add_run("Ad: {{pers")
        paragraph.add_run("onel}} / {{baslangic}}")
        data = BytesIO()
        doc.save(data)
        payload = {"id": "", "name": "Yeni form", "category": "G", "filename": "test.docx",
                   "content": base64.b64encode(data.getvalue()).decode()}
        status, saved = self.json_request("/api/forms", "POST", payload)
        self.assertEqual(status, 200)
        form_id = saved["id"]
        listed = {form["id"]: form for form in self.json_request("/api/forms")[1]["forms"]}
        self.assertEqual(listed[form_id]["status"], "draft")
        body = {"id": form_id, "person_id": person["id"], "start": "2026-10-01",
                "end": "2026-10-01", "category": "G"}
        self.assertEqual(self.json_request("/api/forms/preview", "POST", body)[0], 400)
        self.assertEqual(self.json_request("/api/forms/status", "POST", {
            "id": form_id, "status": "active"})[0], 200)
        status, result = self.json_request("/api/forms/preview", "POST", body)
        self.assertEqual(status, 200)
        self.assertEqual(result["text"], "Ad: Ayşe Yılmaz / 01.10.2026")
        self.assertIn("<main", result["html"])
        self.assertIn("Ayşe Yılmaz", result["html"])
        payload.update(id=form_id, name="Güncel form")
        self.assertEqual(self.json_request("/api/forms", "POST", payload)[0], 200)
        self.assertTrue(any(f["id"] == form_id and f["name"] == "Güncel form"
                            for f in self.json_request("/api/forms")[1]["forms"]))
        self.assertEqual(self.json_request("/api/forms/status", "POST", {
            "id": form_id, "status": "retired"})[0], 200)
        self.assertEqual(self.json_request("/api/forms/preview", "POST", body)[0], 400)
        self.assertEqual(self.json_request("/api/forms/status", "POST", {
            "id": form_id, "status": "active"})[0], 400)
        payload["content"] = base64.b64encode(b"not a docx").decode()
        self.assertEqual(self.json_request("/api/forms", "POST", payload)[0], 400)
        self.assertEqual(self.json_request("/api/forms/delete", "POST", {"id": "absence"})[0], 200)
        self.assertNotIn("absence", [f["id"] for f in self.json_request("/api/forms")[1]["forms"]])

    def test_visual_form_preview_escapes_text_and_renders_excel_grid(self):
        person = self.add_person("<script>alert(1)</script>")
        body = {"id": "absence", "person_id": person["id"], "start": "2026-10-01",
                "end": "2026-10-01", "category": "G"}
        status, preview = self.json_request("/api/forms/preview", "POST", body)
        self.assertEqual(status, 200, preview)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", preview["html"])
        self.assertNotIn("<script>", preview["html"])

        body.update(id="annual", category="S")
        status, preview = self.json_request("/api/forms/preview", "POST", body)
        self.assertEqual(status, 200, preview)
        self.assertIn('class="spreadsheet"', preview["html"])

    def test_form_generated_excel_treats_person_name_as_text(self):
        person = self.add_person("=1+1")
        body = {"id": "annual", "person_id": person["id"], "start": "2026-10-01",
                "end": "2026-10-01", "category": "S"}
        status, _, content = self.request("/api/forms/generate", "POST", body)
        self.assertEqual(status, 200)
        cell = load_workbook(BytesIO(content)).active["D21"]
        self.assertEqual(cell.value, "=1+1")
        self.assertEqual(cell.data_type, "s")

    def test_form_section_and_description_tokens_require_and_fill_mapped_values(self):
        person = self.add_person()
        document = Document()
        document.add_paragraph("Bölüm: {{bolum}}")
        document.add_paragraph("Açıklama: {{aciklama}}")
        stream = BytesIO()
        document.save(stream)
        payload = {
            "id": "", "name": "Bölüm ve açıklama", "category": "G",
            "filename": "mapped-fields.docx",
            "content": base64.b64encode(stream.getvalue()).decode("ascii"),
        }
        status, saved = self.json_request("/api/forms", "POST", payload)
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request("/api/forms/status", "POST", {
            "id": saved["id"], "status": "active"})[0], 200)
        form = {
            "id": saved["id"], "person_id": person["id"],
            "start": "2026-10-01", "end": "2026-10-01", "category": "G",
        }
        status, result = self.json_request("/api/forms/preview", "POST", form)
        self.assertEqual(status, 400)
        self.assertIn("bölüm", result["error"].lower())
        form["section"] = "MARKET"
        status, result = self.json_request("/api/forms/preview", "POST", form)
        self.assertEqual(status, 400)
        self.assertIn("açıklama", result["error"].lower())
        form["description"] = "Personel toplantısında bulundu."
        status, result = self.json_request("/api/forms/preview", "POST", form)
        self.assertEqual(status, 200)
        self.assertIn("Bölüm: MARKET", result["text"])
        self.assertIn("Açıklama: Personel toplantısında bulundu.", result["text"])
        status, result = self.json_request("/api/forms/history", "POST", {
            **form, "id": saved["id"], "file_name": "tutanak.docx",
        })
        self.assertEqual(status, 200)
        history = self.json_request("/api/history")[1]["history"]
        self.assertEqual(history[0]["action"], "form.generated")
        self.assertEqual(history[0]["details"]["employee_id"], person["id"])
        self.assertEqual(history[0]["details"]["start"], "2026-10-01")
        self.assertEqual(history[0]["details"]["file_name"], "tutanak.docx")

    def test_form_save_endpoint_writes_generated_file_and_respects_cancellation(self):
        person = self.add_person()
        path = Path(self.temp.name) / "izin.xlsx"

        class FakeWindow:
            selection = (str(path),)

            def create_file_dialog(self, *args, **kwargs):
                return self.selection

        api = DesktopAPI(self.base_url)
        api._window = FakeWindow()
        self.server.save_form = api.save_form
        body = {"id": "annual", "person_id": person["id"], "start": "2026-10-30",
                "end": "2026-11-02", "category": "S"}
        status, result = self.json_request("/api/forms/save", "POST", body)
        self.assertEqual(status, 200)
        self.assertEqual(result, {"cancelled": False, "path": str(path)})
        history = self.json_request("/api/history")[1]["history"]
        self.assertEqual(history[0]["action"], "form.generated")
        self.assertIn("Ayşe Yılmaz", history[0]["summary"])
        self.assertEqual(history[0]["details"]["file_name"], "izin.xlsx")
        sheet = load_workbook(path).active
        self.assertEqual(sheet["D21"].value, "Ayşe Yılmaz")
        self.assertEqual(sheet["E12"].value, "30.10.2026")
        self.assertEqual(sheet["E13"].value, "02.11.2026")
        before = path.read_bytes()
        api._window.selection = None
        status, result = self.json_request("/api/forms/save", "POST", body)
        self.assertEqual(status, 200)
        self.assertEqual(result, {"cancelled": True})
        self.assertEqual(path.read_bytes(), before)

    def test_jpeg_save_checks_image_and_saves_to_selected_path(self):
        image = BytesIO()
        Image.new("RGB", (10, 12), "white").save(image, "JPEG")
        path = Path(self.temp.name) / "tablo.jpg"

        class FakeWindow:
            def create_file_dialog(self, *args, **kwargs):
                return (str(path),)

        api = DesktopAPI(self.base_url)
        api._window = FakeWindow()
        self.server.save_form = api.save_form
        payload = {"content": base64.b64encode(image.getvalue()).decode()}
        status, result = self.json_request("/api/save-jpeg", "POST", payload)
        self.assertEqual(status, 200)
        self.assertEqual(result["path"], str(path))
        with Image.open(path) as saved:
            self.assertEqual((saved.format, saved.size), ("JPEG", (10, 12)))
        status, _ = self.json_request("/api/save-jpeg", "POST", {"content": base64.b64encode(b"invalid").decode()})
        self.assertEqual(status, 400)

    def test_archive_delete_is_revision_checked_and_preserves_other_data(self):
        person = self.add_person()
        entry = {"row_id": "archive", "employee_id": person["id"], "section": "MARKET",
                 "slot": 1, "days": {"2026-10-31": {"kind": "work", "start": "22:00", "end": "07:00"}}}
        status, saved = self.json_request("/api/schedule", "PUT",
            {"month": "2026-10", "revision": "", "entries": [entry]})
        self.assertEqual(status, 200)
        status, manual = self.json_request("/api/attendance", "PUT", {
            "month": "2026-10", "revision": "",
            "overrides": {"2026-10-31": {str(person["id"]): "H"}},
            "deductions": {str(person["id"]): 20}})
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request("/api/archive")[1]["months"], [
            {"month": "2026-11", "schedule_revision": "", "attendance_revision": "",
             "attendance_derived": True, "locked": False},
            {"month": "2026-10", "schedule_revision": saved["revision"],
             "attendance_revision": manual["revision"], "attendance_derived": True, "locked": False}])
        november = self.json_request("/api/attendance?month=2026-11")[1]["attendance"]["rows"][0]
        self.assertNotIn("2026-11-01", november["codes"])
        payload = {"kind": "schedule", "month": "2026-10", "revision": "stale"}
        self.assertEqual(self.json_request("/api/archive/delete", "POST", payload)[0], 409)
        payload["revision"] = saved["revision"]
        self.assertEqual(self.json_request("/api/archive/delete", "POST", payload)[0], 200)
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1]["entries"], [])
        november_rows = self.json_request("/api/attendance?month=2026-11")[1]["attendance"]["rows"]
        self.assertFalse(any(row["codes"].get("2026-11-01") == "G.Ç" for row in november_rows))
        self.assertEqual(self.json_request("/api/attendance?month=2026-10")[1]["deductions"],
                         {str(person["id"]): 20})
        self.assertEqual(self.json_request("/api/people")[1]["people"][0]["id"], person["id"])
        self.assertEqual(self.json_request("/api/schedule", "PUT",
            {"month": "2026-10", "revision": saved["revision"], "entries": [entry]})[0], 409)
        self.assertEqual(self.json_request("/api/archive/delete", "POST",
            {"kind": "attendance", "month": "2026-10", "revision": manual["revision"]})[0], 200)
        self.assertEqual(self.json_request("/api/archive")[1]["months"], [])

    def test_archive_revisions_compare_restore_and_reject_stale_changes(self):
        person = self.add_person("Ayşe Yılmaz")
        first_entry = {
            "row_id": "archive-revision", "employee_id": person["id"],
            "section": "MARKET", "slot": 1,
            "days": {"2026-10-05": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }
        status, first = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [first_entry],
        })
        self.assertEqual(status, 200)
        second_entry = {
            **first_entry,
            "days": {"2026-10-05": {"kind": "work", "start": "10:00", "end": "18:00"}},
        }
        status, second = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": first["revision"], "entries": [second_entry],
        })
        self.assertEqual(status, 200)

        query = urlencode({"kind": "schedule", "month": "2026-10"})
        status, revisions = self.json_request(f"/api/archive/revisions?{query}")
        self.assertEqual(status, 200)
        self.assertEqual(revisions["current_revision"], second["revision"])
        self.assertEqual(revisions["revisions"][0]["revision"], first["revision"])
        compare_query = urlencode({
            "kind": "schedule", "month": "2026-10", "revision": first["revision"],
        })
        status, comparison = self.json_request(f"/api/archive/compare?{compare_query}")
        self.assertEqual(status, 200)
        self.assertEqual(comparison["previous"][0]["days"]["2026-10-05"]["start"], "09:00")
        self.assertEqual(comparison["current"][0]["days"]["2026-10-05"]["start"], "10:00")

        restore = {
            "kind": "schedule", "month": "2026-10", "revision": first["revision"],
            "expected_revision": second["revision"],
        }
        status, restored = self.json_request("/api/archive/restore", "POST", restore)
        self.assertEqual(status, 200)
        self.assertNotEqual(restored["revision"], first["revision"])
        self.assertEqual(
            self.json_request("/api/schedule?month=2026-10")[1]["entries"],
            [first_entry],
        )
        self.assertEqual(self.json_request("/api/archive/restore", "POST", restore)[0], 409)

        status, locked = self.json_request("/api/archive/period-lock", "POST", {
            "month": "2026-10", "locked": True,
        })
        self.assertEqual(status, 200)
        restore["expected_revision"] = restored["revision"]
        self.assertEqual(self.json_request("/api/archive/restore", "POST", restore)[0], 400)

    def test_period_lock_rechecks_authorization_and_archive_under_write_lock(self):
        person = self.add_person()
        month = "2026-10"
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": month, "revision": "", "entries": [{
                "row_id": "period-lock-race", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        calls = []
        def authorizer(handler, store):
            def authorize():
                calls.append(store.connection.in_transaction)
                if len(calls) == 2:
                    raise ValueError("Oturum iptal edildi.")
            return authorize
        with patch("operations._manager_authorizer", side_effect=authorizer):
            status, result = self.json_request("/api/archive/period-lock", "POST", {
                "month": month, "locked": True,
            })
        self.assertEqual(status, 400, result)
        self.assertEqual(calls, [False, True])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.locked_periods(), [])
            self.assertEqual(store.change_history(action="archive.period_lock"), [])

        original_backup = Store._backup_before_change
        def delete_after_backup(store):
            original_backup(store)
            with Store(self.server.data_path) as other, other.connection:
                other.connection.execute("DELETE FROM schedule_months WHERE period=?", (month,))
        with patch.object(Store, "_backup_before_change", delete_after_backup):
            status, result = self.json_request("/api/archive/period-lock", "POST", {
                "month": month, "locked": True,
            })
        self.assertEqual(status, 400, result)
        self.assertIn("arşiv kaydı bulunamadı", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.locked_periods(), [])
            self.assertEqual(store.change_history(action="archive.period_lock"), [])

    def test_invalid_locked_period_list_blocks_edits_and_preserves_original(self):
        with Store(self.server.data_path) as store:
            for payload in ('{}', '"2026-10"', '["2026-10",123]',
                            '["2026-10","2026-10"]', '["2026-13"]', '['):
                with self.subTest(payload=payload):
                    with store.connection:
                        store.connection.execute(
                            "INSERT INTO app_settings(name,payload) VALUES('locked_periods',?) "
                            "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload", (payload,))
                    with self.assertRaisesRegex(ValueError, "Kilitli dönem listesi"):
                        store.assert_periods_unlocked(["2026-10"])
                    with patch.object(store, "_backup_before_change"):
                        with self.assertRaisesRegex(ValueError, "Kilitli dönem listesi"):
                            store.set_period_locked("2026-10", True)
                    stored = store.connection.execute(
                        "SELECT payload FROM app_settings WHERE name='locked_periods'").fetchone()[0]
                    self.assertEqual(stored, payload)

    def test_period_lock_rejects_revoked_manager_and_accepts_live_session(self):
        person = self.add_person()
        month = "2026-10"
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": month, "revision": "", "entries": [{
                "row_id": "period-lock-manager", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change
        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()
        payload = {"month": month, "locked": True}
        with patch.object(Store, "_backup_before_change", backup_then_revoke):
            status, result, _ = self.cookie_request("/api/archive/period-lock", "POST", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu artık geçerli değil", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.locked_periods(), [])
            self.assertEqual(store.change_history(action="archive.period_lock"), [])
        status, _, admin = self.cookie_request("/api/auth/login", "POST", {
            "username": "Admin", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/archive/period-lock", "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.locked_periods(), [month])

    def test_locked_period_rejects_edits_and_reopens_with_confirmation(self):
        person = self.add_person()
        entry = {
            "row_id": "locked-period", "employee_id": person["id"],
            "section": "MARKET", "slot": 1,
            "days": {"2026-10-12": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [entry],
        })
        self.assertEqual(status, 200)
        event_status, event = self.json_request("/api/attendance-events", "POST", {
            "employee_id": person["id"], "kind": "annual_leave",
            "start": "2026-10-15", "end": "2026-10-16",
            "document": "", "notes": "",
        })
        self.assertEqual(event_status, 201)
        status, locked = self.json_request("/api/archive/period-lock", "POST", {
            "month": "2026-10", "locked": True,
        })
        self.assertEqual(status, 200)
        self.assertTrue(locked["locked"])
        archive = self.json_request("/api/archive")[1]["months"]
        self.assertTrue(next(item for item in archive if item["month"] == "2026-10")["locked"])

        status, result = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": saved["revision"], "entries": [],
        })
        self.assertEqual(status, 400)
        self.assertIn("kilitli", result["error"])
        status, result = self.json_request("/api/attendance-events", "POST", {
            "employee_id": person["id"], "kind": "sick_leave",
            "start": "2026-10-20", "end": "2026-10-20",
            "document": "", "notes": "",
        })
        self.assertEqual(status, 400)
        self.assertIn("kilitli", result["error"])
        status, result = self.json_request("/api/attendance-events/delete", "POST", {
            "id": event["event"]["id"],
        })
        self.assertEqual(status, 400)
        self.assertIn("kilitli", result["error"])
        status, result = self.json_request("/api/archive/delete", "POST", {
            "kind": "schedule", "month": "2026-10", "revision": saved["revision"],
        })
        self.assertEqual(status, 400)
        self.assertIn("kilitli", result["error"])

        status, result = self.json_request("/api/archive/period-lock", "POST", {
            "month": "2026-10", "locked": False,
        })
        self.assertEqual(status, 400)
        self.assertIn("gerekçe", result["error"])
        status, reopened = self.json_request("/api/archive/period-lock", "POST", {
            "month": "2026-10", "locked": False, "reason": "Rapor sonradan geldi",
        })
        self.assertEqual(status, 200)
        self.assertFalse(reopened["locked"])
        history = self.json_request("/api/history")[1]
        self.assertTrue(any("Rapor sonradan geldi" in item["summary"] for item in history["history"]))
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": saved["revision"], "entries": [],
        })[0], 200)

    def test_desktop_save_endpoint_uses_native_callback_without_js_bridge(self):
        self.assertEqual(self.json_request("/api/environment")[1], {"desktop": False})
        self.assertEqual(self.json_request("/api/save-excel", "POST",
            {"kind": "schedule", "month": "2026-10", "week": 0})[0], 400)
        path = Path(self.temp.name) / "secilen.xlsx"
        api = DesktopAPI(self.base_url)
        class FakeWindow:
            def create_file_dialog(self, *args, **kwargs):
                return (str(path),)
        api._window = FakeWindow()
        self.server.save_excel = api.save_excel
        self.assertEqual(self.json_request("/api/environment")[1], {"desktop": True})
        status, result = self.json_request("/api/save-excel", "POST",
            {"kind": "attendance", "month": "2026-10", "week": 0})
        self.assertEqual(status, 200)
        self.assertEqual(result["path"], str(path))
        self.assertTrue(load_workbook(path).worksheets)

    def test_import_combined_shift_and_common_headers(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["Adı Soyadı", "Birim", "Tarih", "Vardiya Saati"])
        ws.append(["Ayşe Yılmaz", "MARKET", "01.10.2026", "07:00–15:00"])
        output = BytesIO()
        wb.save(output)
        status, result = self.json_request("/api/import-preview", "POST", {
            "filename": "liste.xlsx", "content": base64.b64encode(output.getvalue()).decode(),
            "month": "2026-10"})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["rows"][0]["entry"], {"kind": "work", "start": "07:00", "end": "15:00"})

    def test_import_preview_compares_content_not_filename(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Personel", "Bölüm", "Tarih", "Giriş", "Çıkış", "Durum"])
        sheet.append(["Ayşe Yılmaz", "MARKET", "01.10.2026", "07:00", "15:00", ""])
        sheet.append(["Ayşe Yılmaz", "MARKET", "02.10.2026", "", "", "H"])
        sheet.append(["Ayşe Yılmaz", "MARKET", "03.10.2026", "", "", "S"])
        output = BytesIO()
        workbook.save(output)
        existing = [
            {"person": "Ayşe Yılmaz", "section": "MARKET", "date": "2026-10-01",
             "entry": {"kind": "work", "start": "07:00", "end": "15:00"}},
            {"person": "Ayşe Yılmaz", "section": "MARKET", "date": "2026-10-02",
             "entry": {"kind": "annual_leave"}},
        ]
        payload = {
            "content": base64.b64encode(output.getvalue()).decode(),
            "month": "2026-10",
            "existing": existing,
        }
        status, first = self.json_request("/api/import-preview", "POST", {
            **payload, "filename": "vardiya-ilk.xlsx",
        })
        self.assertEqual(status, 200, first)
        self.assertEqual(first["comparison"], {
            "statuses": ["same", "changed", "new"],
            "counts": {"same": 1, "new": 1, "changed": 1},
        })

        status, renamed = self.json_request("/api/import-preview", "POST", {
            **payload, "filename": "farkli-dosya-adi.xlsx",
        })
        self.assertEqual(status, 200, renamed)
        self.assertEqual(renamed["comparison"], first["comparison"])

    def test_import_manual_mapping_supports_rows_matrix_and_validation(self):
        body = {"month": "2026-10",
                "text": "İsim | Gün | Vardiya\nAyşe Yılmaz | 01.10.2026 | 07:00-15:00\nAyşe Yılmaz | 02.10.2026 | H",
                "mapping": {"mode": "rows", "start_row": 2, "person_col": 1, "date_col": 2,
                            "status_col": 3, "default_section": "MARKET"}}
        status, result = self.json_request("/api/import-mapped-preview", "POST", body)
        self.assertEqual(status, 200, result)
        self.assertEqual([row["entry"]["kind"] for row in result["rows"]], ["work", "weekly_off"])
        body["text"] = "İsim | 01.10.2026 | 02.10.2026\nAyşe Yılmaz | 07:00-15:00 | H"
        body["mapping"] = {"mode": "matrix", "start_row": 2, "header_row": 1,
                           "person_col": 1, "first_day_col": 2, "default_section": "MARKET"}
        status, result = self.json_request("/api/import-mapped-preview", "POST", body)
        self.assertEqual(status, 200, result)
        self.assertEqual([row["date"] for row in result["rows"]], ["2026-10-01", "2026-10-02"])
        body["text"] += "\nAyşe Yılmaz | H | H"
        status, result = self.json_request("/api/import-mapped-preview", "POST", body)
        self.assertEqual(status, 400)
        self.assertIn("Çelişkili", result["error"])
        body["text"] = "İsim | 01.10.2026\nAyşe Yılmaz | bilinmeyen"
        status, result = self.json_request("/api/import-mapped-preview", "POST", body)
        self.assertEqual(status, 400)
        self.assertIn("tanınmadı", result["error"])

    def test_import_preview_separates_valid_rows_from_review_rows(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Personel", "Bölüm", "Tarih", "Giriş", "Çıkış", "Durum"])
        sheet.append(["Ayşe Yılmaz", "MARKET", "01.10.2026", "07:00", "15:00", ""])
        sheet.append(["Ayşe Yılmaz", "MARKET", "02.10.2026", "", "", "BİLİNMİYOR"])
        sheet.append(["Ayşe Yılmaz", "MARKET", "03.10.2026", "", "", "H"])
        output = BytesIO()
        workbook.save(output)
        original_bytes = output.getvalue()
        document = {
            "filename": "inceleme.xlsx",
            "content": base64.b64encode(output.getvalue()).decode(),
            "month": "2026-10",
            "partial": True,
        }
        status, automatic = self.json_request("/api/import-preview", "POST", document)
        self.assertEqual(status, 200, automatic)
        self.assertEqual([row["date"] for row in automatic["rows"]], ["2026-10-01", "2026-10-03"])
        self.assertEqual(automatic["comparison"]["counts"], {"same": 0, "new": 2, "changed": 0})
        self.assertEqual(len(automatic["review"]), 1)
        self.assertIn("Tablo 1, satır 3", automatic["review"][0]["location"])
        self.assertIn("tanınmadı", automatic["review"][0]["reason"])
        self.assertEqual(automatic["review"][0]["filename"], "inceleme.xlsx")
        self.assertEqual(automatic["review"][0]["page"], 1)
        self.assertEqual(
            automatic["review"][0]["source"],
            "Ayşe Yılmaz | MARKET | 02.10.2026 |  |  | BİLİNMİYOR",
        )
        self.assertEqual(output.getvalue(), original_bytes)

        mapped = {
            "month": "2026-10",
            "filename": "monthly-list.xlsx",
            "page": 2,
            "text": "İsim | Bölüm | Gün | Giriş | Çıkış | Durum\n"
                    "Ayşe Yılmaz | MARKET | 01.10.2026 | 07:00 | 15:00 |\n"
                    "Ayşe Yılmaz | MARKET | 02.10.2026 | | | BİLİNMİYOR\n"
                    "Ayşe Yılmaz | MARKET | 03.10.2026 | | | H",
            "mapping": {"mode": "rows", "start_row": 2, "person_col": 1, "section_col": 2,
                        "date_col": 3, "start_col": 4, "end_col": 5, "status_col": 6},
            "partial": True,
        }
        status, manual = self.json_request("/api/import-mapped-preview", "POST", mapped)
        self.assertEqual(status, 200, manual)
        self.assertEqual([row["date"] for row in manual["rows"]], ["2026-10-01", "2026-10-03"])
        self.assertEqual(len(manual["review"]), 1)
        self.assertEqual(manual["review"][0]["location"], "Satır 3")
        self.assertEqual(manual["review"][0]["filename"], "monthly-list.xlsx")
        self.assertEqual(manual["review"][0]["page"], 2)
        self.assertEqual(
            manual["review"][0]["source"],
            "Ayşe Yılmaz | MARKET | 02.10.2026 | | | BİLİNMİYOR",
        )

        mapped.pop("partial")
        status, strict = self.json_request("/api/import-mapped-preview", "POST", mapped)
        self.assertEqual(status, 400)
        self.assertIn("tanınmadı", strict["error"])

    def test_import_preview_reconfirms_working_hours_or_selected_codes(self):
        body = {
            "month": "2026-10",
            "text": "İsim | Gün | Vardiya\nAyşe Yılmaz | 01.10.2026 | 07:00-15:00\nAyşe Yılmaz | 02.10.2026 | H\nAyşe Yılmaz | 03.10.2026 | S",
            "mapping": {"mode": "rows", "start_row": 2, "person_col": 1, "date_col": 2,
                        "status_col": 3, "default_section": "MARKET"},
        }
        status, all_rows = self.json_request("/api/import-mapped-preview", "POST", body)
        self.assertEqual(status, 200, all_rows)
        self.assertEqual(len(all_rows["rows"]), 3)

        status, hours = self.json_request("/api/import-mapped-preview", "POST", {
            **body, "fields": {"mode": "hours", "codes": []},
        })
        self.assertEqual(status, 200, hours)
        self.assertEqual([row["date"] for row in hours["rows"]], ["2026-10-01"])

        status, selected = self.json_request("/api/import-mapped-preview", "POST", {
            **body, "fields": {"mode": "codes", "codes": ["H"]},
        })
        self.assertEqual(status, 200, selected)
        self.assertEqual([row["date"] for row in selected["rows"]], ["2026-10-02"])
        self.assertEqual(selected["rows"][0]["entry"]["kind"], "weekly_off")

        status, invalid = self.json_request("/api/import-mapped-preview", "POST", {
            **body, "fields": {"mode": "codes", "codes": ["not-a-code"]},
        })
        self.assertEqual(status, 400)
        self.assertIn("kodlarını seçin", invalid["error"])

    def test_attendance_import_selected_codes_preserves_existing_values_in_blank_or_unselected_cells(self):
        person = self.add_person("Ayşe Yılmaz")
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": "2026-10",
            "revision": "",
            "overrides": {
                "2026-10-01": {str(person["id"]): "G"},
                "2026-10-03": {str(person["id"]): "H"},
                "2026-10-04": {str(person["id"]): "S"},
            },
            "deductions": {},
        })
        self.assertEqual(status, 200, saved)

        workbook = Workbook()
        sheet = workbook.active
        sheet["B3"] = "ADI SOYADI"
        for day in range(1, 32):
            sheet.cell(3, day + 2, day)
        sheet["B4"] = "Ayşe Yılmaz"
        sheet["C4"], sheet["D4"], sheet["F4"] = "X", "R", "H"
        content = BytesIO()
        workbook.save(content)
        payload = {
            "month": "2026-10",
            "filename": "gecmis.xlsx",
            "content": base64.b64encode(content.getvalue()).decode(),
            "apply": False,
            "include_codes": ["H"],
        }
        status, preview = self.json_request("/api/import/attendance-excel", "POST", payload)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["available_codes"], ["H", "R", "X"])
        self.assertEqual(preview["filtered_out_count"], 2)
        self.assertEqual(preview["overrides"], {"2026-10-04": {str(person["id"]): "H"}})
        self.assertEqual(preview["code_count"], 1)

        status, saved_import = self.json_request(
            "/api/import/attendance-excel", "POST",
            payload | {"apply": True, "revision": preview["revision"]},
        )
        self.assertEqual(status, 200, saved_import)
        current = self.json_request("/api/attendance?month=2026-10")[1]["overrides"]
        self.assertEqual(current["2026-10-01"][str(person["id"])], "G")
        self.assertEqual(current["2026-10-03"][str(person["id"])], "H")
        self.assertEqual(current["2026-10-04"][str(person["id"])], "H")
        self.assertNotIn("2026-10-02", current)

    def test_scanned_pdf_requires_review_and_exposes_correctable_text(self):
        pdf = PdfWriter()
        pdf.add_blank_page(width=200, height=200)
        data = BytesIO()
        pdf.write(data)
        payload = {"filename": "scan.pdf", "content": base64.b64encode(data.getvalue()).decode()}
        ocr = {
            "tables": [[("Personel", "Tarih", "Durum"), ("DENEME", "01.10.2026", "H")]],
            "evidence": [{
                "page": 1, "row": 2, "text": "DENEME | 01.10.2026 | H",
                "image": "data:image/jpeg;base64,c2FtcGxl",
            }],
        }
        with (
            patch("document_import.ocr_windows.recognize_pdf_pages_with_evidence", return_value=ocr),
            patch("document_import.ocr_windows.recognize_pdf_pages", return_value=ocr["tables"]),
        ):
            status, extracted = self.json_request("/api/import-extract", "POST", {**payload, "force_ocr": False})
            self.assertEqual(status, 200, extracted)
            self.assertEqual(extracted["ocr_pages"], [1])
            self.assertFalse(extracted["ocr_confidence_available"])
            self.assertEqual(extracted["tables"][0][1], ["DENEME", "01.10.2026", "H"])
            self.assertEqual(extracted["ocr_evidence"][0]["text"], "DENEME | 01.10.2026 | H")
            self.assertTrue(extracted["ocr_evidence"][0]["image"].startswith("data:image/jpeg;base64,"))
            status, result = self.json_request("/api/import-preview", "POST", {**payload, "month": "2026-10"})
            self.assertEqual(status, 400)
            self.assertIn("doğrulanmalıdır", result["error"])

    def test_ocr_rows_keep_image_region_bounds_for_the_recognized_values(self):
        words = [[
            {"text": "DENEME", "x": 10, "y": 20, "width": 50, "height": 10},
            {"text": "MARKET", "x": 100, "y": 20, "width": 50, "height": 10},
        ]]
        row = ocr_windows._lines_to_rows(words, include_regions=True)[0]
        self.assertEqual(row["cells"], ("DENEME", "MARKET"))
        self.assertEqual(row["bounds"], (10, 20, 150, 30))
        image = Image.new("RGB", (300, 100), "white")
        try:
            encoded = ocr_windows._crop_ocr_region(image, row["bounds"])
        finally:
            image.close()
        self.assertTrue(encoded.startswith("data:image/jpeg;base64,"))
        crop = Image.open(BytesIO(base64.b64decode(encoded.split(",", 1)[1])))
        self.assertEqual(crop.size, (160, 30))
        crop.close()

    @unittest.skipUnless(os.environ.get("VARDIYA_TEST_OCR") != "0" and __import__("ocr_windows").turkish_ocr_available(),
                         "Requires Windows Turkish OCR")
    def test_scanned_pdf_ocr_review_save_and_export(self):
        from PIL import Image, ImageDraw, ImageFont
        image = Image.new("RGB", (2500, 600), "white")
        painter = ImageDraw.Draw(image)
        font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 45)
        for y, row in ((50, ("PERSONEL", "BOLUM", "TARIH", "GIRIS", "CIKIS")),
                       (150, ("DENEME", "MARKET", "01.10.2026", "07:00", "15:00"))):
            for x, text in zip((50, 500, 950, 1450, 1900), row):
                painter.text((x, y), text, fill="black", font=font)
        scanned = BytesIO()
        image.save(scanned, format="PDF", resolution=200)
        status, extracted = self.json_request("/api/import-extract", "POST", {
            "filename": "scan.pdf", "content": base64.b64encode(scanned.getvalue()).decode(),
            "force_ocr": False})
        self.assertEqual(status, 200, extracted)
        self.assertEqual(extracted["ocr_pages"], [1])
        self.assertFalse(extracted["ocr_confidence_available"])
        self.assertTrue(extracted["ocr_evidence"])
        employee_evidence = next(item for item in extracted["ocr_evidence"] if "DENEME" in item["text"])
        self.assertEqual(employee_evidence["page"], 1)
        self.assertTrue(employee_evidence["image"].startswith("data:image/jpeg;base64,"))
        text = "\n".join(" | ".join(row) for row in extracted["tables"][0])
        status, preview = self.json_request("/api/import-mapped-preview", "POST", {
            "month": "2026-10", "text": text,
            "mapping": {"mode": "rows", "start_row": 2, "person_col": 1, "section_col": 2,
                        "date_col": 3, "start_col": 4, "end_col": 5}})
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["rows"][0]["entry"], {"kind": "work", "start": "07:00", "end": "15:00"})
        person = self.add_person("DENEME")
        row = preview["rows"][0]
        entry = {"row_id": "ocr", "employee_id": person["id"], "section": row["section"],
                 "slot": 1, "days": {row["date"]: row["entry"]}}
        status, _ = self.json_request("/api/schedule", "PUT",
            {"month": "2026-10", "revision": "", "entries": [entry]})
        self.assertEqual(status, 200)
        attendance = self.json_request("/api/attendance?month=2026-10")[1]["attendance"]["rows"][0]
        self.assertEqual(attendance["codes"]["2026-10-01"], "X")
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body))
        self.assertEqual(workbook.active["C4"].value, "X")

    def test_bulk_people_add_is_atomic_and_supports_template_capacity(self):
        existing = self.add_person("Mevcut Personel")
        status, result = self.json_request(
            "/api/people/bulk",
            "POST",
            {"names": ["Yeni Personel", existing["name"].lower()]},
        )
        self.assertEqual(status, 400)
        self.assertIn("Zaten kayıtlı", result["error"])
        self.assertEqual(
            [person["name"] for person in self.json_request("/api/people")[1]["people"]],
            ["Mevcut Personel"],
        )

        names = [f"Personel {index:02d}" for index in range(1, 19)]
        status, result = self.json_request(
            "/api/people/bulk", "POST", {"names": names}
        )
        self.assertEqual(status, 201)
        self.assertEqual([person["name"] for person in result["people"]], names)

        status, result = self.json_request(
            "/api/people/bulk", "POST", {"names": ["Aynı Ad", "aynı ad"]}
        )
        self.assertEqual(status, 400)
        self.assertIn("yinelenen", result["error"])

    def test_schedule_slots_are_preserved_and_duplicate_slots_are_rejected(self):
        first = self.add_person("Birinci Personel")
        second = self.add_person("İkinci Personel")
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        legacy_entries = [
            {
                "row_id": "legacy-second",
                "employee_id": second["id"],
                "section": "MARKET",
                "days": {},
            },
            {
                "row_id": "legacy-first",
                "employee_id": first["id"],
                "section": "MARKET",
                "days": {},
            },
        ]
        status, _ = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": schedule["revision"], "entries": legacy_entries},
        )
        self.assertEqual(status, 200)
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        self.assertEqual(
            {entry["row_id"]: entry["slot"] for entry in schedule["entries"]},
            {"legacy-second": 2, "legacy-first": 1},
        )
        entries = [
            {
                "row_id": "second-slot",
                "employee_id": second["id"],
                "section": "MARKET",
                "slot": 2,
                "days": {},
            },
            {
                "row_id": "first-slot",
                "employee_id": first["id"],
                "section": "MARKET",
                "slot": 1,
                "days": {},
            },
        ]
        status, saved = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": schedule["revision"], "entries": entries},
        )
        self.assertEqual(status, 200)
        _, persisted = self.json_request("/api/schedule?month=2026-10")
        self.assertEqual(
            {entry["row_id"]: entry["slot"] for entry in persisted["entries"]},
            {"second-slot": 2, "first-slot": 1},
        )
        duplicate_slots = [{**entry, "slot": 1} for entry in entries]
        status, result = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": persisted["revision"], "entries": duplicate_slots},
        )
        self.assertEqual(status, 400)
        self.assertIn("aynı şablon satırına", result["error"])

    def test_quick_entry_presets_are_saved_and_invalid_mappings_are_rejected(self):
        status, initial = self.json_request("/api/quick-entries")
        self.assertEqual(status, 200)
        self.assertEqual(initial["entries"], [])
        presets = [{
            "id": "training-shift",
            "label": "Eğitim vardiyası",
            "code": "X",
            "start": "09:00",
            "end": "17:00",
        }, {
            "id": "special-rest",
            "label": "Özel hafta tatili",
            "code": "H",
            "start": "",
            "end": "",
        }]
        status, saved = self.json_request(
            "/api/quick-entries", "PUT", {"entries": presets}
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["entries"], presets)
        self.assertEqual(self.json_request("/api/quick-entries")[1]["entries"], presets)

        status, result = self.json_request(
            "/api/quick-entries",
            "PUT",
            {"entries": [{**presets[0], "start": "09:00", "end": ""}]},
        )
        self.assertEqual(status, 400)
        self.assertIn("birlikte", result["error"])

    def test_quick_entry_schedule_keys_are_single_unique_turkish_letters(self):
        entries = [
            {"id": "preset-work-0700", "preset": "work-0700", "label": "07:00–15:00", "code": "X",
             "start": "07:00", "end": "15:00", "schedule_key": "ç"},
            {"id": "evening", "label": "Akşam", "code": "X", "start": "15:00", "end": "23:00", "schedule_key": "i"},
            {"id": "rest", "label": "Dinlenme", "code": "H", "start": "", "end": ""},
        ]
        status, saved = self.json_request("/api/quick-entries", "PUT", {"entries": entries})
        self.assertEqual(status, 200, saved)
        self.assertEqual([item.get("schedule_key") for item in saved["entries"]], ["Ç", "İ", None])
        self.assertEqual([item["code"] for item in saved["entries"]], ["X", "X", "H"])
        for bad, message in (("Çİ", "tek bir harf"), ("7", "tek bir harf"), (5, "tek bir harf")):
            with self.subTest(bad=bad):
                status, result = self.json_request("/api/quick-entries", "PUT", {"entries": [{**entries[1], "schedule_key": bad}]})
                self.assertEqual(status, 400)
                self.assertIn(message, result["error"])
        status, result = self.json_request("/api/quick-entries", "PUT", {"entries": [
            entries[0], {**entries[1], "schedule_key": "Ç"}]})
        self.assertEqual(status, 400)
        self.assertIn("Her harf tek girişe", result["error"])
        self.assertEqual(self.json_request("/api/quick-entries")[1]["entries"], saved["entries"])

    def test_holiday_save_rejects_stale_revision_without_overwriting(self):
        import scheduling
        first = [{"date": "2026-10-12", "kind": "public", "name": "Birinci"}]
        second = [{"date": "2026-10-13", "kind": "public", "name": "İkinci"}]
        try:
            status, initial = self.json_request("/api/holidays?year=2026")
            self.assertEqual(status, 200)
            self.assertRegex(initial["revision"], r"^[a-f0-9]{64}$")
            def save(items):
                return self.json_request("/api/holidays", "PUT", {
                    "holidays": items, "expected_revision": initial["revision"],
                })
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(save, (first, second)))
            self.assertEqual(sorted(status for status, _ in results), [200, 409])
            success = next(body for status, body in results if status == 200)
            conflict = next(body for status, body in results if status == 409)
            self.assertIn("değişti", conflict["error"])
            with Store(self.server.data_path) as store:
                self.assertEqual(store.custom_holidays(), success["custom"])
            status, current = self.json_request("/api/holidays?year=2027")
            self.assertEqual(current["revision"], success["revision"])
            self.assertEqual(status, 200)
            imported = [{"date": "2026-10-14", "kind": "eve", "name": "Aktarılan"}]
            status, _ = self.json_request("/api/workspace/settings-import", "POST", {
                "data": {"format": "vardiya-puantaj-ayarlar", "settings": {"custom_holidays": imported}},
                "keys": ["custom_holidays"],
            })
            self.assertEqual(status, 200)
            status, _ = self.json_request("/api/holidays", "PUT", {
                "holidays": first, "expected_revision": success["revision"],
            })
            self.assertEqual(status, 409)
            with Store(self.server.data_path) as store:
                self.assertEqual(store.custom_holidays(), imported)
            status, _ = self.json_request("/api/holidays", "PUT", {"holidays": [], "expected_revision": None})
            self.assertEqual(status, 400)
            status, _ = self.json_request("/api/holidays", "PUT", {"holidays": []})
            self.assertEqual(status, 200)
        finally:
            scheduling.set_custom_holidays([])

    def test_holiday_import_and_direct_save_keep_active_calendar_ordered(self):
        import scheduling
        first = [{"date": "2026-10-12", "kind": "public", "name": "Birinci"}]
        second = [{"date": "2026-10-13", "kind": "public", "name": "İkinci"}]
        original_set = scheduling.set_custom_holidays
        first_saved, release_first, second_started, second_done = (threading.Event() for _ in range(4))

        def delayed_set(items):
            if items == first and not first_saved.is_set():
                first_saved.set()
                if not release_first.wait(5):
                    raise TimeoutError("Sentetik tatil testi zaman aşımı")
            original_set(items)

        def import_second():
            second_started.set()
            try:
                return self.json_request("/api/workspace/settings-import", "POST", {
                    "data": {"format": "vardiya-puantaj-ayarlar", "settings": {"custom_holidays": second}},
                    "keys": ["custom_holidays"],
                })
            finally:
                second_done.set()

        try:
            with patch("scheduling.set_custom_holidays", side_effect=delayed_set), ThreadPoolExecutor(max_workers=2) as pool:
                direct = pool.submit(self.json_request, "/api/holidays", "PUT", {"holidays": first})
                try:
                    self.assertTrue(first_saved.wait(5))
                    imported = pool.submit(import_second)
                    self.assertTrue(second_started.wait(5))
                    self.assertFalse(second_done.wait(0.2))
                finally:
                    release_first.set()
                self.assertEqual(direct.result(timeout=5)[0], 200)
                self.assertEqual(imported.result(timeout=5)[0], 200)
                with Store(self.server.data_path) as store:
                    self.assertEqual(store.custom_holidays(), second)
                self.assertEqual(scheduling.attendance_day_category(date(2026, 10, 12)), "weekday")
                self.assertEqual(scheduling.attendance_day_category(date(2026, 10, 13)), "official")
        finally:
            original_set([])

    def test_holiday_changes_record_previous_and_new_values_atomically(self):
        first = [{"date": "2026-10-01", "kind": "public", "name": "İlk"}]
        second = [{"date": "2026-10-01", "kind": "workday", "name": "Düzeltme"},
                  {"date": "2026-10-02", "kind": "eve", "name": "Arife"}]
        with Store(self.server.data_path) as store:
            store.save_custom_holidays(first)
            store.save_custom_holidays(second)
            history = store.change_history(action="settings.holidays")
            self.assertEqual(history[0]["details"], {"before": first, "after": second})
            self.assertEqual(history[1]["details"], {"before": [], "after": first})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_custom_holidays([])
            self.assertEqual(store.custom_holidays(), second)
            self.assertEqual(store.change_history(action="settings.holidays"), history)

    def test_holiday_changes_require_a_daily_backup_of_the_previous_calendar(self):
        first = [{"date": "2026-10-01", "kind": "public", "name": "İlk"}]
        second = [{"date": "2026-10-02", "kind": "eve", "name": "Arife"}]
        with Store(self.server.data_path) as store:
            with store.connection:
                store._write_setting("custom_holidays", first)
            backup = store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
            with self.assertRaises(ValueError):
                store.save_custom_holidays([{"date": "geçersiz"}])
            self.assertFalse(backup.exists())
            with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                with self.assertRaisesRegex(OSError, "yedek hatası"):
                    store.save_custom_holidays(second)
            self.assertEqual(store.custom_holidays(), first)
            self.assertEqual(store.change_history(action="settings.holidays"), [])
            store.save_custom_holidays(second)
            with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
                self.assertEqual(saved.execute("PRAGMA quick_check").fetchone()[0], "ok")
                payload = saved.execute("SELECT payload FROM app_settings WHERE name='custom_holidays'").fetchone()[0]
                self.assertEqual(json.loads(payload), first)
            self.assertEqual(store.custom_holidays(), second)

    def test_handover_and_planning_writes_require_a_daily_backup(self):
        existing = [{"id": "existing", "date": "2026-10-01", "text": "Eski not", "status": "open"}]
        for case in ("add", "update", "planning"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                with Store(Path(directory) / "data.sqlite3") as store:
                    with store.connection:
                        store._write_setting("handover_notes", existing)
                        store._write_setting("leave_request_settings", {"daily_limit": 5})
                    if case == "add":
                        operation = lambda: store.add_handover_note({"date": "2026-10-02", "text": "Yeni not"})
                        key, before = "handover_notes", existing
                    elif case == "update":
                        operation = lambda: store.update_handover_note("existing", status="read")
                        key, before = "handover_notes", existing
                    else:
                        operation = lambda: store.save_planning_settings({"daily_limit": 3, "skill_requirements": []})
                        key, before = "leave_request_settings", {"daily_limit": 5}
                    with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                        with self.assertRaisesRegex(OSError, "yedek hatası"):
                            operation()
                    self.assertEqual(store._setting(key, None), before)
                    operation()
                    backup = store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
                    with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
                        self.assertEqual(saved.execute("PRAGMA quick_check").fetchone()[0], "ok")
                        payload = saved.execute("SELECT payload FROM app_settings WHERE name=?", (key,)).fetchone()[0]
                        self.assertEqual(json.loads(payload), before)
                    self.assertNotEqual(store._setting(key, None), before)

    def test_handover_rejects_unsafe_numeric_person_ids(self):
        person = self.add_person("Güvenli personel")
        base = {"date": "2026-10-10", "kind": "task", "section": "MARKET",
                "shift": "Sabah", "assignee_id": person["id"], "due_date": "2026-10-10", "text": "Sayım"}
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(unsafe=unsafe):
                status, result = self.json_request("/api/handover", "POST", {**base, "assignee_id": unsafe})
                self.assertEqual(status, 400, result)
                self.assertIn("Sorumlu personel seçimi geçersiz", result["error"])
                status, result = self.json_request("/api/handover", "POST", {
                    **base, "shift_link": {"row_id": "row", "employee_id": unsafe, "start": "08:00", "end": "16:00"},
                })
                self.assertEqual(status, 400, result)
                self.assertIn("Vardiya bağlantısı geçersiz", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.handover_notes(), [])
            self.assertEqual(store.change_history(action="handover.add"), [])
            with store.connection:
                store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                         (2**53 - 1, "Güvenli sınır"))
        status, result = self.json_request("/api/handover", "POST", {**base, "assignee_id": 2**53 - 1})
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.handover_notes()[0]["assignee_id"], 2**53 - 1)

    def test_backup_verifies_copied_templates_before_removing_incomplete_marker(self):
        for scenario in ("ok", "corrupt", "missing", "source_changed", "during_read"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "data.sqlite3"
                with Store(path) as store:
                    store.template_directory.mkdir()
                    template = store.template_directory / "test.xlsx"
                    template.write_bytes(b"synthetic-template")
                    copy_templates = store._copy_templates
                    def copy_then_change(source, destination, **kwargs):
                        result = copy_templates(source, destination, **kwargs)
                        if scenario == "corrupt":
                            (destination / template.name).write_bytes(b"changed-template!!")
                        elif scenario == "missing":
                            (destination / template.name).unlink()
                        elif scenario == "source_changed":
                            template.write_bytes(b"new-template-content")
                        return result
                    digest = hashlib.file_digest
                    def digest_then_change(stream, algorithm):
                        result = digest(stream, algorithm)
                        if scenario == "during_read" and Path(stream.name) == template:
                            template.write_bytes(b"changed-during-verification")
                        return result
                    with patch.object(store, "_copy_templates", side_effect=copy_then_change), \
                            patch("storage.hashlib.file_digest", side_effect=digest_then_change):
                        if scenario == "ok":
                            store._backup_before_change()
                        else:
                            with self.assertRaisesRegex(ValueError, "şablon|Şablon"):
                                store._backup_before_change()
                    backup = store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
                    marker = backup.with_name(backup.name + ".incomplete")
                    self.assertEqual(marker.exists(), scenario != "ok")
                    self.assertEqual(store.connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
                    if scenario != "ok":
                        with self.assertRaisesRegex(ValueError, "tamamlanmamış"):
                            store._backup_before_change()
                    else:
                        self.assertEqual((store._template_backup_path(backup) / template.name).read_bytes(),
                                         template.read_bytes())

    def test_backup_rejects_open_write_transaction_even_if_daily_backup_exists(self):
        for existing in (False, True):
            with self.subTest(existing_backup=existing), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "data.sqlite3"
                with Store(path) as store:
                    if existing:
                        store._backup_before_change()
                    store.connection.execute("INSERT INTO employees(name,active) VALUES('Kaydedilmemiş',1)")
                    with patch.object(store, "_automatic_backup_lock", side_effect=AssertionError("kilide girildi")):
                        for backup in (store._backup_before_change, lambda: store.create_backup("manual"),
                                       lambda: store.create_backup("automatic")):
                            with self.assertRaisesRegex(ValueError, "Açık işlem sırasında"):
                                backup()
                            self.assertTrue(store.connection.in_transaction)
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM employees").fetchone()[0], 1)
                    store.connection.rollback()
                    self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM employees").fetchone()[0], 0)

    def test_incomplete_automatic_backup_blocks_writes_and_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / "data.sqlite3") as store:
                holidays = [{"date": "2026-10-01", "kind": "public", "name": "Sentetik"}]
                with patch.object(store, "_copy_templates", side_effect=OSError("şablon kopyalanamadı")):
                    with self.assertRaisesRegex(OSError, "şablon kopyalanamadı"):
                        store.save_custom_holidays(holidays)
                backup_id = f"automatic-{date.today().isoformat()}.sqlite3"
                backup = store.backup_directory / backup_id
                marker = backup.with_name(backup.name + ".incomplete")
                self.assertTrue(marker.exists())
                original = backup.read_bytes()
                with self.assertRaisesRegex(ValueError, "tamamlanmamış"):
                    store.save_custom_holidays(holidays)
                with self.assertRaisesRegex(ValueError, "tamamlanmamış"):
                    store.verify_backup(backup_id)
                with self.assertRaisesRegex(ValueError, "tamamlanmamış"):
                    store.restore_backup(backup_id)
                self.assertEqual(backup.read_bytes(), original)
                self.assertEqual(store.custom_holidays(), [])

    def test_existing_template_backup_directory_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / "data.sqlite3") as store:
                backup_id = f"automatic-{date.today().isoformat()}.sqlite3"
                templates = store.backup_directory / f"{backup_id}.templates"
                templates.mkdir(parents=True)
                existing = templates / "korunacak.xlsx"
                existing.write_bytes(b"synthetic-template")
                with self.assertRaises(FileExistsError):
                    store.save_custom_holidays([{"date": "2026-10-01", "kind": "public", "name": "Sentetik"}])
                self.assertEqual(existing.read_bytes(), b"synthetic-template")
                self.assertTrue((store.backup_directory / f"{backup_id}.incomplete").exists())
                self.assertEqual(store.custom_holidays(), [])

    def test_changed_automatic_backup_is_rechecked_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            with Store(Path(directory) / "data.sqlite3") as store:
                first = [{"date": "2026-10-01", "kind": "public", "name": "İlk"}]
                second = [{"date": "2026-10-02", "kind": "public", "name": "İkinci"}]
                with patch.object(store, "_verify_backup_file", wraps=store._verify_backup_file) as verify:
                    store.save_custom_holidays(first)
                    store.save_custom_holidays(second)
                    self.assertEqual(verify.call_count, 1)
                    backup = store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
                    original = backup.read_bytes()
                    backup.write_bytes(b"bozuk" + original[5:])
                    with self.assertRaisesRegex(ValueError, "Günlük yedek doğrulanamadı"):
                        store.save_custom_holidays(first)
                    self.assertEqual(verify.call_count, 2)
                    self.assertEqual(store.custom_holidays(), second)
                    self.assertEqual(backup.read_bytes(), b"bozuk" + original[5:])
                backup.write_bytes(original)
                verify_file = store._verify_backup_file
                def change_during_verification(path):
                    verify_file(path)
                    path.write_bytes(original)
                with patch.object(store, "_verify_backup_file", side_effect=change_during_verification):
                    with self.assertRaisesRegex(ValueError, "doğrulama sırasında değişti"):
                        store.save_custom_holidays(first)
                self.assertEqual(store.custom_holidays(), second)

    def test_recurring_tasks_backup_preserves_idempotent_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.sqlite3"
            with Store(path) as store:
                with store.connection:
                    person_id = store.connection.execute(
                        "INSERT INTO employees(name, active) VALUES (?, 1)", ("Sentetik sorumlu",)
                    ).lastrowid
                payload = {"request_id": "backup-recurring-test-2026", "repeat": "daily",
                           "until": "2026-10-11", "task": {
                               "date": "2026-10-10", "kind": "task", "section": "MARKET",
                               "shift": "Sabah", "assignee_id": person_id,
                               "due_date": "2026-10-10", "text": "Sayım"}}
                backup = store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
                with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    with self.assertRaisesRegex(OSError, "yedek hatası"):
                        store.add_recurring_handover_tasks(payload)
                self.assertEqual(store.handover_notes(), [])
                self.assertEqual(store._handover_recurring_requests(), {})
                result = store.add_recurring_handover_tasks(payload)
                with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
                    self.assertEqual(saved.execute("PRAGMA quick_check").fetchone()[0], "ok")
                    self.assertIsNone(saved.execute(
                        "SELECT payload FROM app_settings WHERE name='handover_recurring_requests'").fetchone())
                with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    replay = store.add_recurring_handover_tasks(payload)
                self.assertEqual(replay, {"ids": result["ids"], "replayed": True})
                before_notes = store.handover_notes()
                calls = []
                def revoked():
                    calls.append(True)
                    if len(calls) == 2:
                        raise ValueError("Oturum iptal edildi")
                with self.assertRaisesRegex(ValueError, "Oturum iptal edildi"):
                    store.add_recurring_handover_tasks(payload, authorize=revoked)
                self.assertEqual(len(calls), 2)
                self.assertFalse(store.connection.in_transaction)
                self.assertEqual(store.handover_notes(), before_notes)
                registry = store._handover_recurring_requests()
                with patch.object(store, "_handover_recurring_requests", side_effect=[registry, {}]):
                    with self.assertRaisesRegex(ValueError, "işlem kaydı değişti"):
                        store.add_recurring_handover_tasks(payload)
                self.assertEqual(len(store.handover_notes()), 2)

                concurrent_payload = {**payload, "request_id": "concurrent-backup-test-2026"}
                def concurrent_completion():
                    with Store(path) as other:
                        other.add_recurring_handover_tasks(concurrent_payload)
                    raise OSError("yedek hatası")
                with patch.object(store, "_backup_before_change", side_effect=concurrent_completion):
                    concurrent_replay = store.add_recurring_handover_tasks(concurrent_payload)
                self.assertTrue(concurrent_replay["replayed"])
                self.assertEqual(len(store.handover_notes()), 4)

    def test_handover_template_changes_require_a_daily_backup(self):
        checklist = {"id": "0123456789abcdef", "name": "Eski kontrol", "steps": ["Kontrol"]}
        recurring = {
            "id": "fedcba9876543210", "name": "Eski seri", "section": "MARKET",
            "shift": "sabah", "text": "Kontrol et", "repeat": "daily", "checklist": [],
        }
        for case in ("checklist_add", "checklist_delete", "recurring_add", "recurring_delete"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                with Store(Path(directory) / "data.sqlite3") as store:
                    key = "handover_checklist_templates" if case.startswith("checklist") else "handover_recurring_templates"
                    before = [checklist] if case == "checklist_delete" else [recurring] if case == "recurring_delete" else []
                    with store.connection:
                        store._write_setting(key, before)
                    if case == "checklist_add":
                        operation = lambda: store.add_handover_checklist_template("Yeni kontrol", ["Kontrol"])
                    elif case == "checklist_delete":
                        operation = lambda: store.delete_handover_checklist_template(checklist["id"])
                    elif case == "recurring_add":
                        payload = {key: value for key, value in recurring.items() if key != "id"}
                        payload["name"] = "Yeni seri"
                        operation = lambda: store.save_recurring_handover_template(payload)
                    else:
                        operation = lambda: store.delete_recurring_handover_template(recurring["id"])
                    with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                        with self.assertRaisesRegex(OSError, "yedek hatası"):
                            operation()
                    self.assertEqual(store._setting(key, None), before)
                    operation()
                    backup = store.backup_directory / f"automatic-{date.today().isoformat()}.sqlite3"
                    with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
                        self.assertEqual(saved.execute("PRAGMA quick_check").fetchone()[0], "ok")
                        saved_payload = saved.execute("SELECT payload FROM app_settings WHERE name=?", (key,)).fetchone()[0]
                        self.assertEqual(json.loads(saved_payload), before)
                    self.assertNotEqual(store._setting(key, None), before)

    def test_settings_import_reports_partial_application_after_holiday_backup_failure(self):
        _, _, body = self.request("/api/reports/settings-export")
        data = json.loads(body)
        data["settings"]["overtime_settings"]["daily_limit_hours"] = 9
        data["settings"]["custom_holidays"] = [{"date": "2026-10-01", "kind": "public", "name": "Sentetik"}]
        with patch.object(Store, "save_custom_holidays", side_effect=OSError("hassas dosya yolu")):
            status, result = self.json_request("/api/workspace/settings-import", "POST", {
                "data": data, "keys": ["overtime_settings", "custom_holidays"],
            })
        self.assertEqual(status, 500)
        self.assertIn("önceki gruplar uygulanmış olabilir", result["error"])
        self.assertIn("before-settings-import-", result["error"])
        self.assertNotIn("hassas dosya yolu", result["error"])
        self.assertRegex(result["error_code"], r"^VP-[A-F0-9]{10}$")
        with Store(self.server.data_path) as store:
            self.assertEqual(store.overtime_settings()["daily_limit_hours"], 9)
            self.assertEqual(store.custom_holidays(), [])
            backup_id = result["error"].split(": ")[-1]
            self.assertTrue(store.verify_backup(backup_id)["valid"])

    def test_manager_chart_note_history_is_atomic(self):
        version = "manager-v1-" + "a" * 24
        with Store(self.server.data_path) as store:
            store.save_manager_chart_note("2026-10", version, "worked_hours", "İlk")
            store.save_manager_chart_note("2026-10", version, "worked_hours", "Yeni")
            history = store.change_history(action="analytics.chart_note")
            self.assertEqual(history[0]["details"], {
                "month": "2026-10", "report_version": version, "chart_key": "worked_hours",
                "before": "İlk", "after": "Yeni",
            })
            self.assertIsNone(history[1]["details"]["before"])
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_manager_chart_note("2026-10", version, "worked_hours", "Hata")
            self.assertEqual(store.manager_chart_notes("2026-10", version)["worked_hours"]["text"], "Yeni")
            self.assertEqual(store.change_history(action="analytics.chart_note"), history)

    def test_manager_chart_note_history_tracks_concurrent_writes(self):
        version = "manager-v1-" + "a" * 24
        barrier = threading.Barrier(2)
        def save(value):
            with Store(self.server.data_path) as store:
                barrier.wait(timeout=10)
                store.save_manager_chart_note("2026-10", version, "worked_hours", value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, ["Bir", "İki"]))
        with Store(self.server.data_path) as store:
            history = store.change_history(action="analytics.chart_note")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])
            self.assertEqual(history[0]["details"]["after"], store.manager_chart_notes("2026-10", version)["worked_hours"]["text"])
            self.assertIsNone(history[1]["details"]["before"])

    def test_manager_chart_note_timestamp_is_taken_after_write_lock(self):
        from datetime import datetime, timezone
        version = "manager-v1-" + "a" * 24
        started = threading.Event()
        def save():
            with Store(self.server.data_path) as store:
                started.set()
                return store.save_manager_chart_note("2026-10", version, "worked_hours", "Yeni")
        with Store(self.server.data_path) as guard, ThreadPoolExecutor(max_workers=1) as pool:
            guard.connection.execute("BEGIN IMMEDIATE")
            with patch("storage.datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
                future = pool.submit(save)
                self.assertTrue(started.wait(timeout=5))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.25)
                clock.now.return_value = datetime(2026, 10, 1, 10, 1, tzinfo=timezone.utc)
                guard.connection.rollback()
                self.assertEqual(future.result(timeout=10)["updated_at"], "2026-10-01T10:01:00+00:00")

    def test_import_profile_history_is_atomic_and_preserves_invalid_old_setting(self):
        first = [{"id": "p1", "name": "İlk", "mapping": {"person_col": 1}}]
        second = [{"id": "p1", "name": "Yeni", "mapping": {"person_col": 2}}]
        with Store(self.server.data_path) as store:
            store.save_import_profiles(first)
            store.save_import_profiles(second)
            history = store.change_history(action="settings.import_profiles")
            self.assertEqual(history[0]["details"], {"before": first, "after": second})
            self.assertEqual(history[1]["details"], {"before": [], "after": first})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_import_profiles([])
            self.assertEqual(store.import_profiles(), second)
            self.assertEqual(store.change_history(action="settings.import_profiles"), history)
            with store.connection:
                store._write_setting("import_profiles", {"bozuk": True})
            with self.assertRaisesRegex(ValueError, "Önceki içe aktarma profilleri"):
                store.save_import_profiles([])
            self.assertEqual(store.import_profiles(), {"bozuk": True})
            with store.connection:
                store._write_setting("import_profiles", [{"id": "p1", "name": "Eksik"}])
            with self.assertRaisesRegex(ValueError, "Önceki içe aktarma profilleri"):
                store.save_import_profiles([])
            self.assertEqual(store.import_profiles(), [{"id": "p1", "name": "Eksik"}])

    def test_import_profile_history_tracks_concurrent_writes(self):
        barrier = threading.Barrier(2)
        profiles = [[{"id": "a", "name": "Bir", "mapping": {"person_col": 1}}],
                    [{"id": "b", "name": "İki", "mapping": {"person_col": 2}}]]
        def save(value):
            with Store(self.server.data_path) as store:
                barrier.wait(timeout=10)
                store.save_import_profiles(value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, profiles))
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.import_profiles")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])
            self.assertEqual(history[0]["details"]["after"], store.import_profiles())
            self.assertEqual(history[1]["details"]["before"], [])

    def test_backup_mirror_history_is_atomic_and_preserves_invalid_old_setting(self):
        first = str(Path(self.temp.name) / "mirror-first")
        second = str(Path(self.temp.name) / "mirror-second")
        with Store(self.server.data_path) as store:
            store.save_backup_mirror_folder(first)
            store.save_backup_mirror_folder(second)
            history = store.change_history(action="settings.backup_mirror")
            self.assertEqual(history[0]["details"], {"before": first, "after": second})
            self.assertEqual(history[1]["details"], {"before": "", "after": first})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_backup_mirror_folder("")
            self.assertEqual(store.backup_mirror_folder(), second)
            self.assertEqual(store.change_history(action="settings.backup_mirror"), history)
            with store.connection:
                store._write_setting("backup_mirror", {"folder": 42})
            with self.assertRaisesRegex(ValueError, "Önceki yedek klasörü"):
                store.save_backup_mirror_folder("")
            self.assertEqual(store._setting("backup_mirror", {}), {"folder": 42})

    def test_backup_mirror_history_tracks_concurrent_writes(self):
        barrier = threading.Barrier(2)
        paths = [str(Path(self.temp.name) / "mirror-a"), str(Path(self.temp.name) / "mirror-b")]
        def save(value):
            with Store(self.server.data_path) as store:
                barrier.wait(timeout=10)
                store.save_backup_mirror_folder(value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, paths))
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.backup_mirror")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])
            self.assertEqual(history[0]["details"]["after"], store.backup_mirror_folder())
            self.assertEqual(history[1]["details"]["before"], "")

    def test_backup_retention_history_is_atomic(self):
        with Store(self.server.data_path) as store:
            store.save_backup_settings(7)
            store.save_backup_settings(0)
            history = store.change_history(action="settings.backup")
            self.assertEqual(history[0]["details"], {"previous_keep_automatic": 7, "keep_automatic": 0})
            self.assertEqual(history[1]["details"], {"previous_keep_automatic": 0, "keep_automatic": 7})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_backup_settings(9)
            self.assertEqual(store.backup_settings()["keep_automatic"], 0)
            self.assertEqual(store.change_history(action="settings.backup"), history)

    def test_backup_retention_history_tracks_concurrent_writes(self):
        barrier = threading.Barrier(2)
        def save(value):
            with Store(self.server.data_path) as store:
                barrier.wait(timeout=10)
                store.save_backup_settings(value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, [7, 8]))
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.backup")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["previous_keep_automatic"], history[1]["details"]["keep_automatic"])
            self.assertEqual(history[0]["details"]["keep_automatic"], store.backup_settings()["keep_automatic"])
            self.assertEqual(history[1]["details"]["previous_keep_automatic"], 0)

    def test_backup_retention_waits_for_automatic_backup_lock(self):
        started = threading.Event()
        def save():
            with Store(self.server.data_path) as store:
                started.set()
                store.save_backup_settings(7)
        with Store(self.server.data_path) as guard, ThreadPoolExecutor(max_workers=1) as pool:
            with guard._automatic_backup_lock():
                future = pool.submit(save)
                self.assertTrue(started.wait(timeout=5))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.25)
                self.assertEqual(guard.backup_settings()["keep_automatic"], 0)
            future.result(timeout=10)
            self.assertEqual(guard.backup_settings()["keep_automatic"], 7)

    def test_backup_retention_reports_partial_cleanup_failure(self):
        with patch.object(Store, "prune_automatic_backups", side_effect=OSError("erişim engellendi")):
            status, response = self.json_request("/api/backup-settings", "PUT", {"keep_automatic": 7})
        self.assertEqual(status, 500)
        self.assertIn("Ayar kaydedilmiş", response["error"])
        self.assertIn("bazı yedekler temizlenmiş olabilir", response["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.backup_settings()["keep_automatic"], 7)
            self.assertEqual(store.change_history(action="settings.backup")[0]["details"]["keep_automatic"], 7)

    def test_quick_entry_history_is_atomic_and_preserves_invalid_old_data(self):
        first = [{"id": "early", "label": "Erken", "code": "X", "start": "06:00", "end": "14:00"}]
        second = [{"id": "early", "label": "Sabah", "code": "X", "start": "07:00", "end": "15:00"}]
        with Store(self.server.data_path) as store:
            store.save_quick_entries(first)
            store.save_quick_entries(second)
            history = store.change_history(action="settings.quick_entries")
            self.assertEqual(history[0]["details"], {"before": first, "after": second})
            self.assertEqual(history[1]["details"], {"before": [], "after": first})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_quick_entries([])
            self.assertEqual(store.quick_entries(), second)
            self.assertEqual(store.change_history(action="settings.quick_entries"), history)
            with store.connection:
                store._write_setting("quick_entries", {"bozuk": True})
            with self.assertRaisesRegex(ValueError, "Önceki hızlı girişler okunamıyor"):
                store.save_quick_entries([])
            self.assertEqual(store.quick_entries(), {"bozuk": True})
            self.assertEqual(store.change_history(action="settings.quick_entries"), history)

    def test_quick_entry_history_tracks_concurrent_writes_in_order(self):
        barrier = threading.Barrier(2)
        settings = [
            [{"id": "one", "label": "Bir", "code": "X", "start": "08:00", "end": "16:00"}],
            [{"id": "two", "label": "İki", "code": "H", "start": "", "end": ""}],
        ]
        def save(value):
            barrier.wait(timeout=10)
            return self.json_request("/api/quick-entries", "PUT", {"entries": value})
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, settings))
        self.assertEqual([status for status, _ in results], [200, 200], results)
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.quick_entries")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])
            self.assertEqual(history[0]["details"]["after"], store.quick_entries())
            self.assertEqual(history[1]["details"]["before"], [])
            backup = next(item for item in store.backups() if item["id"].startswith("automatic-"))
            self.assertTrue(store.verify_backup(backup["id"])["valid"])
            with closing(sqlite3.connect(store._backup_path(backup["id"]))) as saved:
                self.assertIsNone(saved.execute(
                    "SELECT payload FROM app_settings WHERE name='quick_entries'"
                ).fetchone())

    @unittest.skipUnless(os.name == "nt", "Windows named mutex is required")
    def test_automatic_backup_lock_is_shared_between_processes(self):
        script = (
            "import sys; from storage import Store; "
            "s=Store(sys.argv[1]); "
            "exec('with s._automatic_backup_lock():\\n print(\"locked\", flush=True)\\n sys.stdin.readline()'); "
            "s.close()"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", script, str(self.server.data_path)], cwd=str(ROOT),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(lambda: child.poll() is None and child.kill())
        self.assertEqual(child.stdout.readline().strip(), "locked")
        entered = threading.Event()

        def lock_in_parent():
            with Store(self.server.data_path) as store:
                with store._automatic_backup_lock():
                    entered.set()

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(lock_in_parent)
                self.assertFalse(entered.wait(0.3))
                child.stdin.write("\n")
                child.stdin.flush()
                future.result(timeout=15)
        finally:
            if child.poll() is None:
                child.stdin.close()
                child.wait(timeout=15)
            child.stdout.close()
            child.stderr.close()
        self.assertTrue(entered.is_set())
        self.assertEqual(child.returncode, 0)

    def test_compliance_and_time_settings_require_backup_and_live_authorization(self):
        cases = [
            ("/api/compliance-settings", {"legal_rest_hours": 10}, "compliance_settings"),
            ("/api/schedule-validation-settings", {"minimum_rest_hours": 12}, "schedule_validation_settings"),
            ("/api/overtime-settings", {"weekly_limit_hours": 36, "week_start": 0,
                                        "daily_limit_hours": 8, "break_rules": []}, "overtime_settings"),
        ]
        with Store(self.server.data_path) as store:
            before = {key: store._setting(key, None) for _, _, key in cases}
        for path, payload, _ in cases:
            with self.subTest(path=path):
                with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    self.assertEqual(self.json_request(path, "PUT", payload)[0], 500)
                authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
                with patch("operations._manager_authorizer", return_value=authorization):
                    with patch.object(Store, "_backup_before_change") as backup:
                        status, result = self.json_request(path, "PUT", payload)
                        self.assertEqual(status, 400, result)
                        backup.assert_called_once()
                self.assertEqual(authorization.call_count, 2)
        with Store(self.server.data_path) as store:
            self.assertEqual({key: store._setting(key, None) for _, _, key in cases}, before)
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        for path, payload, _ in cases:
            status, result, _ = self.cookie_request(path, "PUT", payload, cookie=admin)
            self.assertEqual(status, 200, result)

    def test_planning_settings_recheck_live_authorization(self):
        value = {"daily_limit": 3, "skill_requirements": [{"section": "MARKET", "skill": "Kasa"}]}
        with Store(self.server.data_path) as store:
            before = store.planning_settings()
            authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
            with patch.object(store, "_backup_before_change") as backup:
                with self.assertRaisesRegex(ValueError, "yetki değişti"):
                    store.save_planning_settings(value, authorize=authorization)
                backup.assert_called_once()
            self.assertEqual(authorization.call_count, 2)
            self.assertEqual(store.planning_settings(), before)
            self.assertEqual(store.change_history(action="settings.planning"), [])
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/planning-settings", "PUT", value, cookie=admin)
        self.assertEqual(status, 200, result)

    def test_planning_settings_history_is_atomic_and_preserves_old_values(self):
        first = {"daily_limit": 2, "skill_requirements": [{"section": "MARKET", "skill": "Kasa"}]}
        second = {"daily_limit": 3, "skill_requirements": [{"section": "", "skill": "İlk yardım"}]}
        self.assertEqual(self.json_request("/api/planning-settings", "PUT", first)[0], 200)
        self.assertEqual(self.json_request("/api/planning-settings", "PUT", second)[0], 200)
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.planning")
            self.assertEqual(history[0]["details"]["before"], first)
            self.assertEqual(history[0]["details"]["after"], second)
            self.assertEqual(history[1]["details"]["before"], {"daily_limit": 2, "skill_requirements": []})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_planning_settings(first)
            self.assertEqual(store.planning_settings(), second)
            self.assertEqual(store.change_history(action="settings.planning"), history)
            with store.connection:
                store._write_setting("skill_requirements", {"bozuk": True})
            with self.assertRaisesRegex(ValueError, "Önceki planlama ayarları okunamıyor"):
                store.save_planning_settings(first)
            self.assertEqual(store._setting("skill_requirements", None), {"bozuk": True})
            self.assertEqual(store.change_history(action="settings.planning"), history)

    def test_planning_settings_concurrent_history_has_consistent_before_values(self):
        barrier = threading.Barrier(2)
        settings = [
            {"daily_limit": 3, "skill_requirements": [{"section": "MARKET", "skill": "Kasa"}]},
            {"daily_limit": 4, "skill_requirements": [{"section": "MARKET", "skill": "İlk yardım"}]},
        ]
        def save(value):
            barrier.wait(timeout=10)
            return self.json_request("/api/planning-settings", "PUT", value)[0]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(save, settings)), [200, 200])
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.planning")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])
            self.assertEqual(history[0]["details"]["after"], store.planning_settings())
            self.assertEqual(history[1]["details"]["before"], {"daily_limit": 2, "skill_requirements": []})

    def test_schedule_validation_settings_persist_and_reject_invalid_limits(self):
        status, initial = self.json_request("/api/schedule-validation-settings")
        self.assertEqual(status, 200)
        self.assertEqual(initial, {"minimum_rest_hours": 0.0})

        settings = {"minimum_rest_hours": 11.5}
        status, saved = self.json_request(
            "/api/schedule-validation-settings", "PUT", settings,
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved, settings)
        self.assertEqual(self.json_request("/api/schedule-validation-settings")[1], settings)

        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.schedule_validation")
            self.assertEqual(history[0]["details"], {"previous_rest_hours": 0.0, "rest_hours": 11.5})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    store.save_schedule_validation_settings({"minimum_rest_hours": 12.0})
            self.assertEqual(store.schedule_validation_settings(), settings)
            self.assertEqual(store.change_history(action="settings.schedule_validation"), history)

        for invalid_hours in (-0.5, 24.5, True, "11", float("nan")):
            status, result = self.json_request(
                "/api/schedule-validation-settings",
                "PUT",
                {"minimum_rest_hours": invalid_hours},
            )
            self.assertEqual(status, 400)
            self.assertIn("Asgari dinlenme süresi", result["error"])
        self.assertEqual(self.json_request("/api/schedule-validation-settings")[1], settings)
        status, _, body = self.request("/api/reports/settings-export")
        self.assertEqual(status, 200)
        exported = json.loads(body)
        exported["settings"]["schedule_validation_settings"] = {"minimum_rest_hours": 9}
        status, result = self.json_request("/api/workspace/settings-import", "POST", {
            "data": exported, "keys": ["schedule_validation_settings"]})
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.schedule_validation")
            self.assertEqual(history[0]["details"], {"previous_rest_hours": 11.5, "rest_hours": 9.0})

    def test_overtime_settings_persist_validate_and_apply_weekly_rule(self):
        status, initial = self.json_request("/api/overtime-settings")
        self.assertEqual(status, 200)
        self.assertEqual(initial, {"weekly_limit_hours": 0.0, "week_start": 0, "daily_limit_hours": 8.0, "break_rules": []})

        settings = {"weekly_limit_hours": 36, "week_start": 0}
        status, saved = self.json_request("/api/overtime-settings", "PUT", settings)
        self.assertEqual(status, 200)
        self.assertEqual(saved, {"weekly_limit_hours": 36.0, "week_start": 0, "daily_limit_hours": 8.0, "break_rules": []})
        self.assertEqual(self.json_request("/api/overtime-settings")[1], saved)
        self.assertEqual(
            self.json_request("/api/attendance?month=2026-10")[1]["overtime_settings"],
            saved,
        )

        for invalid in (
            {"weekly_limit_hours": -1, "week_start": 0},
            {"weekly_limit_hours": 169, "week_start": 0},
            {"weekly_limit_hours": True, "week_start": 0},
            {"weekly_limit_hours": 36, "week_start": 7},
            {"weekly_limit_hours": 36, "week_start": False},
            {"weekly_limit_hours": 36, "week_start": 0, "daily_limit_hours": 25},
            {"weekly_limit_hours": 36, "week_start": 0, "daily_limit_hours": True},
        ):
            self.assertEqual(
                self.json_request("/api/overtime-settings", "PUT", invalid)[0],
                400,
            )
        self.assertEqual(self.json_request("/api/overtime-settings")[1], saved)

        employee = {"id": 1, "name": "Ayşe"}
        entries = [{
            "employee_id": 1,
            "section": "MARKET",
            "days": {
                f"2026-10-{day:02d}": {"kind": "work", "start": "09:00", "end": "17:00"}
                for day in range(5, 9)
            },
        }]
        monday_week = calculate_attendance(
            "2026-10", entries, {}, [employee],
            overtime_settings={"weekly_limit_hours": 24, "week_start": 0, "daily_limit_hours": 0},
        )
        wednesday_week = calculate_attendance(
            "2026-10", entries, {}, [employee],
            overtime_settings={"weekly_limit_hours": 24, "week_start": 2, "daily_limit_hours": 0},
        )
        self.assertEqual(monday_week["rows"][0]["overtime_hours"], 8.0)
        self.assertEqual(wednesday_week["rows"][0]["overtime_hours"], 0.0)

        crossing_entries = [{
            "employee_id": 1,
            "section": "MARKET",
            "days": {
                f"2026-10-{day:02d}": {"kind": "work", "start": "09:00", "end": "17:00"}
                for day in range(26, 30)
            },
        }]
        october = calculate_attendance(
            "2026-10", crossing_entries, {}, [employee],
            overtime_settings={"weekly_limit_hours": 24, "week_start": 0, "daily_limit_hours": 0},
        )
        november = calculate_attendance(
            "2026-11", crossing_entries, {}, [employee],
            overtime_settings={"weekly_limit_hours": 24, "week_start": 0, "daily_limit_hours": 0},
        )
        self.assertEqual(october["rows"][0]["overtime_hours"], 8.0)
        self.assertEqual(november["rows"][0]["overtime_hours"], 0.0)

    def test_year_to_date_balances_store_openings_and_count_saved_codes(self):
        person = self.add_person("Bakiye Test Personeli")
        status, initial = self.json_request("/api/balances?month=2026-02")
        self.assertEqual(status, 200)
        row = next(item for item in initial["people"] if item["employee_id"] == person["id"])
        self.assertEqual(row["annual_leave_remaining_days"], 0)
        self.assertEqual(row["overtime_tracked_hours"], 0)

        status, saved = self.json_request("/api/balances", "PUT", {
            "year": 2026,
            "employee_id": person["id"],
            "annual_leave_opening_days": 7.5,
            "overtime_opening_hours": 2.25,
        })
        self.assertEqual(status, 200)
        self.assertEqual(saved["opening"], {"annual_leave_days": 7.5, "overtime_hours": 2.25})

        for month, overrides in (
            ("2026-01", {"2026-01-05": "S"}),
            ("2026-02", {"2026-02-02": "R", "2026-02-03": "Ü", "2026-02-04": "G"}),
        ):
            _, attendance = self.json_request(f"/api/attendance?month={month}")
            self.assertEqual(self.json_request("/api/attendance", "PUT", {
                "month": month,
                "revision": attendance["revision"],
                "overrides": {
                    day: {str(person["id"]): code} for day, code in overrides.items()
                },
            })[0], 200)

        _, summary = self.json_request("/api/balances?month=2026-02")
        row = next(item for item in summary["people"] if item["employee_id"] == person["id"])
        self.assertEqual(row["annual_leave_used_days"], 1)
        self.assertEqual(row["annual_leave_remaining_days"], 6.5)
        self.assertEqual(row["sick_days"], 1)
        self.assertEqual(row["unpaid_leave_days"], 1)
        self.assertEqual(row["absence_days"], 1)
        self.assertEqual(row["overtime_opening_hours"], 2.25)
        self.assertEqual(row["overtime_reported_hours"], 0)
        self.assertEqual(row["overtime_tracked_hours"], 2.25)

        self.assertEqual(self.json_request("/api/balances", "PUT", {
            "year": 2026, "employee_id": person["id"],
            "annual_leave_opening_days": 9.5, "overtime_opening_hours": 2.25,
        })[0], 200)
        status, ledger_summary = self.json_request(
            f"/api/balances?month=2026-02&employee_id={person['id']}"
        )
        self.assertEqual(status, 200)
        ledger = next(item for item in ledger_summary["people"] if item["employee_id"] == person["id"])[
            "leave_balance_ledger"
        ]
        self.assertTrue(ledger["opening_configured"])
        self.assertEqual([item["type"] for item in ledger["movements"]], ["opening", "used", "adjustment"])
        self.assertEqual([item["delta"] for item in ledger["movements"]], [7.5, -1.0, 2.0])
        self.assertEqual(ledger["movements"][1]["source"], "Elle puantaj düzeltmesi")
        self.assertEqual(ledger["closing_days"], 8.5)
        self.assertEqual(ledger["movements"][-1]["running_balance"], 8.5)

        invalid = self.json_request("/api/balances", "PUT", {
            "year": 2026,
            "employee_id": person["id"],
            "annual_leave_opening_days": float("nan"),
            "overtime_opening_hours": 0,
        })
        self.assertEqual(invalid[0], 400)

    def test_user_name_is_recorded_as_history_actor(self):
        status, user = self.json_request("/api/user-settings")
        self.assertEqual((status, user["user_name"]), (200, "Yerel kullanıcı"))
        status, user = self.json_request("/api/user-settings", "PUT", {"user_name": "  Ayşe   Yılmaz "})
        self.assertEqual((status, user["user_name"]), (200, "Ayşe Yılmaz"))
        self.add_person("Geçmiş Kişi")
        status, history = self.json_request("/api/history?limit=5")
        self.assertEqual(history["history"][0]["actor"], "Ayşe Yılmaz")
        self.assertEqual(history["history"][1]["action"], "settings.user")
        self.assertEqual(self.json_request("/api/user-settings", "PUT", {"user_name": "x" * 61})[0], 400)
        self.assertEqual(self.json_request("/api/user-settings", "PUT", {"user_name": ""})[1]["user_name"], "Yerel kullanıcı")

    def test_user_name_history_uses_previous_committed_value(self):
        ready = threading.Event()
        start = threading.Event()
        reading = threading.Event()
        committed = threading.Event()

        def change_name():
            with Store(self.server.data_path) as store:
                original = store.user_name

                def observed_name():
                    value = original()
                    reading.set()
                    if not committed.wait(5):
                        raise TimeoutError("İlk ad değişikliği tamamlanamadı")
                    return value

                store.user_name = observed_name
                ready.set()
                if not start.wait(5):
                    raise TimeoutError("Eşzamanlı ad değişikliği başlatılamadı")
                return store.save_user_name("İkinci")

        with Store(self.server.data_path) as writer, ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(change_name)
            self.assertTrue(ready.wait(5))
            writer.connection.execute("BEGIN IMMEDIATE")
            writer._write_setting("user_settings", {"user_name": "Birinci"})
            start.set()
            reading.wait(0.5)
            writer.connection.commit()
            committed.set()
            self.assertEqual(future.result(timeout=5), "İkinci")
            history = writer.change_history(action="settings.user")
            self.assertEqual(history[0]["details"], {"previous": "Birinci", "current": "İkinci"})

    def test_user_name_change_rolls_back_if_history_fails(self):
        with Store(self.server.data_path) as store:
            with patch.object(store, "record_change", side_effect=sqlite3.OperationalError("history failed")):
                with self.assertRaisesRegex(sqlite3.OperationalError, "history failed"):
                    store.save_user_name("Yeni ad")
            self.assertEqual(store.user_name(), "Yerel kullanıcı")
            self.assertEqual(store.change_history(action="settings.user"), [])

    def test_change_history_filters_by_actor_date_range_action_and_period(self):
        rows = [
            ("2026-03-12T10:00:00+00:00", "Test Admin", "attendance.correct", "matching"),
            ("2026-03-12T10:00:00+00:00", "Other Admin", "attendance.correct", "other-actor"),
            ("2026-03-16T10:00:00+00:00", "Test Admin", "attendance.correct", "after-range"),
            ("2026-02-12T10:00:00+00:00", "Test Admin", "attendance.correct", "other-period"),
            ("2026-03-12T10:00:00+00:00", "Test Admin", "schedule.save", "other-action"),
        ]
        with Store(self.server.data_path) as store, store.connection:
            store.connection.executemany(
                "INSERT INTO change_history(occurred_at,actor,action,summary,details) VALUES(?,?,?,?,?)",
                [(*row, "{}") for row in rows],
            )
        filters = urlencode({
            "actor": "Test Admin",
            "date_from": "2026-03-10",
            "date_to": "2026-03-15",
            "period": "2026-03",
            "action": "attendance",
        })
        status, result = self.json_request(f"/api/history?{filters}")
        self.assertEqual(status, 200)
        self.assertEqual([item["summary"] for item in result["history"]], ["matching"])
        self.assertEqual(self.json_request("/api/history?period=2026-13")[0], 400)
        self.assertEqual(self.json_request(
            "/api/history?date_from=2026-03-20&date_to=2026-03-10",
        )[0], 400)
        with Store(self.server.data_path) as store, store.connection:
            store.connection.execute(
                "INSERT INTO change_history(occurred_at,actor,action,summary,details) VALUES(?,?,?,?,?)",
                ("2026-03-12T10:00:00+00:00", "Test Admin", "pdks.import", "PDKS test", '{"month":"2026-02"}'),
            )
        self.assertEqual([item["summary"] for item in self.json_request(
            "/api/history?period=2026-03&action=pdks.")[1]["history"]], ["PDKS test"])
        self.assertEqual(self.json_request("/api/history?period=2026-02&action=pdks.")[1]["history"], [])
        extras = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        for field in ("history-actor", "history-date-from", "history-date-to", "history-period"):
            self.assertIn(f'id="{field}"', extras)

    def test_reports_check_payroll_and_person_pdf(self):
        from pypdf import PdfReader

        first = self.add_person("Rapor Bir")
        second = self.add_person("Rapor İki")
        self.assertEqual(self.json_request("/api/schedule-validation-settings", "PUT", {"minimum_rest_hours": 11})[0], 200)
        self.assertEqual(self.json_request("/api/balances", "PUT", {
            "year": 2026, "employee_id": first["id"],
            "annual_leave_opening_days": 0, "overtime_opening_hours": 0,
        })[0], 200)
        days = {
            f"2026-10-{day:02d}": {"kind": "work", "start": "09:00", "end": "17:00"}
            for day in range(1, 32) if day not in (4, 11, 18, 25, 20)
        }
        days["2026-10-02"] = {"kind": "work", "start": "15:00", "end": "23:00"}
        days["2026-10-03"] = {"kind": "work", "start": "07:00", "end": "15:00"}
        days["2026-10-04"] = {"kind": "weekly_off"}
        days["2026-10-11"] = {"kind": "annual_leave"}
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [{
            "row_id": "report-1", "employee_id": first["id"], "section": "MARKET", "slot": 1, "days": days,
        }]})
        self.assertEqual(status, 200)

        status, report = self.json_request("/api/reports/check?month=2026-10")
        self.assertEqual(status, 200, report)
        by_type = {}
        for item in report["items"]:
            by_type.setdefault(item["type"], []).append(item)
        self.assertEqual(by_type["rest"][0]["date"], "2026-10-03")
        self.assertEqual(by_type["negative_leave"][0]["employee_id"], first["id"])
        self.assertEqual(by_type["no_records"][0]["employee_id"], second["id"])
        self.assertEqual(by_type["empty_days"][0]["dates"], ["2026-10-18", "2026-10-20", "2026-10-25"])
        self.assertTrue(by_type["holiday_work"])
        self.assertEqual(report["counts"]["error"], 2)

        status, headers, body = self.request("/api/reports/payroll?month=2026-10&format=xlsx")
        self.assertEqual(status, 200)
        self.assertIn("BORDRO_2026-10.xlsx", headers["Content-Disposition"])
        sheet = load_workbook(BytesIO(body)).active
        self.assertEqual(sheet.print_title_rows, "$1:$3")
        self.assertEqual(sheet.print_title_cols, "$A:$B")
        header = [cell.value for cell in sheet[3]]
        row = next(r for r in sheet.iter_rows(min_row=4, values_only=True) if r[1] == "Rapor Bir")
        self.assertEqual(row[header.index("Çalışılan gün (X)")], 26)
        self.assertEqual(row[header.index("Hafta tatili (H)")], 1)
        self.assertEqual(row[header.index("Yıllık izin (S)")], 1)
        self.assertEqual(row[header.index("Boş gün")], 3)
        self.assertTrue(str(sheet.cell(sheet.max_row, 3).value).startswith("=SUM("))
        status, _, body = self.request("/api/reports/payroll?month=2026-10&format=csv")
        text = body.decode("utf-8-sig")
        self.assertTrue(text.startswith("Sıra;Personel;"))
        self.assertIn("Rapor Bir;26;", text)
        self.assertEqual(self.request("/api/reports/payroll?month=2026-10&format=pdf")[0], 400)

        status, headers, body = self.request(f"/api/reports/person-pdf?month=2026-10&employee_id={first['id']}")
        self.assertEqual(status, 200)
        self.assertIn("Rapor_Bir", headers["Content-Disposition"])
        self.assertEqual(len(PdfReader(BytesIO(body)).pages), 1)
        status, _, body = self.request("/api/reports/person-pdf?month=2026-10")
        self.assertEqual(len(PdfReader(BytesIO(body)).pages), 1)
        self.assertEqual(self.request("/api/reports/person-pdf?month=2026-10&employee_id=9999")[0], 400)

    def test_weekly_rest_warning_and_yearly_report(self):
        person = self.add_person("Yıllık Kişi")
        days = {f"2026-10-{day:02d}": {"kind": "work", "start": "09:00", "end": "17:00"} for day in range(1, 32)}
        for day in (9, 16, 23, 30):
            days[f"2026-10-{day:02d}"] = {"kind": "weekly_off"}
        days["2026-10-20"] = {"kind": "sick_leave"}
        status, result = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [{
            "row_id": "yearly-1", "employee_id": person["id"], "section": "MARKET", "slot": 1, "days": days,
        }]})
        self.assertEqual(status, 200, result)
        status, report = self.json_request("/api/reports/check?month=2026-10")
        rest = [item for item in report["items"] if item["type"] == "weekly_rest"]
        self.assertEqual([item["date"] for item in rest], ["2026-10-01"])
        self.assertIn("8 gün", rest[0]["message"])

        status, headers, body = self.request("/api/reports/yearly?year=2026")
        self.assertEqual(status, 200)
        self.assertIn("YILLIK_PUANTAJ_2026.xlsx", headers["Content-Disposition"])
        workbook = load_workbook(BytesIO(body))
        self.assertEqual(workbook.sheetnames[0], "Yıllık toplam")
        sheet = workbook["Yıllık toplam"]
        self.assertEqual(sheet.print_title_rows, "$1:$3")
        self.assertEqual(sheet.print_title_cols, "$A:$B")
        header = [cell.value for cell in sheet[3]]
        row = next(r for r in sheet.iter_rows(min_row=4, values_only=True) if r[1] == "Yıllık Kişi")
        self.assertEqual(row[header.index("Çalışılan gün (X)")], 26)
        self.assertEqual(row[header.index("Hafta tatili (H)")], 4)
        self.assertEqual(row[header.index("Raporlu (R)")], 1)
        monthly = workbook["Aylık çalışılan gün (X)"]
        self.assertEqual(monthly.print_title_rows, "$1:$3")
        self.assertEqual(monthly.print_title_cols, "$A:$B")
        month_header = [cell.value for cell in monthly[3]]
        person_row = next(r for r in monthly.iter_rows(min_row=4, values_only=True) if r[1] == "Yıllık Kişi")
        self.assertEqual(person_row[month_header.index("EKİM")], 26)
        self.assertEqual(person_row[month_header.index("EYLÜL")], 0)
        self.assertEqual(self.request("/api/reports/yearly?year=abc")[0], 400)

    def test_automatic_backup_retention_only_prunes_automatic_backups(self):
        directory = Path(self.temp.name) / "backups"
        directory.mkdir(exist_ok=True)
        for day in range(1, 10):
            (directory / f"automatic-2020-01-{day:02d}.sqlite3").write_bytes(b"x")
        (directory / "automatic-2020-01-01.sqlite3.templates").mkdir()
        status, manual = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        self.assertEqual(manual["backup"]["mirror_status"], "disabled")
        self.assertEqual(self.json_request("/api/backups")[1]["settings"], {"keep_automatic": 0})
        self.assertEqual(self.json_request("/api/backup-settings", "PUT", {"keep_automatic": 3})[0], 400)
        status, result = self.json_request("/api/backup-settings", "PUT", {"keep_automatic": 7})
        self.assertEqual(status, 200, result)
        self.assertEqual(sorted(result["removed"]), ["automatic-2020-01-01.sqlite3", "automatic-2020-01-02.sqlite3"])
        self.assertFalse((directory / "automatic-2020-01-01.sqlite3.templates").exists())
        names = {item["id"] for item in self.json_request("/api/backups")[1]["backups"]}
        self.assertIn(manual["backup"]["id"], names)
        self.assertEqual(sum(name.startswith("automatic-") for name in names), 7)

    def test_backup_tier_preview_never_changes_backups_or_settings(self):
        directory = Path(self.temp.name) / "backups"
        directory.mkdir(exist_ok=True)
        dates = ("2026-03-16", "2026-03-15", "2026-03-12", "2026-03-10", "2026-03-05",
                 "2026-03-02", "2026-02-28", "2026-02-14", "2026-01-31", "2026-01-01", "2025-12-30",
                 "2026-99-99", "2027-01-01")
        for day in dates:
            (directory / f"automatic-{day}.sqlite3").write_bytes(day.encode())
        (directory / "manual-20260316T120000Z-12345678.sqlite3").write_bytes(b"manual")
        before = {path.name: path.read_bytes() for path in directory.iterdir()}
        policy = {"days": 2, "weeks": 3, "months": 3}
        with Store(self.server.data_path) as store:
            settings = store.backup_settings()
            result = store.preview_backup_tiers(policy, date(2026, 3, 16))
            self.assertEqual(result["keep"], [f"automatic-{day}.sqlite3" for day in
                                              ("2026-03-16", "2026-03-15", "2026-03-05", "2026-02-28", "2026-01-31")])
            self.assertEqual(result["protected"], ["automatic-2026-99-99.sqlite3", "automatic-2027-01-01.sqlite3"])
            self.assertEqual(len(result["candidates"]), 6)
            self.assertNotIn("manual-20260316T120000Z-12345678.sqlite3", str(result))
            self.assertEqual(store.backup_settings(), settings)
            zero = store.preview_backup_tiers({"days": 0, "weeks": 0, "months": 0}, date(2026, 3, 16))
            self.assertEqual(zero["keep"], ["automatic-2026-03-16.sqlite3"])
        self.assertEqual(self.json_request("/api/backup-retention-preview", "POST", policy)[0], 200)
        for invalid in ({"days": True, "weeks": 1, "months": 1},
                        {"days": -1, "weeks": 1, "months": 1},
                        {"days": 1, "weeks": 1, "months": 121},
                        {"days": 1, "weeks": 1}):
            self.assertEqual(self.json_request("/api/backup-retention-preview", "POST", invalid)[0], 400)
        self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir()}, before)

    def test_backup_copy_verification_api(self):
        mirror = Path(self.temp.name) / "copy-verification"
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("backup_mirror", {"folder": str(mirror)})
        status, created = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        backup_id = created["backup"]["id"]
        self.assertTrue(self.json_request("/api/backups")[1]["mirror_configured"])
        status, result = self.json_request("/api/backups/verify-copy", "POST", {"id": backup_id})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["cloud_sync"], "unknown")
        self.assertTrue(result["local_copy_matches"])
        self.assertEqual(self.json_request("/api/backups/verify-copy", "POST", {"id": "../unsafe"})[0], 400)
        (mirror / backup_id).write_bytes(b"corrupt")
        status, result = self.json_request("/api/backups/verify-copy", "POST", {"id": backup_id})
        self.assertEqual(status, 400)
        self.assertIn("eşleşmiyor", result["error"])

    def test_manual_backup_api_reports_mirror_space_shortfall(self):
        from types import SimpleNamespace

        mirror = Path(self.temp.name) / "mirror"
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("backup_mirror", {"folder": str(mirror)})
            backup_directory = store.backup_directory

        def disk_usage(directory):
            free = 10_000_000 if Path(directory) == backup_directory else 0
            return SimpleNamespace(total=10_000_000, used=10_000_000 - free, free=free)

        with patch("storage.shutil.disk_usage", side_effect=disk_usage):
            status, result = self.json_request("/api/backups", "POST", {})

        self.assertEqual(status, 201)
        backup = result["backup"]
        self.assertEqual(backup["mirror_status"], "insufficient_space")
        with Store(self.server.data_path) as store:
            self.assertTrue(store._backup_path(backup["id"]).is_file())
        self.assertFalse((mirror / backup["id"]).exists())

    def test_workbook_formatting_and_notes_persist_and_export(self):
        settings = {"sheets": {
            "schedule:2026-10:1": {"cells": {
                "35:4": {"color": "#000000"},
                "6:4": {"color": "#ddebf7"}, "6:5": {"color": "#ddebf7"},
            }, "hide_notes": True, "zoom": 75},
            "attendance:2026-10:0": {"cells": {}, "hide_notes": True, "zoom": 90},
        }, "quick_colors": {"weekly-off": "#fff2cc"}}
        status, result = self.json_request("/api/workbook-settings", "PUT", settings)
        self.assertEqual(status, 200)
        self.assertEqual(result, settings)
        self.assertEqual(self.json_request("/api/workbook-settings")[1], settings)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body))
        ws = workbook.worksheets[1]
        self.assertTrue(ws.row_dimensions[34].hidden)
        self.assertEqual(ws["N35"].value, "İSTASYON MÜDÜRÜ")
        self.assertEqual(ws.max_row, 35)
        self.assertEqual(ws.sheet_view.zoomScale, 75)
        self.assertEqual(ws["D6"].fill.fgColor.rgb[-6:], "DDEBF7")
        self.assertEqual(ws["E6"].fill.fgColor.rgb[-6:], "DDEBF7")
        self.assertEqual(ws["D35"].fill.fgColor.rgb[-6:], "000000")
        self.assertEqual(ws["D35"].font.color.rgb[-6:], "FFFFFF")
        self.assertEqual(workbook.worksheets[0]["D6"].fill.fgColor.rgb[-6:], "FFFFFF")
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).active
        self.assertTrue(ws.row_dimensions[25].hidden)
        self.assertEqual(ws.sheet_view.zoomScale, 90)

        for bad_cell in [{"color": "red"}, {"text": "=1+1"}]:
            invalid = {"sheets": {"schedule:2026-10:1": {
                "cells": {"6:4": bad_cell}, "hide_notes": False, "zoom": 55,
            }}, "quick_colors": {}}
            status, _ = self.json_request("/api/workbook-settings", "PUT", invalid)
            self.assertEqual(status, 400)
        self.assertEqual(self.json_request("/api/workbook-settings")[1], settings)

    def test_health_repair_whats_new_and_version_backup(self):
        from server import record_version_start
        from storage import Store
        from version import APP_VERSION

        status, _, body = self.request("/api/health")
        health = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(health["version"], APP_VERSION)
        self.assertIn("no-backup", {item["code"] for item in health["issues"]})
        self.assertIsNone(health["last_backup"])
        self.assertFalse(any(item["level"] == "error" for item in health["issues"]))
        status, _, script = self.request("/features.js")
        self.assertEqual(status, 200)
        self.assertIn(b"Son listelenen yerel yedek:", script)

        data_path = Path(self.temp.name) / "data.sqlite3"
        with Store(data_path) as store:
            with store.connection:
                store._write_setting("employee_profiles", {"999999": {"phone": "x"}})
        status, _, body = self.request("/api/health")
        self.assertIn("orphan:profiles", {item["code"] for item in json.loads(body)["issues"]})
        status, _, body = self.request("/api/health/repair", "POST", {})
        result = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(result["backup"].startswith("before-repair") or "before-repair" in result["backup"])
        self.assertEqual(result["health"]["last_backup"]["id"], result["backup"])
        self.assertIn("created_at", result["health"]["last_backup"])
        codes = {item["code"] for item in result["health"]["issues"]}
        self.assertNotIn("orphan:profiles", codes)
        self.assertNotIn("no-backup", codes)

        status, _, body = self.request("/api/whats-new")
        news = json.loads(body)
        self.assertEqual(news["version"], APP_VERSION)
        self.assertTrue(news["items"])
        self.request("/api/whats-new/seen", "POST", {})
        self.assertFalse(json.loads(self.request("/api/whats-new")[2])["unseen"])

        with Store(data_path) as store:
            with store.connection:
                store._write_setting("app_version", {"current": "0.9.0"})
        self.assertEqual(record_version_start(data_path), {"changed": True, "previous": "0.9.0"})
        with Store(data_path) as store:
            info = store._setting("app_version", {})
            self.assertEqual(info["current"], APP_VERSION)
            self.assertIn("before-update", info["backup"])
            self.assertTrue(any("before-update" in item["id"] for item in store.backups()))
        self.assertEqual(record_version_start(data_path), {"changed": False})

    def test_health_summarizes_saved_integrations_without_exposing_errors_or_writing(self):
        import health
        from storage import Store

        data_path = Path(self.server.data_path)
        with Store(data_path) as store:
            import attendance_corrections
            import mail_automation
            attendance_corrections.initialize(store.connection)
            mail_automation.initialize(store.connection)
            with store.connection:
                store.connection.execute(
                    "INSERT INTO mail_delivery_settings "
                    "(id,host,port,username,from_address,use_ssl,enabled,password_cipher,updated_at) "
                    "VALUES (1,'smtp.example.test',587,'user','sender@example.test',1,1,?,?)",
                    (b"synthetic-ciphertext", "2026-10-01T08:00:00+00:00"),
                )
                store.connection.executemany(
                    "INSERT INTO mail_delivery_history "
                    "(attempted_at,job_id,source,occurrence,recipients,kinds,month,attempt,status,error) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [
                        ("2026-10-02T09:00:00+00:00", "synthetic", "manual", "", 1, "report",
                         "2026-10", 1, "sent", ""),
                        ("2026-10-03T09:00:00+00:00", "synthetic", "manual", "", 1, "report",
                         "2026-10", 2, "failed", "PRIVATE SMTP DIAGNOSTIC"),
                    ],
                )
                store._write_setting("pdks_records", {"2026-10": {
                    "imported_at": "2026-10-03T10:00:00+00:00",
                    "records": [{"name": "Private Person Name"}],
                    "source_health": {"counts": {"missing": 1, "duplicate": 0, "midnight": 0}},
                }})
                store.connection.execute(
                    "INSERT INTO late_pdks_imports "
                    "(id,month,file,imported_at,imported_by,records,record_count,source_health,status) "
                    "VALUES ('synthetic','2026-10','private.csv','2026-10-04T10:00:00+00:00',"
                    "'admin','[]',1,'{}','pending')"
                )
            changes_before = store.connection.total_changes
            result = health.check(store)
            self.assertEqual(store.connection.total_changes, changes_before)

        integrations = {item["id"]: item for item in result["integrations"]}
        self.assertEqual(integrations["email-delivery"]["status"], "error")
        self.assertEqual(integrations["email-delivery"]["last_success_at"], "2026-10-02T09:00:00+00:00")
        self.assertEqual(integrations["email-delivery"]["non_successful_attempts_in_last_200"], 1)
        self.assertFalse(integrations["email-delivery"]["latency_measured"])
        self.assertEqual(integrations["pdks-file-import"]["findings"]["missing"], 1)
        self.assertEqual(integrations["pdks-late-review"]["pending_count"], 1)
        self.assertNotIn("PRIVATE SMTP DIAGNOSTIC", json.dumps(result))
        self.assertNotIn("Private Person Name", json.dumps(result))
        self.server.mobile_diagnostics = {"service": {"status": "ok", "message": "PRIVATE MOBILE DETAIL"}}
        status, response = self.json_request("/api/health")
        self.assertEqual(status, 200)
        mobile = next(item for item in response["integrations"] if item["id"] == "mobile-https")
        self.assertEqual(mobile["status"], "ok")
        self.assertIn("mevcut hizmet veya dış ağ erişimi doğrulanmaz", mobile["message"])
        self.assertNotIn("PRIVATE MOBILE DETAIL", json.dumps(response))
        self.server.mobile_diagnostics = {"service": {"status": []}}
        status, response = self.json_request("/api/health")
        self.assertEqual(status, 200)
        mobile = next(item for item in response["integrations"] if item["id"] == "mobile-https")
        self.assertEqual(mobile["status"], "unknown")
        status, _, script = self.request("/features.js")
        self.assertEqual(status, 200)
        self.assertIn(b"Aktar\xc4\xb1m ve entegrasyon kay\xc4\xb1tlar\xc4\xb1", script)

    def test_health_does_not_claim_pdks_success_without_complete_source_review(self):
        import health
        with Store(self.server.data_path) as store:
            for source in [
                {"records": [], "imported_at": "2026-10-01"},
                {"records": [], "imported_at": "2026-10-01",
                 "source_health": {"counts": {"duplicate": 0, "missing": 0}}},
                {"records": [], "imported_at": "2026-10-01",
                 "source_health": {"counts": {"duplicate": 0, "missing": -1, "midnight": 0}}},
                {"records": [], "imported_at": "2026-10-01",
                 "source_health": {"counts": {"duplicate": False, "missing": 0, "midnight": 0}}},
                {"records": "bozuk", "imported_at": "2026-10-01",
                 "source_health": {"counts": {"duplicate": 0, "missing": 0, "midnight": 0}}},
            ]:
                with store.connection:
                    store._write_setting("pdks_records", {"2026-10": source})
                result = next(item for item in health._integration_health(store) if item["id"] == "pdks-file-import")
                self.assertEqual(result["status"], "unknown")
                self.assertIsNone(result["last_success_at"])
                self.assertIn("eksik", result["message"])
                if not isinstance(source["records"], list):
                    self.assertIsNone(result["record_count"])
            with store.connection:
                store._write_setting("pdks_records", {"2026-10": {
                    "records": [], "imported_at": "2026-10-01",
                    "source_health": {"counts": {"duplicate": 0, "missing": 0, "midnight": 0}},
                }})
            result = next(item for item in health._integration_health(store) if item["id"] == "pdks-file-import")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["last_success_at"], "2026-10-01")

    def test_pdks_health_orders_timezones_and_reports_unknown_time(self):
        import health
        clean = {"records": [], "source_health": {"counts": {"duplicate": 0, "missing": 0, "midnight": 0}}}
        with Store(self.server.data_path) as store:
            with store.connection:
                store._write_setting("pdks_records", {
                    "2026-10": {**clean, "imported_at": "2026-10-01T10:00:00+03:00"},
                    "2026-11": {**clean, "imported_at": "2026-10-01T08:00:00+00:00"},
                })
            result = next(item for item in health._integration_health(store) if item["id"] == "pdks-file-import")
            self.assertEqual(result["month"], "2026-11")
            self.assertEqual(result["last_success_at"], "2026-10-01T08:00:00+00:00")
            with store.connection:
                store._write_setting("pdks_records", {
                    "2026-10": {**clean, "imported_at": "okunamıyor"},
                    "2026-11": {**clean, "imported_at": "2026-10-01T08:00:00+00:00"},
                })
            result = next(item for item in health._integration_health(store) if item["id"] == "pdks-file-import")
            self.assertEqual(result["status"], "unknown")
            self.assertIsNone(result["last_success_at"])
            self.assertIn("zamanları okunamadı", result["message"])
            with store.connection:
                store._write_setting("pdks_records", {
                    "2026-10": {**clean, "imported_at": "okunamıyor",
                                "source_health": {"counts": {"duplicate": 1, "missing": 0, "midnight": 0}}},
                    "2026-11": {**clean, "imported_at": "2026-10-01T08:00:00+00:00"},
                })
            result = next(item for item in health._integration_health(store) if item["id"] == "pdks-file-import")
            self.assertEqual(result["status"], "warning")
            self.assertIsNone(result["last_success_at"])
            self.assertIn("Zamanı okunamayan bir aktarımda kaynak uyarıları var", result["message"])
            for corrupted in ("bozuk", {"2026-10": "bozuk"}, {
                "2026-10": "bozuk",
                "2026-11": {**clean, "imported_at": "2026-10-01T08:00:00+00:00"},
            }):
                with store.connection:
                    store._write_setting("pdks_records", corrupted)
                result = next(item for item in health._integration_health(store) if item["id"] == "pdks-file-import")
                self.assertEqual(result["status"], "unknown")
                self.assertIsNone(result["last_success_at"])
                self.assertIn("okunam", result["message"])
            with store.connection:
                store.connection.execute(
                    "UPDATE app_settings SET payload=? WHERE name='pdks_records'", ("{bozuk",)
                )
            health_result = health.check(store)
            result = next(item for item in health_result["integrations"] if item["id"] == "pdks-file-import")
            self.assertEqual(result["status"], "unknown")
            self.assertTrue(any(item["code"] == "json:app_settings" for item in health_result["issues"]))

    def test_app_info_reports_active_source_and_executable_paths(self):
        from version import APP_VERSION

        status, source_info = self.json_request("/api/app-info")
        self.assertEqual(status, 200)
        self.assertEqual(source_info["version"], APP_VERSION)
        self.assertEqual(source_info["runtime"], "source")
        self.assertEqual(source_info["executable_path"], "")
        self.assertEqual(source_info["application_path"], str(ROOT.resolve()))
        self.assertEqual(source_info["data_path"], str(self.server.data_path.resolve()))
        self.assertEqual(source_info["branch"], {"id": "ana", "name": "Ana şube"})

        executable = Path(self.temp.name) / "VardiyaPuantaj.exe"
        self.server.app_executable = executable
        status, exe_info = self.json_request("/api/app-info")
        self.assertEqual(status, 200)
        self.assertEqual(exe_info["runtime"], "exe")
        self.assertEqual(exe_info["executable_path"], str(executable.resolve()))
        self.assertEqual(exe_info["application_path"], str(executable.resolve().parent))
        self.assertEqual(exe_info["data_path"], source_info["data_path"])

    def test_app_info_identifies_running_branch_not_next_startup_selection(self):
        directory = Path(self.temp.name)
        (directory / "branches.json").write_text(json.dumps({
            "active": "ana", "branches": [{"id": "dogu", "name": "Doğu istasyonu"}],
        }), encoding="utf-8")
        branch_path = directory / "subeler" / "dogu" / "vardiya_puantaj.sqlite3"
        with patch.object(self.server, "data_path", branch_path):
            status, result = self.json_request("/api/app-info")
        self.assertEqual(status, 200)
        self.assertEqual(result["branch"], {"id": "dogu", "name": "Doğu istasyonu"})
        self.assertEqual(result["data_path"], str(branch_path.resolve()))

    def test_app_info_is_available_in_help_and_update_menu(self):
        status, _, feature_script = self.request("/features.js")
        self.assertEqual(status, 200)
        self.assertIn(b'["Uygulama bilgisi", openAppInfo]', feature_script)
        status, _, easy_mode_script = self.request("/easy-mode.js")
        self.assertEqual(status, 200)
        self.assertIn(b'"Uygulama bilgisi"', easy_mode_script)

    def test_update_refuses_incompatible_candidate_before_changing_executable(self):
        root = Path(self.temp.name)
        current = root / "VardiyaPuantaj.exe"
        candidate = root / "update" / current.name
        candidate.parent.mkdir()
        current.write_bytes(b"synthetic-current-executable")
        candidate.write_bytes(b"synthetic-incompatible-candidate")

        def write_manifest(executable, minimum, maximum):
            manifest = {
                "format": "vardiya-schema-compatibility", "version": 1,
                "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                "minimum_schema": minimum, "maximum_schema": maximum,
            }
            Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")

        write_manifest(current, 0, 1)
        write_manifest(candidate, 2, 4)
        self.server.app_executable = current
        with app_server.Store(self.server.data_path) as store, store.connection:
            store._write_setting("update_settings", {"folder": str(candidate.parent)})
        before_current, before_candidate = current.read_bytes(), candidate.read_bytes()

        status, info = self.json_request("/api/update")
        self.assertEqual(status, 200)
        self.assertTrue(info["available"])
        self.assertFalse(info["schema_compatibility"]["compatible"])
        self.assertIn("desteklemiyor", info["schema_compatibility"]["reason"])
        status, refusal = self.json_request("/api/update/apply", "POST", {})
        self.assertEqual(status, 400)
        self.assertIn("uyumluluk ön denetimi", refusal["error"])
        self.assertEqual(current.read_bytes(), before_current)
        self.assertEqual(candidate.read_bytes(), before_candidate)
        self.assertFalse(Path(f"{current}.onceki").exists())

    def test_rollback_rejects_older_schema_without_changing_new_preference(self):
        import access_services
        from storage import SCHEMA_VERSION
        root = Path(self.temp.name)
        current = root / "VardiyaPuantaj.exe"
        previous = Path(f"{current}.onceki")
        for path, content, maximum in ((current, b"current", SCHEMA_VERSION), (previous, b"old", 3)):
            path.write_bytes(content)
            manifest = {"format": "vardiya-schema-compatibility", "version": 1,
                        "executable_sha256": hashlib.sha256(content).hexdigest(),
                        "minimum_schema": 2, "maximum_schema": maximum}
            Path(f"{path}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.server.app_executable = current
        person = self.add_person("Tercih sahibi")
        with Store(self.server.data_path) as store, store.connection:
            access_services.initialize(store.connection)
            store.connection.execute(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,created_at) VALUES(?,?,?,?,?,?)",
                (person["id"], "preference", "2026-10-10", "2026-10-10", "Sabah tercihi", 1))
            before = tuple(store.connection.execute("SELECT * FROM portal_requests").fetchone())
        with patch("subprocess.Popen") as launch:
            status, result = self.json_request("/api/update/rollback", "POST", {})
        self.assertEqual(status, 400, result)
        self.assertIn("şeması", result["error"])
        launch.assert_not_called()
        self.assertEqual(current.read_bytes(), b"current")
        self.assertEqual(previous.read_bytes(), b"old")
        with Store(self.server.data_path) as store:
            self.assertEqual(tuple(store.connection.execute("SELECT * FROM portal_requests").fetchone()), before)
            self.assertEqual(store.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_schema_five_rollback_preserves_personal_view(self):
        from storage import SCHEMA_VERSION
        self.assertGreater(SCHEMA_VERSION, 5)
        root = Path(self.temp.name)
        current = root / "VardiyaPuantaj.exe"
        previous = Path(f"{current}.onceki")
        for path, content, maximum in ((current, b"current", SCHEMA_VERSION), (previous, b"old", 5)):
            path.write_bytes(content)
            manifest = {"format": "vardiya-schema-compatibility", "version": 1,
                        "executable_sha256": hashlib.sha256(content).hexdigest(),
                        "minimum_schema": 2, "maximum_schema": maximum}
            Path(f"{path}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.server.app_executable = current
        status, _, cookie = self.cookie_request("/api/users", "PUT", {
            "username": "ViewAdmin", "password": "TestPass123!", "role": "admin"})
        self.assertEqual(status, 200)
        status, before, _ = self.cookie_request("/api/personnel-views", cookie=cookie)
        self.assertEqual(status, 200)
        view = {"name": "Kişisel", "filters": {}, "columns": ["name"], "widths": {}}
        self.assertEqual(self.cookie_request("/api/personnel-views", "PUT", {
            "views": [view], "revision": before["revision"]}, cookie=cookie)[0], 200)
        with patch("subprocess.Popen") as launch:
            status, result, _ = self.cookie_request("/api/update/rollback", "POST", {}, cookie=cookie)
        self.assertEqual(status, 400, result)
        launch.assert_not_called()
        self.assertEqual(current.read_bytes(), b"current")
        self.assertEqual(self.cookie_request("/api/personnel-views", cookie=cookie)[1]["views"], [view])

    def test_schema_two_migrates_without_changing_existing_requests(self):
        import access_services
        from contextlib import closing
        from storage import SCHEMA_VERSION
        person = self.add_person("Mevcut personel")
        with Store(self.server.data_path) as store, store.connection:
            access_services.initialize(store.connection)
            store.connection.execute(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,created_at) VALUES(?,?,?,?,?,?)",
                (person["id"], "availability", "2026-10-10", "2026-10-10", "Mevcut talep", 1))
            before = tuple(store.connection.execute("SELECT * FROM portal_requests").fetchone())
            store.connection.execute("PRAGMA user_version=2")
        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        with closing(sqlite3.connect(self.server.data_path)) as source, closing(sqlite3.connect(legacy_path)) as target:
            source.backup(target)
        with Store(legacy_path) as store:
            self.assertEqual(store.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(tuple(store.connection.execute("SELECT * FROM portal_requests").fetchone()), before)
            self.assertEqual(store.connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with closing(sqlite3.connect(legacy_path)) as connection, connection:
            connection.execute("PRAGMA user_version=3")
        with Store(legacy_path) as store:
            self.assertEqual(store.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(tuple(store.connection.execute("SELECT * FROM portal_requests").fetchone()), before)
        with closing(sqlite3.connect(legacy_path)) as connection, connection:
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        with self.assertRaisesRegex(ValueError, "daha yenidir"):
            Store(legacy_path)
        with closing(sqlite3.connect(legacy_path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION + 1)
            self.assertEqual(connection.execute("SELECT * FROM portal_requests").fetchone(), before)

    def test_rollback_uses_named_previous_exe_when_managed_backup_is_missing(self):
        import server as server_module
        from storage import SCHEMA_VERSION

        root = Path(self.temp.name)
        current = root / "VardiyaPuantaj.exe"
        previous = root / "VardiyaPuantaj.onceki.exe"
        current.write_bytes(b"synthetic-current-executable")
        previous.write_bytes(b"synthetic-named-previous-executable")

        for executable in (current, previous):
            manifest = {
                "format": "vardiya-schema-compatibility",
                "version": 1,
                "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                "minimum_schema": 2,
                "maximum_schema": SCHEMA_VERSION,
            }
            Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")

        self.server.app_executable = current
        status, health = self.json_request("/api/health")
        self.assertEqual(status, 200, health)
        self.assertTrue(health["rollback_available"])
        self.assertTrue(health["rollback_compatibility"]["compatible"])

        with patch.object(
            server_module, "_update_powershell_script",
            wraps=server_module._update_powershell_script,
        ) as build_script, patch("subprocess.Popen") as launch:
            status, result = self.json_request("/api/update/rollback", "POST", {})

        self.assertEqual(status, 200, result)
        self.assertTrue(result["started"])
        launch.assert_called_once()
        self.assertEqual(build_script.call_args.args[2], previous)
        self.assertEqual(build_script.call_args.args[3], Path(f"{previous}.schema.json"))

    def test_update_restart_waits_for_loaded_window_and_does_not_bypass_execution_policy(self):
        import main
        import os
        import sys
        from types import SimpleNamespace

        class Event:
            def __init__(self):
                self.callbacks = []

            def __iadd__(self, callback):
                self.callbacks.append(callback)
                return self

            def fire(self):
                for callback in self.callbacks:
                    callback()

        window = SimpleNamespace(events=SimpleNamespace(loaded=Event(), closed=Event()))
        fake_webview = SimpleNamespace(
            create_window=lambda *args, **kwargs: window,
            start=lambda **kwargs: window.events.loaded.fire(),
        )
        fake_server = SimpleNamespace(
            data_path=Path(self.temp.name) / "database.sqlite3",
            server_address=("127.0.0.1", 43127),
            internal_token="synthetic-internal-token",
            serve_forever=lambda: None,
            shutdown=lambda: None,
            server_close=lambda: None,
            lock=SimpleNamespace(release=lambda: None),
            request_exit=None,
        )
        status_path = Path(self.temp.name) / "vardiya-update-acceptance.json"
        with patch.dict(os.environ, {"VARDIYA_PUANTAJ_UPDATE_STATUS_PATH": str(status_path)}), \
                patch.dict("sys.modules", {"webview": fake_webview}), \
                patch("main.create_server", return_value=fake_server), \
                patch("mobile_service.diagnostics", return_value={"status": "ok"}), \
                patch("tempfile.gettempdir", return_value=self.temp.name), \
                patch.object(sys, "frozen", True, create=True):
            self.assertEqual(main.main(data_path=fake_server.data_path), 0)
        self.assertEqual(json.loads(status_path.read_text(encoding="utf-8"))["status"], "ready")

    def test_update_schema_preview_reports_changes_without_writing_database(self):
        import schema_manifest
        from storage import SCHEMA_VERSION, Store

        root = Path(self.temp.name)
        current = root / "VardiyaPuantaj.exe"
        update_folder = root / "update"
        update_folder.mkdir()
        candidate = update_folder / current.name
        current.write_bytes(b"synthetic-current")
        candidate.write_bytes(b"synthetic-schema-candidate")
        self.server.app_executable = current

        def write_manifest(executable):
            manifest = {
                "format": "vardiya-schema-compatibility",
                "version": 1,
                "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                "minimum_schema": 0,
                "maximum_schema": SCHEMA_VERSION,
            }
            Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")

        write_manifest(current)
        with Store(self.server.data_path) as store:
            target = schema_manifest.inventory_from_connection(store.connection)
            target["tables"]["future_feature"] = [
                {"name": "id", "type": "INTEGER", "notnull": 0, "default": None, "pk": 1},
                {"name": "label", "type": "TEXT", "notnull": 1, "default": None, "pk": 0},
            ]
            target["objects"].append({
                "type": "index",
                "name": "future_feature_label",
                "table": "future_feature",
                "sql": "CREATE INDEX future_feature_label ON future_feature(label)",
            })
            person = store.add_person("Sentetik önizleme")
            with store.connection:
                store._write_setting("update_settings", {"folder": str(update_folder)})
                store.connection.execute(
                    "INSERT INTO operations_lifecycle_events(id, employee_id, action, effective_date, source_revision, created_at) "
                    "VALUES (?, ?, 'exit', '2000-01-01', 'sentetik', '2000-01-01')", ("preview-event", person["id"]),
                )
                store.connection.execute("INSERT INTO portal_tokens VALUES (?, ?, ?, NULL, ?)",
                                         ("preview-token", person["id"], 4102444800, 1))
                store.connection.execute(
                    "INSERT INTO workflow_shares(id, token_hash, employee_id, person_name, month, snapshot, expires_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("preview-share", "share-hash", person["id"], "Sentetik önizleme", "2026-01",
                     "{}", "2099-01-01", "2000-01-01"),
                )
                store.connection.execute(
                    "INSERT INTO portal_requests(employee_id, kind, start_date, end_date, details, status, created_at) "
                    "VALUES (?, 'leave', '2026-01-01', '2026-01-01', '{}', 'pending', 1)", (person["id"],),
                )
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            connection.execute("PRAGMA user_version=2")
            def snapshot():
                return {
                    "schema": connection.execute("PRAGMA user_version").fetchone()[0],
                    **{table: list(connection.execute(f"SELECT * FROM {table} ORDER BY rowid"))
                       for table in ("employees", "operations_lifecycle_events", "portal_tokens",
                                     "workflow_shares", "portal_requests", "change_history", "technical_error_events")},
                }
            before = snapshot()
        Store._initialized_paths.discard(str(Path(self.server.data_path).resolve()))
        write_manifest(candidate)
        inventory_manifest = {
            "format": "vardiya-schema-inventory",
            "version": 1,
            "executable_sha256": hashlib.sha256(candidate.read_bytes()).hexdigest(),
            "schema_inventory": target,
        }
        Path(f"{candidate}.schema-inventory.json").write_text(
            json.dumps(inventory_manifest), encoding="utf-8",
        )

        status, info = self.json_request("/api/update")
        self.assertEqual(status, 200, info)
        self.assertEqual(info["schema_compatibility"]["database_schema"], 2)
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            self.assertEqual(snapshot(), before)

        with patch.object(app_server.ScheduleRequestHandler, "_update_info",
                          side_effect=sqlite3.DatabaseError("test")):
            status, failed = self.json_request("/api/update")
        self.assertEqual(status, 500, failed)
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            self.assertEqual(snapshot(), before)

        status, preview = self.json_request("/api/update/preview", "POST", {})
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["database_schema"], 2)
        self.assertEqual(preview["target_schema"], SCHEMA_VERSION)
        self.assertEqual(preview["added_tables"], ["future_feature"])
        self.assertEqual(
            [(item["type"], item["name"]) for item in preview["added_objects"]],
            [("index", "future_feature_label")],
        )
        self.assertTrue(preview["read_only"])
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            self.assertEqual(snapshot(), before)

        with patch("schema_manifest.inventory_from_connection", side_effect=sqlite3.DatabaseError("test")):
            status, failed = self.json_request("/api/update/preview", "POST", {})
        self.assertEqual(status, 500, failed)
        self.assertIn("error_code", failed)

        target["tables"]["future_feature"].append(
            {"name": "ID", "type": "TEXT", "notnull": 0, "default": None, "pk": 0}
        )
        Path(f"{candidate}.schema-inventory.json").write_text(
            json.dumps(inventory_manifest), encoding="utf-8",
        )
        status, rejected = self.json_request("/api/update/preview", "POST", {})
        self.assertEqual(status, 400, rejected)
        self.assertIn("envanter", rejected["error"].lower())

        inventory_file = Path(f"{candidate}.schema-inventory.json")
        target["tables"]["future_feature"].pop()
        serialized = json.dumps(inventory_manifest)
        inventory_file.write_text(serialized.replace('"schema_version":', '"schema_version": 1, "schema_version":', 1),
                                  encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "yinelenen JSON anahtarı"):
            app_server.ScheduleRequestHandler._read_update_schema_inventory(candidate)
        status, rejected = self.json_request("/api/update/preview", "POST", {})
        self.assertEqual(status, 400, rejected)
        self.assertIn("yinelenen json anahtarı", rejected["error"].lower())

        with closing(sqlite3.connect(self.server.data_path)) as connection:
            self.assertEqual(snapshot(), before)

    def test_update_schema_preview_keeps_live_auth_checks_without_migration(self):
        import access

        with Store(self.server.data_path) as store:
            store.save_user("Admin", "abcdef", "admin")
            store.save_user("Viewer", "abcdef", "viewer")
            records = {record["username"]: record for record in store._user_records()}
        for username, role in (("Admin", "admin"), ("Viewer", "viewer")):
            self.server.sessions[username] = {
                "username": username, "role": role, "_account_guard": access.account_guard(records[username]),
            }
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            connection.execute("PRAGMA user_version=2")
        Store._initialized_paths.discard(str(Path(self.server.data_path).resolve()))
        for path, method, body, admin_status in (
            ("/api/update", "GET", None, 200), ("/api/update/preview", "POST", {}, 400),
        ):
            self.assertEqual(self.cookie_request(path, method, body)[0], 401)
            self.assertEqual(self.cookie_request(path, method, body, cookie="vp_session=Viewer")[0], 403)
            self.assertEqual(self.cookie_request(path, method, body, cookie="vp_session=Admin")[0], admin_status)
        with closing(sqlite3.connect(self.server.data_path)) as connection, connection:
            row = connection.execute("SELECT payload FROM app_settings WHERE name='users'").fetchone()
            users = json.loads(row[0])
            next(user for user in users if user["username"] == "Admin")["role"] = "viewer"
            connection.execute("UPDATE app_settings SET payload=? WHERE name='users'", (json.dumps(users),))
        self.assertEqual(self.cookie_request("/api/update", "GET", cookie="vp_session=Admin")[0], 403)
        self.assertEqual(self.cookie_request("/api/update/preview", "POST", {}, cookie="vp_session=Admin")[0], 403)
        with closing(sqlite3.connect(self.server.data_path)) as connection, connection:
            connection.execute("UPDATE app_settings SET payload=? WHERE name='users'",
                               (json.dumps([user for user in users if user["username"] != "Admin"]),))
        self.assertEqual(self.cookie_request("/api/update", "GET", cookie="vp_session=Admin")[0], 401)
        self.assertEqual(self.cookie_request("/api/update/preview", "POST", {}, cookie="vp_session=Admin")[0], 401)
        with closing(sqlite3.connect(self.server.data_path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)

    def test_update_preflight_rejects_low_disk_before_backup_or_process_launch(self):
            from types import SimpleNamespace
            from storage import SCHEMA_VERSION

            root = Path(self.temp.name)
            current = root / "VardiyaPuantaj.exe"
            update_folder = root / "update"
            update_folder.mkdir()
            candidate = update_folder / current.name
            current.write_bytes(b"synthetic-current-executable")
            candidate.write_bytes(b"synthetic-compatible-candidate")

            def write_manifest(executable):
                manifest = {
                    "format": "vardiya-schema-compatibility", "version": 1,
                    "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                    "minimum_schema": 0, "maximum_schema": SCHEMA_VERSION,
                }
                Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")

            for executable in (current, candidate):
                write_manifest(executable)
            self.server.app_executable = current
            with Store(self.server.data_path) as store, store.connection:
                store._write_setting("update_settings", {"folder": str(update_folder)})
                backup_ids_before = {item["id"] for item in store.backups()}
            executable_bytes = current.read_bytes()
            candidate_bytes = candidate.read_bytes()

            with patch(
                "storage.shutil.disk_usage",
                return_value=SimpleNamespace(total=1, used=1, free=0),
            ), patch("subprocess.Popen") as process_launch:
                status, result = self.json_request("/api/update/apply", "POST", {})

            self.assertEqual(status, 507)
            self.assertIn("yeterli disk alanı yok", result["error"])
            process_launch.assert_not_called()
            self.assertEqual(current.read_bytes(), executable_bytes)
            self.assertEqual(candidate.read_bytes(), candidate_bytes)
            self.assertFalse(Path(f"{current}.onceki").exists())
            with Store(self.server.data_path) as store:
                self.assertEqual({item["id"] for item in store.backups()}, backup_ids_before)

    def test_update_blocks_existing_inventories_before_backup_or_launch(self):
        from storage import SCHEMA_VERSION

        root = Path(self.temp.name) / "inventory-guard"
        root.mkdir()
        folder = root / "update"
        folder.mkdir()
        current = root / "VardiyaPuantaj.exe"
        candidate = folder / current.name
        previous = Path(f"{current}.onceki")
        for index, executable in enumerate((current, candidate, previous)):
            executable.write_bytes(("synthetic-" + "x" * (index + 1)).encode())
            manifest = {
                "format": "vardiya-schema-compatibility", "version": 1,
                "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                "minimum_schema": 0, "maximum_schema": SCHEMA_VERSION,
            }
            Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.server.app_executable = current
        self.server.request_exit = lambda: None
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("update_settings", {"folder": str(folder)})
            before_backups = {item["id"] for item in store.backups()}
        for endpoint, executable in (
            ("/api/update/apply", current), ("/api/update/apply", candidate),
            ("/api/update/apply", previous), ("/api/update/rollback", current),
            ("/api/update/rollback", previous),
        ):
            with self.subTest(endpoint=endpoint, executable=executable):
                inventory = Path(f"{executable}.schema-inventory.json")
                inventory.write_bytes(b"synthetic inventory")
                try:
                    with patch("subprocess.Popen") as launch:
                        status, result = self.json_request(endpoint, "POST", {})
                    self.assertEqual(status, 400, result)
                    self.assertIn("elle kurun", result["error"])
                    launch.assert_not_called()
                    self.assertEqual(inventory.read_bytes(), b"synthetic inventory")
                    with Store(self.server.data_path) as store:
                        self.assertEqual({item["id"] for item in store.backups()}, before_backups)
                finally:
                    inventory.unlink()
        for endpoint in ("/api/update/apply", "/api/update/rollback"):
            with self.subTest(endpoint=endpoint, inventory="absent"):
                with patch("subprocess.Popen") as launch:
                    status, result = self.json_request(endpoint, "POST", {})
                self.assertEqual(status, 200, result)
                launch.assert_called_once()
                script = base64.b64decode(launch.call_args.args[0][-1]).decode("utf-16le")
                self.assertIn('Test-Path -LiteralPath "$image.schema-inventory.json"', script)
                self.assertLess(script.index('Test-Path -LiteralPath "$image.schema-inventory.json"'),
                                script.index("$commitStarted = $true"))
                with Store(self.server.data_path) as store:
                    self.assertTrue(store.verify_backup(result["backup"])["valid"])

    def test_compatible_update_and_rollback_start_with_verified_backup(self):
        from storage import SCHEMA_VERSION, Store

        root = Path(self.temp.name) / "Güncelleme 'özel'"
        root.mkdir()
        current = root / "VardiyaPuantaj.exe"
        update_folder = root / "update"
        update_folder.mkdir()
        candidate = update_folder / current.name
        previous = Path(f"{current}.onceki")
        current.write_bytes(b"synthetic-current-executable")
        candidate.write_bytes(b"synthetic-compatible-candidate")

        def write_manifest(executable):
            manifest = {
                "format": "vardiya-schema-compatibility", "version": 1,
                "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                "minimum_schema": 0, "maximum_schema": SCHEMA_VERSION,
            }
            Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")

        for executable in (current, candidate):
            write_manifest(executable)
        before_current_manifest = Path(f"{current}.schema.json").read_bytes()
        before_candidate_manifest = Path(f"{candidate}.schema.json").read_bytes()
        self.server.app_executable = current
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("update_settings", {"folder": str(update_folder)})
            schema = int(store.connection.execute("PRAGMA user_version").fetchone()[0])
        before_current = current.read_bytes()
        before_candidate = candidate.read_bytes()
        script_directory = root / "scripts"
        script_directory.mkdir()
        exits = []
        self.server.request_exit = lambda: exits.append(True)

        def decoded_script(call):
            arguments = call.args[0]
            self.assertEqual(arguments[0], "powershell.exe")
            self.assertIn("-EncodedCommand", arguments)
            return base64.b64decode(arguments[-1]).decode("utf-16le")

        powershell = shutil.which("powershell.exe")

        def execute_synthetic_script(
            source, index, *, release_process=True, expected_returncode=0, signal_ready=True,
        ):
            if release_process:
                source = source.replace(f"$processId = {os.getpid()}", "$processId = -1", 1)
            source = source.replace("Show-FailureDialog $failure", "Write-Output $failure")
            launch_stub = "function Start-Process { "
            launch_stub += (
                "if ($env:PYINSTALLER_RESET_ENVIRONMENT -ne '1') "
                "{ throw 'PyInstaller reset flag missing for child process.' }; "
            )
            if signal_ready:
                launch_stub += (
                    "[IO.File]::WriteAllText($env:VARDIYA_PUANTAJ_UPDATE_STATUS_PATH, "
                    "'{\"status\":\"ready\",\"message\":\"\"}'); "
                )
            launch_stub += (
                "$process = [pscustomobject]@{ Id = 987654; HasExited = $true }; "
                "$process | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}; "
                "return $process }"
            )
            source = launch_stub + "\n" + source
            encoded = base64.b64encode(source.encode("utf-16le")).decode("ascii")
            result = subprocess.run(
                [
                    powershell, "-NoLogo", "-NoProfile", "-NonInteractive",
                    "-EncodedCommand", encoded,
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, expected_returncode, result.stderr or result.stdout)

        with patch("subprocess.Popen") as launch, patch(
            "tempfile.gettempdir", return_value=str(script_directory),
        ):
            status, update = self.json_request("/api/update/apply", "POST", {})
            self.assertEqual(status, 200, update)
            self.assertTrue(update["started"])
            self.assertEqual(launch.call_count, 1)
            update_script = decoded_script(launch.call_args)
            self.assertIn(str(current).replace("'", "''"), update_script)
            self.assertIn("Get-Process -Id $processId", update_script)
            self.assertIn("[IO.FileShare]::None", update_script)
            self.assertIn("AddSeconds(120)", update_script)
            self.assertIn("AddSeconds(60)", update_script)
            self.assertIn("VARDIYA_PUANTAJ_UPDATE_STATUS_PATH", update_script)
            self.assertIn("$env:PYINSTALLER_RESET_ENVIRONMENT = '1'", update_script)
            self.assertIn("Show-FailureDialog $failure", update_script)
            self.assertIn("[System.Windows.Forms.MessageBox]::Show", update_script)
            self.assertLess(update_script.index("$deadline ="), update_script.index("$commitStarted = $true"))
            self.assertLess(
                update_script.index("$commitStarted = $true"),
                update_script.index("[IO.File]::Move($current, $removedCurrent)"),
            )
            self.assertIn(
                f"$expectedCandidateHash = '{hashlib.sha256(before_candidate).hexdigest()}'",
                update_script,
            )
            self.assertIn(
                "Assert-ExecutablePair $current $currentManifest $expectedCandidateHash "
                "$expectedCandidateManifestHash",
                update_script,
            )
            self.assertIn("Assert-ExecutablePair $previous $previousManifest", update_script)
            self.assertIn("Start-Process -FilePath $current", update_script)
            self.assertIn("-WindowStyle Normal", update_script)
            self.assertLess(
                update_script.index("$env:PYINSTALLER_RESET_ENVIRONMENT = '1'"),
                update_script.index("Start-Process -FilePath $current"),
            )
            self.assertNotIn("-ExecutionPolicy", update_script)
            self.assertNotIn("-ExecutionPolicy", launch.call_args.args[0])
            self.assertLess(
                update_script.index("Assert-ExecutablePair $previous $previousManifest"),
                update_script.index("Start-Process -FilePath $current"),
            )
            self.assertEqual(current.read_bytes(), before_current)
            self.assertEqual(candidate.read_bytes(), before_candidate)
            self.assertFalse(previous.exists())
            with Store(self.server.data_path) as store:
                self.assertTrue(store.verify_backup(update["backup"])["valid"])
                self.assertEqual(
                    int(store.connection.execute("PRAGMA user_version").fetchone()[0]),
                    schema,
                )

        if powershell:
            timeout_script = update_script.replace("AddSeconds(120)", "AddSeconds(1)", 1)
            execute_synthetic_script(
                timeout_script, 0, release_process=False, expected_returncode=1,
            )
            status_file = Path(update["status_path"])
            timeout_result = json.loads(status_file.read_text(encoding="utf-8-sig"))
            self.assertEqual(timeout_result["status"], "failed")
            self.assertIn("120 saniye içinde kapanmadı", timeout_result["message"])
            self.assertEqual(current.read_bytes(), before_current)
            self.assertEqual(Path(f"{current}.schema.json").read_bytes(), before_current_manifest)
            self.assertEqual(candidate.read_bytes(), before_candidate)
            self.assertFalse(previous.exists())
            status_file.unlink()
            candidate_manifest_path = Path(f"{candidate}.schema.json")
            changed_manifest = json.loads(before_candidate_manifest)
            changed_manifest["maximum_schema"] += 1
            candidate_manifest_path.write_text(json.dumps(changed_manifest), encoding="utf-8")
            execute_synthetic_script(update_script, 0, expected_returncode=1)
            mismatch_result = json.loads(status_file.read_text(encoding="utf-8-sig"))
            self.assertEqual(mismatch_result["status"], "failed")
            self.assertIn("beklenen sürümle eşleşmiyor", mismatch_result["message"])
            self.assertEqual(current.read_bytes(), before_current)
            self.assertEqual(Path(f"{current}.schema.json").read_bytes(), before_current_manifest)
            self.assertFalse(previous.exists())
            candidate_manifest_path.write_bytes(before_candidate_manifest)
            status_file.unlink()
            failed_start_script = update_script.replace("AddSeconds(60)", "AddSeconds(1)", 1)
            failed_start_script = failed_start_script.replace("AddSeconds(20)", "AddSeconds(1)", 1)
            execute_synthetic_script(
                failed_start_script, 0, expected_returncode=1, signal_ready=False,
            )
            startup_result = json.loads(status_file.read_text(encoding="utf-8-sig"))
            self.assertEqual(startup_result["status"], "failed")
            self.assertIn("Eski sürüm geri yüklendi", startup_result["message"])
            self.assertEqual(current.read_bytes(), before_current)
            self.assertEqual(Path(f"{current}.schema.json").read_bytes(), before_current_manifest)
            self.assertFalse(previous.exists())
            status_file.unlink()
            execute_synthetic_script(update_script, 1)
        else:
            previous.write_bytes(before_current)
            Path(f"{previous}.schema.json").write_bytes(before_current_manifest)
            current.write_bytes(before_candidate)
            Path(f"{current}.schema.json").write_bytes(before_candidate_manifest)
        self.assertEqual(current.read_bytes(), before_candidate)
        self.assertEqual(previous.read_bytes(), before_current)
        self.assertEqual(
            json.loads(Path(f"{current}.schema.json").read_text(encoding="utf-8"))["executable_sha256"],
            hashlib.sha256(before_candidate).hexdigest(),
        )
        self.assertEqual(
            json.loads(Path(f"{previous}.schema.json").read_text(encoding="utf-8"))["executable_sha256"],
            hashlib.sha256(before_current).hexdigest(),
        )

        with patch("subprocess.Popen") as launch, patch(
            "tempfile.gettempdir", return_value=str(script_directory),
        ):
            status, rollback = self.json_request("/api/update/rollback", "POST", {})
            self.assertEqual(status, 200, rollback)
            self.assertTrue(rollback["started"])
            self.assertEqual(launch.call_count, 1)
            rollback_script = decoded_script(launch.call_args)
            escaped_previous = str(previous).replace("'", "''")
            self.assertIn(f"$candidate = '{escaped_previous}'", rollback_script)
            self.assertIn("Assert-ExecutablePair $candidate $candidateManifest", rollback_script)
            self.assertIn("[IO.File]::Move($removedCurrent, $previous)", rollback_script)
            self.assertIn("Start-Process -FilePath $current", rollback_script)
            self.assertIn("$env:PYINSTALLER_RESET_ENVIRONMENT = '1'", rollback_script)
            self.assertLess(
                rollback_script.index("$env:PYINSTALLER_RESET_ENVIRONMENT = '1'"),
                rollback_script.index("Start-Process -FilePath $current"),
            )
            self.assertEqual(current.read_bytes(), before_candidate)
            self.assertEqual(previous.read_bytes(), before_current)
            with Store(self.server.data_path) as store:
                self.assertTrue(store.verify_backup(rollback["backup"])["valid"])

        if powershell:
            execute_synthetic_script(rollback_script, 2)
        self.assertEqual(current.read_bytes(), before_current if powershell else before_candidate)
        self.assertEqual(previous.read_bytes(), before_candidate if powershell else before_current)
        self.assertEqual(exits, [True, True])
        self.assertEqual(candidate.read_bytes(), before_candidate)

    def test_direct_settings_writes_recheck_real_session_under_write_lock(self):
        import operations
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)["settings"]
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        original_authorizer = operations._manager_authorizer

        def revoke_inside_lock(handler, store):
            check = original_authorizer(handler, store)
            calls = 0

            def authorize():
                nonlocal calls
                calls += 1
                if calls == 2:
                    self.assertTrue(store.connection.in_transaction)
                    self.server.sessions.clear()
                check()
            return authorize

        cases = (
            ("/api/ui-settings", data["ui_settings"], "ui_settings"),
            ("/api/template-library", {"items": data["template_library"]}, "template_library"),
            ("/api/warning-rules", data["ignored_warnings"], "ignored_warnings"),
            ("/api/workbook-settings", data["workbook_settings"], "workbook_settings"),
            ("/api/holidays", {"holidays": data["custom_holidays"]}, "custom_holidays"),
            ("/api/backup-settings", data["backup_settings"], "backup_settings"),
        )
        for path, body, key in cases:
            with self.subTest(path=path):
                status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                        {"username": "Admin", "password": "abcdef"})
                self.assertEqual(status, 200)
                with Store(self.server.data_path) as store:
                    before = store._setting(key, None)
                with patch("operations._manager_authorizer", side_effect=revoke_inside_lock):
                    status, result, _ = self.cookie_request(path, "PUT", body, cookie=admin)
                self.assertEqual(status, 400, result)
                self.assertIn("oturumu artık geçerli değil", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store._setting(key, None), before)

    def test_concurrent_warning_ignores_preserve_both_rules(self):
        import warning_rules
        original_load = warning_rules.load
        first_loaded, release_first, second_started, second_done = (threading.Event() for _ in range(4))

        def delayed_load(store):
            rules = original_load(store)
            if not first_loaded.is_set():
                first_loaded.set()
                if not release_first.wait(5):
                    raise TimeoutError("Sentetik uyarı testi zaman aşımı")
            return rules

        def ignore_second():
            second_started.set()
            try:
                return self.json_request("/api/warning-rules/ignore", "POST", {
                    "scope": "type", "item": {"type": "ikinci"},
                })
            finally:
                second_done.set()

        with patch("warning_rules.load", side_effect=delayed_load), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.json_request, "/api/warning-rules/ignore", "POST", {
                "scope": "type", "item": {"type": "birinci"},
            })
            try:
                self.assertTrue(first_loaded.wait(5))
                second = pool.submit(ignore_second)
                self.assertTrue(second_started.wait(5))
                self.assertFalse(second_done.wait(0.2))
            finally:
                release_first.set()
            self.assertEqual(first.result(timeout=5)[0], 200)
            self.assertEqual(second.result(timeout=5)[0], 200)
        with Store(self.server.data_path) as store:
            self.assertEqual(set(warning_rules.load(store)["type"]), {"birinci", "ikinci"})

    def test_warning_rule_corruption_and_capacity_do_not_erase_records(self):
        cases = ('{', json.dumps({"once": ["keep"], "person": "broken"}),
                 json.dumps({"once": [None]}), json.dumps({"type": ["x"] * 2001}))
        for payload in cases:
            with self.subTest(payload=payload[:80]):
                with Store(self.server.data_path) as store, store.connection:
                    store.connection.execute(
                        "INSERT OR REPLACE INTO app_settings(name, payload) VALUES ('ignored_warnings', ?)",
                        (payload,))
                status, _ = self.json_request("/api/warning-rules", "PUT", {"type": []})
                self.assertEqual(status, 400)
                status, _ = self.json_request("/api/warning-rules/ignore", "POST", {
                    "scope": "type", "item": {"type": "sentetik"},
                })
                self.assertEqual(status, 400)
                status, result = self.json_request("/api/reports/settings-export")
                self.assertEqual(status, 400)
                self.assertIn("eksik ayar dosyası oluşturulmadı", result["error"])
                with Store(self.server.data_path) as store:
                    saved = store.connection.execute(
                        "SELECT payload FROM app_settings WHERE name='ignored_warnings'").fetchone()[0]
                    self.assertEqual(saved, payload)

        full = {"type": [f"rule-{index}" for index in range(2000)]}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("ignored_warnings", full)
        status, result = self.json_request("/api/warning-rules/ignore", "POST", {
            "scope": "type", "item": {"type": "additional"},
        })
        self.assertEqual(status, 400)
        self.assertIn("önce eski bir kuralı kaldırın", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("ignored_warnings", None), full)

    def test_warning_rules_history_is_atomic_without_personal_details(self):
        import warning_rules
        with Store(self.server.data_path) as store:
            warning_rules.ignore(store, "person", {"type": "sentetik", "name": "Özel Ad"})
            history = store.change_history(action="settings.warning_rules")[0]["details"]
            self.assertEqual(history, {"before": {"once": 0, "person": 0, "type": 0},
                                       "after": {"once": 0, "person": 1, "type": 0}})
            self.assertNotIn("Özel Ad", json.dumps(history, ensure_ascii=False))
            before = warning_rules.load(store)
            for operation in (
                lambda: warning_rules.save(store, {}),
                lambda: warning_rules.ignore(store, "type", {"type": "diğer"}),
            ):
                with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                    with self.assertRaises(RuntimeError):
                        operation()
                self.assertEqual(warning_rules.load(store), before)
            self.assertEqual(len(store.change_history(action="settings.warning_rules")), 1)

    def test_warning_ignore_rechecks_session_under_write_lock(self):
        import operations
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                {"username": "Admin", "password": "abcdef"})
        self.assertEqual(status, 200)
        original_authorizer = operations._manager_authorizer

        def revoke_inside_lock(handler, store):
            check = original_authorizer(handler, store)
            calls = 0

            def authorize():
                nonlocal calls
                calls += 1
                if calls == 2:
                    self.assertTrue(store.connection.in_transaction)
                    self.server.sessions.clear()
                check()
            return authorize

        body = {"scope": "type", "item": {"type": "sentetik"}}
        with patch("operations._manager_authorizer", side_effect=revoke_inside_lock):
            status, result, _ = self.cookie_request("/api/warning-rules/ignore", "POST", body, cookie=admin)
        self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store:
            self.assertIsNone(store._setting("ignored_warnings", None))
        status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                {"username": "Admin", "password": "abcdef"})
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/warning-rules/ignore", "POST", body, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertIn("sentetik", result["rules"]["type"])

    def test_direct_settings_writes_accept_live_manager_session(self):
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)["settings"]
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                {"username": "Admin", "password": "abcdef"})
        self.assertEqual(status, 200)
        for path, body in (
            ("/api/ui-settings", data["ui_settings"]),
            ("/api/template-library", {"items": data["template_library"]}),
            ("/api/warning-rules", data["ignored_warnings"]),
            ("/api/workbook-settings", data["workbook_settings"]),
            ("/api/holidays", {"holidays": data["custom_holidays"]}),
            ("/api/backup-settings", data["backup_settings"]),
        ):
            with self.subTest(path=path):
                status, result, _ = self.cookie_request(path, "PUT", body, cookie=admin)
                self.assertEqual(status, 200, result)

    def test_settings_import_rechecks_real_session_during_supported_group_writes(self):
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change

        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()

        for key in ("quick_entries", "schedule_sections", "overtime_settings",
                    "schedule_validation_settings", "planning_settings", "compliance_settings"):
            with self.subTest(key=key):
                status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                        {"username": "Admin", "password": "abcdef"})
                self.assertEqual(status, 200)
                with Store(self.server.data_path) as store:
                    before = store._setting(key, None)
                with patch.object(Store, "_backup_before_change", backup_then_revoke):
                    status, result, _ = self.cookie_request("/api/workspace/settings-import", "POST", {
                        "data": data, "keys": [key],
                    }, cookie=admin)
                self.assertEqual(status, 403, result)
                self.assertIn("oturumu artık geçerli değil", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store._setting(key, None), before)
                    self.assertEqual(store.change_history(action="settings.import"), [])

    def test_settings_import_rechecks_remaining_groups_under_write_lock(self):
        import operations
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        original_authorizer = operations._manager_authorizer

        def revoke_inside_lock(handler, store):
            check = original_authorizer(handler, store)
            calls = 0

            def authorize():
                nonlocal calls
                calls += 1
                if calls == 4:
                    self.assertTrue(store.connection.in_transaction)
                    self.server.sessions.clear()
                check()
            return authorize

        for key in ("ui_settings", "template_library", "ignored_warnings", "workbook_settings",
                    "custom_holidays", "backup_settings"):
            with self.subTest(key=key):
                status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                        {"username": "Admin", "password": "abcdef"})
                self.assertEqual(status, 200)
                with Store(self.server.data_path) as store:
                    before = store._setting(key, None)
                with patch("operations._manager_authorizer", side_effect=revoke_inside_lock):
                    status, result, _ = self.cookie_request("/api/workspace/settings-import", "POST", {
                        "data": data, "keys": [key],
                    }, cookie=admin)
                self.assertEqual(status, 403, result)
                self.assertIn("oturumu artık geçerli değil", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store._setting(key, None), before)
                    self.assertEqual(store.change_history(action="settings.import"), [])

    def test_settings_import_reports_session_revocation_after_prior_group(self):
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)
        data["settings"]["quick_entries"] = []
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                {"username": "Admin", "password": "abcdef"})
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change
        calls = 0

        def revoke_on_second_backup(store):
            nonlocal calls
            calls += 1
            original_backup(store)
            if calls == 2:
                self.server.sessions.clear()

        with patch.object(Store, "_backup_before_change", revoke_on_second_backup):
            status, result, _ = self.cookie_request("/api/workspace/settings-import", "POST", {
                "data": {"format": data["format"], "settings": {
                    "quick_entries": data["settings"]["quick_entries"],
                    "schedule_validation_settings": data["settings"]["schedule_validation_settings"],
                }},
            }, cookie=admin)
        self.assertEqual(status, 403, result)
        self.assertIn("önceki gruplar uygulanmış olabilir", result["error"])
        self.assertIn("İşlem öncesi yedek:", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("quick_entries", None), [])
            self.assertIsNone(store._setting("schedule_validation_settings", None))

    def test_settings_import_rejects_changed_group_after_preview_and_backup(self):
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)
        status, preview = self.json_request("/api/workspace/settings-import/preview", "POST", {
            "data": data, "keys": ["quick_entries"],
        })
        self.assertEqual(status, 200)
        revision = preview["groups"][0]["revision"]
        self.assertRegex(revision, r"^[a-f0-9]{64}$")
        status, backup = self.json_request("/api/workspace/settings-import/backup", "POST", {})
        self.assertEqual(status, 200)
        replacement = [{"id": "other", "label": "Diğer", "code": "G", "start": "08:00", "end": "16:00"}]

        def concurrent_write(store):
            with closing(sqlite3.connect(self.server.data_path)) as other, other:
                other.execute("INSERT OR REPLACE INTO app_settings(name, payload) VALUES ('quick_entries', ?)",
                              (json.dumps(replacement),))

        with patch.object(Store, "_backup_before_change", concurrent_write):
            status, result = self.json_request("/api/workspace/settings-import", "POST", {
                "data": data, "keys": ["quick_entries"], "backup": backup["backup"],
                "expected_revision": revision,
            })
        self.assertEqual(status, 409, result)
        self.assertIn("önizlemeden sonra değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.quick_entries(), replacement)
            self.assertEqual(store.change_history(action="settings.quick_entries"), [])

        status, preview = self.json_request("/api/workspace/settings-import/preview", "POST", {
            "data": data, "keys": ["quick_entries"],
        })
        self.assertEqual(status, 200)
        status, result = self.json_request("/api/workspace/settings-import", "POST", {
            "data": data, "keys": ["quick_entries"], "backup": backup["backup"],
            "expected_revision": preview["groups"][0]["revision"],
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["applied"], ["Hızlı girişler"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.quick_entries(), data["settings"]["quick_entries"])

    def test_settings_import_accepts_preview_revision_for_each_staged_group(self):
        import workspace_tools
        with Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)
        status, preview = self.json_request("/api/workspace/settings-import/preview", "POST", {"data": data})
        self.assertEqual(status, 200)
        status, backup = self.json_request("/api/workspace/settings-import/backup", "POST", {})
        self.assertEqual(status, 200)
        for group in preview["groups"]:
            with self.subTest(key=group["key"]):
                self.assertRegex(group["revision"], r"^[a-f0-9]{64}$")
                status, result = self.json_request("/api/workspace/settings-import", "POST", {
                    "data": data, "keys": [group["key"]], "backup": backup["backup"],
                    "expected_revision": group["revision"],
                })
                self.assertEqual(status, 200, result)
                self.assertEqual(len(result["applied"]), 1, result)

    def test_settings_import_stages_groups_with_verified_backup_and_partial_completion(self):
        import workspace_tools
        with app_server.Store(self.server.data_path) as store:
            data = workspace_tools.export_settings(store)
            original_quick_entries = store._setting("quick_entries", [])
        data["settings"]["overtime_settings"]["daily_limit_hours"] = 11
        data["settings"]["quick_entries"] = "invalid synthetic setting"
        keys = ["overtime_settings", "quick_entries"]

        status, preview = self.json_request("/api/workspace/settings-import/preview", "POST", {
            "data": data, "keys": keys,
        })
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["changed"], 2)
        self.assertEqual([item["key"] for item in preview["groups"]], keys)

        status, prepared = self.json_request("/api/workspace/settings-import/backup", "POST", {})
        self.assertEqual(status, 200, prepared)
        backup_id = prepared["backup"]
        with app_server.Store(self.server.data_path) as store:
            self.assertTrue(store.verify_backup(backup_id)["valid"])
            self.assertNotEqual(store.overtime_settings()["daily_limit_hours"], 11)

        status, first = self.json_request("/api/workspace/settings-import", "POST", {
            "data": data, "keys": ["overtime_settings"], "backup": backup_id,
        })
        self.assertEqual(status, 200, first)
        self.assertEqual(first["applied"], ["Fazla mesai kuralları"])
        self.assertEqual(first["backup"], backup_id)
        with app_server.Store(self.server.data_path) as store:
            self.assertEqual(store.overtime_settings()["daily_limit_hours"], 11)
            self.assertEqual(store._setting("quick_entries", []), original_quick_entries)

        status, refusal = self.json_request("/api/workspace/settings-import", "POST", {
            "data": data, "keys": ["overtime_settings", "quick_entries"], "backup": backup_id,
        })
        self.assertEqual(status, 400)
        self.assertIn("tek bir grup", refusal["error"])
        with app_server.Store(self.server.data_path) as store:
            self.assertEqual(store._setting("quick_entries", []), original_quick_entries)

    def test_settings_import_ui_reports_stages_safe_cancel_and_completed_groups(self):
        status, _, script = self.request("/workspace.js")
        self.assertEqual(status, 200)
        for expected in (
            "Ayar dosyası okunuyor", "Ayar grupları mevcut değerlerle karşılaştırılıyor",
            "Güvenlik yedeği hazırlanıyor", "Devam eden tek ayar grubu tamamlanacak",
            "güvenli bir grup sınırında", "Başlatılmayanlar:",
        ):
            self.assertIn(expected.encode("utf-8"), script)

    def test_rollback_refuses_incompatible_previous_executable_without_replacing_current(self):
        root = Path(self.temp.name)
        current = root / "VardiyaPuantaj.exe"
        previous = Path(f"{current}.onceki")
        current.write_bytes(b"synthetic-current-executable")
        previous.write_bytes(b"synthetic-previous-executable")

        def write_manifest(executable, minimum, maximum):
            manifest = {
                "format": "vardiya-schema-compatibility", "version": 1,
                "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
                "minimum_schema": minimum, "maximum_schema": maximum,
            }
            Path(f"{executable}.schema.json").write_text(json.dumps(manifest), encoding="utf-8")

        write_manifest(current, 0, 1)
        write_manifest(previous, 0, 0)
        self.server.app_executable = current
        before_current, before_previous = current.read_bytes(), previous.read_bytes()
        status, refusal = self.json_request("/api/update/rollback", "POST", {})
        self.assertEqual(status, 400)
        self.assertIn("uyumluluk ön denetimi", refusal["error"])
        self.assertEqual(current.read_bytes(), before_current)
        self.assertEqual(previous.read_bytes(), before_previous)
        status, health = self.json_request("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["rollback_available"])
        self.assertFalse(health["rollback_compatibility"]["compatible"])
        status, _, script = self.request("/features.js")
        self.assertEqual(status, 200)
        self.assertIn(b"rollbackCompatible", script)

    def test_ui_settings_template_library_and_personnel_bulk(self):
        status, result = self.json_request("/api/ui-settings")
        self.assertEqual(status, 200)
        self.assertTrue(result["settings"]["hide_empty_rows"])
        self.assertEqual(result["settings"]["shift_types"][0]["id"], "sabah")
        status, result = self.json_request("/api/ui-settings", "PUT", {
            "shortcuts": {"zoom-in": "Ctrl+Shift+Z", "jump": ""}, "density": "compact",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["settings"]["shortcuts"], {"zoom-in": "Ctrl+Shift+Z", "jump": ""})
        self.assertTrue(result["settings"]["hide_empty_rows"])
        status, history = self.json_request("/api/history?action=settings.table_display")
        self.assertEqual(status, 200)
        self.assertEqual(history["history"][0]["details"]["changes"], {
            "density": {"before": "comfortable", "after": "compact"},
        })
        status, result = self.json_request("/api/ui-settings", "PUT", {
            "shortcuts": {"zoom-in": "Ctrl+M", "zoom-out": "Ctrl+M"},
        })
        self.assertEqual(status, 400)
        self.assertIn("iki işleme", result["error"])
        self.assertEqual(self.json_request("/api/ui-settings", "PUT", {"bogus": 1})[0], 400)
        self.assertEqual(self.json_request("/api/ui-settings")[1]["settings"]["density"], "compact")

        import ui_settings
        settings = ui_settings.merged({})
        self.assertEqual(ui_settings.classify_shift("07:00", "15:00", settings), "sabah")
        self.assertEqual(ui_settings.classify_shift("16:00", "00:00", settings), "aksam")
        self.assertEqual(ui_settings.classify_shift("23:00", "07:00", settings), "gece")
        self.assertEqual(ui_settings.classify_shift("09:00", "13:00", settings), "yarim")

        item = {"name": "Kış düzeni", "kind": "schedule", "sheets": {"0": {"cells": {}, "hide_notes": False, "zoom": 70}}}
        status, result = self.json_request("/api/template-library", "PUT", {"items": [item]})
        self.assertEqual(status, 200, result)
        self.assertEqual(self.json_request("/api/template-library")[1]["items"][0]["name"], "Kış düzeni")
        status, result = self.json_request("/api/template-library", "PUT", {"items": [item, item]})
        self.assertEqual(status, 400)

        first, second = self.add_person("Liste Bir"), self.add_person("Liste İki")
        status, result = self.json_request("/api/personnel/bulk", "POST", {
            "ids": [first["id"], second["id"]], "action": "section", "value": "MARKET",
        })
        self.assertEqual((status, result["done"]), (200, [first["id"], second["id"]]))
        self.json_request("/api/personnel/bulk", "POST", {"ids": [second["id"]], "action": "deactivate"})
        overview = {item["name"]: item for item in self.json_request("/api/personnel-overview")[1]["people"]}
        self.assertEqual(overview["Liste Bir"]["home_section"], "MARKET")
        self.assertFalse(overview["Liste İki"]["active"])
        self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [{
            "row_id": "bulk-del", "employee_id": first["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-10-12": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }]})
        status, result = self.json_request("/api/personnel/bulk", "POST", {
            "ids": [first["id"], second["id"]], "action": "delete",
        })
        self.assertEqual((result["done"], result["blocked"]), ([second["id"]], [first["id"]]))
        self.assertEqual(self.json_request("/api/personnel/bulk", "POST", {"ids": [], "action": "delete"})[0], 400)

    def test_bulk_personnel_reports_per_person_failures_for_status_and_profile(self):
        first, second = self.add_person("Toplu Bir"), self.add_person("Toplu İki")
        missing = max(first["id"], second["id"]) + 1000
        ids = [first["id"], missing, second["id"]]
        batch_ids = []
        for action, value in (("deactivate", None), ("section", "MARKET")):
            status, result = self.json_request("/api/personnel/bulk", "POST",
                                               {"ids": ids, "action": action, "value": value})
            self.assertEqual(status, 200, result)
            self.assertEqual(result["done"], [first["id"], second["id"]])
            self.assertEqual(result["blocked"], [missing])
            self.assertIn("bulunamadı", result["errors"][str(missing)])
            history_action = "employee.status" if action == "deactivate" else "employee.profile"
            with Store(self.server.data_path) as store:
                events = store.change_history(action=history_action)[:2]
            self.assertEqual({event["details"]["employee_id"] for event in events}, {first["id"], second["id"]})
            self.assertEqual(len({event["details"]["batch_id"] for event in events}), 1)
            batch_ids.append(events[0]["details"]["batch_id"])
        self.assertNotEqual(batch_ids[0], batch_ids[1])
        people = {item["id"]: item for item in self.json_request("/api/personnel-overview")[1]["people"]}
        for person in (first, second):
            self.assertFalse(people[person["id"]]["active"])
            self.assertEqual(people[person["id"]]["home_section"], "MARKET")

    def test_bulk_history_group_survives_partial_failure(self):
        first, second = self.add_person("Toplu İlk"), self.add_person("Toplu Hata")
        original = Store.record_change

        def fail_second(store, action, summary, details=None):
            if action == "employee.status" and details["employee_id"] == second["id"]:
                raise sqlite3.OperationalError("history failed")
            return original(store, action, summary, details)

        with patch.object(Store, "record_change", fail_second):
            status, _ = self.json_request("/api/personnel/bulk", "POST", {
                "ids": [first["id"], second["id"]], "action": "deactivate",
            })
        self.assertEqual(status, 500)
        with Store(self.server.data_path) as store:
            people = {person["id"]: person for person in store.people()}
            self.assertFalse(people[first["id"]]["active"])
            self.assertTrue(people[second["id"]]["active"])
            events = store.change_history(action="employee.status")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["details"]["employee_id"], first["id"])
            self.assertRegex(events[0]["details"]["batch_id"], r"^[a-f0-9]{32}$")

    def test_bulk_delete_continues_if_blocked_person_disappears_before_preview(self):
        first, second = self.add_person("Önizleme Bir"), self.add_person("Önizleme İki")
        delete = Store.delete_person

        def delete_with_race(store, employee_id, *args, **kwargs):
            if employee_id == first["id"]:
                raise PermissionError("Kayıtlı veri var.")
            return delete(store, employee_id, *args, **kwargs)

        with patch.object(Store, "delete_person", delete_with_race), \
                patch.object(Store, "person_deletion_preview", side_effect=ValueError("Personel bulunamadı.")):
            status, result = self.json_request("/api/personnel/bulk", "POST",
                                               {"ids": [first["id"], second["id"]], "action": "delete"})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["done"], [second["id"]])
        self.assertEqual(result["blocked"], [first["id"]])
        self.assertEqual(result["errors"][str(first["id"])], "Personel bulunamadı.")
        self.assertNotIn(str(first["id"]), result["previews"])
        people = {item["id"] for item in self.json_request("/api/personnel-overview")[1]["people"]}
        self.assertIn(first["id"], people)
        self.assertNotIn(second["id"], people)

    def test_task_points_manager_api_rejects_viewer_and_preserves_schedule(self):
        person = self.add_person("Görev Noktası Personeli")
        day, month = "2026-10-12", "2026-10"
        status, _ = self.json_request("/api/schedule", "PUT", {"month": month, "revision": "", "entries": [{
            "row_id": "point-person", "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {day: {"kind": "work", "start": "08:00", "end": "17:00"}},
        }]})
        self.assertEqual(status, 200)
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        self.assertEqual(self.cookie_request("/api/users", "PUT", {
            "username": "İzleyici", "password": "gizli123", "role": "viewer",
        }, cookie=admin)[0], 200)
        _, _, viewer = self.cookie_request("/api/auth/login", "POST",
                                           {"username": "İzleyici", "password": "gizli123"})
        route = "/api/operations/task-points"
        query = f"{route}?month={month}&date={day}"
        create = {"month": month, "action": "create", "name": "Kasa", "section": "MARKET"}
        self.assertEqual(self.cookie_request(query, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(route, "POST", create, cookie=viewer)[0], 403)
        status, point, _ = self.cookie_request(route, "POST", create, cookie=admin)
        self.assertEqual(status, 201, point)
        status, before, _ = self.cookie_request(query, cookie=admin)
        self.assertEqual(status, 200, before)
        assignment = {"month": month, "action": "assign", "date": day, "point_id": point["point"]["id"],
                      "employee_id": person["id"], "start": "09:00", "end": "10:00",
                      "revisions": before["revisions"]}
        self.assertEqual(self.cookie_request(route, "POST", assignment, cookie=viewer)[0], 403)
        status, result, _ = self.cookie_request(route, "POST", assignment, cookie=admin)
        self.assertEqual(status, 201, result)
        status, after, _ = self.cookie_request(query, cookie=admin)
        self.assertEqual(status, 200, after)
        self.assertEqual(after["items"][0]["id"], result["item"]["id"])
        self.assertEqual(after["revisions"], before["revisions"])
        coverage = {"month": month, "action": "coverage", "date": day, "point_id": point["point"]["id"],
                    "start": "08:00", "end": "10:00"}
        self.assertEqual(self.cookie_request(route, "POST", coverage, cookie=viewer)[0], 403)
        status, preview, _ = self.cookie_request(route, "POST", coverage, cookie=admin)
        self.assertEqual(status, 200, preview)
        self.assertEqual([row["status"] for row in preview["rows"]], ["existing_gap", "covered"])
        outage = {**coverage, "action": "equipment-outage", "start": "09:30"}
        self.assertEqual(self.cookie_request(route, "POST", outage, cookie=viewer)[0], 403)
        status, preview, _ = self.cookie_request(route, "POST", outage, cookie=admin)
        self.assertEqual(status, 200, preview)
        self.assertEqual([(item["start"], item["end"]) for item in preview["affected"]], [("09:30", "10:00")])
        self.assertEqual(self.cookie_request(query, cookie=admin)[1]["items"], after["items"])
        status, second_point, _ = self.cookie_request(route, "POST", {**create, "name": "Reyon"}, cookie=admin)
        self.assertEqual(status, 201, second_point)
        rotation = {"month": month, "action": "rotation-preview", "date": day,
                    "first_id": point["point"]["id"], "second_id": second_point["point"]["id"],
                    "start": "08:00", "switch": "09:00", "end": "10:00",
                    "first_skill": "", "second_skill": "Kasa"}
        self.assertEqual(self.cookie_request(route, "POST", rotation, cookie=viewer)[0], 403)
        status, preview, _ = self.cookie_request(route, "POST", rotation, cookie=admin)
        self.assertEqual(status, 200, preview)
        self.assertFalse(preview["candidates"][0]["eligible"])
        self.assertTrue(any("kayıtlı görev var" in reason for reason in preview["candidates"][0]["reasons"]))
        self.assertTrue(any("yetkinliği kayıtlı değil" in reason for reason in preview["candidates"][0]["reasons"]))
        self.assertEqual(self.cookie_request(query, cookie=admin)[1]["items"], after["items"])
        activity = {"month": month, "date": day, "section": "MARKET", "kind": "break",
                    "start": "09:15", "end": "09:30", "employee_id": person["id"],
                    "recipient_id": None, "protect_task_coverage": True}
        self.assertEqual(self.cookie_request("/api/operations/shift-activities", "POST", activity, cookie=viewer)[0], 403)
        status, result, _ = self.cookie_request("/api/operations/shift-activities", "POST", activity, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("yeni personel boşluğu", result["error"])
        status, activities, _ = self.cookie_request(
            f"/api/operations/shift-activities?month={month}&date={day}", cookie=admin)
        self.assertEqual(status, 200, activities)
        self.assertEqual(activities["items"], [])
        training = {"month": month, "date": day, "section": "MARKET", "action": "training-preview",
                    "start": "09:15", "end": "09:30", "employee_id": person["id"]}
        self.assertEqual(self.cookie_request("/api/operations/shift-activities", "POST", training, cookie=viewer)[0], 403)
        status, preview, _ = self.cookie_request("/api/operations/shift-activities", "POST", training, cookie=admin)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["task_conflicts"][0]["point"], "Kasa")
        self.assertEqual([(row["before"], row["during"]) for row in preview["point_coverage"]],
                         [("covered", "break_gap")])
        training_save = {**training, "action": "training-plan-save", "title": "Kasa eğitimi",
                         "preview_fingerprint": preview["preview_fingerprint"]}
        self.assertEqual(self.cookie_request(
            "/api/operations/shift-activities", "POST", training_save, cookie=viewer)[0], 403)
        status, saved_training, _ = self.cookie_request(
            "/api/operations/shift-activities", "POST", training_save, cookie=admin)
        self.assertEqual(status, 201, saved_training)
        training_cancel = {"action": "training-plan-cancel", "id": saved_training["plan"]["id"]}
        self.assertEqual(self.cookie_request(
            "/api/operations/shift-activities", "POST", training_cancel, cookie=viewer)[0], 403)
        status, cancelled_training, _ = self.cookie_request(
            "/api/operations/shift-activities", "POST", training_cancel, cookie=admin)
        self.assertEqual(status, 200, cancelled_training)
        self.assertEqual(cancelled_training["training_plans"][0]["status"], "cancelled")
        self.assertEqual(self.cookie_request(
            f"/api/operations/shift-activities?month={month}&date={day}", cookie=admin)[1]["items"], [])
        distribution = {"month": month, "date": day, "section": "MARKET",
                        "action": "break-distribution-preview", "employee_ids": [person["id"]],
                        "start": "09:15", "end": "09:30", "duration": 15}
        self.assertEqual(self.cookie_request("/api/operations/shift-activities", "POST", distribution, cookie=viewer)[0], 403)
        status, preview, _ = self.cookie_request("/api/operations/shift-activities", "POST", distribution, cookie=admin)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["proposals"], [])
        self.assertEqual(self.cookie_request(
            f"/api/operations/shift-activities?month={month}&date={day}", cookie=admin)[1]["items"], [])
        wage = {"month": month, "action": "wage-comparison",
                "rates": {str(person["id"]): {"basis": "hourly", "amount": 100}},
                "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 2,
                "change_percent": 10}
        with Store(self.server.data_path) as store:
            history = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
            profile = store.employee_profile(person["id"])
        self.assertEqual(self.cookie_request("/api/operations/cost", "POST", wage, cookie=viewer)[0], 403)
        status, comparison, _ = self.cookie_request("/api/operations/cost", "POST", wage, cookie=admin)
        self.assertEqual(status, 200, comparison)
        self.assertGreater(comparison["difference"], 0)
        budget = {key: value for key, value in wage.items() if key != "change_percent"}
        budget.update(action="budget-comparison", budget=0)
        self.assertEqual(self.cookie_request("/api/operations/cost", "POST", budget, cookie=viewer)[0], 403)
        status, comparison, _ = self.cookie_request("/api/operations/cost", "POST", budget, cookie=admin)
        self.assertEqual(status, 200, comparison)
        self.assertTrue(comparison["comparable"])
        self.assertGreater(comparison["difference"], 0)
        self.assertEqual(self.cookie_request("/api/operations/cost", "POST", {**budget, "extra": 1}, cookie=admin)[0], 400)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
            self.assertEqual(store.employee_profile(person["id"]), profile)

    def test_task_points_account_change_rejected_inside_write(self):
        import task_points
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        original = task_points.create_point

        def changed_before_create(store, name, section, authorize=None):
            store.save_user("Yönetici", "yeni-gizli123", "admin")
            return original(store, name, section, authorize=authorize)

        with patch.object(task_points, "create_point", changed_before_create):
            status, result, _ = self.cookie_request("/api/operations/task-points", "POST", {
                "month": "2026-10", "action": "create", "name": "Kasa", "section": "MARKET",
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(task_points.list_day(store, "2026-10-12")["points"], [])

    def test_shift_activity_account_change_rejected_inside_write(self):
        import operations
        person = self.add_person("Mola Personeli")
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        original = operations.save_shift_activity

        def changed_before_save(store, payload, authorize=None):
            store.save_user("Yönetici", "yeni-gizli123", "admin")
            return original(store, payload, authorize=authorize)

        with patch.object(operations, "save_shift_activity", changed_before_save):
            status, result, _ = self.cookie_request("/api/operations/shift-activities", "POST", {
                "month": "2026-10", "date": "2026-10-12", "section": "MARKET", "kind": "break",
                "start": "09:00", "end": "09:15", "employee_id": person["id"],
                "recipient_id": None, "protect_task_coverage": True,
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("shift_activities", {}), {})

    def test_open_shift_manager_api_rejects_viewer_and_applies_only_volunteer(self):
        import open_shifts
        import operations
        person = self.add_person("Açık Vardiya Personeli")
        day = (date.today() + timedelta(days=10)).isoformat()
        month = day[:7]
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        self.assertEqual(self.cookie_request("/api/users", "PUT", {
            "username": "İzleyici", "password": "gizli123", "role": "viewer",
        }, cookie=admin)[0], 200)
        _, _, viewer = self.cookie_request("/api/auth/login", "POST",
                                           {"username": "İzleyici", "password": "gizli123"})
        route = "/api/operations/open-shifts"
        create = {"month": month, "action": "create", "date": day,
                  "section": "MARKET", "start": "09:00", "end": "17:00"}
        self.assertEqual(self.cookie_request(route, "POST", create, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request(route + "?month=" + month, cookie=viewer)[0], 403)
        candidate_query = {**create, "action": "candidates"}
        self.assertEqual(self.cookie_request(route, "POST", candidate_query, cookie=viewer)[0], 403)
        with Store(self.server.data_path) as store:
            store.save_planning_settings({
                "daily_limit": 0, "skill_requirements": [{"section": "MARKET", "skill": "Forklift"}],
            })
            store.save_employee_profile(person["id"], {"skills": ["Forklift"]})
            unqualified = store.add_person("Açık Vardiya Yetkinliksiz")
            preference_only = store.add_person("Açık Vardiya Tercihli")
            store.save_employee_profile(preference_only["id"], {"skills": ["Forklift"]})
            hard_unavailable = store.add_person("Açık Vardiya Kesin Kısıtlı")
            conflicted = store.add_person("Açık Vardiya Çakışmalı")
            for employee_id, preference in ((preference_only["id"], True), (hard_unavailable["id"], False)):
                with store.connection:
                    operations.save_availability(store.connection, {
                        "employee_id": employee_id, "start_date": day, "end_date": day,
                        "unavailable_weekdays": [date.fromisoformat(day).weekday()],
                        "preference": preference,
                    }, store.people())
            store.save_schedule_month(month, [{
                "row_id": "candidate-conflict", "employee_id": conflicted["id"], "section": "MARKET",
                "slot": 1, "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
            }], "")
        status, pool, _ = self.cookie_request(route, "POST", candidate_query, cookie=admin)
        self.assertEqual(status, 200, pool)
        suggestions = {item["employee_id"]: item for item in pool["candidates"]}
        self.assertTrue(suggestions[person["id"]]["eligible"])
        self.assertFalse(suggestions[unqualified["id"]]["eligible"])
        self.assertTrue(any("yetkinlik" in reason.lower() for reason in suggestions[unqualified["id"]]["reasons"]))
        self.assertTrue(suggestions[preference_only["id"]]["eligible"])
        self.assertTrue(any(day in warning for warning in suggestions[preference_only["id"]]["advisories"]))
        self.assertFalse(suggestions[hard_unavailable["id"]]["eligible"])
        self.assertTrue(any(day in reason for reason in suggestions[hard_unavailable["id"]]["reasons"]))
        self.assertFalse(suggestions[conflicted["id"]]["eligible"])
        self.assertTrue(any("çakış" in reason.lower() for reason in suggestions[conflicted["id"]]["reasons"]))
        self.assertIn("Bölüm için gereken yetkinlikler", pool["checked_rules"])
        with Store(self.server.data_path) as store:
            self.assertEqual(open_shifts.manager_offers(store, month), [])
        status, result, _ = self.cookie_request(route, "POST", create, cookie=admin)
        self.assertEqual(status, 201, result)
        identifier = result["item"]["id"]
        with Store(self.server.data_path) as store:
            store.connection.execute("BEGIN IMMEDIATE")
            with store.connection:
                open_shifts.respond(store, person["id"], identifier, "volunteer")
        status, listing, _ = self.cookie_request(route + "?month=" + month, cookie=admin)
        self.assertEqual(status, 200, listing)
        applicant = listing["items"][0]["applicants"][0]
        payload = {"month": month, "action": "approve", "id": identifier,
                   "employee_id": person["id"], "revision": listing["revision"],
                   "advisories": applicant["advisories"]}
        self.assertEqual(self.cookie_request(route, "POST", payload, cookie=viewer)[0], 403)
        status, result, _ = self.cookie_request(route, "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual(self.cookie_request(route, "POST", payload, cookie=admin)[0], 400)
        with Store(self.server.data_path) as store:
            assigned = next(row for row in store.schedule_month(month)["entries"]
                            if row["employee_id"] == person["id"])
            self.assertEqual(assigned["days"][day]["start"], "09:00")
            self.assertFalse(store._setting("published_plans", {}).get(month))

    def test_open_shift_manager_account_change_rejected_inside_write(self):
        import open_shifts
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        day = (date.today() + timedelta(days=10)).isoformat()
        original = open_shifts.create

        def changed_before_create(store, fields, authorize=None):
            store.save_user("Yönetici", "yeni-gizli123", "admin")
            return original(store, fields, authorize=authorize)

        with patch.object(open_shifts, "create", changed_before_create):
            status, result, _ = self.cookie_request("/api/operations/open-shifts", "POST", {
                "month": day[:7], "action": "create", "date": day,
                "section": "MARKET", "start": "09:00", "end": "17:00",
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(open_shifts.manager_offers(store, day[:7]), [])

    def test_midnight_end_accepts_24_00_and_exports_as_24_hours(self):
        person = self.add_person("Gece Yarısı")
        status, saved = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [{
            "row_id": "midnight", "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-10-12": {"kind": "work", "start": "16:00", "end": "24:00", "shift_type": "aksam"}},
        }]})
        self.assertEqual(status, 200, saved)
        day = self.json_request("/api/schedule?month=2026-10")[1]["entries"][0]["days"]["2026-10-12"]
        self.assertEqual((day["end"], day["shift_type"]), ("00:00", "aksam"))
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        from datetime import datetime, timedelta
        workbook = load_workbook(BytesIO(body))
        midnight = [cell for ws in workbook.worksheets for row in ws.iter_rows() for cell in row
                    if cell.number_format == "[hh]:mm" and cell.value in (1, timedelta(days=1), datetime(1899, 12, 31))]
        self.assertTrue(midnight, "24:00 bitiş hücresi [hh]:mm biçiminde 1 gün olarak yazılmalı")
        status, entries = self.json_request("/api/quick-entries", "PUT", {"entries": [
            {"id": "preset-weekly-off", "preset": "weekly-off", "label": "Hafta tatili", "code": "H",
             "start": "", "end": "", "hidden": True},
            {"id": "evening", "label": "Akşam", "code": "X", "start": "16:00", "end": "24:00", "shift_type": "aksam"},
        ]})
        self.assertEqual(status, 200, entries)
        self.assertTrue(entries["entries"][0]["hidden"])
        self.assertEqual(entries["entries"][1]["end"], "00:00")

    def test_min_staffing_and_warning_rules_hide_without_blocking(self):
        person = self.add_person("Kadro Bir")
        days = {f"2026-10-{day:02d}": {"kind": "work", "start": "09:00", "end": "17:00"} for day in range(1, 32)}
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [{
            "row_id": "staff-1", "employee_id": person["id"], "section": "MARKET", "slot": 1, "days": days,
        }]})
        self.assertEqual(status, 200)
        status, settings = self.json_request("/api/compliance-settings", "PUT", {"min_staffing": {"MARKET": 2, "TEMİZLİK": 0}})
        self.assertEqual(status, 200, settings)
        self.assertEqual(settings["min_staffing"], {"MARKET": 2})
        self.assertEqual(settings["legal_rest_hours"], 11.0)
        status, settings = self.json_request("/api/compliance-settings", "PUT", {"legal_rest_hours": 10})
        self.assertEqual(settings["min_staffing"], {"MARKET": 2}, "diğer ayarı kaydetmek asgari kadroyu silmemeli")
        self.assertEqual(self.json_request("/api/compliance-settings", "PUT", {"min_staffing": {"MARKET": 120}})[0], 400)

        report = self.json_request("/api/reports/check?month=2026-10")[1]
        staffing = [item for item in report["items"] if item["type"] == "min_staffing"]
        self.assertEqual(len(staffing), 31)
        self.assertEqual(staffing[0]["name"], "MARKET")
        self.assertIn("1 çalışan; asgari kadro 2", staffing[0]["message"])
        self.assertEqual(report["ignored"], 0)
        before = report["counts"]["warning"]

        status, rules = self.json_request("/api/warning-rules/ignore", "POST", {"scope": "once", "item": staffing[0]})
        self.assertEqual(status, 200, rules)
        report = self.json_request("/api/reports/check?month=2026-10")[1]
        self.assertEqual((report["ignored"], report["counts"]["warning"]), (1, before - 1))
        self.json_request("/api/warning-rules/ignore", "POST", {"scope": "type", "item": staffing[1]})
        report = self.json_request("/api/reports/check?month=2026-10")[1]
        self.assertFalse([item for item in report["items"] if item["type"] == "min_staffing"])
        self.assertEqual(report["ignored"], 31)
        self.assertEqual(report["counts"]["warning"], before - 31)
        self.assertEqual(self.json_request("/api/warning-rules/ignore", "POST", {"scope": "forever", "item": staffing[0]})[0], 400)
        self.assertEqual(self.json_request("/api/warning-rules/ignore", "POST", {"scope": "once", "item": {}})[0], 400)
        # Uyarı kaydı engellemez: aynı plan yeniden kaydedilebilir.
        revision = self.json_request("/api/schedule?month=2026-10")[1]["revision"]
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": revision, "entries": [{
            "row_id": "staff-1", "employee_id": person["id"], "section": "MARKET", "slot": 1, "days": days,
        }]})
        self.assertEqual(status, 200)
        status, rules = self.json_request("/api/warning-rules", "PUT", {"once": [], "person": [], "type": []})
        self.assertEqual((status, rules["rules"]["type"]), (200, []))
        self.assertEqual(self.json_request("/api/reports/check?month=2026-10")[1]["ignored"], 0)

    def test_time_window_min_staffing_counts_concurrent_workers_and_overnight_shifts(self):
        first, second, third = (
            self.add_person("Saatli Kadro 1"),
            self.add_person("Saatli Kadro 2"),
            self.add_person("Saatli Kadro 3"),
        )
        work = lambda start, end: {"kind": "work", "start": start, "end": end}
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-09", "revision": "", "entries": [{
            "row_id": "night-before", "employee_id": first["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-09-30": work("22:00", "02:00")},
        }]})
        self.assertEqual(status, 200)
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [
            {"row_id": "early", "employee_id": first["id"], "section": "MARKET", "slot": 1,
             "days": {"2026-10-05": work("08:00", "16:00")}},
            {"row_id": "mid", "employee_id": second["id"], "section": "MARKET", "slot": 2,
             "days": {"2026-10-05": work("09:00", "12:00"), "2026-10-01": work("00:00", "04:00")}},
            {"row_id": "late", "employee_id": third["id"], "section": "MARKET", "slot": 3,
             "days": {"2026-10-05": work("13:00", "16:00")}},
        ]})
        self.assertEqual(status, 200)
        status, settings = self.json_request("/api/compliance-settings", "PUT", {"min_staffing_windows": [
            {"section": "MARKET", "start": "00:00", "end": "02:00", "minimum": 2},
            {"section": "MARKET", "start": "09:00", "end": "12:00", "minimum": 2},
            {"section": "MARKET", "start": "12:00", "end": "16:00", "minimum": 2},
        ]})
        self.assertEqual(status, 200, settings)
        self.assertEqual(settings["min_staffing_windows"][0]["end"], "02:00")
        self.assertEqual(self.json_request("/api/compliance-settings", "PUT", {"min_staffing_windows": [
            {"section": "MARKET", "start": "09:00", "end": "13:00", "minimum": 2},
            {"section": "MARKET", "start": "12:00", "end": "16:00", "minimum": 2},
        ]})[0], 400)
        report = self.json_request("/api/reports/check?month=2026-10")[1]
        staffing = [item for item in report["items"] if item["type"] == "min_staffing"]
        overnight = [item for item in staffing if item["date"] == "2026-10-01" and "00:00–02:00" in item["message"]]
        self.assertEqual(overnight, [], "the prior day's overnight shift covers the 00:00-02:00 window")
        gap = [item for item in staffing if item["date"] == "2026-10-05" and "12:00–13:00" in item["message"]]
        self.assertEqual(len(gap), 1)
        self.assertIn("en düşük sayı 1", gap[0]["message"])

    def test_correction_decisions_recheck_authorization_and_backup(self):
        import attendance_corrections
        employee = self.add_person("Puantaj Personeli")["id"]
        with Store(self.server.data_path) as store:
            with store.connection:
                store.connection.execute(
                    "INSERT INTO attendance_corrections VALUES (?,?,?,?,?,?,?,?,?,'pending',NULL,NULL)",
                    ("pending", "2026-10", "2026-10-12", employee, "R", "Eski talep", "x", "Test", "2026-10-01"))
            before = store.attendance_month("2026-10")
            for approve in (True, False):
                payload = {"month": "2026-10", "id": "pending", "approve": approve}
                with self.subTest(approve=approve):
                    with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                        with self.assertRaisesRegex(OSError, "yedek hatası"):
                            attendance_corrections.decide(None, store, payload)
                    authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
                    with patch.object(store, "_backup_before_change") as backup:
                        with self.assertRaisesRegex(ValueError, "yetki değişti"):
                            attendance_corrections.decide(None, store, payload, authorize=authorization)
                        backup.assert_called_once()
                    self.assertEqual(authorization.call_count, 2)
                    self.assertEqual(store.attendance_month("2026-10"), before)
                    self.assertEqual(store.connection.execute(
                        "SELECT status FROM attendance_corrections WHERE id='pending'").fetchone()[0], "pending")

    def test_attendance_correction_rejects_unsafe_person_ids_but_allows_rejection(self):
        from storage import Store
        route = "/api/attendance/corrections"
        month, day = "2026-10", "2026-10-12"
        before = self.json_request(f"/api/attendance?month={month}")[1]["overrides"]
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(employee_id=unsafe):
                status, result = self.json_request(f"{route}?month={month}&date={day}&employee_id={unsafe}")
                self.assertEqual(status, 400, result)
                self.assertIn("güvenle okunamıyor", result["error"])
                status, result = self.json_request(route, "POST", {
                    "month": month, "date": day, "employee_id": unsafe, "code": "R",
                    "reason": "Kaynak kontrolü", "fingerprint": "x"})
                self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store, store.connection:
            store.connection.execute(
                "INSERT INTO attendance_corrections VALUES (?,?,?,?,?,?,?,?,?,'pending',NULL,NULL)",
                ("legacy", month, day, 2**53, "R", "Eski talep", "x", "Test", "2026-10-01"))
        status, result = self.json_request(route, "PUT", {"month": month, "id": "legacy", "approve": True})
        self.assertEqual(status, 400, result)
        self.assertIn("güvenle okunamıyor", result["error"])
        self.assertEqual(self.json_request(f"/api/attendance?month={month}")[1]["overrides"], before)
        self.assertEqual(self.json_request(route, "PUT", {"month": month, "id": "legacy", "approve": False})[0], 200)

    def test_attendance_correction_approves_only_one_cell_and_respects_period_lock(self):
        employee = self.add_person("Düzeltme Personeli")["id"]
        month, day, second = "2026-10", "2026-10-12", "2026-10-13"
        route = "/api/attendance/corrections"
        attendance = f"/api/attendance?month={month}"
        initial = {day: {str(employee): "X"}, second: {str(employee): "H"}}
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": initial, "deductions": {str(employee): 12},
        })
        self.assertEqual(status, 200, saved)
        status, preview = self.json_request(f"{route}?month={month}&date={day}&employee_id={employee}")
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["code"], "X")
        status, proposed_preview = self.json_request(
            f"{route}?month={month}&date={day}&employee_id={employee}&code=R"
        )
        self.assertEqual(status, 200, proposed_preview)
        self.assertEqual(proposed_preview["monthly_code_totals"], {
            "before": {"H": 1, "X": 1}, "after": {"H": 1, "R": 1},
        })
        self.assertEqual(proposed_preview["fingerprint"], preview["fingerprint"])
        self.assertEqual(self.json_request(attendance)[1]["overrides"], initial)
        status, created = self.json_request(route, "POST", {
            "month": month, "date": day, "employee_id": employee, "code": "R",
            "reason": "Kaynak karşılaştırıldı", "fingerprint": proposed_preview["fingerprint"],
        })
        self.assertEqual(status, 201, created)
        self.assertEqual(self.json_request(attendance)[1]["overrides"], initial)
        decision = {"month": month, "id": created["id"], "approve": True}
        from storage import Store
        with Store(self.server.data_path) as store:
            store.set_period_locked(month, True)
        self.assertEqual(self.json_request(route, "PUT", decision)[0], 400)
        with Store(self.server.data_path) as store:
            store.set_period_locked(month, False)
        self.assertEqual(self.json_request(route, "PUT", decision)[0], 200)
        with Store(self.server.data_path) as store:
            details = json.loads(store.connection.execute(
                "SELECT details FROM change_history WHERE action='attendance.correction_approve' ORDER BY id DESC"
            ).fetchone()[0])
            self.assertEqual((details["previous_status"], details["status"]), ("pending", "approved"))
            self.assertNotIn("reason", details)
        actual = self.json_request(attendance)[1]
        self.assertEqual(actual["overrides"], {**initial, day: {str(employee): "R"}})
        self.assertEqual(actual["deductions"], {str(employee): 12})
        self.assertEqual(self.json_request(route, "PUT", decision)[0], 400)

    def test_attendance_correction_marks_ambiguous_pdks_names_without_assigning_punches(self):
        from storage import Store

        first = self.add_person("Ipek Kaya")["id"]
        second = self.add_person("İpek Kaya")["id"]
        month, day = "2026-10", "2026-10-12"
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": {day: {str(first): "X"}},
        })[0], 200)
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {month: {"records": [{
                "name": "Ipek Kaya", "date": day, "in": "08:00", "out": "16:00",
            }]}})
        status, evidence = self.json_request(
            f"/api/attendance/corrections?month={month}&date={day}&employee_id={first}",
        )
        self.assertEqual(status, 200, evidence)
        self.assertTrue(evidence["ambiguous"])
        self.assertEqual(evidence["punches"], [])
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {month: {"records": [
                {"employee_id": first, "name": "Ipek Kaya", "date": day, "in": "08:00", "out": "16:00"},
                {"employee_id": second, "name": "İpek Kaya", "date": day, "in": "09:00", "out": "17:00"},
            ]}})
        status, evidence = self.json_request(
            f"/api/attendance/corrections?month={month}&date={day}&employee_id={first}",
        )
        self.assertEqual(status, 200, evidence)
        self.assertFalse(evidence["ambiguous"])
        self.assertEqual(evidence["punches"], [{"in": "08:00", "out": "16:00"}])

    def test_dated_overtime_rule_preserves_prior_month_and_requires_fresh_preview(self):
        from datetime import date
        from analytics import shift_month

        old_month = date.today().strftime("%Y-%m")
        new_month = shift_month(old_month, 1)
        route = "/api/overtime-settings/transition"
        baseline = self.json_request(f"/api/overtime-settings?month={old_month}")[1]
        payload = {"month": new_month, "settings": {**baseline, "daily_limit_hours": 7}}
        self.assertEqual(self.json_request(route, "POST", {**payload, "month": old_month})[0], 400)
        status, preview = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200, preview)
        self.assertEqual(self.json_request(f"/api/overtime-settings?month={new_month}")[1], baseline)
        self.add_person("Geçiş Personeli")
        self.assertEqual(self.json_request(route, "PUT", {**payload, "preview": preview["preview"]})[0], 400)
        status, fresh = self.json_request(route, "POST", payload)
        self.assertEqual(status, 200, fresh)
        with patch.object(Store, "record_change", side_effect=sqlite3.OperationalError("history failed")):
            self.assertEqual(self.json_request(route, "PUT", {**payload, "preview": fresh["preview"]})[0], 500)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("overtime_rule_versions", {}), {})
            self.assertEqual(store.change_history(action="settings.overtime_transition"), [])
        self.assertEqual(self.json_request(route, "PUT", {**payload, "preview": fresh["preview"]})[0], 200)
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.overtime_transition")
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["details"]["effective_date"], f"{new_month}-01")
            self.assertEqual(history[0]["details"]["before"], baseline)
            self.assertEqual(history[0]["details"]["after"], payload["settings"])
        for month, hours in ((old_month, baseline["daily_limit_hours"]), (new_month, 7)):
            self.assertEqual(self.json_request(f"/api/attendance?month={month}")[1]["overtime_settings"]["daily_limit_hours"], hours)
        self.assertEqual(self.json_request("/api/overtime-settings", "PUT", baseline)[0], 400)

    def test_dated_overtime_rejects_unreadable_previous_settings_without_writing(self):
        from datetime import date
        from analytics import shift_month

        month = shift_month(date.today().strftime("%Y-%m"), 1)
        settings = self.json_request("/api/overtime-settings")[1]
        payload = {"month": month, "settings": {**settings, "daily_limit_hours": 7}}
        status, preview = self.json_request("/api/overtime-settings/transition", "POST", payload)
        self.assertEqual(status, 200, preview)
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("overtime_settings", "geçersiz")
        for method, request in (("POST", payload), ("PUT", {**payload, "preview": preview["preview"]})):
            status, result = self.json_request("/api/overtime-settings/transition", method, request)
            self.assertEqual(status, 400, result)
            self.assertIn("Önceki fazla mesai", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("overtime_settings", None), "geçersiz")
            self.assertEqual(store._setting("overtime_rule_versions", {}), {})
            self.assertEqual(store.change_history(action="settings.overtime_transition"), [])

        for versions in ([], {"geçersiz": settings}, {date.today().strftime("%Y-%m"): "geçersiz"}):
            with self.subTest(versions=versions):
                with Store(self.server.data_path) as store, store.connection:
                    store._write_setting("overtime_settings", settings)
                    store._write_setting("overtime_rule_versions", versions)
                status, result = self.json_request("/api/overtime-settings/transition", "POST", payload)
                self.assertEqual(status, 400, result)
                self.assertIn("Önceki fazla mesai", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store._setting("overtime_rule_versions", {}), versions)
                    self.assertEqual(store.change_history(action="settings.overtime_transition"), [])

    def test_protected_schedule_cell_rejects_direct_write_and_is_skipped_in_bulk(self):
        employee = self.add_person("Korunan Personel")["id"]
        month, day, other_day = "2026-10", "2026-10-12", "2026-10-13"
        row = {"row_id": "protected-row", "employee_id": employee, "section": "MARKET", "slot": 1}
        work = {"kind": "work", "start": "08:00", "end": "16:00"}
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": [{**row, "days": {day: work}}], "revision": "",
        })
        self.assertEqual(status, 200, saved)
        route = "/api/schedule/protection"
        protection = {"month": month, "row_id": row["row_id"], "date": day,
                      "revision": saved["revision"], "protected": True,
                      "reason": "Personel talebiyle kesinleşti"}
        self.assertEqual(self.json_request(route, "PUT", protection)[0], 200)
        _, protection_list = self.json_request(f"{route}?month={month}")
        self.assertEqual([(item["reason"], item["protected_by"]) for item in protection_list["cells"]],
                         [("Personel talebiyle kesinleşti", "Yerel kullanıcı")])
        proposed = [{**row, "days": {other_day: work}}]
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": proposed, "revision": saved["revision"],
        })[0], 409)
        status, preview = self.json_request("/api/schedule/bulk-check", "POST", {
            "month": month, "months": {
                "2026-09": {"revision": "", "entries": []},
                month: {"revision": saved["revision"], "entries": proposed},
                "2026-11": {"revision": "", "entries": []},
            },
        })
        self.assertEqual(status, 200, preview)
        self.assertEqual([item["day"] for item in preview["skipped"]], [day])
        self.assertEqual(set(preview["months"][month]["entries"][0]["days"]), {day, other_day})
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": month, **preview["months"][month],
        })[0], 200)
        revision = self.json_request(f"/api/schedule?month={month}")[1]["revision"]
        self.assertEqual(self.json_request(route, "PUT", {**protection, "protected": False})[0], 400)
        self.assertEqual(self.json_request(route, "PUT", {
            **protection, "protected": False, "revision": revision,
        })[0], 200)
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": proposed, "revision": revision,
        })[0], 200)

    def test_schedule_protection_requires_backup_and_rechecks_authorization(self):
        employee = self.add_person("Koruma testi")["id"]
        month, day = "2026-10", "2026-10-12"
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": [{
                "row_id": "protection-test", "employee_id": employee, "section": "MARKET",
                "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
            }], "revision": "",
        })
        self.assertEqual(status, 200, saved)
        route = "/api/schedule/protection"
        payload = {"month": month, "row_id": "protection-test", "date": day,
                   "revision": saved["revision"], "protected": True, "reason": "Kesinleşen vardiya"}
        for protected in (True, False):
            payload["protected"] = protected
            with Store(self.server.data_path) as store:
                before = store.connection.execute("SELECT COUNT(*) FROM schedule_protection").fetchone()[0]
                history_before = len(store.change_history(action="schedule.protect")) + len(
                    store.change_history(action="schedule.unprotect"))
            with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                self.assertEqual(self.json_request(route, "PUT", payload)[0], 500)
            authorization = Mock(side_effect=[None, PermissionError("Oturum artık geçerli değil")])
            with patch("operations._manager_authorizer", return_value=authorization):
                with patch.object(Store, "_backup_before_change"):
                    self.assertEqual(self.json_request(route, "PUT", payload)[0], 403)
            self.assertEqual(authorization.call_count, 2)
            with Store(self.server.data_path) as store:
                self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM schedule_protection").fetchone()[0], before)
                self.assertEqual(len(store.change_history(action="schedule.protect")) + len(
                    store.change_history(action="schedule.unprotect")), history_before)
            status, result = self.json_request(route, "PUT", payload)
            self.assertEqual(status, 200, result)
            self.assertEqual(len(result["cells"]), int(protected))

    def test_schedule_protection_rejects_manager_revoked_during_backup(self):
        employee = self.add_person("Oturum testi")["id"]
        month, day = "2026-10", "2026-10-12"
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": [{
                "row_id": "session-test", "employee_id": employee, "section": "MARKET",
                "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
            }], "revision": "",
        })
        self.assertEqual(status, 200, saved)
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        payload = {"month": month, "row_id": "session-test", "date": day,
                   "revision": saved["revision"], "protected": True, "reason": "Kesinleşen vardiya"}
        original_backup = Store._backup_before_change
        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()
        with patch.object(Store, "_backup_before_change", backup_then_revoke):
            status, result, _ = self.cookie_request("/api/schedule/protection", "PUT", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu artık geçerli değil", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM schedule_protection").fetchone()[0], 0)
            self.assertEqual(store.change_history(action="schedule.protect"), [])
        status, _, admin = self.cookie_request("/api/auth/login", "POST", {
            "username": "Admin", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/schedule/protection", "PUT", payload, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual(len(result["cells"]), 1)

    def test_existing_schedule_protection_rows_migrate_with_explicit_unknown_metadata(self):
        import schedule_protection
        from storage import Store

        path = Path(self.temp.name) / "legacy-protection.sqlite3"
        connection = sqlite3.connect(path)
        connection.execute(
            "CREATE TABLE schedule_protection (month TEXT NOT NULL, row_id TEXT NOT NULL, day TEXT NOT NULL, "
            "employee_id INTEGER NOT NULL, section TEXT NOT NULL, protected_at TEXT NOT NULL, "
            "PRIMARY KEY(month,row_id,day))"
        )
        connection.execute(
            "INSERT INTO schedule_protection VALUES ('2026-10','legacy-row','2026-10-12',1,'MARKET','2026-10-01')"
        )
        connection.commit()
        connection.close()

        with Store(path) as store:
            cell = schedule_protection.locks(store, "2026-10")[0]
            self.assertEqual((cell["reason"], cell["protected_by"]), ("", ""))

    def test_both_publish_endpoints_require_matching_retention_consent(self):
        person = self.add_person("Yayın Personeli")
        month = "2026-10"
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": [{
                "row_id": "publish", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}},
            }], "revision": "",
        })
        self.assertEqual(status, 200, saved)
        plans = {
            f"{year}-{number:02d}": {"entries": [], "at": f"{year}-{number:02d}-01T00:00:00+00:00"}
            for year in (2023, 2024) for number in range(1, 13)
        }
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("published_plans", plans)
        payload = {"month": month, "revision": saved["revision"]}
        for endpoint in ("/api/schedule/publish", "/api/operations/publish"):
            status, result = self.json_request(endpoint, "POST", payload)
            self.assertEqual(status, 400, result)
            with Store(self.server.data_path) as store:
                self.assertEqual(store._setting("published_plans", {}), plans)
        status, preview = self.json_request(f"/api/schedule/plan-diff?month={month}")
        self.assertEqual(status, 200, preview)
        status, other = self.json_request(f"/api/operations/publish-diff?month={month}")
        self.assertEqual(status, 200, other)
        self.assertEqual(preview["retention"], other["retention"])
        self.assertEqual(preview["retention"]["discard_month"], "2023-01")
        status, result = self.json_request("/api/schedule/publish", "POST", {
            **payload, "retention": preview["retention"],
        })
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            retained = store._setting("published_plans", {})
            self.assertNotIn("2023-01", retained)
            self.assertIn(month, retained)
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("published_plans", plans)
        status, result = self.json_request("/api/operations/publish", "POST", {
            **payload, "retention": other["retention"],
        })
        self.assertEqual(status, 200, result)

    def test_publish_endpoints_recheck_session_and_require_backup(self):
        person = self.add_person("Sentetik")
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "publish", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}},
            }],
        })
        self.assertEqual(status, 200, saved)
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/users", "PUT", {
            "username": "Operator", "password": "abcdef", "role": "operator",
        }, cookie=admin)
        self.assertEqual(status, 200)
        status, _, _ = self.cookie_request("/api/access/permissions", "PUT", {
            "username": "Operator", "permissions": ["schedule.write"], "confirm_sensitive": True,
        }, cookie=admin)
        self.assertEqual(status, 200)
        payload = {"month": "2026-10", "revision": saved["revision"]}
        original_backup = Store._backup_before_change
        for route, username in (("/api/schedule/publish", "Operator"), ("/api/operations/publish", "Admin")):
            status, _, cookie = self.cookie_request("/api/auth/login", "POST", {
                "username": username, "password": "abcdef",
            })
            self.assertEqual(status, 200)
            with self.subTest(route=route, failure="backup"):
                with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik hata")):
                    status, _, _ = self.cookie_request(route, "POST", payload, cookie=cookie)
                self.assertEqual(status, 500)
            with self.subTest(route=route, failure="revoked"):
                def revoke_after_backup(store):
                    original_backup(store)
                    self.server.sessions.clear()
                with patch.object(Store, "_backup_before_change", revoke_after_backup):
                    status, result, _ = self.cookie_request(route, "POST", payload, cookie=cookie)
                self.assertEqual(status, 400, result)
                self.assertIn("oturum", result["error"].lower())
            with Store(self.server.data_path) as store:
                self.assertEqual(store._setting("published_plans", {}), {})
                self.assertEqual(store.change_history(action="schedule.publish"), [])
                self.assertEqual(store.connection.execute(
                    "SELECT COUNT(*) FROM access_notifications").fetchone()[0], 0)
            status, _, cookie = self.cookie_request("/api/auth/login", "POST", {
                "username": username, "password": "abcdef",
            })
            self.assertEqual(status, 200)
            status, result, _ = self.cookie_request(route, "POST", payload, cookie=cookie)
            self.assertEqual(status, 200, result)
            with Store(self.server.data_path) as store, store.connection:
                store._write_setting("published_plans", {})
                store.connection.execute("DELETE FROM change_history WHERE action='schedule.publish'")
                store.connection.execute("DELETE FROM access_notifications")

    def test_emergency_apply_rechecks_manager_after_backup(self):
        absent = self.add_person("Devamsız")["id"]
        replacement = self.add_person("Yedek")["id"]
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "absent", "employee_id": absent, "section": "MARKET",
                "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}},
            }],
        })
        self.assertEqual(status, 200, saved)
        status, preview = self.json_request("/api/operations/emergency/preview", "POST", {
            "employee_id": absent, "date": "2026-10-12", "reason": "Acil devamsızlık",
        })
        self.assertEqual(status, 200, preview)
        candidate = next(item for item in preview["alternatives"] if item["employee_id"] == replacement)
        self.assertTrue(candidate["eligible"])
        payload = {
            "employee_id": absent, "date": "2026-10-12", "reason": "Acil devamsızlık",
            "status": "absent", "replacement_id": replacement,
            "revision": saved["revision"], "confirm": True,
        }
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change
        def revoke_after_backup(store):
            original_backup(store)
            self.server.sessions.clear()
        with patch.object(Store, "_backup_before_change", revoke_after_backup):
            status, result, _ = self.cookie_request(
                "/api/operations/emergency/apply", "POST", payload, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu artık geçerli değil", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-10")["revision"], saved["revision"])
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM operations_emergency_audit").fetchone()[0], 0)
            self.assertEqual(store.change_history(action="operations.emergency"), [])
        status, _, admin = self.cookie_request("/api/auth/login", "POST", {
            "username": "Admin", "password": "abcdef",
        })
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request(
            "/api/operations/emergency/apply", "POST", payload, cookie=admin)
        self.assertEqual(status, 200, result)

    def test_mutual_swap_manager_session_change_is_rejected(self):
        import operations
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        original = operations.manage_mutual_swap

        def changed_before_action(store, month, payload, authorize=None):
            store.save_user("Yönetici", "yeni-gizli123", "admin")
            return original(store, month, payload, authorize=authorize)

        with patch.object(operations, "manage_mutual_swap", changed_before_action):
            status, result, _ = self.cookie_request("/api/operations/mutual-swaps", "POST", {
                "month": "2026-10", "action": "cancel", "id": "missing",
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("mutual_shift_swaps", {}), {})

    def test_mutual_swap_preview_reports_attendance_and_rejects_stale_preview(self):
        ada = self.add_person("Takas Personeli Ada")["id"]
        bora = self.add_person("Takas Personeli Bora")["id"]
        month, day = "2026-10", "2026-10-12"
        entries = [
            {"row_id": f"swap-{employee_id}", "employee_id": employee_id, "section": "MARKET", "slot": slot,
             "days": {day: {"kind": "work", "start": start, "end": end}}}
            for slot, (employee_id, start, end) in enumerate(
                ((ada, "08:00", "16:00"), (bora, "15:00", "24:00")), start=1,
            )
        ]
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": month, "entries": entries, "revision": "",
        })
        self.assertEqual(status, 200, saved)
        status, published = self.json_request("/api/operations/publish", "POST", {
            "month": month, "revision": saved["revision"],
        })
        self.assertEqual(status, 200, published)

        route = "/api/operations/mutual-swaps"
        request = {"month": month, "action": "preview", "date": day, "first_id": ada, "second_id": bora}
        status, preview = self.json_request(route, "POST", request)
        self.assertEqual(status, 200, preview)
        self.assertTrue(preview["can_create"])
        impacts = {item["employee_id"]: item for item in preview["attendance_impacts"]}
        self.assertLess(impacts[ada]["worked_hours_before"], impacts[ada]["worked_hours_after"])
        self.assertGreater(impacts[bora]["worked_hours_before"], impacts[bora]["worked_hours_after"])
        for employee_id in (ada, bora):
            hours = impacts[employee_id]["cost_hours"]
            self.assertEqual(hours["before"]["worked_hours"], impacts[employee_id]["worked_hours_before"])
            self.assertEqual(hours["after"]["worked_hours"], impacts[employee_id]["worked_hours_after"])
            self.assertEqual(hours["before"]["overtime_hours"], impacts[employee_id]["overtime_hours_before"])
            self.assertIn("ubgt_hours", hours["before"])
            self.assertFalse(hours["overtime_manual"])
        self.assertEqual(self.json_request(f"/api/schedule?month={month}")[1]["revision"], saved["revision"])
        self.assertEqual(self.json_request(f"{route}?month={month}")[1]["items"], [])

        attendance = self.json_request(f"/api/attendance?month={month}")[1]
        status, _ = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": attendance["revision"],
            "overrides": {day: {str(ada): "X"}}, "deductions": {}, "overtime": {},
        })
        self.assertEqual(status, 200)
        stale = {**request, "action": "create", "fingerprint": preview["fingerprint"]}
        self.assertEqual(self.json_request(route, "POST", stale)[0], 400)

        status, fresh = self.json_request(route, "POST", request)
        self.assertEqual(status, 200, fresh)
        status, created = self.json_request(route, "POST", {
            **request, "action": "create", "fingerprint": fresh["fingerprint"],
        })
        self.assertEqual(status, 200, created)
        self.assertEqual(created["items"][0]["status"], "pending")

    def test_payroll_delivery_rejects_stale_and_duplicate_and_shows_field_changes(self):
        employee = str(self.add_person("Teslim Personeli")["id"])
        month = "2026-10"
        route = "/api/operations/payroll-delivery"
        status_path = f"{route}?month={month}"
        initial = self.json_request(status_path)[1]
        payload = {"month": month, "fingerprint": initial["fingerprint"], "reference": "Muhasebeye teslim", "confirmed": True}
        self.assertEqual(self.json_request(route, "POST", payload)[0], 400)
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": {"2026-10-12": {employee: "X"}},
        })
        self.assertEqual(status, 200, saved)
        current = self.json_request(status_path)[1]
        self.assertEqual(self.json_request(route, "POST", payload)[0], 400)
        payload["fingerprint"] = current["fingerprint"]
        self.assertEqual(self.json_request(route, "POST", {**payload, "confirmed": False})[0], 400)
        delivery_status, delivery = self.json_request(route, "POST", payload)
        self.assertEqual(delivery_status, 201)
        self.assertEqual(self.json_request(route, "POST", payload)[0], 400)
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": saved["revision"], "overrides": {"2026-10-12": {employee: "X"}},
            "deductions": {employee: 50},
        })[0], 200)
        result = self.json_request(status_path)[1]
        self.assertFalse(result["duplicate"])
        self.assertEqual(len(result["versions"]), 1)
        self.assertEqual(result["changes"], [{"name": "Teslim Personeli", "fields": [
            {"name": "Kesinti tutarı", "before": 0, "after": 50},
        ]}])
        correction = {
            "month": month, "fingerprint": result["fingerprint"],
            "delivery_id": delivery["id"], "reason": "Kilitli dönem bildirilen kesinti düzeltmesi",
        }
        request_route = "/api/operations/payroll-adjustments/request"
        self.assertEqual(self.json_request(request_route, "POST", correction)[0], 400)
        from storage import Store

        with Store(Path(self.temp.name) / "data.sqlite3") as store, store.connection:
            store._write_setting("locked_periods", [month])
        self.assertTrue(self.json_request(status_path)[1]["locked"])
        self.assertEqual(self.json_request(request_route, "POST", correction)[0], 201)
        pending = self.json_request(status_path)[1]
        self.assertEqual(len(pending["versions"]), 1)
        self.assertEqual(pending["adjustments"][0]["status"], "pending")
        self.assertTrue(pending["adjustments"][0]["locked"])
        self.assertEqual(pending["adjustments"][0]["reason"], correction["reason"])
        review_route = "/api/operations/payroll-adjustments/review"
        rejected_id = pending["adjustments"][0]["id"]
        with patch.object(Store, "record_change", side_effect=sqlite3.OperationalError("history failed")):
            self.assertEqual(self.json_request(review_route, "POST", {
                "month": month, "id": rejected_id, "approve": False,
            })[0], 500)
        self.assertEqual(self.json_request(status_path)[1]["adjustments"][0]["status"], "pending")
        self.assertEqual(self.json_request(review_route, "POST", {
            "month": month, "id": rejected_id, "approve": False,
        })[0], 200)
        self.assertEqual(self.json_request(request_route, "POST", correction)[0], 201)
        pending = self.json_request(status_path)[1]
        approved_id = next(item["id"] for item in pending["adjustments"] if item["status"] == "pending")
        self.assertEqual(self.json_request(review_route, "POST", {
            "month": month, "id": approved_id, "approve": True,
        })[0], 200)
        approved = self.json_request(status_path)[1]
        self.assertEqual(next(item["status"] for item in approved["adjustments"] if item["id"] == approved_id), "approved")
        self.assertEqual(len(approved["versions"]), 1)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            requested = store.change_history(action="operations.payroll_adjustment_request")[0]["details"]
            decision = store.change_history(action="operations.payroll_adjustment_approved")[0]["details"]
            rejected = store.change_history(action="operations.payroll_adjustment_rejected")[0]["details"]
            self.assertEqual((requested["previous_status"], requested["status"]), (None, "pending"))
            self.assertEqual((decision["previous_status"], decision["status"]), ("pending", "approved"))
            self.assertEqual((rejected["previous_status"], rejected["status"]), ("pending", "rejected"))
            self.assertEqual(rejected["id"], rejected_id)
            self.assertEqual(requested["id"], decision["id"])
            self.assertEqual(requested["delivery_id"], decision["delivery_id"])
            self.assertNotIn(correction["reason"], json.dumps(requested, ensure_ascii=False))
            saved_delivery = store.connection.execute(
                "SELECT fingerprint,payload FROM operations_payroll_deliveries WHERE id=?", (delivery["id"],),
            ).fetchone()
            self.assertEqual(saved_delivery["fingerprint"], current["fingerprint"])
            self.assertEqual(json.loads(saved_delivery["payload"])["1"]["Kesinti tutarı"], 0)
        self.assertEqual(self.json_request(route, "POST", {**payload, "fingerprint": result["fingerprint"]})[0], 201)

    def test_payroll_delivery_and_adjustments_recheck_session_and_backup(self):
        employee = str(self.add_person("Sentetik")["id"])
        month = "2026-10"
        route = "/api/operations/payroll-delivery"
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": {"2026-10-12": {employee: "X"}},
        })
        self.assertEqual(status, 200, saved)
        first = self.json_request(f"{route}?month={month}")[1]
        delivery_payload = {"month": month, "fingerprint": first["fingerprint"],
                            "reference": "Muhasebeye teslim", "confirmed": True}
        status, delivery = self.json_request(route, "POST", delivery_payload)
        self.assertEqual(status, 201, delivery)
        status, _ = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": saved["revision"],
            "overrides": {"2026-10-12": {employee: "X"}}, "deductions": {employee: 50},
        })
        self.assertEqual(status, 200)
        current = self.json_request(f"{route}?month={month}")[1]
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("locked_periods", [month])
        correction = {"month": month, "fingerprint": current["fingerprint"],
                      "delivery_id": delivery["id"], "reason": "Sentetik düzeltme"}
        request_route = "/api/operations/payroll-adjustments/request"
        status, requested = self.json_request(request_route, "POST", correction)
        self.assertEqual(status, 201, requested)
        cases = [
            (route, {**delivery_payload, "fingerprint": current["fingerprint"]}),
            (request_route, correction),
            ("/api/operations/payroll-adjustments/review",
             {"month": month, "id": requested["id"], "approve": False}),
        ]
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change
        for path, payload in cases:
            with self.subTest(path=path, failure="backup"):
                with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik hata")):
                    status, _, _ = self.cookie_request(path, "POST", payload, cookie=admin)
                self.assertEqual(status, 500)
            with self.subTest(path=path, failure="revoked"):
                def revoke_after_backup(store):
                    original_backup(store)
                    self.server.sessions.clear()
                with patch.object(Store, "_backup_before_change", revoke_after_backup):
                    status, result, _ = self.cookie_request(path, "POST", payload, cookie=admin)
                self.assertEqual(status, 400, result)
                self.assertIn("oturumu artık geçerli değil", result["error"])
                status, _, admin = self.cookie_request("/api/auth/login", "POST", {
                    "username": "Admin", "password": "abcdef",
                })
                self.assertEqual(status, 200)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM operations_payroll_deliveries").fetchone()[0], 1)
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM operations_payroll_adjustments").fetchone()[0], 1)
            self.assertEqual(store.connection.execute(
                "SELECT status FROM operations_payroll_adjustments").fetchone()[0], "pending")
            self.assertEqual(len(store.change_history(action="operations.payroll_delivery")), 1)
            self.assertEqual(len(store.change_history(action="operations.payroll_adjustment_request")), 1)
            self.assertEqual(store.change_history(action="operations.payroll_adjustment_rejected"), [])

    def test_payroll_adjustment_rechecks_period_lock_after_backup(self):
        employee = str(self.add_person("Sentetik")["id"])
        month = "2026-10"
        route = "/api/operations/payroll-delivery"
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": {"2026-10-12": {employee: "X"}},
        })
        self.assertEqual(status, 200)
        first = self.json_request(f"{route}?month={month}")[1]
        status, delivery = self.json_request(route, "POST", {
            "month": month, "fingerprint": first["fingerprint"],
            "reference": "Muhasebe", "confirmed": True,
        })
        self.assertEqual(status, 201)
        status, _ = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": saved["revision"],
            "overrides": {"2026-10-12": {employee: "X"}}, "deductions": {employee: 50},
        })
        self.assertEqual(status, 200)
        current = self.json_request(f"{route}?month={month}")[1]
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("locked_periods", [month])
        original_backup = Store._backup_before_change
        def unlock_after_backup(store):
            original_backup(store)
            with Store(self.server.data_path) as other, other.connection:
                other._write_setting("locked_periods", [])
        with patch.object(Store, "_backup_before_change", unlock_after_backup):
            status, result = self.json_request("/api/operations/payroll-adjustments/request", "POST", {
                "month": month, "fingerprint": current["fingerprint"],
                "delivery_id": delivery["id"], "reason": "Sentetik düzeltme",
            })
        self.assertEqual(status, 400, result)
        self.assertIn("Dönem kilidi değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM operations_payroll_adjustments").fetchone()[0], 0)
            self.assertEqual(store.change_history(action="operations.payroll_adjustment_request"), [])

    def test_hourly_leave_rule_history_via_http(self):
        rule = {"description": "Özel kurum açıklaması", "effective_date": "2026-10-01"}
        self.assertEqual(self.json_request("/api/linked-leave/hourly-rule", "PUT", rule)[0], 200)
        status, response = self.json_request("/api/linked-leave/hourly-rule")
        self.assertEqual(status, 200)
        self.assertEqual(response["description"], rule["description"])
        status, response = self.json_request("/api/history?action=linked_leave.hourly_rule")
        self.assertEqual(status, 200)
        item = response["history"][0]
        self.assertEqual(item["details"]["previous_effective_date"], "")
        self.assertEqual(item["details"]["effective_date"], "2026-10-01")
        self.assertNotIn(rule["description"], str(item))
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("hourly_leave_attendance_rule", {"description": "bozuk"})
        status, response = self.json_request("/api/linked-leave/hourly-rule", "PUT", rule)
        self.assertEqual(status, 400)
        self.assertIn("Önceki saatlik izin açıklaması", response["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("hourly_leave_attendance_rule", {}), {"description": "bozuk"})

    def test_overtime_budget_backup_failure_and_revoked_authorization_preserve_target(self):
        import operations
        payload = {"month": "2026-10", "section": "MARKET", "target": 5.5}
        with Store(self.server.data_path) as store:
            operations.save_overtime_budget(store, payload)
            before = store._setting("overtime_budget:2026-10", {})
            with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                with self.assertRaisesRegex(OSError, "yedek hatası"):
                    operations.save_overtime_budget(store, {**payload, "target": None})
            authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
            with patch.object(store, "_backup_before_change") as backup:
                with self.assertRaisesRegex(ValueError, "yetki değişti"):
                    operations.save_overtime_budget(store, {**payload, "target": 7}, authorize=authorization)
                backup.assert_called_once()
            self.assertEqual(authorization.call_count, 2)
            self.assertEqual(store._setting("overtime_budget:2026-10", {}), before)

    def test_overtime_budget_history_is_atomic_and_preserves_invalid_setting(self):
        import operations
        payload = {"month": "2026-10", "section": "MARKET", "target": 0}
        with Store(self.server.data_path) as store:
            operations.save_overtime_budget(store, payload)
            operations.save_overtime_budget(store, {**payload, "target": 5.5})
            operations.save_overtime_budget(store, {**payload, "target": None})
            history = store.change_history(action="operations.overtime_budget")
            self.assertEqual([(row["details"]["previous_target"], row["details"]["target"]) for row in history],
                             [(5.5, None), (0, 5.5), (None, 0)])
            with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                with self.assertRaises(RuntimeError):
                    operations.save_overtime_budget(store, payload)
            self.assertEqual(store._setting("overtime_budget:2026-10", {}), {})
            with store.connection:
                store._write_setting("overtime_budget:2026-10", {"MARKET": "bozuk"})
            with self.assertRaisesRegex(ValueError, "Önceki mesai hedefleri"):
                operations.save_overtime_budget(store, payload)
            self.assertEqual(store._setting("overtime_budget:2026-10", {}), {"MARKET": "bozuk"})

    def test_overtime_budget_history_tracks_concurrent_writes(self):
        import operations
        barrier = threading.Barrier(2)
        def save(target):
            with Store(self.server.data_path) as store:
                barrier.wait(timeout=10)
                operations.save_overtime_budget(store, {"month": "2026-10", "section": "MARKET", "target": target})
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, (3, 5)))
        with Store(self.server.data_path) as store:
            history = store.change_history(action="operations.overtime_budget")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["previous_target"], history[1]["details"]["target"])
            self.assertIsNone(history[1]["details"]["previous_target"])
            self.assertEqual(history[0]["details"]["target"], store._setting("overtime_budget:2026-10", {})["MARKET"])

    def test_overtime_budget_separates_forecast_and_recorded_hours(self):
        person = self.add_person("Bütçe Personeli")
        month = "2026-10"
        schedule = f"/api/schedule?month={month}"
        entries = [{"row_id": "budget-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {"2026-10-03": {"kind": "work", "start": "08:00", "end": "18:00"}}}]
        self.assertEqual(self.json_request("/api/schedule", "PUT",
                                          {"month": month, "entries": entries, "revision": ""})[0], 200)
        route = "/api/operations/overtime-budget"
        target = {"month": month, "section": "MARKET", "target": 0}
        self.assertEqual(self.json_request(route, "PUT", {**target, "target": True})[0], 400)
        self.assertEqual(self.json_request(route, "PUT", target)[0], 200)

        def market():
            status, report = self.json_request(f"{route}?month={month}")
            self.assertEqual(status, 200, report)
            return next(row for row in report["rows"] if row["section"] == "MARKET")

        before = market()
        self.assertEqual((before["target"], before["actual"]), (0, None))
        self.assertGreater(before["forecast"], 0)
        attendance = f"/api/attendance?month={month}"
        source = self.json_request(schedule)[1]["revision"]
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": {}, "overtime": {str(person["id"]): 7},
        })[0], 200)
        saved = self.json_request(attendance)[1]["revision"]
        self.assertEqual(market(), {**before, "actual": 7})
        self.assertEqual(self.json_request(route, "PUT", {**target, "target": None})[0], 200)
        self.assertIsNone(market()["target"])
        self.assertEqual(self.json_request(schedule)[1]["revision"], source)
        self.assertEqual(self.json_request(attendance)[1]["revision"], saved)

    def test_compare_plans_reports_weekend_staffing_and_overtime_without_saving(self):
        person = self.add_person("Senaryo Personeli")
        month = "2026-10"
        self.assertEqual(self.json_request("/api/compliance-settings", "PUT", {
            "min_staffing_windows": [{"section": "MARKET", "start": "08:00", "end": "10:00", "minimum": 1}],
        })[0], 200)
        path = f"/api/schedule?month={month}"
        baseline = self.json_request(path)[1]
        entries = [{"row_id": "scenario-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {"2026-10-03": {"kind": "work", "start": "08:00", "end": "18:00"}}}]
        route = "/api/schedule/compare-plans"
        status, result = self.json_request(route, "POST", {"month": month, "a": None, "b": entries})
        self.assertEqual(status, 200, result)
        self.assertGreater(result["a"]["staffing_findings"], result["b"]["staffing_findings"])
        self.assertEqual(result["a"]["overtime_hours"], 0)
        self.assertGreater(result["b"]["overtime_hours"], 0)
        self.assertEqual(result["b"]["weekend"], [{"employee_id": person["id"], "name": person["name"], "shifts": 1}])
        self.assertFalse(result["b"]["published_plan_available"])
        self.assertEqual((result["b"]["published_change_count"], result["b"]["published_affected_people"]), (0, 0))
        self.assertEqual(self.json_request(route, "POST", {"month": month, "a": {}, "b": entries})[0], 400)
        self.assertEqual(self.json_request(path)[1], baseline)

    def test_compare_plans_reports_published_people_and_change_notice_dates(self):
        person = self.add_person("Yayımlı Plan Çalışanı")
        month = "2026-10"
        initial = [{"row_id": "published-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}}}]
        status, saved = self.json_request("/api/schedule", "PUT", {
            "month": month, "revision": "", "entries": initial,
        })
        self.assertEqual(status, 200, saved)
        status, published = self.json_request("/api/operations/publish", "POST", {
            "month": month, "revision": saved["revision"],
        })
        self.assertEqual(status, 200, published)
        changed = [{"row_id": "scenario-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {"2026-10-13": {"kind": "work", "start": "08:00", "end": "16:00"}}}]
        status, comparison = self.json_request("/api/schedule/compare-plans", "POST", {
            "month": month, "a": None, "b": changed,
        })
        self.assertEqual(status, 200, comparison)
        self.assertTrue(comparison["a"]["published_plan_available"])
        self.assertEqual(comparison["a"]["published_change_count"], 0)
        self.assertEqual(comparison["b"]["published_affected_people"], 1)
        self.assertEqual(comparison["b"]["published_change_count"], 2)
        self.assertEqual(comparison["b"]["earliest_change_date"], "2026-10-12")
        self.assertIsInstance(comparison["b"]["days_until_earliest_change"], int)
        self.assertEqual({item["type"] for item in comparison["b"]["published_changes"]}, {"removed", "added"})
        self.assertEqual(self.json_request(f"/api/schedule?month={month}")[1]["revision"], saved["revision"])

    def test_schedule_suggestion_check_compares_staffing_and_skill_coverage_without_saving(self):
        person = self.add_person("Öneri Denetim")
        self.assertEqual(self.json_request("/api/compliance-settings", "PUT", {
            "min_staffing_windows": [
                {"section": "MARKET", "start": "08:00", "end": "10:00", "minimum": 1},
            ],
        })[0], 200)
        self.assertEqual(self.json_request("/api/planning-settings", "PUT", {
            "daily_limit": 8,
            "skill_requirements": [{"section": "MARKET", "skill": "Forklift"}],
        })[0], 200)
        entries = [{
            "row_id": "suggested-worker",
            "employee_id": person["id"],
            "section": "MARKET",
            "slot": 1,
            "days": {"2026-10-01": {"kind": "work", "start": "08:00", "end": "10:00"}},
        }]

        status, result = self.json_request("/api/schedule/suggestion-check", "POST", {
            "month": "2026-10", "entries": entries,
        })

        self.assertEqual(status, 200, result)
        self.assertEqual(result["baseline"]["skill_coverage"], 0)
        self.assertEqual(result["proposed"]["skill_coverage"], 1)
        self.assertGreater(result["baseline"]["staffing"], result["proposed"]["staffing"])
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1]["entries"], [])

    def test_schedule_suggestion_check_reports_preferences_as_soft_targets(self):
        person = self.add_person("Gece tercihi")
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"preferences": {"no_night": True}},
        })[0], 200)
        original = [{
            "row_id": "preference-worker", "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-10-01": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": original,
        })[0], 200)
        proposed = [{
            **original[0],
            "days": {"2026-10-01": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }]

        status, result = self.json_request("/api/schedule/suggestion-check", "POST", {
            "month": "2026-10", "entries": proposed,
        })

        self.assertEqual(status, 200, result)
        self.assertEqual(result["baseline"]["preferences"], 1)
        self.assertEqual(result["proposed"]["preferences"], 0)
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1]["entries"], original)

    def test_balancing_uses_plan_and_fixed_pattern_not_manual_overtime(self):
        scheduled = self.add_person("Planlı")
        fixed = self.add_person("Sabit")
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": fixed["id"], "profile": {
                "staff_type": "nonshift", "fixed_pattern": ["X", "H", "H", "H", "H", "H", "H"],
                "fixed_start": "08:00", "fixed_end": "16:00",
            },
        })[0], 200)
        self.assertEqual(self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "plan", "employee_id": scheduled["id"], "section": "MARKET", "slot": 1,
                "days": {"2026-10-26": {"kind": "work", "start": "08:00", "end": "20:00"}},
            }],
        })[0], 200)
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": "2026-10", "revision": "",
            "overrides": {"2026-10-26": {str(scheduled["id"]): "R", str(fixed["id"]): "R"}},
            "overtime": {str(scheduled["id"]): 9},
        })[0], 200)
        status, report = self.json_request("/api/payroll/balancing?month=2026-10&weeks=2")
        self.assertEqual(status, 200)
        totals = {row["employee_id"]: row["total_hours"] for row in report["rows"]}
        self.assertEqual(totals[scheduled["id"]], 12)
        self.assertEqual(totals[fixed["id"]], 8)
        status, estimate = self.json_request("/api/operations/cost", "POST", {
            "month": "2026-10", "rates": {
                str(scheduled["id"]): {"basis": "hourly", "amount": 100},
                str(fixed["id"]): {"basis": "hourly", "amount": 100},
            },
            "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 1,
        })
        self.assertEqual(status, 200)
        hours = {row["employee_id"]: row["worked_hours"] for row in estimate["people"]}
        self.assertEqual(hours[scheduled["id"]], 12)
        self.assertEqual(hours[fixed["id"]], 24)
        self.assertIn("sabit çalışma düzeninden", estimate["notice"])

    def test_payroll_extras_comp_leave_balancing_exit_close_and_future_holidays(self):
        from datetime import date as day_type

        import scheduling
        from storage import Store

        first, second = self.add_person("Ece Ekler"), self.add_person("Ferhat Çıkan")
        shift = {"kind": "work", "start": "08:00", "end": "20:00"}
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1,
             "days": {f"2026-10-{day}": shift for day in range(26, 32)}},
            {"row_id": "b", "employee_id": second["id"], "section": "MARKET", "slot": 2,
             "days": {"2026-10-12": shift, "2026-10-20": shift}},
        ]})[0], 200)
        # Existing plans remain available for review when a departure is recorded later.
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": second["id"], "profile": {"exit_date": "2026-10-15"}})[0], 200)
        status, data = self.json_request("/api/payroll-extras?month=2026-10")
        self.assertEqual(status, 200)
        row = next(item for item in data["rows"] if item["employee_id"] == first["id"])
        # 28 Ekim 13:00 sonrası 7 saat + 29 Ekim 12 saat resmî tatil çalışması.
        self.assertEqual((row["meal_days"], row["transport_days"], row["ubgt_hours"], row["paid_ubgt_hours"]), (6, 6, 19.0, 19.0))

        bad = [
            {str(first["id"]): {"advances": [{"date": "2026-10-10", "amount": 0}]}},
            {str(first["id"]): {"advances": [{"date": "2026-11-01", "amount": 10}]}},
            {str(first["id"]): {"holiday_choice": "maybe"}},
            {"999999": {"meal": False}},
        ]
        for people in bad:
            self.assertEqual(self.json_request("/api/payroll-extras", "PUT", {"month": "2026-10", "people": people})[0], 400)
        status, data = self.json_request("/api/payroll-extras", "PUT", {"month": "2026-10", "people": {
            str(first["id"]): {"holiday_choice": "leave", "meal": False, "deduction_note": "  Telefon\nborcu ",
                               "advances": [{"date": "2026-10-10", "amount": "1500,50", "note": "Ekim"}]},
            str(second["id"]): {"meal": True, "transport": True},
        }})
        self.assertEqual(status, 200)
        self.assertEqual(set(data["people"]), {str(first["id"])})
        row = next(item for item in data["rows"] if item["employee_id"] == first["id"])
        self.assertEqual((row["meal_days"], row["transport_days"], row["advances_total"], row["deduction_note"]),
                         (0, 6, 1500.5, "Telefon borcu"))
        self.assertEqual((row["paid_ubgt_hours"], row["comp_earned_hours"]), (0, 19.0))

        status, _, content = self.request("/api/reports/payroll-program?month=2026-10&format=logo")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(content)).active
        headers = [cell.value for cell in sheet[1]]
        self.assertEqual(headers[-5:], ["Yemek Günü", "Yol Günü", "Avans Tutarı", "Telafi İzni Saat", "Kesinti Açıklaması"])
        line = next(item for item in sheet.iter_rows(min_row=2, values_only=True) if item[1] == "Ece Ekler")
        self.assertEqual(tuple(line[-5:]), (0, 6, 1500.5, 19, "Telefon borcu"))

        _, attendance = self.json_request("/api/attendance?month=2026-11")
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": "2026-11", "revision": attendance["revision"],
            "overrides": {"2026-11-02": {str(first["id"]): "Tİ"}}})[0], 200)
        _, data = self.json_request("/api/payroll-extras?month=2026-11")
        balance = next(item for item in data["comp_balance"] if item["employee_id"] == first["id"])
        self.assertEqual((balance["earned_hours"], balance["used_hours"], balance["balance_hours"]), (19.0, 8.0, 11.0))

        self.assertEqual(self.json_request("/api/payroll/balancing?month=2026-10&weeks=3")[0], 400)
        for invalid_weeks in ("-2", "abc", "2.0", "9999"):
            self.assertEqual(self.json_request(f"/api/payroll/balancing?month=2026-10&weeks={invalid_weeks}")[0], 400)
        status, report = self.json_request("/api/payroll/balancing?month=2026-10&weeks=2")
        self.assertEqual((status, report["start"], report["end"]), (200, "2026-10-19", "2026-11-01"))
        item = next(row for row in report["rows"] if row["employee_id"] == first["id"])
        self.assertEqual([week["hours"] for week in item["weeks"]], [0.0, 72.0])
        self.assertEqual((item["total_hours"], item["average_hours"], item["over_weeks"], item["excess_hours"], item["status"]),
                         (72.0, 36.0, 1, 0.0, "ok"))

        items = self.json_request("/api/reports/check?month=2026-10")[1]["items"]
        late = [item for item in items if item["type"] == "after_exit"]
        self.assertEqual([(item["employee_id"], item["date"]) for item in late], [(second["id"], "2026-10-20")])
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            self.assertEqual(store.close_exited_people(day_type(2026, 10, 10)), [])
            self.assertEqual(store.close_exited_people(day_type(2026, 11, 1)), [second["id"]])
            self.assertFalse(next(person for person in store.people() if person["id"] == second["id"])["active"])

        _, holidays = self.json_request("/api/holidays?year=2027")
        found = {(item["date"], item["kind"]) for item in holidays["builtin"]}
        self.assertTrue({("2027-03-08", "eve"), ("2027-03-09", "religious"), ("2027-05-19", "religious")} <= found)
        self.assertTrue(holidays["religious_known"])
        self.assertFalse(self.json_request("/api/holidays?year=2031")[1]["religious_known"])
        self.assertEqual(scheduling.holiday_window(day_type(2029, 4, 23))[0].hour, 0)
        self.assertEqual(scheduling.holiday_window(day_type(2028, 5, 4))[0].hour, 13)

    def test_fixed_pattern_exception_applies_to_one_week_then_returns_to_base_pattern(self):
        person = self.add_person("Sabit Düzen")
        status, _ = self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"],
            "profile": {
                "staff_type": "nonshift",
                "fixed_pattern": ["X", "X", "X", "X", "X", "X", "H"],
                "fixed_pattern_exceptions": [{
                    "start_date": "2026-11-02",
                    "pattern": ["X", "X", "H", "X", "X", "X", "H"],
                }],
            },
        })
        self.assertEqual(status, 200)
        status, attendance = self.json_request("/api/attendance?month=2026-11")
        self.assertEqual(status, 200)
        row = next(item for item in attendance["attendance"]["rows"] if item["employee_id"] == person["id"])
        self.assertEqual(row["codes"]["2026-11-04"], "H")
        self.assertEqual(row["codes"]["2026-11-11"], "X")
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {
                "fixed_pattern_exceptions": [{"start_date": "2026-11-03", "pattern": ["X"] * 7}],
            },
        })[0], 400)

    def test_future_fixed_pattern_change_previews_periods_and_preserves_prior_codes(self):
        person = self.add_person("Tarihli Sabit Düzen")
        status, saved_profile = self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {
                "staff_type": "nonshift", "fixed_pattern": ["X"] * 7,
                "fixed_start": "08:00", "fixed_end": "16:00",
            },
        })
        self.assertEqual(status, 200, saved_profile)
        effective = date.today() + timedelta(days=10)
        before = effective - timedelta(days=1)
        periods = {effective.strftime("%Y-%m"), before.strftime("%Y-%m")}
        for period in periods:
            status, saved = self.json_request("/api/schedule", "PUT", {
                "month": period, "revision": "", "entries": [],
            })
            self.assertEqual(status, 200, saved)
        pattern = ["X"] * 7
        pattern[effective.weekday()] = "H"
        request = {
            "employee_id": person["id"], "action": "fixed_pattern",
            "effective_date": effective.isoformat(), "pattern": pattern,
        }
        status, preview = self.json_request("/api/operations/lifecycle/preview", "POST", request)
        self.assertEqual(status, 200, preview)
        effect = next(item for item in preview["future_work"] if item["date"] == effective.isoformat())
        self.assertEqual((effect["old_code"], effect["new_code"]), ("X", "H"))
        self.assertEqual(self.json_request("/api/employee-profile?employee_id=" + str(person["id"]))[1]
                         ["profile"]["fixed_pattern_changes"], [])
        status, before_attendance = self.json_request(f"/api/attendance?month={before:%Y-%m}")
        self.assertEqual(status, 200)
        before_row = next(row for row in before_attendance["attendance"]["rows"]
                          if row["employee_id"] == person["id"])
        self.assertEqual(before_row["codes"][before.isoformat()], "X")

        status, applied = self.json_request("/api/operations/lifecycle/apply", "POST", {
            **request, "revision": preview["revision"], "confirm": True,
        })
        self.assertEqual(status, 200, applied)
        self.assertTrue(applied["pending"])
        profile = self.json_request("/api/employee-profile?employee_id=" + str(person["id"]))[1]["profile"]
        self.assertEqual(profile["fixed_pattern_changes"], [{
            "effective_date": effective.isoformat(), "pattern": pattern,
        }])
        status, future_attendance = self.json_request(f"/api/attendance?month={effective:%Y-%m}")
        self.assertEqual(status, 200)
        future_row = next(row for row in future_attendance["attendance"]["rows"]
                          if row["employee_id"] == person["id"])
        self.assertEqual(future_row["codes"][effective.isoformat()], "H")
        self.assertIn("fixed_pattern", [
            item["action"] for item in self.json_request(f"/api/operations/lifecycle?month={effective:%Y-%m}")[1]
            ["pending_transitions"]
        ])

    def test_document_renewal_stages_keep_expired_and_new_versions_distinct(self):
        person = self.add_person("Belge Yenileme")
        original = {
            "id": "certificate-old", "name": "Hijyen Belgesi", "expires": "2026-10-15",
            "note": "Eski nüsha", "renewal_stage": "", "supersedes": "",
        }
        status, saved = self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"documents": [original]}})
        self.assertEqual(status, 200)
        document_id = saved["profile"]["documents"][0]["id"]

        requested = {**original, "id": document_id, "renewal_stage": "requested"}
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"documents": [requested]}})[0], 200)
        skipped = {**requested, "renewal_stage": "checked"}
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"documents": [skipped]}})[0], 400)
        received = {**requested, "renewal_stage": "received"}
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"documents": [received]}})[0], 200)
        checked = {**received, "renewal_stage": "checked"}
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"documents": [checked]}})[0], 200)

        renewed_without_copy = {**checked, "renewal_stage": "renewed"}
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"], "profile": {"documents": [renewed_without_copy]}})[0], 400)
        replacement = {
            "id": "certificate-new", "name": "Hijyen Belgesi", "expires": "2027-10-15",
            "note": "", "renewal_stage": "", "supersedes": document_id,
        }
        status, saved = self.json_request("/api/employee-profile", "PUT", {
            "employee_id": person["id"],
            "profile": {"documents": [renewed_without_copy, replacement]},
        })
        self.assertEqual(status, 200)
        documents = {item["id"]: item for item in saved["profile"]["documents"]}
        self.assertEqual(documents[document_id]["expires"], "2026-10-15")
        self.assertEqual(documents[document_id]["renewal_stage"], "renewed")
        self.assertEqual(documents["certificate-new"]["supersedes"], document_id)
        self.assertEqual(documents["certificate-new"]["expires"], "2027-10-15")

    def test_documents_expiry_person_history_handover_notes_and_duty_board(self):
        person, other = self.add_person("Gül Belge"), self.add_person("Hakan Gece")
        for documents in ([{"name": "", "expires": "2026-10-01"}], [{"name": "Rapor", "expires": "01.10.2026"}],
                          [{"name": "x"}] * 21, "liste"):
            self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
                "employee_id": person["id"], "profile": {"documents": documents}})[0], 400)
        status, saved = self.json_request("/api/employee-profile", "PUT", {"employee_id": person["id"], "profile": {
            "documents": [{"name": " Hijyen  eğitimi ", "expires": "2026-11-20", "note": ""},
                          {"name": "Sağlık raporu", "expires": "2026-09-30"},
                          {"name": "Forklift", "expires": "2027-06-01"},
                          {"name": "", "expires": "", "note": ""}]}})
        self.assertEqual(status, 200)
        self.assertEqual([item["name"] for item in saved["profile"]["documents"]],
                         ["Sağlık raporu", "Hijyen eğitimi", "Forklift"])
        self.json_request("/api/employee-profile", "PUT", {"employee_id": other["id"], "profile": {"title": "Kasiyer"}})
        items = self.json_request("/api/reports/check?month=2026-10")[1]["items"]
        found = sorted((item["employee_id"], item["date"], item["message"]) for item in items if item["type"] == "document_expiry")
        self.assertEqual(found, [
            (person["id"], None, "Hijyen eğitimi süresi 2026-11-20 tarihinde doluyor"),
            (person["id"], None, "Sağlık raporu süresi 2026-09-30 tarihinde dolmuş"),
        ])
        _, card = self.json_request(f"/api/employee-profile?employee_id={person['id']}")
        self.assertTrue(card["history"])
        self.assertTrue(all("Gül Belge" in item["summary"] for item in card["history"]))
        self.assertFalse(any("Hakan" in item["summary"] for item in card["history"]))

        self.assertEqual(self.json_request("/api/handover", "POST", {"date": "2026-10-05", "text": "  "})[0], 400)
        self.assertEqual(self.json_request("/api/handover", "POST", {"date": "05.10.2026", "text": "x"})[0], 400)
        status, created = self.json_request("/api/handover", "POST", {
            "date": "2026-10-05", "section": "MARKET", "shift": "Akşam", "text": "Kasa 2 arızalı"})
        self.assertEqual((status, created["note"]["done"]), (200, False))
        self.json_request("/api/handover", "POST", {"date": "2026-10-06", "text": "Ertesi gün"})
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": created["note"]["id"], "done": "evet"})[0], 400)
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": "yok", "done": True})[0], 400)
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": created["note"]["id"], "done": True})[0], 200)
        _, notes = self.json_request("/api/handover?from=2026-10-05&to=2026-10-05")
        self.assertEqual([(note["text"], note["done"]) for note in notes["notes"]], [("Kasa 2 arızalı", True)])
        self.assertEqual(self.json_request("/api/handover?from=2026-10-06&to=2026-10-05")[0], 400)
        _, open_task = self.json_request("/api/handover", "POST", {
            "date": "2026-10-05", "text": "Sonraki ekibe taşınacak iş"})
        task_id = open_task["note"]["id"]
        self.assertEqual(open_task["note"]["status"], "open")
        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": task_id, "status": "completed"})[0], 400)
        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": task_id, "status": "claimed"})[0], 200)
        _, next_day_notes = self.json_request("/api/handover?from=2026-10-06&to=2026-10-06")
        carried = next(note for note in next_day_notes["notes"] if note["id"] == task_id)
        self.assertEqual(carried["status"], "claimed")
        self.assertTrue(carried["claimed_by"])
        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": task_id, "status": "completed"})[0], 200)
        _, historical_notes = self.json_request("/api/handover?from=2026-10-05&to=2026-10-05")
        self.assertEqual(
            {note["text"]: note["status"] for note in historical_notes["notes"]},
            {"Kasa 2 arızalı": "completed", "Sonraki ekibe taşınacak iş": "completed"},
        )
        self.assertFalse(any(note["id"] == task_id for note in self.json_request(
            "/api/duty-board?date=2026-10-06")[1]["notes"]))

        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [
            {"row_id": "a", "employee_id": person["id"], "section": "MARKET", "slot": 1,
             "days": {"2026-10-05": {"kind": "work", "start": "08:00", "end": "16:00"},
                      "2026-10-04": {"kind": "work", "start": "09:00", "end": "17:00"}}},
            {"row_id": "b", "employee_id": other["id"], "section": "TEMİZLİK", "slot": 1,
             "days": {"2026-10-04": {"kind": "work", "start": "22:00", "end": "06:00"},
                      "2026-10-05": {"kind": "annual_leave"}}},
        ]})[0], 200)
        status, board = self.json_request("/api/duty-board?date=2026-10-05")
        self.assertEqual(status, 200)
        self.assertEqual([(section["name"], [(item["name"], item["from_previous"]) for item in section["people"]])
                          for section in board["sections"]],
                         [("MARKET", [("Gül Belge", False)]), ("TEMİZLİK", [("Hakan Gece", True)])])
        self.assertEqual([(item["name"], item["status"]) for item in board["off"]], [("Hakan Gece", "Yıllık izin")])
        self.assertEqual(
            {note["text"]: note["status"] for note in board["notes"]},
            {"Kasa 2 arızalı": "completed", "Sonraki ekibe taşınacak iş": "completed"},
        )
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": created["note"]["id"], "delete": True})[0], 200)
        self.assertEqual(self.json_request("/api/handover", "POST", {"id": task_id, "delete": True})[0], 200)
        self.assertEqual(self.json_request("/api/duty-board?date=2026-10-05")[1]["notes"], [])
        self.assertEqual(self.json_request("/api/duty-board?date=today")[0], 400)

    def test_asset_http_rechecks_real_session_after_backup(self):
        import personnel_assets
        person = self.add_person("Zimmet Yetkisi")
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "Yönetici", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        payload = {"action": "issue", "employee_id": person["id"], "category": "key",
                   "item": "Anahtar", "note": ""}
        status, issued, _ = self.cookie_request("/api/personnel-assets", "POST", payload, cookie=admin)
        self.assertEqual(status, 200, issued)
        original = personnel_assets.return_asset
        def change_user_after_backup(store, payload, authorize=None):
            backup = store._backup_before_change
            def backup_then_change():
                backup()
                with Store(self.server.data_path) as other:
                    other.save_user("Yönetici", "yeni-parola", "admin")
            with patch.object(store, "_backup_before_change", side_effect=backup_then_change):
                return original(store, payload, authorize=authorize)
        with patch.object(personnel_assets, "return_asset", side_effect=change_user_after_backup):
            status, result, _ = self.cookie_request("/api/personnel-assets", "POST",
                {"action": "return", "asset_id": issued["asset"]["id"]}, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("yetkisi", result["error"])
        with Store(self.server.data_path) as store:
            self.assertIsNone(store.connection.execute(
                "SELECT returned_at FROM employee_assets WHERE id=?", (issued["asset"]["id"],)).fetchone()[0])

    def test_asset_writes_recheck_person_and_authorization_after_backup(self):
        import personnel_assets
        person = self.add_person("Zimmet Yarışı")
        payload = {"action": "issue", "employee_id": person["id"], "category": "key",
                   "item": "Anahtar", "note": ""}
        with Store(self.server.data_path) as store:
            def deactivate_during_backup():
                with closing(sqlite3.connect(self.server.data_path)) as connection, connection:
                    connection.execute("UPDATE employees SET active=0 WHERE id=?", (person["id"],))
            with patch.object(store, "_backup_before_change", side_effect=deactivate_during_backup):
                with self.assertRaisesRegex(ValueError, "Pasif"):
                    personnel_assets.issue_asset(store, payload)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM employee_assets").fetchone()[0], 0)
        with Store(self.server.data_path) as store, store.connection:
            store.connection.execute("UPDATE employees SET active=1 WHERE id=?", (person["id"],))
        with Store(self.server.data_path) as store:
            issued = personnel_assets.issue_asset(store, payload)
            calls = []
            def authorize():
                calls.append(True)
                if len(calls) == 2:
                    raise ValueError("Yetki değişti.")
            with self.assertRaisesRegex(ValueError, "Yetki değişti"):
                personnel_assets.return_asset(store, {"action": "return", "asset_id": issued["id"]},
                                              authorize=authorize)
            self.assertEqual(len(calls), 2)
            self.assertIsNone(store.connection.execute(
                "SELECT returned_at FROM employee_assets WHERE id=?", (issued["id"],)).fetchone()[0])
            self.assertFalse(store.connection.in_transaction)

    def test_personnel_home_and_assets_reject_unsafe_ids_without_writes(self):
        person = self.add_person("Güvenli Personel")
        unsafe_ids = (2**53, 2**53 + 1)
        with Store(self.server.data_path) as store, store.connection:
            for employee_id in unsafe_ids:
                store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                         (employee_id, f"Büyük {employee_id}"))
            for asset_id in (2**53 - 1, *unsafe_ids):
                store.connection.execute(
                    "INSERT INTO employee_assets(id, employee_id, category, item, issued_at, issued_by) "
                    "VALUES (?, ?, 'key', ?, '2026-01-01', 'Test')", (asset_id, person["id"], f"Eşya {asset_id}"))
        for employee_id in unsafe_ids:
            for path, method, payload in (
                (f"/api/personnel-assets?employee_id={employee_id}", "GET", None),
                (f"/api/employee-profile?employee_id={employee_id}", "GET", None),
                ("/api/employee-profile", "PUT", {"employee_id": employee_id, "profile": {"home_section": "MARKET"}}),
                ("/api/personnel-assets", "POST", {"action": "issue", "employee_id": employee_id,
                                                   "category": "key", "item": "Anahtar", "note": ""}),
            ):
                with self.subTest(path=path, employee_id=employee_id):
                    status, result = self.json_request(path, method, payload)
                    self.assertEqual(status, 400, result)
            status, result = self.json_request("/api/personnel-assets", "POST", {
                "action": "return", "asset_id": employee_id})
            self.assertEqual(status, 400, result)
            self.assertIn("Zimmet kimliği", result["error"])
        status, result = self.json_request("/api/personnel-assets", "POST", {
            "action": "issue", "employee_id": person["id"], "category": "key", "item": "Yeni", "note": ""})
        self.assertEqual(status, 400, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM employee_assets").fetchone()[0], 3)
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM employee_assets WHERE returned_at IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(self.json_request("/api/personnel-assets", "POST", {
            "action": "return", "asset_id": 2**53 - 1})[0], 200)

    def test_personnel_asset_issue_return_history_and_person_preservation(self):
        from storage import Store

        person = self.add_person("Deneme Personel Zimmet")
        status, empty = self.json_request(f"/api/personnel-assets?employee_id={person['id']}")
        self.assertEqual((status, empty["assets"]), (200, []))
        invalid = self.json_request("/api/personnel-assets", "POST", {
            "action": "issue", "employee_id": person["id"], "category": "unknown", "item": "Kart", "note": "",
        })
        self.assertEqual(invalid[0], 400)
        status, issued = self.json_request("/api/personnel-assets", "POST", {
            "action": "issue", "employee_id": person["id"], "category": "card", "item": "Giriş kartı 12", "note": "Geçici kart",
        })
        self.assertEqual(status, 200)
        self.assertEqual((issued["asset"]["item"], issued["asset"]["note"], issued["asset"]["returned_at"]),
                         ("Giriş kartı 12", "Geçici kart", ""))
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            store.set_person_active(person["id"], False)
        self.assertEqual(self.json_request("/api/personnel-assets", "POST", {
            "action": "issue", "employee_id": person["id"], "category": "key", "item": "Anahtar", "note": "",
        })[0], 400)
        status, returned = self.json_request("/api/personnel-assets", "POST", "INVALID")
        self.assertEqual(status, 400)
        status, returned = self.json_request("/api/personnel-assets", "POST", {
            "action": "return", "asset_id": issued["asset"]["id"],
        })
        self.assertEqual(status, 200)
        self.assertTrue(returned["asset"]["returned_at"])
        self.assertEqual(returned["asset"]["returned_by"], "Yerel kullanıcı")
        self.assertEqual(self.json_request("/api/personnel-assets", "POST", {
            "action": "return", "asset_id": issued["asset"]["id"],
        })[0], 400)
        _, history = self.json_request(f"/api/personnel-assets?employee_id={person['id']}")
        self.assertEqual(len(history["assets"]), 1)
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            with self.assertRaisesRegex(ValueError, "zimmet kayıtları"):
                store.delete_person(person["id"], force=True)
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM employee_assets WHERE employee_id=?", (person["id"],),
            ).fetchone()[0], 1)
            events = store.change_history(action="employee_asset.")
            self.assertEqual([item["action"] for item in events], ["employee_asset.return", "employee_asset.issue"])
            self.assertEqual([(item["details"]["previous_status"], item["details"]["status"]) for item in events],
                             [("issued", "returned"), (None, "issued")])

    def test_person_status_history_preserves_previous_value_and_rolls_back(self):
        from storage import Store

        person = self.add_person("Durum Testi")
        path = Path(self.temp.name) / "data.sqlite3"
        with Store(path) as store:
            store.set_person_active(person["id"], False)
            history = store.change_history(action="employee.status")
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["details"]["previous_active"], True)
            self.assertEqual(history[0]["details"]["active"], False)
            with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                with self.assertRaises(RuntimeError):
                    store.set_person_active(person["id"], True)
            self.assertFalse(store.connection.in_transaction)
            self.assertFalse(next(item for item in store.people() if item["id"] == person["id"])["active"])

            def concurrent_change():
                with Store(path) as other, other.connection:
                    other.connection.execute("UPDATE employees SET active=1 WHERE id=?", (person["id"],))

            with patch.object(store, "_backup_before_change", side_effect=concurrent_change):
                store.set_person_active(person["id"], True)
            self.assertEqual(len(store.change_history(action="employee.status")), 1)
            self.assertTrue(next(item for item in store.people() if item["id"] == person["id"])["active"])
            self.assertFalse(store.connection.in_transaction)

    def test_handover_task_owner_and_due_date_are_validated_and_returned(self):
        from storage import Store

        person = self.add_person("Devir Sorumlusu")
        inactive = self.add_person("Devre Dışı Sorumlu")
        with Store(Path(self.temp.name) / "data.sqlite3") as store:
            store.set_person_active(inactive["id"], False)
        status, created = self.json_request("/api/handover", "POST", {
            "date": "2026-10-05", "section": "MARKET", "shift": "Akşam",
            "text": "Soğutucu kontrolünü tamamla", "assignee_id": person["id"],
            "due_date": "2026-10-06",
        })
        self.assertEqual(status, 200)
        self.assertEqual(created["note"]["assignee_id"], person["id"])
        self.assertEqual(created["note"]["due_date"], "2026-10-06")

        _, board = self.json_request("/api/duty-board?date=2026-10-05")
        self.assertIn({"id": person["id"], "name": person["name"]}, board["assignees"])
        task = next(item for item in board["notes"] if item["id"] == created["note"]["id"])
        self.assertEqual((task["assignee_id"], task["due_date"]), (person["id"], "2026-10-06"))

        for invalid in (
            {"date": "20261005"},
            {"assignee_id": 999999},
            {"assignee_id": inactive["id"]},
            {"assignee_id": True},
            {"due_date": "2026-10-04"},
            {"due_date": "05.10.2026"},
            {"unexpected": "field"},
        ):
            payload = {"date": "2026-10-05", "text": "Geçersiz devir görevi"} | invalid
            self.assertEqual(self.json_request("/api/handover", "POST", payload)[0], 400, invalid)

    def test_handover_capacity_and_corruption_never_discard_existing_tasks(self):
        from storage import Store

        path = Path(self.temp.name) / "data.sqlite3"
        payload = {"date": "2026-10-05", "text": "Açık iş"}
        with patch.object(Store, "_HANDOVER_LIMIT", 2):
            with Store(path) as store:
                first = store.add_handover_note(payload)
                with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                    with self.assertRaises(RuntimeError):
                        store.add_handover_note(payload)
                    with self.assertRaises(RuntimeError):
                        store.update_handover_note(first["id"], status="read")
                self.assertEqual([(item["id"], item["status"]) for item in store.handover_notes()],
                                 [(first["id"], "open")])
                self.assertFalse(store.connection.in_transaction)
            barrier = threading.Barrier(2)
            results = []

            def create():
                with Store(path) as store:
                    barrier.wait(timeout=10)
                    try:
                        results.append(store.add_handover_note(payload)["id"])
                    except ValueError as exc:
                        results.append(str(exc))

            threads = [threading.Thread(target=create) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
                self.assertFalse(thread.is_alive())
            self.assertEqual(len(results), 2)
            self.assertEqual(sum("sınırına ulaşıldı" in result for result in results), 1)
            status, response = self.json_request("/api/handover", "POST", payload)
            self.assertEqual(status, 400)
            self.assertIn("mevcut kayıtlar silinmedi", response["error"])
            with Store(path) as store:
                notes = store.handover_notes()
                self.assertEqual(len(notes), 2)
                self.assertIn(first["id"], [note["id"] for note in notes])
            barrier = threading.Barrier(2)
            errors = []

            def mark_read(note_id):
                with Store(path) as store:
                    barrier.wait(timeout=10)
                    try:
                        store.update_handover_note(note_id, status="read")
                    except Exception as exc:
                        errors.append(exc)

            threads = [threading.Thread(target=mark_read, args=(note["id"],)) for note in notes]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
                self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            with Store(path) as store:
                notes = store.handover_notes()
                self.assertEqual([note["status"] for note in notes], ["read", "read"])
                with store.connection:
                    store._write_setting("handover_notes", [notes[0], "bozuk kayıt"])
                with self.assertRaisesRegex(ValueError, "mevcut kayıtlar değiştirilmedi"):
                    store.handover_notes()
                with self.assertRaisesRegex(ValueError, "mevcut kayıtlar değiştirilmedi"):
                    store.add_handover_note(payload)
                with self.assertRaisesRegex(ValueError, "mevcut kayıtlar değiştirilmedi"):
                    store.update_handover_note(notes[0]["id"], delete=True)
                self.assertEqual(store._setting("handover_notes", []), [notes[0], "bozuk kayıt"])
                self.assertFalse(store.connection.in_transaction)
            status, response = self.json_request("/api/handover?from=2026-10-05&to=2026-10-05")
            self.assertEqual(status, 400)
            self.assertIn("mevcut kayıtlar değiştirilmedi", response["error"])

    def test_handover_read_acknowledgment_persists_without_claiming_and_carries_forward(self):
        _, created = self.json_request("/api/handover", "POST", {
            "date": "2026-10-05", "section": "MARKET", "shift": "Sabah",
            "text": "Okunma durumunu sınayan görev",
        })
        note_id = created["note"]["id"]
        self.assertEqual((created["note"]["status"], created["note"]["done"]), ("open", False))
        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": note_id, "done": False,
        })[0], 200)
        _, legacy_open = self.json_request("/api/handover?from=2026-10-05&to=2026-10-05")
        self.assertEqual(
            (legacy_open["notes"][0]["status"], legacy_open["notes"][0]["done"]),
            ("open", False),
        )

        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": note_id, "status": "read",
        })[0], 200)
        _, read_note = self.json_request("/api/handover?from=2026-10-05&to=2026-10-05")
        read = read_note["notes"][0]
        self.assertEqual((read["status"], read["done"], read["claimed_by"]), ("read", False, ""))
        self.assertTrue(read["read_by"])
        self.assertTrue(read["read_at"])
        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": note_id, "status": "completed",
        })[0], 400)

        _, next_day_notes = self.json_request("/api/handover?from=2026-10-06&to=2026-10-06")
        carried = next(note for note in next_day_notes["notes"] if note["id"] == note_id)
        self.assertEqual(carried["status"], "read")
        self.assertEqual(carried["claimed_by"], "")
        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": note_id, "status": "claimed",
        })[0], 200)
        _, claimed_notes = self.json_request("/api/handover?from=2026-10-06&to=2026-10-06")
        claimed = next(note for note in claimed_notes["notes"] if note["id"] == note_id)
        self.assertEqual(claimed["status"], "claimed")
        self.assertTrue(claimed["claimed_by"])
        self.assertEqual(claimed["read_by"], read["read_by"])

        self.assertEqual(self.json_request("/api/handover", "POST", {
            "id": note_id, "status": "completed",
        })[0], 200)
        _, completed_notes = self.json_request("/api/handover?from=2026-10-05&to=2026-10-05")
        completed = next(note for note in completed_notes["notes"] if note["id"] == note_id)
        self.assertEqual((completed["status"], completed["done"]), ("completed", True))
        self.assertFalse(any(note["id"] == note_id for note in self.json_request(
            "/api/handover?from=2026-10-06&to=2026-10-06")[1]["notes"]))

    def test_new_month_reports_concurrent_target_change_without_locking_source(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        original_save = Store.save_schedule_month
        def competing_save(store, month, entries, revision, **kwargs):
            with Store(self.server.data_path) as other:
                concurrent = [{**entries[0], "row_id": "concurrent"}]
                self.assertIsNotNone(original_save(other, month, concurrent, ""))
            return original_save(store, month, entries, revision, **kwargs)
        with patch.object(Store, "save_schedule_month", competing_save):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            })
        self.assertEqual(status, 400, result)
        self.assertIn("sihirbaz sırasında değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-11")["entries"][0]["row_id"], "concurrent")
            self.assertNotIn("2026-10", store.locked_periods())
            self.assertEqual(store.change_history(action="month.wizard"), [])

    def test_new_month_rechecks_source_before_saving_target(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        original_save = Store.save_schedule_month
        def change_source(store, month, entries, revision, **kwargs):
            with Store(self.server.data_path) as other:
                previous = other.schedule_month("2026-10")
                changed = [{**previous["entries"][0], "days": {
                    "2026-10-31": {"kind": "work", "start": "08:00", "end": "16:00"},
                }}]
                self.assertIsNotNone(original_save(other, "2026-10", changed, previous["revision"]))
            return original_save(store, month, entries, revision, **kwargs)
        with patch.object(Store, "save_schedule_month", change_source):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": True, "lock_previous": True,
            })
        self.assertEqual(status, 400, result)
        self.assertIn("Kaynak vardiya veya etkin personel değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-11")["entries"], [])
            self.assertNotIn("2026-10", store.locked_periods())
            self.assertEqual(store.change_history(action="month.wizard"), [])

    def test_new_month_reports_saved_plan_when_manager_session_expires_before_lock(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        original_save = Store.save_schedule_month
        def revoke_after_save(store, month, entries, revision, **kwargs):
            saved = original_save(store, month, entries, revision, **kwargs)
            self.server.sessions.clear()
            return saved
        with patch.object(Store, "save_schedule_month", revoke_after_save):
            status, result, _ = self.cookie_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            }, cookie=admin)
        self.assertEqual(status, 500, result)
        self.assertIn("2026-11 vardiyası kaydedildi", result["error"])
        self.assertIn("sonraki adım tamamlanamadı", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(len(store.schedule_month("2026-11")["entries"]), 1)
            self.assertNotIn("2026-10", store.locked_periods())
            self.assertEqual(store.change_history(action="month.wizard"), [])

    def test_new_month_rechecks_active_personnel_before_saving_target(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        original_save = Store.save_schedule_month
        def deactivate_before_save(store, month, entries, revision, **kwargs):
            with Store(self.server.data_path) as other:
                other.set_person_active(person["id"], False)
            return original_save(store, month, entries, revision, **kwargs)
        with patch.object(Store, "save_schedule_month", deactivate_before_save):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            })
        self.assertEqual(status, 400, result)
        self.assertIn("etkin personel değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-11")["entries"], [])
            self.assertNotIn("2026-10", store.locked_periods())

    def test_new_month_does_not_lock_source_changed_after_target_save(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        original_save = Store.save_schedule_month
        def change_source_after_save(store, month, entries, revision, **kwargs):
            saved = original_save(store, month, entries, revision, **kwargs)
            with Store(self.server.data_path) as other:
                previous = other.schedule_month("2026-10")
                changed = [{**previous["entries"][0], "days": {
                    "2026-10-31": {"kind": "work", "start": "08:00", "end": "16:00"},
                }}]
                self.assertIsNotNone(original_save(other, "2026-10", changed, previous["revision"]))
            return saved
        with patch.object(Store, "save_schedule_month", change_source_after_save):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            })
        self.assertEqual(status, 500, result)
        self.assertIn("2026-11 vardiyası kaydedildi", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(len(store.schedule_month("2026-11")["entries"]), 1)
            self.assertNotIn("2026-10", store.locked_periods())
            self.assertEqual(store.change_history(action="month.wizard"), [])

    def test_new_month_rechecks_manager_session_before_saving_plan(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        status, _, admin = self.cookie_request("/api/users", "PUT", {
            "username": "Admin", "password": "abcdef", "role": "admin",
        })
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change
        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()
        with patch.object(Store, "_backup_before_change", backup_then_revoke):
            status, result, _ = self.cookie_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu artık geçerli değil", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_month("2026-11")["entries"], [])
            self.assertNotIn("2026-10", store.locked_periods())

    def test_new_month_reports_completed_steps_when_final_history_fails(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        original_record = Store.record_change
        def fail_final_history(store, action, *args, **kwargs):
            if action == "month.wizard":
                raise sqlite3.OperationalError("sentetik teknik ayrıntı")
            return original_record(store, action, *args, **kwargs)
        with patch.object(Store, "record_change", fail_final_history):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            })
        self.assertEqual(status, 500, result)
        self.assertIn("2026-11 vardiyası kaydedildi", result["error"])
        self.assertIn("2026-10 dönemi kilitlendi", result["error"])
        self.assertNotIn("sentetik teknik ayrıntı", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(len(store.schedule_month("2026-11")["entries"]), 1)
            self.assertIn("2026-10", store.locked_periods())
            self.assertEqual(store.change_history(action="month.wizard"), [])

    def test_new_month_reports_completed_steps_after_unexpected_history_error(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        original_record = Store.record_change

        def fail_final_history(store, action, *args, **kwargs):
            if action == "month.wizard":
                raise RuntimeError("sentetik teknik ayrıntı")
            return original_record(store, action, *args, **kwargs)

        with patch.object(Store, "record_change", fail_final_history):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": True,
                "fill_pattern": False, "lock_previous": True,
            })
        self.assertEqual(status, 500, result)
        self.assertIn("2026-11 vardiyası kaydedildi", result["error"])
        self.assertIn("2026-10 dönemi kilitlendi", result["error"])
        self.assertNotIn("sentetik teknik ayrıntı", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(len(store.schedule_month("2026-11")["entries"]), 1)
            self.assertIn("2026-10", store.locked_periods())
            self.assertEqual(store.change_history(action="month.wizard"), [])
            self.assertEqual(store.technical_error_history()[0]["error_type"], "RuntimeError")

    def test_new_month_does_not_lock_a_missing_previous_period(self):
        status, result = self.json_request("/api/workspace/new-month", "POST", {
            "month": "2026-11", "copy_roster": True,
            "fill_pattern": False, "lock_previous": True,
        })
        self.assertEqual(status, 400, result)
        self.assertIn("arşiv kaydı bulunamadı", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.locked_periods(), [])
            self.assertEqual(store.schedule_month("2026-11")["entries"], [])

    def test_new_month_lock_request_handles_concurrent_unlock(self):
        person = self.add_person("Sentetik")
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": [{
                "row_id": "source", "employee_id": person["id"],
                "section": "MARKET", "slot": 1, "days": {},
            }],
        })
        self.assertEqual(status, 200)
        with Store(self.server.data_path) as store:
            store.set_period_locked("2026-10", True)
        original_lock = Store.set_period_locked
        def unlock_before_write(store, month, locked, reason="", **kwargs):
            with Store(self.server.data_path) as other:
                original_lock(other, month, False, "Sentetik yarış")
            return original_lock(store, month, locked, reason, **kwargs)
        with patch.object(Store, "set_period_locked", unlock_before_write):
            status, result = self.json_request("/api/workspace/new-month", "POST", {
                "month": "2026-11", "copy_roster": False,
                "fill_pattern": False, "lock_previous": True,
            })
        self.assertEqual(status, 200, result)
        self.assertTrue(result["locked"])
        with Store(self.server.data_path) as store:
            self.assertIn("2026-10", store.locked_periods())

    def test_workspace_settings_transfer_problem_report_sample_new_month_branches_and_phone(self):
        import io as _io
        import zipfile as _zipfile
        from urllib.request import urlopen as _urlopen
        import workspace_tools
        # Örnek veri yalnız boş veri dosyasına yüklenir.
        status, sample = self.json_request("/api/workspace/sample-data", "POST", {"month": "2026-10"})
        self.assertEqual(status, 200, sample)
        self.assertEqual(sample["people"], 6)
        status, error = self.json_request("/api/workspace/sample-data", "POST", {"month": "2026-10"})
        self.assertEqual(status, 400)
        status, schedule = self.json_request("/api/schedule?month=2026-10")
        self.assertEqual(len(schedule["entries"]), 6)
        night = [row for row in schedule["entries"] if any(
            cell.get("start") == "00:00" and cell.get("end") == "08:00" for cell in row["days"].values())]
        self.assertTrue(night, "24:00 girişi gece yarısı (00:00) olarak saklanmalı")

        # Ayar dışa aktarımı: biçim + kişisel veri yok.
        status, headers, body = self.request("/api/reports/settings-export")
        self.assertEqual(status, 200)
        exported = json.loads(body.decode("utf-8"))
        self.assertEqual(exported["format"], "vardiya-puantaj-ayarlar")
        self.assertIn("quick_entries", exported["settings"])
        self.assertNotIn("Örnek Ayşe", body.decode("utf-8"))
        # İçe aktarma: geçerli grup uygulanır, bozuk grup atlanır, yedek alınır.
        exported["settings"]["overtime_settings"] = {**exported["settings"]["overtime_settings"], "daily_limit_hours": 9}
        exported["settings"]["quick_entries"] = "bozuk"
        status, result = self.json_request("/api/workspace/settings-import", "POST", {
            "data": exported, "keys": ["overtime_settings", "quick_entries"]})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["applied"], ["Fazla mesai kuralları"])
        self.assertEqual([item["key"] for item in result["skipped"]], ["quick_entries"])
        self.assertTrue(result["backup"])
        status, overtime = self.json_request("/api/overtime-settings")
        self.assertEqual(overtime["daily_limit_hours"], 9)
        status, error = self.json_request("/api/workspace/settings-import", "POST", {"data": {"format": "x"}})
        self.assertEqual(status, 400)

        # Sorun raporu: zip içinde isim veya veritabanı yok.
        status, headers, body = self.request("/api/reports/problem-report")
        self.assertEqual(status, 200)
        with _zipfile.ZipFile(_io.BytesIO(body)) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, {"README.txt", "sistem.json", "saglik_kontrolu.json", "sayilar.json", "ayarlar.json"})
            joined = "".join(archive.read(name).decode("utf-8") for name in names)
        self.assertNotIn("Örnek", joined)

        # Yeni ay sihirbazı: dizilim + son hafta deseni + önceki ayı kilitleme.
        status, wizard = self.json_request("/api/workspace/new-month", "POST", {
            "month": "2026-11", "copy_roster": True, "fill_pattern": True, "lock_previous": True})
        self.assertEqual(status, 200, wizard)
        self.assertEqual(wizard["rows"], 6)
        self.assertTrue(wizard["locked"])
        status, november = self.json_request("/api/schedule?month=2026-11")
        october_last = {}
        for row in schedule["entries"]:
            october_last[(row["employee_id"], row["section"])] = row["days"]
        filled = [row for row in november["entries"] if row["days"]]
        self.assertFalse(filled, "Ekim son haftası boş olduğu için desen gün eklememeli")
        status, locked = self.json_request("/api/workspace/new-month", "POST", {
            "month": "2026-11", "copy_roster": True, "fill_pattern": False, "lock_previous": False})
        self.assertEqual(status, 400, "Dolu ayın üzerine yazılmamalı")
        status, error = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": schedule["revision"], "entries": []})
        self.assertEqual(status, 400, "Önceki ay kilitlenmiş olmalı")

        # Şubeler: ekle, seç (yeniden başlatma gerekir), ana şube kaldırılamaz.
        status, branches = self.json_request("/api/workspace/branches")
        self.assertEqual(branches["running"], "ana")
        status, branches = self.json_request("/api/workspace/branches", "POST", {"action": "add", "name": "Merkez İstasyon"})
        self.assertEqual(status, 200, branches)
        new_id = [item["id"] for item in branches["branches"] if item["name"] == "Merkez İstasyon"][0]
        self.assertEqual(new_id, "merkez-istasyon")
        status, branches = self.json_request("/api/workspace/branches", "POST", {"action": "switch", "id": new_id, "restart": True})
        self.assertTrue(branches["restart_required"])
        self.assertFalse(branches.get("restarting"), "Kaynak koddan çalışırken uygulama kapatılmamalı")
        status, error = self.json_request("/api/workspace/branches", "POST", {"action": "remove", "id": "ana"})
        self.assertEqual(status, 400)
        root = Path(self.temp.name)
        self.assertEqual(workspace_tools.resolve_data_file(root / "vardiya_puantaj.sqlite3"),
                         root / "subeler" / "merkez-istasyon" / "vardiya_puantaj.sqlite3")

        # Telefon görünümü: varsayılan kapalı, belirteçsiz erişim reddedilir, salt okunur hafta tablosu.
        status, phone = self.json_request("/api/workspace/phone")
        self.assertFalse(phone["running"])
        workspace_tools.PhoneViewServer.host = "127.0.0.1"
        try:
            status, phone = self.json_request("/api/workspace/phone", "POST", {"action": "start"})
        finally:
            workspace_tools.PhoneViewServer.host = "0.0.0.0"
        self.assertTrue(phone["running"], phone)
        port = phone["port"]
        token = phone["urls"][0].split("t=")[1]
        try:
            with self.assertRaises(HTTPError) as refused:
                _urlopen(f"http://127.0.0.1:{port}/m?t=yanlis")
            with refused.exception:
                self.assertEqual(refused.exception.code, 403)
            with _urlopen(f"http://127.0.0.1:{port}/m?t={token}&d=2026-10-05") as response:
                page = response.read().decode("utf-8")
            self.assertIn("05.10 – 11.10.2026", page)
            self.assertIn("Örnek Ayşe", page)
            self.assertIn("08:00–16:00", page)
            self.assertNotIn("{token}", page)
        finally:
            status, phone = self.json_request("/api/workspace/phone", "POST", {"action": "stop"})
        self.assertFalse(phone["running"])

    def test_mobile_diagnostics_route_and_private_technical_error_trace(self):
        self.server.mobile_diagnostics = {
            "service": {"status": "ok", "message": "Sentetik HTTPS hizmeti çalışıyor."},
            "network": {"status": "warning", "message": "Ağ ayrıca doğrulanmalı."},
            "address": {"status": "ok", "message": "HTTPS adresi geçerli."},
            "certificate": {"status": "ok", "message": "Sertifika geçerli."},
            "addresses": [],
        }
        status, diagnostics = self.json_request("/api/workspace/mobile-diagnostics")
        self.assertEqual(status, 200)
        self.assertEqual(diagnostics, self.server.mobile_diagnostics)

        with patch.object(app_server.ScheduleRequestHandler, "_dashboard",
                          side_effect=RuntimeError("Kişi adı ve gizli hata metni")):
            status, failed = self.json_request("/api/dashboard?date=2026-10-01")
        self.assertEqual(status, 500)
        self.assertNotIn("Kişi adı", repr(failed))
        self.assertEqual(failed["operation"], "yönetici özeti")
        self.assertRegex(failed["error_code"], r"^VP-[A-F0-9]{10}$")
        self.assertRegex(failed["operation_id"], r"^[a-f0-9]{16}$")

        status, records = self.json_request("/api/diagnostics/errors")
        self.assertEqual(status, 200)
        self.assertEqual(len(records["events"]), 1)
        event = records["events"][0]
        self.assertEqual((event["app_version"], event["stage"], event["error_type"]),
                         (app_server.version.APP_VERSION, "GET /api/dashboard", "RuntimeError"))
        self.assertEqual(event["operation_id"], failed["operation_id"])
        self.assertEqual(event["error_code"], failed["error_code"])
        self.assertEqual(event["steps"], [
            "request_received", "route_resolved", "authorization_passed", "operation_started",
            "operation_failed", "error_code_assigned", "diagnostic_record_prepared",
        ])
        self.assertNotIn("Kişi adı", repr(event))
        self.assertNotIn("gizli hata metni", repr(event))

    def test_technical_error_steps_migrate_legacy_database_schema(self):
        from storage import SCHEMA_VERSION, Store

        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                "CREATE TABLE form_templates (id TEXT PRIMARY KEY, name TEXT NOT NULL, "
                "category TEXT NOT NULL, extension TEXT NOT NULL, content BLOB NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE technical_error_events (id INTEGER PRIMARY KEY, operation_id TEXT NOT NULL, "
                "occurred_at TEXT NOT NULL, app_version TEXT NOT NULL, stage TEXT NOT NULL, "
                "error_code TEXT NOT NULL, error_type TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE portal_plan_views (token_hash TEXT NOT NULL, month TEXT NOT NULL, "
                "revision TEXT NOT NULL, viewed_at INTEGER NOT NULL, PRIMARY KEY(token_hash, month))"
            )
            connection.execute(
                "INSERT INTO portal_plan_views VALUES ('legacy-token', '2026-03', ?, 1)",
                ("a" * 32,),
            )
            connection.execute("PRAGMA user_version=1")
            connection.commit()
        finally:
            connection.close()
        with Store(legacy_path) as store:
            columns = {row[1] for row in store.connection.execute(
                "PRAGMA table_info(technical_error_events)"
            )}
            self.assertIn("steps_json", columns)
            view_columns = {row[1] for row in store.connection.execute(
                "PRAGMA table_info(portal_plan_views)"
            )}
            self.assertIn("confirmed", view_columns)
            self.assertEqual(store.connection.execute(
                "SELECT confirmed FROM portal_plan_views WHERE token_hash='legacy-token'"
            ).fetchone()[0], 0)
            self.assertEqual(store.connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            store.record_technical_error(
                "0123456789abcdef", "test-version", "GET /api/test", "VP-ABCDEF0123",
                "RuntimeError", ["request_received", "operation_failed"],
            )
            event = store.technical_error_history()[0]
            self.assertEqual(event["steps"], ["request_received", "operation_failed"])
    def test_support_package_preview_matches_zip_and_excludes_free_text(self):
        import zipfile
        from storage import Store
        path = "/api/reports/problem-report"
        person = self.add_person("Destek Gizlilik Denemesi")
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("test.private", {"smtp_subject": "Ozel-Baslik", "password": "test-parolasi"})
            store.record_change("ornek@example.test", "Ozel-Baslik", {"person": person["name"]})
        status, preview = self.json_request(path + "?preview=1")
        self.assertEqual(status, 200, preview)
        reviewed_path = path + "?review=" + preview["review"]
        status, _, binary = self.request(reviewed_path)
        self.assertEqual(status, 200)
        with zipfile.ZipFile(BytesIO(binary)) as archive:
            contents = {n: archive.read(n).decode("utf-8") for n in archive.namelist()}
        self.assertEqual(contents, preview["files"])
        for private in (person["name"], "Ozel-Baslik", "test-parolasi", "ornek@example.test", str(self.server.data_path)):
            self.assertNotIn(private, str(contents))
        self.add_person("Onizlemeden Sonra")
        self.assertEqual(self.request(reviewed_path)[0], 400)

    def test_print_settings_helpers_filename_template_and_preview(self):
        person = self.add_person("Çıktı Kişi")
        days = {f"2026-10-{day:02d}": {"kind": "work", "start": "09:00", "end": "17:00"} for day in range(1, 32)}
        days["2026-10-05"] = {"kind": "sick_leave"}
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [{
            "row_id": "out-1", "employee_id": person["id"], "section": "MARKET", "slot": 1, "days": days,
        }]})
        self.assertEqual(status, 200)
        # Şablon katmanına kaydedilen yazdırma ayarı, kendi biçimi olan ayda da hatırlanır.
        page_setup = {"orientation": "landscape", "fit_width": 1, "fit_height": 0, "header_text": "İSTASYON & İSTASYON",
                      "footer_text": "Hazırlayan: ____", "page_numbers": True, "code_dropdown": True, "highlight_codes": True}
        settings = {"sheets": {
            "attendance:template:0": {"cells": {}, "hide_notes": False, "zoom": 100, "page_setup": page_setup},
            "attendance:2026-10:0": {"cells": {"2:2": {"color": "#ddebf7"}}, "hide_notes": False, "zoom": 90},
        }, "quick_colors": {}}
        status, result = self.json_request("/api/workbook-settings", "PUT", settings)
        self.assertEqual(status, 200, result)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).active
        self.assertEqual(ws.page_setup.orientation, "landscape")
        self.assertEqual(ws.print_title_rows, "$1:$3")
        self.assertEqual(ws.print_title_cols, "$A:$B")
        self.assertEqual(ws.oddHeader.center.text, "İSTASYON && İSTASYON")
        self.assertEqual(ws.oddFooter.left.text, "Hazırlayan: ____")
        self.assertEqual(ws.oddFooter.right.text, "Sayfa &P / &N")
        status, preview = self.json_request("/api/export-preview?kind=attendance&month=2026-10")
        self.assertEqual(status, 200, preview)
        self.assertIn("1 sayfa genişlik", preview["html"])
        self.assertIn("Yinelenen başlıklar hesaba katılır", preview["html"])
        validations = ws.data_validations.dataValidation
        self.assertEqual(len(validations), 1)
        self.assertIn("G.Ç", validations[0].formula1)
        self.assertFalse(validations[0].showErrorMessage, "açılır liste özel kodları engellememeli")
        self.assertIn(str(validations[0].sqref).split()[0], ("C4", "C4:C4"))
        self.assertEqual(len(str(validations[0].sqref).split()), 31)
        rules = [rule for ranges in ws.conditional_formatting for rule in ranges.rules]
        self.assertIn('EXACT(C4,"R")', [formula for rule in rules for formula in rule.formula])
        self.assertEqual(ws["G4"].value, "R")
        self.assertEqual(ws["C4"].value, "X")
        # Yardımcılar kapalıyken çıktı şablondaki gibi kalır.
        settings["sheets"]["attendance:template:0"]["page_setup"] = {"orientation": "landscape"}
        self.json_request("/api/workbook-settings", "PUT", settings)
        ws = load_workbook(BytesIO(self.request("/api/export?kind=attendance&month=2026-10")[2])).active
        self.assertFalse(ws.data_validations.dataValidation)
        self.assertFalse(ws.oddFooter.right.text)
        self.assertEqual(ws.print_title_rows, "$1:$3")
        bad = json.loads(json.dumps(settings))
        bad["sheets"]["attendance:template:0"]["page_setup"] = {"footer_text": "x" * 121}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", bad)[0], 400)

        status, naming = self.json_request("/api/export-name?kind=attendance&month=2026-10")
        self.assertEqual((status, naming["filename"]), (200, "PUANTAJ_2026-10.xlsx"))
        status, result = self.json_request("/api/ui-settings", "PUT", {"export": {
            "filename_template": "{AYADI} {YIL}/{TUR} {HAFTA}", "last_folder": "C:\\Çıktılar"}})
        self.assertEqual(status, 200, result)
        naming = self.json_request("/api/export-name?kind=schedule&month=2026-10&week=1")[1]
        self.assertEqual(naming, {"filename": "EKİM 2026_VARDIYA_LISTESI 2.HAFTA.xlsx", "folder": "C:\\Çıktılar"})
        self.assertEqual(self.json_request("/api/export-name?kind=attendance&month=2026-10")[1]["filename"],
                         "EKİM 2026_PUANTAJ.xlsx")
        self.assertEqual(self.json_request("/api/ui-settings", "PUT", {"export": {"filename_template": "{}", "last_folder": ""}})[0], 400)

        status, preview = self.json_request("/api/export-preview?kind=attendance&month=2026-10")
        self.assertEqual(status, 200, preview)
        html = preview["html"]
        self.assertTrue(html.startswith('<table class="xl-preview"'))
        self.assertIn("İSTASYON EKİM 2026 PUANTAJ", html)
        self.assertIn("Çıktı Kişi", html)
        self.assertIn('colspan="', html, "birleştirilmiş hücreler önizlemede korunmalı")
        status, preview = self.json_request("/api/export-preview?kind=schedule&month=2026-10&week=0")
        self.assertEqual(status, 200, preview)
        self.assertIn("Çıktı Kişi", preview["html"])
        schedule_sheet = load_workbook(BytesIO(self.request(
            "/api/export?kind=schedule&month=2026-10&week=0",
        )[2])).active
        self.assertEqual(schedule_sheet.print_title_rows, "$1:$3")
        self.assertEqual(schedule_sheet.print_title_cols, "$B:$C")

    def test_excel_preview_estimates_print_pages_and_marks_boundaries(self):
        import export_preview

        workbook = Workbook()
        sheet = workbook.active
        sheet.page_setup.paperSize = 9
        sheet.page_setup.orientation = "portrait"
        sheet.sheet_properties.pageSetUpPr.fitToPage = False
        for column in range(1, 4):
            sheet.column_dimensions[get_column_letter(column)].width = 80
            sheet.cell(1, column, f"Column {column}")
        data = BytesIO()
        workbook.save(data)

        html = export_preview.workbook_html(data.getvalue())

        self.assertIn("3 sayfa genişlik × 1 sayfa yükseklik (3 sayfa)", html)
        self.assertIn("border-left:2px dashed #c24f35", html)
        self.assertIn("yazıcı ayarlarına göre değişebilir", html)

        sheet.print_area = "A1:B2"
        data = BytesIO()
        workbook.save(data)
        html = export_preview.workbook_html(data.getvalue())
        self.assertIn("Yazdırma alanı dışında kalıp yazdırılmayacak dolu hücre: 1.", html)

        sheet["B2"] = "inside"
        sheet.print_area = "B2:C3"
        data = BytesIO()
        workbook.save(data)
        html = export_preview.workbook_html(data.getvalue())
        self.assertIn(">inside</td>", html)
        self.assertNotIn(">Column 1</td>", html)
        sheet.column_dimensions["B"].width = 200
        data = BytesIO()
        workbook.save(data)
        html = export_preview.workbook_html(data.getvalue())
        self.assertIn("Tek sayfaya sığmayan: 1 sütun, 0 satır.", html)

    def test_excel_preview_fits_grouped_columns_with_repeated_titles(self):
        from export_preview import workbook_html

        book = Workbook()
        sheet = book.active
        sheet.append(list("ABCDEFG"))
        sheet.column_dimensions.group("A", "G", hidden=False)
        sheet.column_dimensions["A"].width = 35
        sheet.print_title_cols = "A:A"
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToHeight = 0
        for width, pages in ((None, 1), (0, 6), (2, 2)):
            with self.subTest(width=width):
                sheet.page_setup.fitToWidth = width
                output = BytesIO()
                book.save(output)
                html = workbook_html(output.getvalue())
                self.assertIn(f"{pages} sayfa genişlik × 1 sayfa yükseklik", html)
                self.assertEqual(html.count('<col style="width:250px">'), 7)

    def test_excel_preview_reserves_print_titles_outside_print_area(self):
        from export_preview import workbook_html

        book = Workbook()
        sheet = book.active
        sheet.print_area = "A3:A5"
        sheet.print_title_rows = "1:2"
        for i in range(1, 6):
            sheet.row_dimensions[i].height = 210
            sheet.cell(i, 1, i)
        sheet.row_dimensions[2].hidden = True
        sheet.sheet_properties.pageSetUpPr.fitToPage = False
        data = BytesIO()
        book.save(data)
        self.assertIn("1 sayfa genişlik × 2 sayfa yükseklik", workbook_html(data.getvalue()))

    def test_fit_reserves_titles_on_every_trial_page_but_not_twice_in_print(self):
        from export_preview import workbook_html

        book = Workbook()
        sheet = book.active
        sheet.page_setup.paperSize = sheet.PAPERSIZE_LETTER
        sheet.page_margins.top = sheet.page_margins.bottom = 1  # 648 printable points
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 0
        for i, height in enumerate((140, 190, 190, 190, 190), 1):
            sheet.cell(i, 1, i)
            sheet.row_dimensions[i].height = height

        def preview():
            output = BytesIO()
            book.save(output)
            return workbook_html(output.getvalue())

        sheet.page_setup.fitToHeight = 2
        self.assertIn("Tahmini ölçek: %100.", preview())
        sheet.print_title_rows = "1:1"
        html = preview()
        # At 99% the first three rows plus the title reserve do not fit;
        # their 660 points fit at 98%. Dividing total height by two misses this.
        self.assertIn("Tahmini ölçek: %98.", html)
        self.assertIn("2 sayfa yükseklik", html)
        sheet.print_area = "A1:A3"
        sheet.page_setup.fitToHeight = 0
        html = preview()
        self.assertIn("Tahmini ölçek: %100.", html)
        self.assertIn("1 sayfa yükseklik", html)

    def test_excel_preview_discloses_truncation_and_limited_outside_check(self):
        import export_preview

        workbook = Workbook()
        sheet = workbook.active
        sheet["A1"] = "visible"
        sheet["A161"] = "outside scanned rows"
        data = BytesIO()
        workbook.save(data)
        html = export_preview.workbook_html(data.getvalue())
        self.assertIn("sayfa tahmini yalnız gösterilen alan içindir", html)
        self.assertNotIn("outside scanned rows", html)

        sheet.print_area = "A1:A1"
        data = BytesIO()
        workbook.save(data)
        html = export_preview.workbook_html(data.getvalue())
        self.assertIn("dolu hücre denetimi yalnız ilk 160 satır ve 60 sütunla sınırlıdır", html)
        self.assertNotIn("sayfa tahmini yalnız gösterilen alan içindir", html)

    def test_exports_match_template_structure_cell_by_cell(self):
        def signature(cell):
            border = cell.border
            return (
                cell.font.name, cell.font.sz, bool(cell.font.b),
                border.left.style, border.right.style, border.top.style, border.bottom.style,
                cell.alignment.horizontal, cell.alignment.vertical, bool(cell.alignment.wrap_text),
                cell.number_format,
            )

        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        exported = load_workbook(BytesIO(body))
        template = load_workbook(ROOT / "templates" / "weekly_schedule.xlsx")
        self.assertEqual(exported.sheetnames, template.sheetnames)
        for out, ref in zip(exported.worksheets, template.worksheets):
            self.assertEqual(out.dimensions, ref.dimensions)
            self.assertEqual(out.page_setup.orientation, ref.page_setup.orientation)
            for letter, dimension in ref.column_dimensions.items():
                self.assertEqual(out.column_dimensions[letter].width, dimension.width, letter)
            for row, dimension in ref.row_dimensions.items():
                self.assertEqual(out.row_dimensions[row].height, dimension.height, f"{out.title} row {row}")
            out_merges = {str(item) for item in out.merged_cells.ranges}
            ref_merges = {str(item) for item in ref.merged_cells.ranges}
            self.assertLessEqual(out_merges, ref_merges)
            self.assertTrue({item for item in ref_merges if int(re.sub(r"\D", "", item.split(":")[0])) <= 3} <= out_merges)
            for row in range(1, 4):
                for column in range(1, ref.max_column + 1):
                    expected, actual = ref.cell(row, column), out.cell(row, column)
                    self.assertEqual(signature(actual), signature(expected), f"{out.title}!{actual.coordinate}")
                    if not isinstance(expected.value, str) or expected.value.strip():
                        self.assertEqual(actual.value, expected.value, f"{out.title}!{actual.coordinate}")

        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        out = load_workbook(BytesIO(body)).active
        ref = load_workbook(ROOT / "templates" / "attendance.xlsx").active
        dropped = 34  # NORMAL MESAİ sütunu şablondan çıkarıldı; sonrakiler bir sola kayar.
        source = lambda column: column if column < dropped else column + 1
        self.assertEqual(out.max_column, ref.max_column - 1)
        self.assertEqual(out.max_row, ref.max_row)
        self.assertEqual(len(out.merged_cells.ranges), len(ref.merged_cells.ranges))
        for column in range(1, out.max_column + 1):
            self.assertEqual(out.column_dimensions[get_column_letter(column)].width,
                             ref.column_dimensions[get_column_letter(source(column))].width, column)
        for row, dimension in ref.row_dimensions.items():
            self.assertEqual(out.row_dimensions[row].height, dimension.height, f"row {row}")
        for row in list(range(2, 6)) + list(range(37, ref.max_row + 1)):
            for column in range(1, out.max_column + 1):
                expected, actual = ref.cell(row, source(column)), out.cell(row, column)
                if column == dropped - 1 and row < 6:
                    continue  # sağ kenarlık, silinen sütunun yerine bitişik sütuna taşınır
                self.assertEqual(signature(actual)[:3] + signature(actual)[7:10], signature(expected)[:3] + signature(expected)[7:10],
                                 f"{actual.coordinate}")
        headers = [out.cell(3, column).value for column in range(34, out.max_column + 1)]
        self.assertNotIn("NORMAL MESAİ", headers)
        self.assertIn("KESİNTİ", headers)

    def upload_table_template(self, kind, workbook):
        buffer = BytesIO()
        workbook.save(buffer)
        return self.json_request("/api/table-templates/upload", "POST", {
            "kind": kind, "content": base64.b64encode(buffer.getvalue()).decode("ascii"),
        })

    def test_table_template_upload_validates_layout_and_drives_exports(self):
        status, templates = self.json_request("/api/table-templates")
        self.assertEqual(status, 200)
        self.assertFalse(templates["schedule"]["custom"])
        self.assertEqual(len(templates["schedule"]["sheets"]), 5)
        status, headers, original = self.request("/api/table-templates/download?kind=schedule")
        self.assertEqual(status, 200)
        self.assertIn("VARDIYA_SABLONU.xlsx", headers["Content-Disposition"])

        inserted = load_workbook(BytesIO(original))
        inserted.worksheets[2].insert_rows(10)
        status, result = self.upload_table_template("schedule", inserted)
        self.assertEqual(status, 400)
        self.assertIn("Satır/sütun eklemeyin", result["error"])
        unmerged = load_workbook(BytesIO(original))
        unmerged.worksheets[0].unmerge_cells(str(next(iter(unmerged.worksheets[0].merged_cells.ranges))))
        status, result = self.upload_table_template("schedule", unmerged)
        self.assertEqual(status, 400)
        self.assertIn("birleştirilmiş", result["error"])
        self.assertFalse(self.json_request("/api/table-templates")[1]["schedule"]["custom"])

        edited = load_workbook(BytesIO(original))
        for ws in edited.worksheets:
            ws["N35"] = "İSTASYON ŞEFİ"
        edited.worksheets[0]["V40"].value = None  # empty styled cell beyond the layout is trimmed
        status, result = self.upload_table_template("schedule", edited)
        self.assertEqual(status, 200, result)
        self.assertTrue(result["custom"])
        self.assertIn("İSTASYON ŞEFİ", self.request("/api/template?kind=schedule&sheet=0")[2].decode("utf-8"))
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body))
        self.assertEqual(workbook.worksheets[0]["N35"].value, "İSTASYON ŞEFİ")
        self.assertEqual(workbook.worksheets[0].max_row, 35)

        status, created = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        self.assertEqual(created["backup"]["template_count"], 1)
        status, result = self.json_request("/api/table-templates/reset", "POST", {"kind": "schedule"})
        self.assertFalse(result["custom"])
        status, restored = self.json_request("/api/backups/restore", "POST", {"id": created["backup"]["id"]})
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["safety_backup"]["template_count"], 0)
        self.assertTrue(self.json_request("/api/table-templates")[1]["schedule"]["custom"])
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(load_workbook(BytesIO(body)).worksheets[0]["N35"].value, "İSTASYON ŞEFİ")
        status, result = self.json_request("/api/table-templates/reset", "POST", {"kind": "schedule"})
        self.assertEqual(status, 200)
        self.assertFalse(result["custom"])
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(load_workbook(BytesIO(body)).worksheets[0]["N35"].value, "İSTASYON MÜDÜRÜ")

    def test_template_format_layer_applies_until_page_has_own_settings(self):
        settings = {"sheets": {
            "schedule:template:0": {"cells": {"6:4": {"color": "#ddebf7"}}, "hide_notes": False, "zoom": 70},
            "attendance:template:0": {"cells": {}, "hide_notes": False, "zoom": 85},
        }, "quick_colors": {}}
        status, result = self.json_request("/api/workbook-settings", "PUT", settings)
        self.assertEqual(status, 200, result)
        for month in ("2026-10", "2027-02"):
            status, _, body = self.request(f"/api/export?kind=schedule&month={month}")
            ws = load_workbook(BytesIO(body)).worksheets[0]
            self.assertEqual(ws["D6"].fill.fgColor.rgb[-6:], "DDEBF7")
            self.assertEqual(ws.sheet_view.zoomScale, 70)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(load_workbook(BytesIO(body)).active.sheet_view.zoomScale, 85)

        settings["sheets"]["schedule:2026-10:0"] = {
            "cells": {"6:4": {"color": "#fff2cc"}}, "hide_notes": False, "zoom": 60,
        }
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        ws = load_workbook(BytesIO(body)).worksheets[0]
        self.assertEqual(ws["D6"].fill.fgColor.rgb[-6:], "FFF2CC")
        self.assertEqual(ws.sheet_view.zoomScale, 60)

        for invalid_key in ("attendance:template:1", "schedule:templat:0"):
            invalid = {"sheets": {invalid_key: {"cells": {}, "hide_notes": False, "zoom": 55}}, "quick_colors": {}}
            self.assertEqual(self.json_request("/api/workbook-settings", "PUT", invalid)[0], 400)

    def test_schedule_row_and_column_deletion_preserves_staff_and_manager_layout(self):
        person = self.add_person("Silme Sonrası Personel")
        additional_person = self.add_person("Ek Vardiya Satırı")
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        status, _ = self.json_request("/api/schedule-months", "PUT", {
            "months": {"2026-10": {
                "revision": schedule["revision"],
                "entries": [{
                    "row_id": "delete-layout-person",
                    "employee_id": person["id"],
                    "section": "MARKET",
                    "slot": 1,
                    "days": {"2026-10-12": {"kind": "work", "start": "09:00", "end": "18:00"}},
                }, {
                    "row_id": "delete-layout-extra-person",
                    "employee_id": additional_person["id"],
                    "section": "MARKET",
                    "slot": 7,
                    "days": {"2026-10-12": {"kind": "weekly_off"}},
                }],
            }},
        })
        self.assertEqual(status, 200)

        settings = {"sheets": {
            "schedule:2026-10:1": {
                "cells": {}, "hide_notes": False, "zoom": 55,
                "extra_cols": 1, "delete_rows": [34], "delete_cols": [23],
            },
        }, "quick_colors": {}}
        status, saved = self.json_request("/api/workbook-settings", "PUT", settings)
        self.assertEqual(status, 200)
        self.assertEqual(saved["sheets"]["schedule:2026-10:1"]["delete_rows"], [34])
        self.assertEqual(saved["sheets"]["schedule:2026-10:1"]["delete_cols"], [23])

        status, _, body = self.request("/api/export?kind=schedule&month=2026-10&week=1")
        self.assertEqual(status, 200)
        worksheet = load_workbook(BytesIO(body)).worksheets[1]
        self.assertEqual(worksheet["C6"].value, person["name"])
        self.assertEqual(worksheet["C12"].value, additional_person["name"])
        self.assertEqual(worksheet["C14"].value, "TEMİZLİK")
        self.assertEqual(worksheet["N35"].value, "İSTASYON MÜDÜRÜ")
        self.assertEqual(worksheet.max_row, 35)
        self.assertEqual(worksheet.max_column, 22)

        for field, position in (("delete_rows", 35), ("delete_rows", 6), ("delete_cols", 21)):
            invalid = {"sheets": {
                "schedule:2026-10:1": {
                    "cells": {}, "hide_notes": False, "zoom": 55,
                    field: [position],
                },
            }, "quick_colors": {}}
            status, result = self.json_request("/api/workbook-settings", "PUT", invalid)
            self.assertEqual(status, 400, (field, position))
            self.assertIn("silinemez", result["error"])

    def test_attendance_calendar_categories_match_ui_and_excel_colors(self):
        _, october = self.json_request("/api/attendance?month=2026-10")
        self.assertEqual(october["calendar"]["2026-10-01"], "weekday")
        self.assertEqual(october["calendar"]["2026-10-03"], "weekend")
        self.assertEqual(october["calendar"]["2026-10-28"], "official")
        self.assertEqual(october["calendar"]["2026-10-29"], "official")

        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        worksheet = load_workbook(BytesIO(body)).active
        for day, category in (
            (1, "weekday"), (3, "weekend"), (28, "official"), (29, "official"),
        ):
            expected = ATTENDANCE_CATEGORY_COLORS[category].lstrip("#")
            self.assertEqual(worksheet.cell(3, 2 + day).fill.fgColor.rgb[-6:], expected)
            self.assertEqual(worksheet.cell(2, 2 + day).fill.fgColor.rgb[-6:], expected)

        for month, eve, holiday_days in (
            ("2026-03", 19, (20, 21, 22)),
            ("2026-05", 26, (27, 28, 29, 30)),
        ):
            _, calendar_data = self.json_request(f"/api/attendance?month={month}")
            self.assertEqual(calendar_data["calendar"][f"{month}-{eve:02d}"], "official")
            for day in holiday_days:
                self.assertEqual(calendar_data["calendar"][f"{month}-{day:02d}"], "religious")
            status, _, body = self.request(f"/api/export?kind=attendance&month={month}")
            self.assertEqual(status, 200)
            worksheet = load_workbook(BytesIO(body)).active
            self.assertEqual(
                worksheet.cell(3, 2 + eve).fill.fgColor.rgb[-6:],
                ATTENDANCE_CATEGORY_COLORS["official"].lstrip("#"),
            )
            for day in holiday_days:
                self.assertEqual(
                    worksheet.cell(3, 2 + day).fill.fgColor.rgb[-6:],
                    ATTENDANCE_CATEGORY_COLORS["religious"].lstrip("#"),
                )

    def test_multiple_months_save_atomically_and_export_selected_month_rows(self):
        first = self.add_person("Birinci Personel")
        second = self.add_person("İkinci Personel")
        october = [{"row_id": "oct-a", "employee_id": first["id"], "section": "MARKET",
                    "slot": 2, "days": {"2026-10-31": {"kind": "weekly_off"}}},
                   {"row_id": "oct-b", "employee_id": second["id"], "section": "MARKET",
                    "slot": 1, "days": {}}]
        november = [{"row_id": "nov-a", "employee_id": first["id"], "section": "MARKET",
                     "slot": 1, "days": {"2026-11-01": {"kind": "work", "start": "09:00", "end": "18:00"}}}]
        payload = {"months": {"2026-10": {"revision": "", "entries": october},
                              "2026-11": {"revision": "", "entries": november}}}
        status, saved = self.json_request("/api/schedule-months", "PUT", payload)
        self.assertEqual(status, 200)
        self.assertEqual(set(saved["revisions"]), {"2026-10", "2026-11"})
        october_rows = self.json_request("/api/attendance?month=2026-10")[1]["attendance"]["rows"]
        self.assertEqual([row["employee_id"] for row in october_rows], [second["id"], first["id"]])
        self.assertEqual(october_rows[1]["codes"]["2026-10-31"], "H")
        self.assertEqual(self.json_request("/api/attendance?month=2026-11")[1]["attendance"]["rows"][0]["codes"]["2026-11-01"], "X")
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11&week=0")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[0]
        self.assertEqual(sheet["C6"].value, first["name"])
        self.assertEqual(sheet["N6"].value, "HAFTALIK İZİNLİ")
        self.assertIsNone(sheet["C7"].value)
        self.assertEqual(sheet["P6"].value.hour, 9)

        payload["months"]["2026-10"]["revision"] = saved["revisions"]["2026-10"]
        payload["months"]["2026-10"]["entries"][0]["days"] = {}
        status, _ = self.json_request("/api/schedule-months", "PUT", payload)
        self.assertEqual(status, 409)
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1]["entries"][0]["days"]["2026-10-31"]["kind"], "weekly_off")
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1]["revision"], saved["revisions"]["2026-10"])

    def test_font_settings_export_and_validate(self):
        font = {"font_name": "Arial", "font_size": 18, "font_color": "#123456",
                "font_bold": True, "font_italic": True}
        settings = {"sheets": {"schedule:2026-10:0": {
            "cells": {"6:4": font, "6:5": font}, "hide_notes": False, "zoom": 55,
        }}, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        cell = load_workbook(BytesIO(body)).worksheets[0]["D6"]
        self.assertEqual((cell.font.name, cell.font.sz, cell.font.bold, cell.font.italic), ("Arial", 18, True, True))
        self.assertEqual(cell.font.color.rgb[-6:], "123456")
        settings["sheets"]["schedule:2026-10:0"]["cells"]["6:4"]["font_size"] = 100
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 400)

    def test_dimensions_and_alignment_round_trip_and_export(self):
        settings = {"sheets": {
            "schedule:2026-10:0": {
                "cells": {"7:4": {"horizontal": "right", "vertical": "top",
                                    "shrink_to_fit": True, "wrap_text": False}},
                "row_heights": {"7": 35, "45": 29},
                "column_widths": {"4": 24.5},
                "insert_rows": [6], "hide_notes": False, "zoom": 55,
            },
            "attendance:2026-10:0": {
                "cells": {"4:2": {"horizontal": "left", "vertical": "bottom",
                                   "shrink_to_fit": False, "wrap_text": True}},
                "row_heights": {"4": 32}, "column_widths": {"2": 28},
                "hide_notes": False, "zoom": 100,
            },
        }, "quick_colors": {}}
        status, saved = self.json_request("/api/workbook-settings", "PUT", settings)
        self.assertEqual(status, 200)
        self.assertEqual(saved, settings)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).worksheets[0]
        self.assertEqual(ws.row_dimensions[7].height, 35)
        self.assertEqual(ws.row_dimensions[45].height, 29)
        self.assertEqual(ws.column_dimensions["D"].width, 24.5)
        self.assertEqual((ws["D7"].alignment.horizontal, ws["D7"].alignment.vertical), ("right", "top"))
        self.assertTrue(ws["D7"].alignment.shrinkToFit)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).active
        self.assertEqual(ws.row_dimensions[4].height, 32)
        self.assertEqual(ws.column_dimensions["B"].width, 28)
        self.assertEqual((ws["B4"].alignment.horizontal, ws["B4"].alignment.vertical), ("left", "bottom"))
        self.assertTrue(ws["B4"].alignment.wrapText)
        invalid = json.loads(json.dumps(settings))
        invalid["sheets"]["attendance:2026-10:0"]["column_widths"]["2"] = 256
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", invalid)[0], 400)
        invalid = json.loads(json.dumps(settings))
        invalid["sheets"]["attendance:2026-10:0"]["cells"]["4:2"]["shrink_to_fit"] = True
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", invalid)[0], 400)
        self.assertEqual(self.json_request("/api/workbook-settings")[1], settings)

    def test_excel_style_merges_borders_text_effects_and_page_setup_export(self):
        from openpyxl.utils import get_column_letter
        from scheduling import workbook_template
        template = workbook_template("attendance", 0)
        note_merge = next(merge for merge in template["merges"] if merge["row"] >= 25)
        anchor = f"{note_merge['row']}:{note_merge['column']}"
        width = len(template["columns"])
        border = {side: {"style": "thick", "color": "#FF0000"} for side in ("top", "bottom", "left", "right")}
        sheet = {
            "cells": {
                f"{note_merge['row']}:{note_merge['column']}": {"text": "Not"},
                f"1:{width + 1}": {"text": "Ek başlık", "font_underline": True, "font_strike": True,
                                    "text_rotation": 90, "border": border, "font_name": "Georgia"},
            },
            "extra_cols": 3, "hide_notes": False, "zoom": 100,
            "merges_remove": [anchor],
            "merges_add": [{"row": 1, "column": width + 1, "rowspan": 2, "colspan": 3}],
            "page_setup": {"print_area": "A1:AK40", "orientation": "landscape", "paper": "A3",
                           "fit_width": 1, "fit_height": 0, "margins": {"top": 2.54, "left": 1},
                           "print_title_rows": "1:3", "center_horizontally": True},
        }
        settings = {"sheets": {"attendance:2026-10:0": sheet}, "quick_colors": {}}
        status, saved = self.json_request("/api/workbook-settings", "PUT", settings)
        self.assertEqual(status, 200, saved)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).active
        ranges = {str(item) for item in ws.merged_cells.ranges}
        first = get_column_letter(width + 1)
        self.assertIn(f"{first}1:{get_column_letter(width + 3)}2", ranges)
        self.assertFalse(any(item.min_row == note_merge["row"] and item.min_col == note_merge["column"]
                             for item in ws.merged_cells.ranges))
        cell = ws[f"{first}1"]
        self.assertEqual(cell.value, "Ek başlık")
        self.assertEqual((cell.font.u, cell.font.strike, cell.font.name), ("single", True, "Georgia"))
        self.assertEqual(cell.alignment.textRotation, 90)
        self.assertEqual((cell.border.top.style, cell.border.left.style), ("thick", "thick"))
        self.assertEqual(cell.border.top.color.rgb[-6:], "FF0000")
        # The bottom/right edges of a merged range carry the border, not the anchor alone.
        self.assertEqual(ws[f"{get_column_letter(width + 3)}2"].border.right.style, "thick")
        self.assertTrue(ws.print_area.endswith("$A$1:$AK$40"))
        self.assertEqual((ws.page_setup.orientation, str(ws.page_setup.paperSize)), ("landscape", "8"))
        self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
        self.assertEqual((ws.page_setup.fitToWidth, ws.page_setup.fitToHeight), (1, 0))
        self.assertAlmostEqual(ws.page_margins.top, 1.0, places=2)
        self.assertEqual(ws.print_title_rows, "$1:$3")
        self.assertIsNone(ws.print_title_cols)
        self.assertTrue(ws.print_options.horizontalCentered)

        area_only = {"sheets": {"attendance:2026-10:0": {
            "cells": {}, "hide_notes": False, "zoom": 100,
            "page_setup": {"print_area": "C1:H20"},
        }}, "quick_colors": {}}
        status, saved = self.json_request("/api/workbook-settings", "PUT", area_only)
        self.assertEqual(status, 200, saved)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        self.assertIsNone(load_workbook(BytesIO(body)).active.print_title_cols)

        for invalid_sheet in (
            {**sheet, "merges_add": [{"row": 5, "column": 3, "rowspan": 1, "colspan": 2}]},
            {**sheet, "merges_add": [{"row": 1, "column": width + 1, "rowspan": 1, "colspan": 1}]},
            {**sheet, "merges_remove": ["999:1"]},
            {**sheet, "page_setup": {"print_area": "Z9:A1"}},
            {**sheet, "page_setup": {"paper": "B5"}},
            {**sheet, "cells": {f"1:{width + 1}": {"border": {"top": {"style": "wavy"}}}}},
            {**sheet, "cells": {f"1:{width + 1}": {"font_name": "Comic Sans"}}},
        ):
            status, _ = self.json_request("/api/workbook-settings", "PUT",
                                          {"sheets": {"attendance:2026-10:0": invalid_sheet}, "quick_colors": {}})
            self.assertEqual(status, 400, invalid_sheet)

    def test_template_versions_keep_previous_snapshots(self):
        key = "schedule:template:0"
        for zoom in (60, 70, 80):
            settings = {"sheets": {key: {"cells": {}, "hide_notes": False, "zoom": zoom}}, "quick_colors": {}}
            self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, payload = self.json_request("/api/template-versions")
        self.assertEqual(status, 200)
        self.assertEqual([item["sheet"]["zoom"] for item in payload["versions"][key]], [70, 60])
        status, current = self.json_request("/api/workbook-settings")
        self.assertEqual(status, 200)
        restored_sheet = payload["versions"][key][0]["sheet"]
        current["sheets"][key] = restored_sheet
        status, restored = self.json_request("/api/workbook-settings", "PUT", current)
        self.assertEqual(status, 200)
        self.assertEqual(restored["sheets"][key], restored_sheet)
        status, payload = self.json_request("/api/template-versions")
        self.assertEqual(status, 200)
        self.assertEqual(payload["versions"][key][0]["sheet"]["zoom"], 80)

    def test_template_versions_capture_latest_committed_snapshot(self):
        key = "schedule:template:0"
        def settings(zoom):
            return {"sheets": {key: {"cells": {}, "hide_notes": False, "zoom": zoom}}, "quick_colors": {}}

        ready = threading.Event()
        start = threading.Event()
        reading = threading.Event()
        committed = threading.Event()

        def change_template():
            with Store(self.server.data_path) as store:
                original = store.workbook_settings

                def observed_settings():
                    value = original()
                    reading.set()
                    if not committed.wait(5):
                        raise TimeoutError("İlk şablon değişikliği tamamlanamadı")
                    return value

                store.workbook_settings = observed_settings
                store._backup_before_change = lambda: None
                ready.set()
                if not start.wait(5):
                    raise TimeoutError("Eşzamanlı şablon değişikliği başlatılamadı")
                store.save_workbook_settings(settings(80))

        with Store(self.server.data_path) as writer, ThreadPoolExecutor(max_workers=1) as pool:
            writer._write_setting("workbook_settings", settings(60))
            writer.connection.commit()
            future = pool.submit(change_template)
            self.assertTrue(ready.wait(5))
            writer.connection.execute("BEGIN IMMEDIATE")
            writer._write_setting("workbook_settings", settings(70))
            start.set()
            reading.wait(0.5)
            writer.connection.commit()
            committed.set()
            future.result(timeout=5)
            self.assertEqual(writer.workbook_settings()["sheets"][key]["zoom"], 80)
            self.assertEqual(writer.template_versions()[key][0]["sheet"]["zoom"], 70)

    def test_template_versions_roll_back_when_history_fails(self):
        key = "schedule:template:0"
        before = {"sheets": {key: {"cells": {}, "zoom": 60}}, "quick_colors": {}}
        after = {"sheets": {key: {"cells": {}, "zoom": 80}}, "quick_colors": {}}
        with Store(self.server.data_path) as store:
            store.save_workbook_settings(before)
            with patch.object(store, "record_change", side_effect=sqlite3.OperationalError("history failed")):
                with self.assertRaisesRegex(sqlite3.OperationalError, "history failed"):
                    store.save_workbook_settings(after)
            self.assertEqual(store.workbook_settings(), before)
            self.assertEqual(store.template_versions(), {})

    def test_workbook_history_summarizes_counts_without_cell_contents(self):
        key = "schedule:template:0"
        before = {"sheets": {key: {"cells": {"1:1": {"text": "Gizli içerik"}}}},
                  "quick_colors": {"work": "#123456"}}
        after = {"sheets": {key: {"cells": {"1:1": {"text": "Yeni içerik"}}},
                            "schedule:2026-10:0": {"cells": {}}},
                 "quick_colors": {"work": "#654321", "leave": "#abcdef"}}
        with Store(self.server.data_path) as store:
            store.save_workbook_settings(before)
            store.save_workbook_settings(after)
            history = store.change_history(action="settings.workbook")
            self.assertEqual(history[0]["details"], {
                "previous_sheets": 1, "sheets": 2, "changed_sheets": 2,
                "previous_colors": 1, "colors": 2, "changed_colors": 2,
            })
            self.assertNotIn("Gizli içerik", json.dumps(history, ensure_ascii=False))
            self.assertNotIn("Yeni içerik", json.dumps(history, ensure_ascii=False))

    def test_monthly_exports_record_the_template_revision_used(self):
        import hashlib

        key = "schedule:template:0"
        for zoom in (60, 80):
            settings = {
                "sheets": {key: {"cells": {}, "hide_notes": False, "zoom": zoom}},
                "quick_colors": {},
            }
            self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
            status, _, content = self.request("/api/export?kind=schedule&month=2026-10&week=0")
            self.assertEqual(status, 200)
            if zoom == 60:
                first_content = content
        _, payload = self.json_request("/api/document-workflows/exports")
        records = {item["sha256"]: item for item in payload["exports"]}
        first_record = records[hashlib.sha256(first_content).hexdigest()]
        later_record = next(
            item for item in payload["exports"]
            if item["sha256"] != hashlib.sha256(first_content).hexdigest()
        )
        self.assertRegex(first_record["template_revision"], r"^[0-9a-f]{64}$")
        self.assertRegex(later_record["template_revision"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(first_record["template_revision"], later_record["template_revision"])
        self.assertEqual(first_record["sha256"], hashlib.sha256(first_content).hexdigest())

    def test_stale_out_of_layout_settings_are_repaired_so_saving_still_works(self):
        import sqlite3

        stale = {"sheets": {
            "schedule:2026-10:0": {"cells": {"6:4": {"color": "#FFEEAA"}, "80:11": {"color": "#FFEEAA"}},
                                   "hide_notes": False, "zoom": 55, "row_heights": {"90": 20}},
            "attendance:2026-10:0": {"cells": {}, "hide_notes": False, "zoom": 500},
        }, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings")[0], 200)
        connection = sqlite3.connect(Path(self.temp.name) / "data.sqlite3")
        try:
            with connection:
                connection.execute("INSERT INTO app_settings(name, payload) VALUES ('workbook_settings', ?) "
                                   "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload", (json.dumps(stale),))
        finally:
            connection.close()
        status, settings = self.json_request("/api/workbook-settings")
        self.assertEqual(status, 200)
        sheet = settings["sheets"]["schedule:2026-10:0"]
        self.assertEqual(list(sheet["cells"]), ["6:4"])
        self.assertFalse(sheet.get("row_heights"))
        self.assertNotIn("attendance:2026-10:0", settings["sheets"])
        sheet["cells"]["7:4"] = {"color": "#AACCEE"}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)

    def test_desktop_save_dialog_writes_to_selected_path_and_cancellation_does_not_write(self):
        path = Path(self.temp.name) / "secilen-cikti.xlsx"
        export_lock_patch = patch.object(DesktopAPI, "_cross_process_export", return_value=nullcontext())
        export_lock_patch.start()
        self.addCleanup(export_lock_patch.stop)

        class FakeWindow:
            def __init__(self, selection):
                self.selection = selection

            def create_file_dialog(self, *args, **kwargs):
                return self.selection

        api = DesktopAPI(self.base_url)
        api._window = FakeWindow((str(path),))
        result = api.save_excel("schedule", "2026-10", 0)
        self.assertEqual(result, {"cancelled": False, "path": str(path)})
        self.assertGreater(len(load_workbook(path).worksheets), 1)
        api._window = FakeWindow(None)
        self.assertEqual(api.save_excel("attendance", "2026-10"), {"cancelled": True})
        with self.assertRaises(ValueError):
            api.save_excel("other", "2026-10")

    def test_desktop_duplicate_exports_are_rejected_across_api_instances(self):
        first = DesktopAPI(self.base_url)
        second = DesktopAPI(self.base_url)
        export_lock_patch = patch.object(DesktopAPI, "_cross_process_export", return_value=nullcontext())
        export_lock_patch.start()
        self.addCleanup(export_lock_patch.stop)
        for method, args, other in (
            ("save_excel", ("schedule", "2026-10", 0, ""), ("attendance", "2026-10", 0, "")),
            ("save_form", ("pdf", b"report", "summary.pdf"), ("csv", b"report", "summary.csv")),
            ("save_form", ("jpg", b"report", None), ("csv", b"report", "summary.csv")),
        ):
            with self.subTest(method=method):
                entered, release = threading.Event(), threading.Event()

                def hold(*_args):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("Test kaydetme işlemi serbest bırakılmadı.")
                    return {"cancelled": True}

                private = "_save_excel" if method == "save_excel" else "_save_form"
                with patch.object(first, private, side_effect=hold), \
                     patch.object(second, private, return_value={"cancelled": True}):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(getattr(first, method), *args)
                        try:
                            self.assertTrue(entered.wait(5))
                            with self.assertRaisesRegex(ValueError, "zaten kaydediliyor"):
                                getattr(second, method)(*args)
                            if method == "save_form" and args[0] == "jpg":
                                with self.assertRaisesRegex(ValueError, "zaten kaydediliyor"):
                                    second.save_form("jpg", b"report", "TABLO.jpg")
                            if method == "save_excel":
                                self.server.save_excel = second.save_excel
                                status, body = self.json_request("/api/save-excel", "POST", {
                                    "kind": "schedule", "month": "2026-10", "week": 0,
                                })
                                self.assertEqual(status, 400)
                                self.assertIn("zaten kaydediliyor", body["error"])
                            self.assertEqual(getattr(second, method)(*other), {"cancelled": True})
                        finally:
                            release.set()
                        self.assertEqual(future.result(timeout=5), {"cancelled": True})
                    self.assertEqual(getattr(second, method)(*args), {"cancelled": True})

                with patch.object(first, private, side_effect=OSError("test hatası")):
                    with self.assertRaises(OSError):
                        getattr(first, method)(*args)
                with patch.object(second, private, return_value={"cancelled": True}):
                    self.assertEqual(getattr(second, method)(*args), {"cancelled": True})

    @unittest.skipUnless(os.name == "nt", "Windows named mutexes are required")
    def test_desktop_duplicate_exports_are_rejected_across_processes(self):
        key = ("excel", "schedule", "2026-10", 0, Path(__file__).resolve().parents[1].name)
        child_code = (
            "from main import DesktopAPI\n"
            "try:\n"
            f"    with DesktopAPI._cross_process_export({key!r}): pass\n"
            "except ValueError as error:\n"
            "    print(error)\n"
            "    raise SystemExit(23)\n"
        )
        with DesktopAPI._cross_process_export(key):
            result = subprocess.run(
                [sys.executable, "-c", child_code], cwd=Path(__file__).resolve().parents[1],
                capture_output=True, text=True, encoding="utf-8", timeout=30,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("başka bir uygulama penceresinde", result.stdout)
        with DesktopAPI._cross_process_export(key):
            pass

    def test_desktop_save_conflict_supports_overwrite_new_version_and_cancel(self):
        path = Path(self.temp.name) / "summary.pdf"
        path.write_bytes(b"original")
        export_lock_patch = patch.object(DesktopAPI, "_cross_process_export", return_value=nullcontext())
        export_lock_patch.start()
        self.addCleanup(export_lock_patch.stop)

        class FakeWindow:
            def __init__(self, selection, decisions):
                self.selection = selection
                self.decisions = iter(decisions)

            def create_file_dialog(self, *args, **kwargs):
                return self.selection

            def create_confirmation_dialog(self, *args, **kwargs):
                return next(self.decisions)

        api = DesktopAPI(self.base_url)
        api._window = FakeWindow((str(path),), [False, True])
        result = api.save_form("pdf", b"new version", "summary.pdf")
        version = path.with_name("summary_v2.pdf")
        self.assertEqual(result, {"cancelled": False, "path": str(version)})
        self.assertEqual(path.read_bytes(), b"original")
        self.assertEqual(version.read_bytes(), b"new version")

        api._window = FakeWindow((str(path),), [False, False])
        self.assertEqual(api.save_form("pdf", b"discard", "summary.pdf"), {"cancelled": True})
        self.assertEqual(path.read_bytes(), b"original")

        version.write_bytes(b"existing version")
        api._window = FakeWindow((str(path),), [False, True])
        next_version = path.with_name("summary_v3.pdf")
        self.assertEqual(api.save_form("pdf", b"third version", "summary.pdf")["path"], str(next_version))
        self.assertEqual(version.read_bytes(), b"existing version")
        self.assertEqual(next_version.read_bytes(), b"third version")

        api._window = FakeWindow((str(path),), [True])
        self.assertEqual(api.save_form("pdf", b"replacement", "summary.pdf")["path"], str(path))
        self.assertEqual(path.read_bytes(), b"replacement")
        with self.assertRaises(FileExistsError):
            api._write_export_file(path, b"unapproved overwrite", False)
        self.assertEqual(path.read_bytes(), b"replacement")

    def test_desktop_excel_conflict_paths_match_confirmation_labels(self):
        class FakeWindow:
            def __init__(self, path, decisions):
                self.path = path
                self.decisions = iter(decisions)
                self.messages = []

            def create_file_dialog(self, *args, **kwargs):
                return (str(self.path),)

            def create_confirmation_dialog(self, title, message):
                self.messages.append((title, message))
                return next(self.decisions)

        api = DesktopAPI(self.base_url)
        with patch.object(DesktopAPI, "_cross_process_export", return_value=nullcontext()):
            for name, decisions in (("cancel", [False, False]), ("version", [False, True]),
                                    ("overwrite", [True])):
                with self.subTest(choice=name):
                    path = Path(self.temp.name) / f"{name}.xlsx"
                    original = Workbook()
                    original.active["A1"] = "SENTETIK_ORIJINAL"
                    original.save(path)
                    original.close()
                    before = path.read_bytes()
                    window = FakeWindow(path, decisions)
                    api._window = window
                    result = api.save_excel("schedule", "2026-10")
                    self.assertIn("Tamam: üzerine yaz. İptal: yeni sürüm oluştur.", window.messages[0][1])
                    version = path.with_name(f"{name}_v2.xlsx")
                    if name != "overwrite":
                        self.assertIn("Tamam: kaydet. İptal: vazgeç.", window.messages[1][1])
                    if name == "cancel":
                        self.assertEqual(result, {"cancelled": True})
                        self.assertEqual(path.read_bytes(), before)
                        self.assertFalse(version.exists())
                    elif name == "version":
                        self.assertEqual(result["path"], str(version))
                        self.assertEqual(path.read_bytes(), before)
                        with closing(load_workbook(version, read_only=True)) as output:
                            self.assertNotEqual(output.worksheets[0]["A1"].value, "SENTETIK_ORIJINAL")
                    else:
                        self.assertEqual(result["path"], str(path))
                        self.assertNotEqual(path.read_bytes(), before)
                        with closing(load_workbook(path, read_only=True)) as output:
                            self.assertNotEqual(output.worksheets[0]["A1"].value, "SENTETIK_ORIJINAL")
                    if name != "overwrite":
                        with closing(load_workbook(path, read_only=True)) as output:
                            self.assertEqual(output.active["A1"].value, "SENTETIK_ORIJINAL")

    def test_import_previews_excel_and_word_without_saving(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["Personel", "Bölüm", "Tarih", "Giriş", "Çıkış", "Durum"])
        ws.append(["Ayşe Yılmaz", "MARKET", "01.10.2026", "09:00", "18:00", "X"])
        ws.append(["Ayşe Yılmaz", "MARKET", "02.10.2026", "", "", "H"])
        stream = BytesIO()
        wb.save(stream)
        document = Document()
        table = document.add_table(rows=0, cols=6)
        for values in (["Personel", "Bölüm", "Tarih", "Giriş", "Çıkış", "Durum"],
                       ["Ayşe Yılmaz", "MARKET", "01.10.2026", "09:00", "18:00", "X"],
                       ["Ayşe Yılmaz", "MARKET", "02.10.2026", "", "", "H"]):
            for cell, value in zip(table.add_row().cells, values):
                cell.text = value
        word = BytesIO()
        document.save(word)
        for filename, contents in (("liste.xlsx", stream.getvalue()), ("liste.docx", word.getvalue())):
            status, result = self.json_request("/api/import-preview", "POST", {
                "filename": filename, "content": base64.b64encode(contents).decode(), "month": "2026-10",
            })
            self.assertEqual(status, 200, result)
            self.assertEqual(len(result["rows"]), 2)
            self.assertEqual(result["rows"][0]["entry"], {"kind": "work", "start": "09:00", "end": "18:00"})
            self.assertEqual(result["rows"][1]["entry"], {"kind": "weekly_off"})
        self.assertEqual(self.json_request("/api/schedule?month=2026-10")[1]["entries"], [])
        self.assertEqual(self.json_request("/api/people")[1]["people"], [])

    def test_import_existing_schedule_export_and_reject_scanned_pdf(self):
        person = self.add_person("Ayşe Yılmaz")
        entry = {"row_id": "import-test", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                 "days": {"2026-10-01": {"kind": "work", "start": "09:00", "end": "18:00"},
                          "2026-10-02": {"kind": "weekly_off"}}}
        self.assertEqual(self.json_request("/api/schedule", "PUT",
            {"month": "2026-10", "revision": "", "entries": [entry]})[0], 200)
        _, _, workbook = self.request("/api/export?kind=schedule&month=2026-10")
        status, result = self.json_request("/api/import-preview", "POST", {
            "filename": "vardiya.xlsx", "content": base64.b64encode(workbook).decode(), "month": "2026-10",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual({row["date"] for row in result["rows"]}, {"2026-10-01", "2026-10-02"})
        pdf = PdfWriter()
        pdf.add_blank_page(width=200, height=200)
        stream = BytesIO()
        pdf.write(stream)
        with patch("document_import.ocr_windows.recognize_pdf_pages", return_value=[[]]):
            status, result = self.json_request("/api/import-preview", "POST", {
                "filename": "taranmis.pdf", "content": base64.b64encode(stream.getvalue()).decode(), "month": "2026-10",
            })
        self.assertEqual(status, 400)
        self.assertIn("doğrulanmalıdır", result["error"])

    def test_import_text_pdf_table(self):
        pdf = PdfWriter()
        page = pdf.add_blank_page(width=600, height=800)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): pdf._add_object(font)})})
        text = DecodedStreamObject()
        text.set_data(b"BT /F1 11 Tf 30 750 Td "
                      b"(Personel  |  Bolum  |  Tarih  |  Giris  |  Cikis  |  Durum) Tj "
                      b"0 -18 Td (Ayse Yilmaz  |  MARKET  |  01.10.2026  |  09:00  |  18:00  |  X) Tj ET")
        page[NameObject("/Contents")] = pdf._add_object(text)
        stream = BytesIO()
        pdf.write(stream)
        status, result = self.json_request("/api/import-preview", "POST", {
            "filename": "liste.pdf", "content": base64.b64encode(stream.getvalue()).decode(), "month": "2026-10",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["rows"][0]["entry"], {"kind": "work", "start": "09:00", "end": "18:00"})

    def test_append_note_rows_and_columns_preserves_template_and_exports_content(self):
        settings = {"sheets": {
            "schedule:2026-11:0": {"cells": {"45:3": {"text": "Ek satır"},
                                               "6:23": {"text": "Ek sütun", "color": "#ddebf7"}},
                                     "hide_notes": False, "zoom": 55, "extra_rows": 1, "extra_cols": 1},
            "attendance:2026-11:0": {"cells": {"44:2": {"text": "Puantaj notu"},
                                                 "4:37": {"text": "Ek bilgi"}},
                                       "hide_notes": False, "zoom": 100, "extra_rows": 1, "extra_cols": 1},
        }, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[0]
        self.assertIsNone(sheet.print_title_cols)
        self.assertEqual(sheet["C45"].value, "Ek satır")
        self.assertEqual(sheet["W6"].value, "Ek sütun")
        self.assertEqual(sheet["W6"].fill.fgColor.rgb[-6:], "DDEBF7")
        self.assertEqual(sheet["U6"].value, "=SUM(R6:T6)")
        self.assertEqual(sheet.column_dimensions["W"].width, 12)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-11")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).active
        self.assertEqual(sheet["B44"].value, "Puantaj notu")
        self.assertEqual(sheet["AK4"].value, "Ek bilgi")
        invalid = json.loads(json.dumps(settings))
        invalid["sheets"]["schedule:2026-11:0"]["extra_cols"] = 0
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", invalid)[0], 400)

    def test_insert_rows_and_columns_preserves_data_merges_and_formulas(self):
        person = self.add_person("Deneme Personeli")
        entry = {"row_id": "entry", "employee_id": person["id"], "section": "MARKET",
                 "slot": 1, "days": {"2026-11-02": {"kind": "work", "start": "09:00", "end": "18:00"}}}
        self.assertEqual(self.json_request("/api/schedule", "PUT",
                         {"month": "2026-11", "revision": "", "entries": [entry]})[0], 200)
        settings = {"sheets": {"schedule:2026-11:1": {
            "cells": {"6:4": {"text": "Ek satır"}, "7:6": {"text": "Ek sütun", "color": "#ddebf7"}},
            "hide_notes": False, "zoom": 55, "insert_rows": [6], "insert_cols": [6],
        }}, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11&week=1")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[1]
        self.assertEqual(sheet["C7"].value, person["name"])
        self.assertEqual(sheet["D7"].value.hour, 9)
        self.assertEqual(sheet["E7"].value.hour, 18)
        self.assertEqual(sheet["D6"].value, "Ek satır")
        self.assertEqual(sheet["F7"].value, "Ek sütun")
        self.assertEqual(sheet["F7"].fill.fgColor.rgb[-6:], "DDEBF7")
        self.assertEqual(sheet["V7"].value, "=SUM(S7:U7)")
        self.assertEqual(sheet["D14"].value, "=D2")
        self.assertIn("D2:E3", {str(merge) for merge in sheet.merged_cells.ranges})
        self.assertIn("G2:H3", {str(merge) for merge in sheet.merged_cells.ranges})
        invalid = json.loads(json.dumps(settings))
        invalid["sheets"]["schedule:2026-11:1"]["insert_cols"] = [5]
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", invalid)[0], 400)

    def test_attendance_insertion_keeps_codes_and_expands_merged_ranges(self):
        person = self.add_person("Deneme Personeli")
        entry = {"row_id": "entry", "employee_id": person["id"], "section": "MARKET",
                 "slot": 1, "days": {"2026-11-01": {"kind": "weekly_off"}}}
        self.assertEqual(self.json_request("/api/schedule", "PUT",
                         {"month": "2026-11", "revision": "", "entries": [entry]})[0], 200)
        settings = {"sheets": {"attendance:2026-11:0": {
            "cells": {"4:3": {"text": "Ek bilgi"}}, "hide_notes": False, "zoom": 100,
            "insert_rows": [4], "insert_cols": [3],
        }}, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-11")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).active
        self.assertEqual(sheet["B5"].value, person["name"])
        self.assertEqual(sheet["D5"].value, "H")
        self.assertEqual(sheet["C4"].value, "Ek bilgi")
        original = load_workbook(ROOT / "templates" / "attendance.xlsx").active
        containing = [merge for merge in original.merged_cells.ranges if merge.min_col < 3 <= merge.max_col]
        self.assertTrue(containing)
        for merge in containing:
            expected = (merge.min_row + (merge.min_row >= 4), merge.min_col,
                        merge.max_row + (merge.max_row >= 4), merge.max_col + 1)
            self.assertIn(expected, {(m.min_row, m.min_col, m.max_row, m.max_col) for m in sheet.merged_cells.ranges})

    def test_inserted_first_column_is_in_print_area(self):
        settings = {"sheets": {"schedule:2026-11:0": {
            "cells": {"6:1": {"text": "Ek alan"}}, "hide_notes": False, "zoom": 55,
            "insert_cols": [1],
        }}, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[0]
        self.assertEqual(sheet["A6"].value, "Ek alan")
        self.assertIn("$A$1:", str(sheet.print_area))

    def test_twenty_personnel_and_extra_rows_export_with_shifted_columns(self):
        names = [f"Personel {index:02d}" for index in range(1, 21)]
        status, result = self.json_request("/api/people/bulk", "POST", {"names": names})
        self.assertEqual(status, 201)
        people = result["people"]
        slots = [("MARKET", slot) for slot in range(1, 10)]
        slots += [("TEMİZLİK", slot) for slot in range(1, 5)]
        slots += [("ÖSSE", slot) for slot in range(1, 8)]
        entries = [
            {"row_id": f"row-{index}", "employee_id": person["id"], "section": section,
             "slot": slot, "days": {"2026-11-01": {"kind": "work", "start": "09:00", "end": "18:00"}}}
            for index, (person, (section, slot)) in enumerate(zip(people, slots))
        ]
        status, _ = self.json_request("/api/schedule", "PUT",
                                      {"month": "2026-11", "revision": "", "entries": entries})
        self.assertEqual(status, 200)
        _, data = self.json_request("/api/attendance?month=2026-11")
        self.assertEqual(len(data["attendance"]["rows"]), 20)
        self.assertEqual(data["attendance"]["rows"][6]["codes"]["2026-11-01"], "X")
        settings = {"sheets": {"schedule:2026-11:0": {
            "cells": {"13:3": {"font_bold": True, "font_italic": True}}, "hide_notes": False, "zoom": 55,
            "insert_rows": [6], "insert_cols": [6],
        }}, "quick_colors": {}}
        self.assertEqual(self.json_request("/api/workbook-settings", "PUT", settings)[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[0]
        # MARKET's extra slots 7-9 stay inside the MARKET block (template rows 6-11, shifted by one inserted row).
        self.assertEqual([sheet[f"C{row}"].value for row in range(7, 16)],
                         [person["name"] for person in people[:9]])
        self.assertEqual(sheet["B13"].value, 7)
        self.assertTrue(sheet["C13"].font.italic)
        self.assertEqual(sheet["Q13"].value.hour, 9)
        self.assertEqual(sheet["R13"].value.hour, 18)
        self.assertEqual(sheet["V13"].value, "=SUM(S13:U13)")
        self.assertEqual(sheet["C17"].value, "TEMİZLİK")
        status, _, body = self.request("/api/export?kind=attendance&month=2026-11")
        self.assertEqual(status, 200)
        attendance = load_workbook(BytesIO(body)).active
        self.assertEqual(attendance["B10"].value, people[6]["name"])
        self.assertEqual(attendance["C10"].value, "X")
        status, additional = self.json_request("/api/people/bulk", "POST",
                                               {"names": ["Personel 21", "Personel 22"]})
        self.assertEqual(status, 201)
        current = self.json_request("/api/schedule?month=2026-11")[1]
        extra_entries = [
            {"row_id": f"extra-{slot}", "employee_id": person["id"],
             "section": "ÖSSE", "slot": slot, "days": {}}
            for person, slot in zip(additional["people"], (8, 9))
        ]
        payload = {"month": "2026-11", "revision": current["revision"],
                   "entries": current["entries"] + extra_entries}
        self.assertEqual(self.json_request("/api/schedule", "PUT", payload)[0], 200)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-11")
        self.assertEqual(status, 200)
        attendance = load_workbook(BytesIO(body)).active
        names = [attendance[f"B{row}"].value for row in range(4, 26)]
        self.assertEqual(len(names), 22)
        self.assertIn("Personel 22", names)
        self.assertEqual(attendance["A25"].value, 22)
        self.assertEqual(attendance.row_dimensions[25].height, attendance.row_dimensions[24].height)
        self.assertEqual(attendance["B25"].border.left.style, attendance["B24"].border.left.style)

    def test_quick_entry_colors_follow_schedule_slot_and_attendance_code(self):
        person = self.add_person()
        row = {"row_id": "colored", "employee_id": person["id"], "section": "MARKET",
               "slot": 3, "days": {
                   "2026-10-05": {"kind": "work", "start": "07:00", "end": "15:00", "fill_color": "#e2efda"},
                   "2026-10-06": {"kind": "weekly_off", "fill_color": "#fff2cc"},
               }}
        status, _ = self.json_request("/api/schedule", "PUT",
            {"month": "2026-10", "revision": "", "entries": [row]})
        self.assertEqual(status, 200)
        saved = self.json_request("/api/schedule?month=2026-10")[1]
        self.assertEqual(saved["entries"][0]["days"], row["days"])
        attendance = self.json_request("/api/attendance?month=2026-10")[1]["attendance"]["rows"][0]
        self.assertEqual(attendance["colors"]["2026-10-06"], "#fff2cc")
        status, _, body = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).worksheets[1]
        self.assertEqual(ws["C8"].value, person["name"])
        self.assertEqual(ws["D8"].fill.fgColor.rgb[-6:], "E2EFDA")
        self.assertEqual(ws["E8"].fill.fgColor.rgb[-6:], "E2EFDA")
        self.assertEqual(ws["F8"].value, "HAFTALIK İZİNLİ")
        self.assertEqual(ws["F8"].fill.fgColor.rgb[-6:], "FFF2CC")
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        ws = load_workbook(BytesIO(body)).active
        self.assertEqual(ws["H4"].value, "H")
        self.assertEqual(ws["H4"].fill.fgColor.rgb[-6:], "FFF2CC")

    def test_custom_quick_entry_code_synchronizes_to_attendance(self):
        person = self.add_person()
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        entry = {
            "row_id": "custom-shift-code",
            "employee_id": person["id"],
            "section": "MARKET",
            "days": {
                "2026-10-05": {
                    "kind": "work",
                    "start": "09:00",
                    "end": "17:00",
                    "attendance_code": "H",
                    "shift_label": "Gündüz görevi",
                },
                "2026-10-06": {
                    "kind": "custom",
                    "custom_code": "R",
                    "custom_label": "Rapor",
                },
            },
        }
        status, _ = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": schedule["revision"], "entries": [entry]},
        )
        self.assertEqual(status, 200)
        _, current = self.json_request("/api/schedule?month=2026-10")
        self.assertEqual(current["entries"][0]["days"]["2026-10-05"]["attendance_code"], "H")
        self.assertEqual(current["entries"][0]["days"]["2026-10-06"]["custom_label"], "Rapor")

        _, attendance = self.json_request("/api/attendance?month=2026-10")
        codes = attendance["attendance"]["rows"][0]["codes"]
        self.assertEqual(codes["2026-10-05"], "H")
        self.assertEqual(codes["2026-10-06"], "R")

    def test_schedule_template_and_quick_entry_writes_recheck_live_authorization(self):
        cases = [
            ("/api/schedule-templates", {"templates": []}, "schedule_templates", "settings.schedule_templates"),
            ("/api/quick-entries", {"entries": []}, "quick_entries", "settings.quick_entries"),
        ]
        for path, payload, setting, action in cases:
            with self.subTest(path=path):
                authorize = Mock(side_effect=[None, ValueError("Oturum yetkisi değişti")])
                with patch("operations._manager_authorizer", return_value=authorize), \
                        patch.object(Store, "_backup_before_change"):
                    status, result = self.json_request(path, "PUT", payload)
                self.assertEqual(status, 400, result)
                self.assertIn("yetkisi değişti", result["error"])
                self.assertEqual(authorize.call_count, 2)
                with Store(self.server.data_path) as store:
                    self.assertIsNone(store._setting(setting, None))
                    self.assertEqual(store.change_history(action=action), [])

    def test_schedule_template_and_quick_entry_reject_revoked_real_session(self):
        status, _, _ = self.cookie_request("/api/users", "PUT",
                                           {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        original_backup = Store._backup_before_change

        def backup_then_revoke(store):
            original_backup(store)
            self.server.sessions.clear()

        for path, payload, setting in (
            ("/api/schedule-templates", {"templates": []}, "schedule_templates"),
            ("/api/quick-entries", {"entries": []}, "quick_entries"),
        ):
            with self.subTest(path=path):
                status, _, admin = self.cookie_request("/api/auth/login", "POST",
                                                        {"username": "Admin", "password": "abcdef"})
                self.assertEqual(status, 200)
                with patch.object(Store, "_backup_before_change", backup_then_revoke):
                    status, result, _ = self.cookie_request(path, "PUT", payload, cookie=admin)
                self.assertEqual(status, 400, result)
                self.assertIn("oturumu artık geçerli değil", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertIsNone(store._setting(setting, None))

    def test_schedule_template_history_is_atomic_and_omits_personnel_details(self):
        from unittest.mock import patch
        self.add_person("Şablon Personeli")
        initial = [{"id": "weekly", "name": "Eski", "entries": [
            {"employee_id": 1, "section": "MARKET", "slot": 1, "days": {"0": {"note": "özel not"}}}
        ]}]
        changed = [{"id": "weekly", "name": "Yeni", "entries": [
            {"employee_id": 1, "section": "MARKET", "slot": 1, "days": {"0": {"note": "başka not"}}}
        ]}]
        with Store(self.server.data_path) as store:
            store.save_schedule_templates(initial)
            store.save_schedule_templates(changed)
            history = store.change_history(action="settings.schedule_templates")[0]["details"]
            self.assertEqual(history, {"before": [{"id": "weekly", "name": "Eski", "rows": 1}],
                                       "after": [{"id": "weekly", "name": "Yeni", "rows": 1}],
                                       "modified_entries": ["weekly"]})
            self.assertNotIn("not", str(history))
            self.assertNotIn("employee_id", str(history))
            second = {"id": "second", "name": "Diğer", "entries": []}
            store.save_schedule_templates([changed[0], second])
            reordered = [second, changed[0]]
            store.save_schedule_templates(reordered)
            reorder_history = store.change_history(action="settings.schedule_templates")[0]["details"]
            self.assertEqual([item["id"] for item in reorder_history["before"]], ["weekly", "second"])
            self.assertEqual([item["id"] for item in reorder_history["after"]], ["second", "weekly"])
            self.assertEqual(reorder_history["modified_entries"], [])
            with patch.object(store, "record_change", side_effect=RuntimeError("test")):
                with self.assertRaises(RuntimeError):
                    store.save_schedule_templates([])
            self.assertEqual(store.schedule_templates(), reordered)
            with store.connection:
                store._write_setting("schedule_templates", {"malformed": True})
            with self.assertRaisesRegex(ValueError, "Önceki vardiya şablonları"):
                store.save_schedule_templates([])
            self.assertEqual(store.schedule_templates(), {"malformed": True})

    def test_schedule_template_history_tracks_concurrent_writes(self):
        barrier = threading.Barrier(2)
        templates = [[{"id": "a", "name": "Bir", "entries": []}],
                     [{"id": "b", "name": "İki", "entries": []}]]
        def save(value):
            with Store(self.server.data_path) as store:
                barrier.wait(timeout=10)
                store.save_schedule_templates(value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(save, templates))
        with Store(self.server.data_path) as store:
            history = store.change_history(action="settings.schedule_templates")
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])
            self.assertEqual(history[1]["details"]["before"], [])
            current = store.schedule_templates()[0]
            self.assertEqual(history[0]["details"]["after"],
                             [{"id": current["id"], "name": current["name"], "rows": 0}])

    def test_schedule_templates_reject_person_deleted_after_preview(self):
        person = self.add_person("Şablon Personeli")
        payload = {"templates": [{"id": "weekly", "name": "Hafta", "entries": [{
            "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {"0": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }]}]}

        def delete_after_backup(_store):
            connection = sqlite3.connect(self.server.data_path)
            try:
                connection.execute("DELETE FROM employees WHERE id=?", (person["id"],))
                connection.commit()
            finally:
                connection.close()

        with patch.object(Store, "_backup_before_change", delete_after_backup):
            status, result = self.json_request("/api/schedule-templates", "PUT", payload)
        self.assertEqual(status, 400, result)
        self.assertIn("personel değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_templates(), [])
            self.assertEqual(store.change_history(action="settings.schedule_templates"), [])

    def test_schedule_templates_reject_section_removed_after_validation(self):
        person = self.add_person("Şablon Personeli")
        sections = [{"name": "MARKET", "rows": 6}, {"name": "TEMİZLİK", "rows": 1},
                    {"name": "ÖSSE", "rows": 11}, {"name": "KASA", "rows": 2}]
        self.assertEqual(self.json_request("/api/schedule-sections", "PUT", {"sections": sections})[0], 200)
        payload = {"templates": [{"id": "weekly", "name": "Hafta", "entries": [{
            "employee_id": person["id"], "section": "KASA", "slot": 1,
            "days": {"0": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }]}]}

        def remove_section_after_backup(_store):
            connection = sqlite3.connect(self.server.data_path)
            try:
                connection.execute("UPDATE app_settings SET payload=? WHERE name='schedule_sections'",
                                   (json.dumps(sections[:3], ensure_ascii=False),))
                connection.commit()
            finally:
                connection.close()

        with patch.object(Store, "_backup_before_change", remove_section_after_backup):
            status, result = self.json_request("/api/schedule-templates", "PUT", payload)
        self.assertEqual(status, 400, result)
        self.assertIn("bölüm veya satır değişti", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_templates(), [])
            self.assertEqual(store.change_history(action="settings.schedule_templates"), [])

    def test_schedule_sections_reject_removal_of_template_section(self):
        person = self.add_person("Şablon Personeli")
        sections = [{"name": "MARKET", "rows": 6}, {"name": "TEMİZLİK", "rows": 1},
                    {"name": "ÖSSE", "rows": 11}, {"name": "KASA", "rows": 2}]
        self.assertEqual(self.json_request("/api/schedule-sections", "PUT", {"sections": sections})[0], 200)
        templates = [{"id": "weekly", "name": "Hafta", "entries": [{
            "employee_id": person["id"], "section": "KASA", "slot": 1,
            "days": {"0": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }]}]
        self.assertEqual(self.json_request("/api/schedule-templates", "PUT", {"templates": templates})[0], 200)
        status, result = self.json_request("/api/schedule-sections", "PUT", {"sections": sections[:3]})
        self.assertEqual(status, 400, result)
        self.assertIn("vardiya şablonu", result["error"])
        self.assertIn("KASA", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_sections(), sections)
            self.assertEqual(store.schedule_templates(), templates)
        self.assertIn("KASA", [item["name"] for item in self.json_request("/api/schedule-sections")[1]["sections"]])

    def test_schedule_templates_validate_and_persist_weekly_entries(self):
        person = self.add_person()
        template = {
            "id": "weekday-template",
            "name": "  Normal   hafta ",
            "entries": [{
                "employee_id": person["id"],
                "section": "MARKET",
                "slot": 1,
                "days": {"0": {
                    "kind": "work",
                    "start": "07:00",
                    "end": "15:00",
                    "fill_color": "#123456",
                }},
            }],
        }
        status, saved = self.json_request(
            "/api/schedule-templates", "PUT", {"templates": [template]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["templates"][0]["name"], "Normal hafta")
        self.assertEqual(
            saved["templates"][0]["entries"][0]["days"]["0"]["fill_color"],
            "#123456",
        )
        self.assertEqual(
            self.json_request("/api/schedule-templates")[1]["templates"],
            saved["templates"],
        )

        invalid = json.loads(json.dumps(template))
        invalid["entries"][0]["days"] = {"7": {"kind": "weekly_off"}}
        self.assertEqual(
            self.json_request("/api/schedule-templates", "PUT", {"templates": [invalid]})[0],
            400,
        )
        invalid["entries"][0]["days"] = {
            "0": {"kind": "work", "start": "07:00", "end": "15:00"},
        }
        invalid["entries"][0]["employee_id"] = person["id"] + 999
        self.assertEqual(
            self.json_request("/api/schedule-templates", "PUT", {"templates": [invalid]})[0],
            400,
        )

    def test_schedule_save_synchronizes_shift_and_holiday_hours(self):
        person = self.add_person()
        status, data = self.json_request("/api/schedule?month=2026-10")
        self.assertEqual(status, 200)
        entry = {
            "row_id": "october-shift",
            "employee_id": person["id"],
            "section": "MARKET",
            "days": {
                "2026-10-28": {"kind": "work", "start": "12:00", "end": "02:00"},
            },
        }
        status, result = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": data["revision"], "entries": [entry]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["revision"])

        status, attendance = self.json_request("/api/attendance?month=2026-10")
        self.assertEqual(status, 200)
        row = attendance["attendance"]["rows"][0]
        self.assertEqual(row["codes"]["2026-10-28"], "X")
        self.assertNotIn("2026-10-29", row["codes"])
        self.assertEqual(row["normal_hours"], 1.0)
        self.assertEqual(row["holiday_28_hours"], 11.0)
        self.assertEqual(row["holiday_29_hours"], 2.0)

    def test_manual_attendance_code_overrides_schedule_and_stale_write_is_rejected(self):
        person = self.add_person()
        _, month = self.json_request("/api/schedule?month=2026-10")
        entry = {
            "row_id": "work-row",
            "employee_id": person["id"],
            "section": "MARKET",
            "days": {"2026-10-05": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }
        self.assertEqual(
            self.json_request(
                "/api/schedule",
                "PUT",
                {"month": "2026-10", "revision": month["revision"], "entries": [entry]},
            )[0],
            200,
        )
        _, attendance = self.json_request("/api/attendance?month=2026-10")
        overrides = {"2026-10-05": {str(person["id"]): "R"}}
        status, saved = self.json_request(
            "/api/attendance",
            "PUT",
            {"month": "2026-10", "revision": attendance["revision"], "overrides": overrides},
        )
        self.assertEqual(status, 200)
        _, current = self.json_request("/api/attendance?month=2026-10")
        row = current["attendance"]["rows"][0]
        self.assertEqual(row["codes"]["2026-10-05"], "R")
        self.assertEqual(row["sources"]["2026-10-05"], "manual")
        self.assertEqual(row["automatic_codes"]["2026-10-05"], "X")

        stale_status, stale = self.json_request(
            "/api/attendance",
            "PUT",
            {"month": "2026-10", "revision": attendance["revision"], "overrides": {}},
        )
        self.assertEqual(stale_status, 409)
        self.assertIn("başka bir pencerede", stale["error"])
        self.assertTrue(saved["revision"])

    def test_manual_deduction_is_persisted_and_exported_to_template_currency_cell(self):
        person = self.add_person()
        _, attendance = self.json_request("/api/attendance?month=2026-10")
        status, saved = self.json_request(
            "/api/attendance",
            "PUT",
            {
                "month": "2026-10",
                "revision": attendance["revision"],
                "overrides": {},
                "deductions": {str(person["id"]): 125.5},
            },
        )
        self.assertEqual(status, 200)

        _, current = self.json_request("/api/attendance?month=2026-10")
        row = current["attendance"]["rows"][0]
        self.assertEqual(row["deduction_amount"], 125.5)
        self.assertEqual(current["deductions"], {str(person["id"]): 125.5})

        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        worksheet = load_workbook(BytesIO(body)).active
        self.assertEqual(worksheet["AJ4"].value, 125.5)
        template = load_workbook(ROOT / "templates" / "attendance.xlsx").active
        self.assertEqual(worksheet["AJ4"].number_format, template["AK4"].number_format)

        status, legacy_save = self.json_request(
            "/api/attendance",
            "PUT",
            {
                "month": "2026-10",
                "revision": saved["revision"],
                "overrides": {"2026-10-05": {str(person["id"]): "R"}},
            },
        )
        self.assertEqual(status, 200)
        _, after_legacy_save = self.json_request("/api/attendance?month=2026-10")
        self.assertEqual(after_legacy_save["deductions"], {str(person["id"]): 125.5})

    def test_invalid_manual_deduction_is_rejected(self):
        person = self.add_person()
        _, attendance = self.json_request("/api/attendance?month=2026-10")
        status, result = self.json_request(
            "/api/attendance",
            "PUT",
            {
                "month": "2026-10",
                "revision": attendance["revision"],
                "overrides": {},
                "deductions": {str(person["id"]): -1},
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("0 ile", result["error"])

    def test_adjacent_month_night_hours_are_counted_without_automatic_exit_code(self):
        person = self.add_person()
        _, november = self.json_request("/api/schedule?month=2026-11")
        entry = {
            "row_id": "october-night",
            "employee_id": person["id"],
            "section": "ÖSSE",
            "days": {"2026-10-31": {"kind": "work", "start": "22:00", "end": "02:00"}},
        }
        status, _ = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": "", "entries": [entry]},
        )
        self.assertEqual(status, 200)
        status, data = self.json_request("/api/attendance?month=2026-11")
        self.assertEqual(status, 200)
        row = data["attendance"]["rows"][0]
        self.assertNotIn("2026-11-01", row["codes"])
        self.assertEqual(row["normal_hours"], 2.0)

    def test_same_employee_can_work_in_multiple_sections_without_double_counting(self):
        person = self.add_person()
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        entries = [
            {
                "row_id": "market-shift",
                "employee_id": person["id"],
                "section": "MARKET",
                "days": {"2026-10-05": {"kind": "work", "start": "09:00", "end": "13:00"}},
            },
            {
                "row_id": "osse-shift",
                "employee_id": person["id"],
                "section": "ÖSSE",
                "days": {"2026-10-05": {"kind": "work", "start": "13:00", "end": "17:00"}},
            },
        ]
        status, _ = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": schedule["revision"], "entries": entries},
        )
        self.assertEqual(status, 200)
        _, data = self.json_request("/api/attendance?month=2026-10")
        row = data["attendance"]["rows"][0]
        self.assertEqual(row["codes"]["2026-10-05"], "X")
        self.assertEqual(row["normal_hours"], 8.0)

    def test_schedule_events_map_to_attendance_codes_in_the_source_workbook(self):
        person = self.add_person()
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        entry = {
            "row_id": "event-codes",
            "employee_id": person["id"],
            "section": "MARKET",
            "days": {
                "2026-10-05": {"kind": "marriage_leave"},
                "2026-10-06": {"kind": "quarantine"},
                "2026-10-07": {"kind": "half_day"},
                "2026-10-08": {"kind": "absent"},
                "2026-10-09": {"kind": "resignation"},
            },
        }
        status, _ = self.json_request(
            "/api/schedule",
            "PUT",
            {"month": "2026-10", "revision": schedule["revision"], "entries": [entry]},
        )
        self.assertEqual(status, 200)

        _, data = self.json_request("/api/attendance?month=2026-10")
        codes = data["attendance"]["rows"][0]["codes"]
        self.assertEqual(
            [codes[f"2026-10-{day:02d}"] for day in range(5, 10)],
            ["E", "K", "Y", "G", "İST."],
        )

        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body))
        worksheet = workbook.active
        self.assertEqual([worksheet.cell(4, column).value for column in range(7, 12)], ["E", "K", "Y", "G", "İST."])

    def test_exports_retain_template_workbook_layout_and_styles(self):
        person = self.add_person()
        _, schedule = self.json_request("/api/schedule?month=2026-10")
        entry = {
            "row_id": "export-row",
            "employee_id": person["id"],
            "section": "MARKET",
            "days": {"2026-10-05": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }
        self.assertEqual(
            self.json_request(
                "/api/schedule",
                "PUT",
                {"month": "2026-10", "revision": schedule["revision"], "entries": [entry]},
            )[0],
            200,
        )

        for kind in ("schedule", "attendance"):
            status, headers, body = self.request(f"/api/export?kind={kind}&month=2026-10")
            self.assertEqual(status, 200)
            self.assertIn("spreadsheetml", headers.get("Content-Type", ""))
            workbook = load_workbook(BytesIO(body), data_only=False)
            self.assertGreaterEqual(len(workbook.worksheets), 1)
            self.assertFalse(workbook.active.sheet_view.showGridLines)
            self.assertGreater(workbook.active.column_dimensions["B"].width, 0)
            theme = _theme_colors(workbook)
            black_fills = [
                (sheet.title, cell.coordinate)
                for sheet in workbook.worksheets
                for row in sheet.iter_rows()
                for cell in row
                if cell.fill.fill_type == "solid"
                and _css_color(cell.fill.fgColor, theme) == "#000000"
            ]
            self.assertEqual(black_fills, [])
            if kind == "schedule":
                schedule_sheet = workbook["EKİM 1"]
                self.assertIn("09:00", str(schedule_sheet["D6"].value))
                self.assertEqual(schedule_sheet["U6"].value, "=SUM(R6:T6)")
                self.assertGreater(schedule_sheet.row_dimensions[6].height, 0)
                self.assertGreater(len(workbook.worksheets), 1)
                self.assertGreater(len(workbook.active.merged_cells.ranges), 0)
            else:
                self.assertIn("PUANTAJ", workbook.active["A1"].value)
                self.assertEqual(workbook.active["G4"].value, "X")
                self.assertGreater(workbook.active["G4"].style_id, 0)

    def test_attendance_export_colors_weekdays_weekends_and_public_holidays(self):
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body), data_only=False)
        exported = workbook.active
        for day, category in ((1, "weekday"), (3, "weekend"), (28, "official"), (29, "official")):
            cell = exported.cell(3, 2 + day)
            self.assertEqual(cell.value.strftime("%Y-%m-%d"), f"2026-10-{day:02d}")
            self.assertEqual(
                cell.fill.fgColor.rgb[-6:],
                ATTENDANCE_CATEGORY_COLORS[category].lstrip("#"),
            )

    def test_attendance_lower_tables_sync_movements_and_legend(self):
        import scheduling

        def days(*items):
            return {day: {"kind": "work", "start": "07:00", "end": "15:00", "fill_color": "#FFC000"} for day in items}

        staff = [
            {"id": 1, "name": "ALİ", "active": True},
            {"id": 2, "name": "AYŞE", "active": True},
            {"id": 3, "name": "VELİ", "active": False},
        ]
        entries = [
            {"employee_id": 1, "days": {**days("2026-09-30", "2026-10-01", "2026-10-02"), "2026-10-03": {"kind": "annual_leave"}}},
            {"employee_id": 2, "days": {**days("2026-10-10", "2026-10-11"), "2026-10-12": {"kind": "custom", "custom_code": "EĞT"}}},
            {"employee_id": 3, "days": {**days("2026-09-29", "2026-10-05"), "2026-10-06": {"kind": "resignation"}}},
        ]
        attendance = scheduling.calculate_attendance("2026-10", entries, {}, staff)
        movements = {item["name"]: item for item in attendance["movements"]}
        self.assertEqual(set(movements), {"AYŞE", "VELİ"})
        self.assertEqual(movements["AYŞE"]["hire_date"], "2026-10-10")
        self.assertIsNone(movements["AYŞE"]["exit_date"])
        self.assertEqual(movements["VELİ"]["exit_date"], "2026-10-05")
        self.assertEqual(movements["VELİ"]["resignation_date"], "2026-10-06")
        legend = {item["code"]: item for item in attendance["legend"]}
        self.assertEqual(legend["X"]["count"], 5)
        self.assertEqual(legend["X"]["color"], "#FFC000")
        self.assertFalse(legend["EĞT"]["standard"])

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "puantaj.xlsx"
            scheduling.export_attendance_xlsx(output, "2026-10", attendance)
            ws = load_workbook(output).active
        rows = {ws.cell(row, 2).value: row for row in range(26, 36) if ws.cell(row, 2).value}
        self.assertEqual(ws.cell(rows["AYŞE"], 3).value.date().isoformat(), "2026-10-10")
        self.assertEqual(ws.cell(rows["VELİ"], 9).value.date().isoformat(), "2026-10-05")
        self.assertEqual(ws.cell(rows["VELİ"], 13).value.date().isoformat(), "2026-10-06")
        self.assertEqual(ws["E37"].value, "X")
        self.assertEqual(ws["F37"].value, 5)
        self.assertEqual(ws["E37"].fill.fgColor.rgb[-6:], "FFC000")
        self.assertEqual(ws["F38"].value, 1)
        self.assertEqual(ws["M38"].value, 1)
        self.assertEqual((ws["G42"].value, ws["L42"].value, ws["M42"].value), ("ÖZEL KODLAR", "EĞT", 1))
        self.assertEqual(ws["B42"].value, "GECEDEN ÇIKIŞ")
        self.assertIn("M37:N37", {str(item) for item in ws.merged_cells.ranges})

    def test_schedule_export_names_and_opens_to_selected_week(self):
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11&week=3")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body), data_only=False)
        self.assertEqual(
            workbook.sheetnames,
            ["EKİM 5", "KASIM 1", "KASIM 2", "KASIM 3", "KASIM 4", "KASIM 5"],
        )
        self.assertEqual(workbook.active.title, "KASIM 3")

        invalid_status, _, _ = self.request("/api/export?kind=schedule&month=2026-11&week=6")
        self.assertEqual(invalid_status, 400)

    def test_weekly_source_template_cleanup_preserves_manager_row_on_all_sheets(self):
        workbook = load_workbook(ROOT / "templates" / "weekly_schedule.xlsx", data_only=False)
        self.assertEqual(len(workbook.worksheets), 5)
        for worksheet in workbook.worksheets:
            with self.subTest(sheet=worksheet.title):
                self.assertEqual(worksheet.max_row, 35)
                self.assertEqual(worksheet["N35"].value, "İSTASYON MÜDÜRÜ")

    def test_template_endpoint_exposes_workbook_geometry_and_formatting(self):
        status, schedule = self.json_request("/api/template?kind=schedule&sheet=1")
        self.assertEqual(status, 200)
        self.assertEqual(schedule["sheet_name"], "EKİM 1")
        self.assertEqual((len(schedule["rows"]), len(schedule["columns"])), (35, 22))
        self.assertEqual(schedule["cells"][34][13]["value"], "İSTASYON MÜDÜRÜ")
        self.assertEqual(schedule["zoom"], 55)
        self.assertEqual(schedule["print_scale"], 52)
        self.assertIn({"row": 2, "column": 4, "rowspan": 2, "colspan": 2}, schedule["merges"])
        self.assertTrue(schedule["styles"]["150"])
        self.assertEqual(schedule["cells"][1][3]["value"], "2026-10-05T00:00:00")
        self.assertIn("background-color:#FFFFFF", schedule["styles"]["26"])
        self.assertIn("color:#000000", schedule["styles"]["26"])
        self.assertFalse(any("background-color:#000000" in style for style in schedule["styles"].values()))

        status, attendance = self.json_request("/api/template?kind=attendance")
        self.assertEqual(status, 200)
        self.assertEqual(attendance["sheet_name"], "PUANTAJ EKİM 2026")
        self.assertEqual((len(attendance["rows"]), len(attendance["columns"])), (43, 36))
        self.assertEqual(attendance["zoom"], 100)
        self.assertIn({"row": 1, "column": 1, "rowspan": 1, "colspan": 34}, attendance["merges"])
        self.assertEqual(attendance["cells"][2][2]["rotation"], 90)
        self.assertIn("background-color:#FFFFFF", attendance["styles"]["10"])
        self.assertFalse(any("background-color:#000000" in style for style in attendance["styles"].values()))


    def test_backup_creation_verification_restore_and_safety_copy(self):
        first = self.add_person("İlk Personel")
        status, created = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        backup_id = created["backup"]["id"]
        self.assertTrue(backup_id.startswith("manual-"))
        self.add_person("Sonradan Eklenen")

        status, verified = self.json_request(
            "/api/backups/verify", "POST", {"id": backup_id},
        )
        self.assertEqual(status, 200)
        self.assertTrue(verified["backup"]["valid"])
        self.assertEqual(verified["backup"]["contents"]["attachment_count"], 0)

        # Verification describes the selected snapshot, not today's settings.
        self.assertEqual(self.json_request("/api/ui-settings", "PUT", {"density": "compact"})[0], 200)
        _, latest = self.json_request("/api/backups", "POST", {})
        _, latest_info = self.json_request("/api/backups/verify", "POST", {"id": latest["backup"]["id"]})
        self.assertTrue(latest_info["backup"]["contents"]["ui_settings"])
        _, original_info = self.json_request("/api/backups/verify", "POST", {"id": backup_id})
        self.assertEqual(original_info["backup"]["contents"], verified["backup"]["contents"])

        status, restored = self.json_request(
            "/api/backups/restore", "POST", {"id": backup_id},
        )
        self.assertEqual(status, 200)
        self.assertEqual(restored["restored"]["id"], backup_id)
        self.assertTrue(restored["safety_backup"]["id"].startswith("before-restore-"))
        history = self.json_request("/api/history")[1]["history"]
        self.assertEqual(history[0]["action"], "backup.restore")
        self.assertEqual(history[0]["details"]["backup_id"], backup_id)
        people = self.json_request("/api/people")[1]["people"]
        self.assertEqual([(person["id"], person["name"]) for person in people],
                         [(first["id"], "İlk Personel")])
        backups = self.json_request("/api/backups")[1]["backups"]
        self.assertIn(restored["safety_backup"]["id"], [item["id"] for item in backups])

    def test_schedule_scenarios_restore_from_backup(self):
        payload = {"month": "2026-11", "name": "Yedeklenen", "entries": []}
        status, created = self.json_request("/api/schedule/scenarios", "POST", payload)
        self.assertEqual(status, 201)
        scenario = created["scenario"]
        status, backup = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        self.assertEqual(self.json_request("/api/schedule/scenarios/delete", "POST", {
            "month": "2026-11", "id": scenario["id"],
        })[0], 200)
        self.assertEqual(self.json_request("/api/schedule/scenarios?month=2026-11")[1]["scenarios"], [])
        self.assertEqual(self.json_request("/api/backups/restore", "POST", {
            "id": backup["backup"]["id"],
        })[0], 200)
        self.assertEqual(self.json_request("/api/schedule/scenarios?month=2026-11")[1]["scenarios"], [scenario])

    def test_backup_failure_reports_cause_and_offers_retry(self):
        with patch.object(Store, "create_backup", side_effect=OSError(errno.ENOSPC, "private path")):
            status, result = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 500)
        self.assertIn("yeterli alan", result["error"])
        self.assertNotIn("private path", result["error"])
        self.assertTrue(result["error_code"])
        self.assertTrue(result["operation_id"])

        _, _, html = self.request("/")
        _, _, script = self.request("/app.js")
        self.assertIn(b'id="backup-operation-result" role="status" aria-live="polite"', html)
        self.assertIn(b"Yeniden dene", script)
        self.assertIn(b"createBackup(event.currentTarget)", script)

    def test_selected_backup_restores_nonempty_template_and_document_attachment(self):
        import document_workflows

        person = self.add_person("Sentetik belge personeli")
        template_directory = Path(self.temp.name) / "table_templates"
        template_directory.mkdir()
        template_path = template_directory / "custom-synthetic.xlsx"
        workbook = Workbook()
        workbook.active["A1"] = "Seçili yedek özel şablonu"
        workbook.save(template_path)
        template_bytes = template_path.read_bytes()
        attachment_bytes = b"%PDF-1.4\nsynthetic document attachment\n"
        document_id = "synthetic-document-98"
        attachment_id = "synthetic-attachment-98"
        timestamp = "2026-10-12T09:00:00+00:00"
        with app_server.Store(self.server.data_path) as store:
            document_workflows.initialize(store.connection)
            store.connection.execute(
                """INSERT INTO workflow_documents
                   (id,employee_id,person_name,exact_dates,code,template_id,filename,content_type,content,
                    status,source_revisions,app_version,code_revision,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,'draft','{}','synthetic','synthetic',?,?)""",
                (document_id, person["id"], "Sentetik belge personeli", "2026-10-12", "annual_leave",
                 "synthetic-template", "sentetik-izin.pdf", "application/pdf", attachment_bytes,
                 timestamp, timestamp),
            )
            store.connection.execute(
                """INSERT INTO workflow_attachments
                   (id,document_id,filename,content_type,content,sha256,status,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,'draft',?,?)""",
                (attachment_id, document_id, "ek-belge.pdf", "application/pdf", attachment_bytes,
                 hashlib.sha256(attachment_bytes).hexdigest(), timestamp, timestamp),
            )
            store.connection.commit()

        status, created = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        selected_id = created["backup"]["id"]
        status, selected = self.json_request("/api/backups/verify", "POST", {"id": selected_id})
        self.assertEqual(status, 200)
        self.assertEqual(selected["backup"]["contents"]["attachment_count"], 1)
        self.assertEqual(selected["backup"]["template_count"], 1)

        with app_server.Store(self.server.data_path) as store, store.connection:
            store.connection.execute("DELETE FROM workflow_attachments WHERE id=?", (attachment_id,))
        template_path.write_bytes(b"later template version")
        status, later = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        status, later_info = self.json_request("/api/backups/verify", "POST", {"id": later["backup"]["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(later_info["backup"]["contents"]["attachment_count"], 0)
        self.assertEqual(later_info["backup"]["template_count"], 1)

        status, restored = self.json_request("/api/backups/restore", "POST", {"id": selected_id})
        self.assertEqual(status, 200, restored)
        with app_server.Store(self.server.data_path) as store:
            attachment = store.connection.execute(
                "SELECT filename,content,sha256 FROM workflow_attachments WHERE id=?", (attachment_id,),
            ).fetchone()
        self.assertEqual(attachment["filename"], "ek-belge.pdf")
        self.assertEqual(bytes(attachment["content"]), attachment_bytes)
        self.assertEqual(attachment["sha256"], hashlib.sha256(attachment_bytes).hexdigest())
        self.assertEqual(template_path.read_bytes(), template_bytes)
        safety_status, safety_info = self.json_request(
            "/api/backups/verify", "POST", {"id": restored["safety_backup"]["id"]},
        )
        self.assertEqual(safety_status, 200)
        self.assertEqual(safety_info["backup"]["contents"]["attachment_count"], 0)
        self.assertEqual(safety_info["backup"]["template_count"], 1)

    def test_corrupt_backup_is_rejected_without_changing_live_data(self):
        person = self.add_person("Korunacak Personel")
        status, created = self.json_request("/api/backups", "POST", {})
        self.assertEqual(status, 201)
        backup_id = created["backup"]["id"]
        backup_path = Path(self.temp.name) / "backups" / backup_id
        backup_path.write_bytes(b"not a sqlite database")

        status, result = self.json_request(
            "/api/backups/restore", "POST", {"id": backup_id},
        )
        self.assertEqual(status, 400)
        self.assertIn("bozuk", result["error"])
        self.assertEqual(self.json_request("/api/people")[1]["people"][0]["id"],
                         person["id"])
        self.assertEqual(
            self.json_request("/api/backups/restore", "POST", {"id": "../data.sqlite3"})[0],
            400,
        )

    def test_first_daily_data_change_creates_automatic_backup(self):
        self.add_person("Otomatik yedek öncesi")
        backups = self.json_request("/api/backups")[1]["backups"]
        self.assertTrue(any(item["id"].startswith("automatic-") for item in backups))
        history = self.json_request("/api/history")[1]["history"]
        self.assertEqual(history[0]["action"], "employee.create")
        self.assertEqual(history[0]["actor"], "Yerel kullanıcı")
        self.assertEqual(history[0]["details"]["names"], ["Otomatik yedek öncesi"])
        self.assertEqual(self.json_request("/api/history?limit=501")[0], 400)

    def test_archive_filters_by_month_employee_section_and_record_type(self):
        person = self.add_person("Ayşe Yılmaz")
        for month, shift_day, shift_kind in (
            ("2026-10", "2026-10-05", "weekly_off"),
            ("2026-11", "2026-11-02", "annual_leave"),
        ):
            revision = self.json_request(f"/api/schedule?month={month}")[1]["revision"]
            status, _ = self.json_request(
                "/api/schedule", "PUT",
                {"month": month, "revision": revision, "entries": [{
                    "row_id": f"archive-{month}",
                    "employee_id": person["id"],
                    "section": "MARKET",
                    "slot": 1,
                    "days": {shift_day: {"kind": shift_kind}},
                }]},
            )
            self.assertEqual(status, 200)

        query = urlencode({
            "kind": "schedule",
            "month": "2026-10",
            "employee": "AYŞE",
            "section": "market",
            "type": "hafta tatili",
        })
        self.assertEqual(
            self.json_request(f"/api/archive/search?{query}")[1]["months"],
            ["2026-10"],
        )
        query = urlencode({"kind": "attendance", "employee": "Ayşe", "type": "izin"})
        self.assertEqual(
            self.json_request(f"/api/archive/search?{query}")[1]["months"],
            ["2026-11"],
        )
        query = urlencode({"kind": "schedule", "month": "2026-99"})
        self.assertEqual(self.json_request(f"/api/archive/search?{query}")[0], 400)

    def test_global_search_paginates_matching_people(self):
        for index in range(10):
            self.add_person(f"Deneme Kisi {index:02d}")
        first = self.json_request("/api/search?q=deneme")[1]
        self.assertEqual(len(first["results"]), 8)
        self.assertEqual(first["total"], 10)
        self.assertEqual(first["next_offset"], 8)
        second = self.json_request("/api/search?q=deneme&offset=8")[1]
        self.assertEqual(first["people_revision"], second["people_revision"])
        self.assertEqual(len(second["results"]), 2)
        self.assertIsNone(second["next_offset"])
        self.assertEqual(len({p["id"] for p in first["results"] + second["results"]}), 10)
        self.add_person("Deneme Kisi 11")
        self.assertNotEqual(first["people_revision"], self.json_request("/api/search?q=deneme&offset=8")[1]["people_revision"])
        self.assertEqual(self.json_request("/api/search?q=deneme&offset=-1")[0], 400)
        self.assertEqual(self.json_request("/api/search?q=deneme&offset=abc")[0], 400)

    def test_global_search_months_belong_to_exact_employee(self):
        first = self.add_person("Ali")
        second = self.add_person("Ali Veli")
        for month, person in (("2026-10", first), ("2026-11", second)):
            revision = self.json_request(f"/api/schedule?month={month}")[1]["revision"]
            status, _ = self.json_request("/api/schedule", "PUT", {
                "month": month, "revision": revision, "entries": [{
                    "row_id": f"search-{month}", "employee_id": person["id"],
                    "section": "MARKET", "slot": 1,
                    "days": {f"{month}-05": {"kind": "weekly_off"}},
                }],
            })
            self.assertEqual(status, 200)
        results = self.json_request("/api/search?q=ali")[1]["results"]
        by_id = {person["id"]: person["months"] for person in results}
        self.assertEqual(by_id[first["id"]], ["2026-10"])
        self.assertEqual(by_id[second["id"]], ["2026-11"])
        archive = self.json_request("/api/archive/search?kind=schedule&employee=ali")[1]
        self.assertEqual(archive["months"], ["2026-11", "2026-10"])

    def test_global_search_revision_changes_when_saved_schedule_changes(self):
        people = [self.add_person(f"Aranan Kisi {index:02d}") for index in range(10)]
        first = self.json_request("/api/search?q=aranan")[1]
        self.assertEqual(first["people_revision"], self.json_request("/api/search?q=aranan&offset=8")[1]["people_revision"])
        revision = self.json_request("/api/schedule?month=2026-10")[1]["revision"]
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": revision, "entries": [{
                "row_id": "search-revision", "employee_id": people[0]["id"],
                "section": "MARKET", "slot": 1,
                "days": {"2026-10-05": {"kind": "weekly_off"}},
            }],
        })
        self.assertEqual(status, 200)
        changed = self.json_request("/api/search?q=aranan&offset=8")[1]
        self.assertNotEqual(first["people_revision"], changed["people_revision"])
        refreshed = self.json_request("/api/search?q=aranan")[1]
        self.assertEqual(refreshed["people_revision"], changed["people_revision"])
        self.assertIn("2026-10", refreshed["results"][0]["months"])

    def test_archive_export_filters_by_selected_employee_and_preserves_template(self):
        first = self.add_person("Ayşe Yılmaz")
        second = self.add_person("Mehmet Kaya")
        entries = [
            {
                "row_id": f"archive-export-{person['id']}",
                "employee_id": person["id"],
                "section": "MARKET",
                "slot": index,
                "days": {
                    f"2026-10-{index + 4:02d}": {
                        "kind": "work", "start": "09:00", "end": "17:00",
                    },
                },
            }
            for index, person in enumerate((first, second), 1)
        ]
        status, _ = self.json_request("/api/schedule", "PUT", {
            "month": "2026-10", "revision": "", "entries": entries,
        })
        self.assertEqual(status, 200)

        query = urlencode({
            "kind": "schedule", "month": "2026-10", "employee": "AYŞE YILMAZ",
        })
        status, _, body = self.request(f"/api/export?{query}")
        self.assertEqual(status, 200, body.decode("utf-8", errors="replace"))
        schedule = load_workbook(BytesIO(body))
        self.assertEqual(schedule.active["C6"].value, "Ayşe Yılmaz")
        self.assertIsNone(schedule.active["C7"].value)

        query = urlencode({
            "kind": "attendance", "month": "2026-10", "employee": "Ayşe Yılmaz",
        })
        status, _, body = self.request(f"/api/export?{query}")
        self.assertEqual(status, 200)
        attendance = load_workbook(BytesIO(body))
        self.assertEqual(attendance.active["B4"].value, "Ayşe Yılmaz")
        self.assertIsNone(attendance.active["B5"].value)
        self.assertEqual(
            self.request(f"/api/export?{urlencode({'kind': 'schedule', 'month': '2026-10', 'employee': 'Ayşe'})}")[0],
            400,
        )

        selected_path = Path(self.temp.name) / "secilen-personel.xlsx"
        api = DesktopAPI(self.base_url)

        class FakeWindow:
            def create_file_dialog(self, *args, **kwargs):
                return (str(selected_path),)

        api._window = FakeWindow()
        self.server.save_excel = api.save_excel
        status, result = self.json_request("/api/save-excel", "POST", {
            "kind": "schedule", "month": "2026-10", "week": 0, "employee": "Ayşe Yılmaz",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["path"], str(selected_path))
        self.assertEqual(load_workbook(selected_path).active["C6"].value, "Ayşe Yılmaz")

    def test_desktop_api_does_not_expose_window_to_pywebview(self):
        # pywebview walks every public attribute of js_api; a public native
        # window reference makes that walk hang and freezes the app on startup.
        api = DesktopAPI(self.base_url)
        api._window = object()
        public_objects = [
            name for name, value in vars(api).items()
            if not name.startswith("_") and not isinstance(value, (str, int, float, bool, type(None)))
        ]
        self.assertEqual(public_objects, [])

    def test_leave_entitlement_follows_seniority_and_age(self):
        from datetime import date

        from reports import leave_entitlement

        on = date(2026, 10, 1)
        self.assertEqual(leave_entitlement("2026-01-01", "", on)["days"], 0)
        self.assertEqual(leave_entitlement("2023-01-01", "", on)["days"], 14)
        self.assertEqual(leave_entitlement("2023-01-01", "1970-01-01", on)["days"], 20)
        self.assertEqual(leave_entitlement("2018-01-01", "", on)["days"], 20)
        self.assertEqual(leave_entitlement("2010-01-01", "", on)["days"], 26)
        self.assertIsNone(leave_entitlement("", "", on))

    def test_day_widget_summary_reports_only_counts_and_keeps_authorization(self):
        first, second = self.add_person("Widget Bir"), self.add_person("Widget İki")
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-12", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1,
             "days": {"2026-12-14": {"kind": "work", "start": "07:00", "end": "15:00"}}},
            {"row_id": "b", "employee_id": second["id"], "section": "MARKET", "slot": 2,
             "days": {"2026-12-14": {"kind": "annual_leave"}}},
        ]})
        self.assertEqual(status, 200)
        with Store(self.server.data_path) as store, store.connection:
            store.connection.executemany(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                "VALUES(?,?,?,?,?,?,1)",
                [(first["id"], "leave", "2027-02-01", "2027-02-02", "gizli açıklama", "pending"),
                 (second["id"], "leave", "2026-12-01", "2026-12-01", "", "approved")])
        status, summary = self.json_request("/api/dashboard?date=2026-12-14&summary=widget")
        self.assertEqual(status, 200)
        self.assertEqual(set(summary), {"working", "off", "pending", "as_of"})
        self.assertEqual((summary["working"], summary["off"], summary["pending"]), (1, 1, 1))
        self.assertEqual(self.json_request("/api/dashboard?date=2026-12-14")[1]["pending"], 1)
        with Store(self.server.data_path) as store:
            store.save_user("Yönetici", "abcdef", "admin")
        self.assertEqual(self.json_request("/api/dashboard?date=2026-12-14&summary=widget")[0], 401)

    def test_device_presentation_preferences_validate_and_survive_a_new_port(self):
        import device_appearance
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "data" / "vardiya_puantaj.sqlite3"
            with patch.dict(os.environ, {"LOCALAPPDATA": temporary}):
                folder = device_appearance.directory(database)
                self.assertEqual(folder, device_appearance.directory(Path(temporary) / "data" / ".." / "data" /
                                                                     "vardiya_puantaj.sqlite3"))
                self.assertNotEqual(folder, device_appearance.directory(Path(temporary) / "other.sqlite3"))
            first = DesktopAPI("http://127.0.0.1:1111", appearance_dir=folder)
            first.save_presentation_preference("vp-appearance", '{"theme":"dark","accent":"","size":"normal"}')
            first.save_presentation_preference("vp-ring-position-v1", '{"x":0.25,"y":1}')
            first.save_presentation_preference("vp-dashboard", '{"hidden":["Yarın çalışacak"]}')
            first.save_presentation_preference("vp-workspace-brand-v1", None)
            for key, value in (("vp-session", "{}"), ("vp-appearance", '{"theme":"<b>"}'),
                               ("vp-ring-position-v1", '{"x":2,"y":0}'), ("vp-dashboard", "[]"),
                               ("vp-workspace-brand-v1", '{"mode":"company","logo":"https://example.test/a.png"}'),
                               ("vp-appearance", "x" * 600)):
                with self.subTest(key=key, value=value[:30]), self.assertRaises(ValueError):
                    first.save_presentation_preference(key, value)
            restored = DesktopAPI("http://127.0.0.1:2222", appearance_dir=folder).load_presentation_preferences()
            self.assertEqual(restored, {
                "vp-appearance": '{"theme":"dark","accent":"","size":"normal"}',
                "vp-ring-position-v1": '{"x":0.25,"y":1}', "vp-dashboard": '{"hidden":["Yarın çalışacak"]}',
                "vp-workspace-brand-v1": None})
            self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted(k + ".json" for k in restored))
            (folder / "vp-dashboard.json").write_text('{"hidden":[1]}', encoding="utf-8")
            with self.assertRaises(ValueError):
                device_appearance.load(folder)

    def test_desktop_day_widget_is_reused_on_top_and_closes_with_the_main_window(self):
        from types import SimpleNamespace
        widget = Mock()
        widget.events.closed.is_set.return_value = False
        webview = Mock()
        webview.create_window.return_value = widget
        api = DesktopAPI("http://127.0.0.1:3333")
        api._window = Mock(x=-11, y=-1091)
        api._window.native.scale_factor = 1.5
        webview.screens = [SimpleNamespace(x=0, y=0, width=1920, height=1080),
                           SimpleNamespace(x=0, y=-1080, width=1920, height=1080)]
        with patch.dict("sys.modules", {"webview": webview}):
            api.open_day_widget()
            api.open_day_widget()
            self.assertEqual(webview.create_window.call_count, 1)
            args, options = webview.create_window.call_args
            self.assertEqual(args[1], "http://127.0.0.1:3333/day-widget.html")
            self.assertTrue(options["on_top"])
            self.assertNotIn("js_api", options)
            self.assertEqual((round(options["x"] * 1.5), round(options["y"] * 1.5)), (25, -1019))
            widget.restore.assert_called_once()
            widget.show.assert_called_once()
            widget.events.closed.is_set.return_value = True
            webview.screens = webview.screens[:1]
            api.open_day_widget()
            self.assertEqual(webview.create_window.call_count, 2)
            self.assertNotIn("x", webview.create_window.call_args.kwargs)
            widget.events.closed.is_set.return_value = False
            api._close_with_main()
            widget.destroy.assert_called_once()
            with self.assertRaises(RuntimeError):
                api.open_day_widget()
        self.assertEqual(webview.create_window.call_count, 2)

    def test_extra_tools_cover_limits_notes_profiles_swaps_and_month_package(self):
        import zipfile

        import scheduling

        first, second = self.add_person("Ayşe Yılmaz"), self.add_person("Mehmet Kaya")
        work = {"kind": "work", "start": "09:00", "end": "18:00"}
        days = {f"2026-10-{day:02d}": dict(work) for day in range(5, 11)}
        days["2026-10-05"]["note"] = "rapor getirecek"
        days["2026-10-14"] = {"kind": "work", "start": "22:00", "end": "08:00"}
        status, saved = self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1, "days": days},
            {"row_id": "b", "employee_id": second["id"], "section": "MARKET", "slot": 2,
             "days": {"2026-10-05": {"kind": "weekly_off"}}},
        ]})
        self.assertEqual(status, 200)

        check = self.json_request("/api/reports/check?month=2026-10")[1]
        types = {item["type"] for item in check["items"] if item["employee_id"] == first["id"]}
        self.assertIn("legal_weekly", types)
        self.assertIn("legal_night", types)
        attendance = self.json_request("/api/attendance?month=2026-10")[1]["attendance"]
        row = next(item for item in attendance["rows"] if item["employee_id"] == first["id"])
        self.assertGreater(row["night_hours"], 0)

        status, _, content = self.request("/api/export?kind=schedule&month=2026-10")
        self.assertEqual(status, 200)
        comments = [cell.comment.text for sheet in load_workbook(BytesIO(content)).worksheets
                    for line in sheet.iter_rows() for cell in line if cell.comment]
        self.assertIn("rapor getirecek", comments)

        dashboard = self.json_request("/api/dashboard?date=2026-10-05")[1]
        self.assertEqual([item["name"] for item in dashboard["working"]], ["Ayşe Yılmaz"])
        self.assertEqual([item["name"] for item in dashboard["off"]], ["Mehmet Kaya"])

        status, _ = self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "title": "Kasiyer", "phone": "0555", "hire_date": "2018-03-01", "birth_date": "",
            "notes": "", "rotation": ["weekly_off"],
        }})
        self.assertEqual(status, 200)
        card = self.json_request(f"/api/employee-profile?employee_id={first['id']}")[1]
        self.assertEqual(card["profile"]["title"], "Kasiyer")
        self.assertEqual(card["profile"]["rotation"], ["weekly_off"])
        self.assertEqual(card["balance"]["entitlement"]["days"], 20)
        self.assertIn("2026-10", card["months"])

        results = self.json_request("/api/search?q=ayse")[1]["results"]
        self.assertEqual([item["name"] for item in results], ["Ayşe Yılmaz"])

        swap = {"date": "2026-10-05", "first_id": first["id"], "second_id": second["id"],
                "reason": "Karşılıklı", "first_before": "09:00–18:00", "second_before": "Hafta tatili"}
        self.assertEqual(self.json_request("/api/swaps", "POST", swap)[0], 200)
        self.assertEqual(self.json_request("/api/swaps", "POST", dict(swap, second_id=first["id"]))[0], 400)
        self.assertEqual(self.json_request("/api/swaps")[1]["swaps"][0]["second_name"], "Mehmet Kaya")
        history = self.json_request("/api/history?limit=50&action=schedule.swap")[1]["history"]
        self.assertTrue(history)
        self.assertTrue(all(item["action"].startswith("schedule.swap") for item in history))

        try:
            status, saved_holidays = self.json_request("/api/holidays", "PUT", {"holidays": [
                {"date": "2026-10-13", "kind": "public", "name": "Yerel tatil"},
            ]})
            self.assertEqual(status, 200)
            self.assertEqual(scheduling.attendance_day_category(scheduling.date(2026, 10, 13)), "official")
            self.assertEqual(self.json_request("/api/holidays?year=2026")[1]["custom"], saved_holidays["custom"])
        finally:
            self.json_request("/api/holidays", "PUT", {"holidays": []})
        self.assertEqual(scheduling.attendance_day_category(scheduling.date(2026, 10, 13)), "weekday")

        mirror = Path(self.temp.name) / "mirror"
        status, result = self.json_request("/api/backup-mirror", "PUT", {"folder": str(mirror)})
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request("/api/backup-mirror")[1]["folder"], str(mirror))

        status, event = self.json_request("/api/attendance-events", "POST", {
            "employee_id": second["id"], "kind": "annual_leave", "start": "2026-10-20", "end": "2026-10-21",
            "document": "", "notes": "",
        })
        self.assertEqual(status, 201)
        status, applied = self.json_request("/api/attendance-events/apply", "POST", {"id": event["event"]["id"]})
        self.assertEqual(status, 200)
        self.assertEqual(applied["applied_days"], 2)
        entries = self.json_request("/api/schedule?month=2026-10")[1]["entries"]
        second_row = next(item for item in entries if item["employee_id"] == second["id"])
        self.assertEqual(second_row["days"]["2026-10-20"]["kind"], "annual_leave")

        status, _, content = self.request("/api/reports/person-program?month=2026-10")
        self.assertEqual(status, 200)
        self.assertTrue(content.startswith(b"%PDF"))
        status, _, personal_program = self.request(
            f"/api/reports/person-program?month=2026-10&employee_id={first['id']}"
        )
        self.assertEqual(status, 200)
        self.assertTrue(personal_program.startswith(b"%PDF"))
        export_history = self.json_request("/api/history?limit=20&action=schedule.program_export")[1]["history"]
        self.assertTrue(export_history)
        self.assertEqual(export_history[0]["details"]["employee_id"], first["id"])
        self.assertIn("schedule_revision", export_history[0]["details"])
        status, headers, content = self.request("/api/reports/month-package?month=2026-10")
        self.assertEqual(status, 200)
        names = zipfile.ZipFile(BytesIO(content)).namelist()
        self.assertTrue(any(name.endswith(".xlsx") for name in names))
        self.assertTrue(any(name.endswith(".pdf") for name in names))
        self.assertIn("DONEM_KONTROLU_2026-10.txt", names)
        self.assertIn("PAKET_OZETI_2026-10.txt", names)
        with zipfile.ZipFile(BytesIO(content)) as package:
            summary = package.read("PAKET_OZETI_2026-10.txt").decode("utf-8-sig")
            package_names = set(package.namelist())
        self.assertIn("Oluşturulan dosyalar:", summary)
        self.assertIn("Oluşturulmayan dosyalar:", summary)
        self.assertIn("BORDRO_2026-10.xlsx", summary)
        self.assertIn("CIKTI_KIMLIGI.json", summary)
        self.assertIn("- Yok.", summary)
        generated_section = summary.split("Oluşturulan dosyalar:", 1)[1].split("Oluşturulmayan dosyalar:", 1)[0]
        reported_files = {line[2:] for line in generated_section.splitlines() if line.startswith("- ")}
        self.assertEqual(reported_files, package_names - {"PAKET_OZETI_2026-10.txt"})
        self.assertEqual(self.request("/api/reports/month-package?month=2027-03")[0], 400)

    def test_month_package_lists_schedule_outputs_missing_without_schedule(self):
        import zipfile

        person = self.add_person("Ayşe Yılmaz")
        status, _ = self.json_request("/api/attendance", "PUT", {
            "month": "2026-10", "revision": "",
            "overrides": {"2026-10-05": {str(person["id"]): "X"}},
            "deductions": {},
        })
        self.assertEqual(status, 200)

        status, _, content = self.request("/api/reports/month-package?month=2026-10")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(BytesIO(content)) as package:
            names = package.namelist()
            summary = package.read("PAKET_OZETI_2026-10.txt").decode("utf-8-sig")
        self.assertIn("PUANTAJ_2026-10.xlsx", names)
        self.assertNotIn("VARDIYA_LISTESI_2026-10.xlsx", names)
        self.assertIn("- VARDIYA_LISTESI_2026-10.xlsx — ilgili dönem kaydı bulunmadığından oluşturulmadı.", summary)
        self.assertIn("- VARDIYA_PROGRAMI_2026-10.pdf — ilgili dönem kaydı bulunmadığından oluşturulmadı.", summary)
        generated_section = summary.split("Oluşturulan dosyalar:", 1)[1].split("Oluşturulmayan dosyalar:", 1)[0]
        reported_files = {line[2:] for line in generated_section.splitlines() if line.startswith("- ")}
        self.assertEqual(reported_files, set(names) - {"PAKET_OZETI_2026-10.txt"})

    def test_pdks_invalid_source_container_is_reported_without_replacement(self):
        employee = self.add_person("Deneme")
        source = "Personel;Tarih;Giris;Cikis\nCihaz Deneme;2026-01-05;08:00;16:00\n"
        content = base64.b64encode(source.encode("utf-8")).decode()
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", ["invalid"])
        status, result = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 400, result)
        self.assertIn("kaynak listesi geçersiz", result["error"])
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": "2026-01", "filename": "pdks.csv", "content": content, "tolerance": 5,
        })
        self.assertEqual(status, 400, result)
        self.assertIn("kaynak listesi geçersiz", result["error"])
        status, result = self.json_request("/api/pdks/clear", "POST", {
            "month": "2026-01", "source_revision": "a" * 64,
        })
        self.assertEqual(status, 400, result)
        self.assertIn("kaynak listesi geçersiz", result["error"])
        status, preview = self.json_request("/api/continuity/pdks/preview", "POST", {
            "month": "2026-01", "filename": "pdks.csv", "content": content,
            "mapping": {"Cihaz Deneme": employee["id"]},
        })
        self.assertEqual(status, 200, preview)
        status, result = self.json_request("/api/continuity/pdks/apply", "POST", {
            "preview_id": preview["preview_id"], "confirmed": True,
        })
        self.assertEqual(status, 400, result)
        self.assertIn("kaynak listesi geçersiz", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), ["invalid"])

    def test_pdks_invalid_monthly_source_is_not_reported_as_missing(self):
        for invalid in ({}, None, [], {"records": "invalid"}, {"records": []}):
            with self.subTest(invalid=invalid):
                with Store(self.server.data_path) as store, store.connection:
                    store._write_setting("pdks_records", {"2026-01": invalid})
                status, result = self.json_request("/api/pdks?month=2026-01&tolerance=5")
                self.assertEqual(status, 400, result)
                self.assertIn("PDKS kaynağı geçersiz", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store._setting("pdks_records", {}), {"2026-01": invalid})

    def test_pdks_import_never_evicts_other_months_at_capacity(self):
        self.add_person("Deneme")
        initial = {
            f"2026-{month:02d}": {"file": f"previous-{month}.csv", "records": [],
                                  "imported_at": "2026-01-01T10:00", "actor": "Test"}
            for month in range(1, 7)
        }
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", initial)

        def import_month(month):
            source = f"Personel;Tarih;Giris;Cikis\nDeneme;{month}-05;08:00;16:00\n"
            return self.json_request("/api/pdks/import", "POST", {
                "month": month, "filename": "pdks.csv",
                "content": base64.b64encode(source.encode("utf-8")).decode(), "tolerance": 5,
            })

        for month in ("2026-07", "2025-12"):
            status, result = import_month(month)
            self.assertEqual(status, 400, result)
            self.assertIn("6 dönem", result["error"])
            with Store(self.server.data_path) as store:
                self.assertEqual(store._setting("pdks_records", {}), initial)
        status, result = import_month("2026-06")
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            saved = store._setting("pdks_records", {})
            self.assertEqual(set(saved), set(initial))
            self.assertEqual({m: saved[m] for m in initial if m != "2026-06"},
                             {m: initial[m] for m in initial if m != "2026-06"})
            details = store.change_history(action="pdks.import")[0]["details"]
            self.assertEqual((details["previous_source"], details["previous_records"], details["records"]),
                             (True, 0, 1))
        status, current = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 200, current)
        self.assertEqual(self.json_request("/api/pdks/clear", "POST", {
            "month": "2026-01", "source_revision": current["source_revision"],
        })[0], 200)
        with Store(self.server.data_path) as store:
            details = store.change_history(action="pdks.clear")[0]["details"]
            self.assertEqual((details["previous_source"], details["previous_records"], details["records"]),
                             (True, 0, None))
        status, result = import_month("2026-07")
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(set(store._setting("pdks_records", {})), set(initial) - {"2026-01"} | {"2026-07"})
            details = store.change_history(action="pdks.import")[0]["details"]
            self.assertEqual((details["previous_source"], details["previous_records"], details["records"]),
                             (False, None, 1))
        with Store(self.server.data_path) as store, store.connection:
            saved = store._setting("pdks_records", {})
            saved["2026-08"] = {"file": "other-path.csv", "records": []}
            store._write_setting("pdks_records", saved)
        status, result = import_month("2026-07")
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            saved = store._setting("pdks_records", {})
            self.assertEqual(len(saved), 7)
            self.assertIn("2026-08", saved)
        self.assertEqual(import_month("2026-09")[0], 400)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), saved)

    def test_mapped_pdks_apply_accepts_live_admin_session(self):
        employee = self.add_person("Deneme")
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        source = "Personel;Tarih;Giris;Cikis\nCihaz Deneme;2026-01-05;08:00;16:00\n"
        status, preview, _ = self.cookie_request("/api/continuity/pdks/preview", "POST", {
            "month": "2026-01", "filename": "pdks.csv",
            "content": base64.b64encode(source.encode("utf-8")).decode(), "mapping": {"Cihaz Deneme": employee["id"]},
        }, cookie=admin)
        self.assertEqual(status, 200, preview)
        status, result, _ = self.cookie_request("/api/continuity/pdks/apply", "POST", {
            "preview_id": preview["preview_id"], "confirmed": True,
        }, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertTrue(result["saved"])

    def test_pdks_import_requires_backup_and_live_authorization_for_both_paths(self):
        self.add_person("Deneme")
        with Store(self.server.data_path) as store:
            store.set_period_locked("2026-02", True)
            before = store._setting("pdks_records", {})
        for month in ("2026-01", "2026-02"):
            source = f"Personel;Tarih;Giris;Cikis\nDeneme;{month}-05;08:00;16:00\n"
            payload = {"month": month, "filename": "pdks.csv",
                       "content": base64.b64encode(source.encode("utf-8")).decode(), "tolerance": 5}
            with self.subTest(month=month):
                with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    self.assertEqual(self.json_request("/api/pdks/import", "POST", payload)[0], 500)
                authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
                with patch("operations._manager_authorizer", return_value=authorization):
                    with patch.object(Store, "_backup_before_change") as backup:
                        status, result = self.json_request("/api/pdks/import", "POST", payload)
                        self.assertEqual(status, 400, result)
                        backup.assert_called_once()
                self.assertEqual(authorization.call_count, 2)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), before)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM late_pdks_imports").fetchone()[0], 0)
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        source = "Personel;Tarih;Giris;Cikis\nDeneme;2026-01-05;08:00;16:00\n"
        status, result, _ = self.cookie_request("/api/pdks/import", "POST", {
            "month": "2026-01", "filename": "pdks.csv",
            "content": base64.b64encode(source.encode("utf-8")).decode(), "tolerance": 5,
        }, cookie=admin)
        self.assertEqual(status, 200, result)

    def test_pdks_history_failure_rolls_back_import_and_clear(self):
        self.add_person("Deneme")
        initial = {"2026-01": {"file": "original.csv", "records": [],
                               "imported_at": "2026-01-01T10:00", "actor": "Test"}}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", initial)
        source = "Personel;Tarih;Giris;Cikis\nDeneme;2026-01-05;08:00;16:00\n"
        payload = {"month": "2026-01", "filename": "pdks.csv",
                   "content": base64.b64encode(source.encode("utf-8")).decode(), "tolerance": 5}
        with patch.object(Store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            self.assertEqual(self.json_request("/api/pdks/import", "POST", payload)[0], 500)
        status, current = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 200, current)
        with patch.object(Store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            self.assertEqual(self.json_request("/api/pdks/clear", "POST", {
                "month": "2026-01", "source_revision": current["source_revision"],
            })[0], 500)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), initial)
            self.assertEqual(store.change_history(action="pdks.import"), [])
            self.assertEqual(store.change_history(action="pdks.clear"), [])

    def test_pdks_capacity_is_checked_inside_write_transaction(self):
        self.add_person("Deneme")
        initial = {
            f"2026-{month:02d}": {"file": f"previous-{month}.csv", "records": []}
            for month in range(1, 6)
        }
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", initial)
        barrier = threading.Barrier(2)

        def submit(month):
            source = f"Personel;Tarih;Giris;Cikis\nDeneme;{month}-05;08:00;16:00\n"
            body = {"month": month, "filename": "pdks.csv",
                    "content": base64.b64encode(source.encode("utf-8")).decode(), "tolerance": 5}
            barrier.wait(timeout=10)
            return self.json_request("/api/pdks/import", "POST", body)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, ("2026-06", "2026-07")))
        self.assertEqual(sorted(status for status, _ in responses), [200, 400])
        with Store(self.server.data_path) as store:
            saved = store._setting("pdks_records", {})
            self.assertEqual(len(saved), 6)
            self.assertTrue(set(initial) <= set(saved))
            self.assertEqual({m: saved[m] for m in initial}, initial)

    def test_pdks_clear_preserves_concurrent_period_update(self):
        initial = {"2026-01": {"file": "first.csv", "records": [],
                               "imported_at": "2026-01-01T10:00", "actor": "Test"}}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", initial)
        status, current = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 200, current)
        source_revision = current["source_revision"]
        read_started = threading.Event()
        original_setting = Store._setting

        def watch_setting(store, name, default):
            value = original_setting(store, name, default)
            if name == "pdks_records":
                read_started.set()
            return value

        with Store(self.server.data_path) as writer:
            writer.connection.execute("BEGIN IMMEDIATE")
            writer._write_setting("pdks_records", {
                **initial, "2026-02": {"file": "second.csv", "records": []},
            })
            with patch.object(Store, "_setting", watch_setting), ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.json_request, "/api/pdks/clear", "POST", {
                    "month": "2026-01", "source_revision": source_revision,
                })
                read_started.wait(timeout=1)
                writer.connection.commit()
                status, result = pending.result(timeout=15)
        self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), {
                "2026-02": {"file": "second.csv", "records": []},
            })

    def test_pdks_clear_requires_backup_and_live_authorization(self):
        source = {"file": "first.csv", "records": [], "imported_at": "2026-01-01T10:00", "actor": "Test"}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {"2026-01": source})
        status, current = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 200, current)
        payload = {"month": "2026-01", "source_revision": current["source_revision"]}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            self.assertEqual(self.json_request("/api/pdks/clear", "POST", payload)[0], 500)
        authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
        with patch("operations._manager_authorizer", return_value=authorization):
            with patch.object(Store, "_backup_before_change") as backup:
                status, result = self.json_request("/api/pdks/clear", "POST", payload)
                self.assertEqual(status, 400, result)
                backup.assert_called_once()
        self.assertEqual(authorization.call_count, 2)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), {"2026-01": source})
            self.assertEqual(store.change_history(action="pdks.clear"), [])

    def test_pdks_clear_rejects_stale_or_missing_source_revision(self):
        source = {"file": "first.csv", "records": [], "imported_at": "2026-01-01T10:00", "actor": "Test"}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {"2026-01": source})
        status, result = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 200, result)
        revision = result["source_revision"]
        updated = {**source, "file": "updated.csv"}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {"2026-01": updated})
        for payload in ({"month": "2026-01"}, {"month": "2026-01", "source_revision": revision}):
            status, result = self.json_request("/api/pdks/clear", "POST", payload)
            self.assertEqual(status, 400, result)
            with Store(self.server.data_path) as store:
                self.assertEqual(store._setting("pdks_records", {}), {"2026-01": updated})
        status, result = self.json_request("/api/pdks?month=2026-01&tolerance=5")
        self.assertEqual(status, 200, result)
        self.assertNotEqual(result["source_revision"], revision)
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        self.assertEqual(self.cookie_request("/api/pdks/clear", "POST", {
            "month": "2026-01", "source_revision": result["source_revision"],
        }, cookie=admin)[0], 200)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), {})

    def test_pdks_rejects_bad_identity_or_date_without_partial_import(self):
        source = "Personel;Tarih;Giris;Cikis\nDeneme;2026-10-05;08:00;16:00\n"
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {"2026-10": {"file": "existing.csv", "records": []}})
            before = store._setting("pdks_records", {})
        for invalid in (";2026-10-06;08:00;16:00", "Deneme;geçersiz;08:00;16:00"):
            content = base64.b64encode((source + invalid + "\n").encode("utf-8")).decode()
            for path, payload in (
                ("/api/pdks/import", {"month": "2026-10", "filename": "pdks.csv", "content": content, "tolerance": 5}),
                ("/api/continuity/pdks/preview", {"month": "2026-10", "filename": "pdks.csv", "content": content, "mapping": {}}),
            ):
                with self.subTest(invalid=invalid, path=path):
                    status, result = self.json_request(path, "POST", payload)
                    self.assertEqual(status, 400, result)
                    self.assertIn("3. satır", result["error"])
                    self.assertIn("aktarım yapılmadı", result["error"])
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Personel", "Tarih", "Giris", "Cikis"])
        sheet.append(["Deneme", "2026-10-05", "08:00", "16:00"])
        sheet.append(["Deneme", "geçersiz", "08:00", "16:00"])
        buffer = BytesIO()
        workbook.save(buffer)
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": "2026-10", "filename": "pdks.xlsx",
            "content": base64.b64encode(buffer.getvalue()).decode(), "tolerance": 5,
        })
        self.assertEqual(status, 400, result)
        self.assertIn("3. satır", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), before)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM late_pdks_imports").fetchone()[0], 0)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM continuity_previews").fetchone()[0], 0)

    def test_pdks_excess_csv_rows_are_rejected_without_replacing_saved_source(self):
        source = "Personel;Tarih;Giris;Cikis\n" + "Test;2026-10-05;08:00;16:00\n" * 6020
        content = base64.b64encode(source.encode("utf-8")).decode()
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {"2026-10": {"file": "existing.csv", "records": []}})
            before = store._setting("pdks_records", {})
        for path, payload in (
            ("/api/pdks/import", {"month": "2026-10", "filename": "pdks.csv", "content": content, "tolerance": 5}),
            ("/api/continuity/pdks/preview", {"month": "2026-10", "filename": "pdks.csv", "content": content, "mapping": {}}),
        ):
            with self.subTest(path=path):
                status, result = self.json_request(path, "POST", payload)
                self.assertEqual(status, 400, result)
                self.assertIn("satır sınırını aşıyor", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), before)

    def test_pdks_excess_xlsx_rows_are_rejected_without_replacing_saved_source(self):
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet()
        sheet.append(["Personel", "Tarih", "Giris", "Cikis"])
        for _ in range(6020):
            sheet.append(["Test", "2026-10-05", "08:00", "16:00"])
        buffer = BytesIO()
        workbook.save(buffer)
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {"2026-10": {"file": "existing.csv", "records": []}})
            before = store._setting("pdks_records", {})
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": "2026-10", "filename": "pdks.xlsx",
            "content": base64.b64encode(buffer.getvalue()).decode(), "tolerance": 5,
        })
        self.assertEqual(status, 400, result)
        self.assertIn("satır sınırını aşıyor", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), before)

    def test_pdks_invalid_csv_encoding_returns_actionable_error_without_changes(self):
        content = base64.b64encode(b"Personel;Tarih;Giris;Cikis\n\x81;2026-10-05;08:00;16:00\n").decode()
        with Store(self.server.data_path) as store:
            before = store._setting("pdks_records", {})
        for path, payload in (
            ("/api/pdks/import", {"month": "2026-10", "filename": "pdks.csv", "content": content, "tolerance": 5}),
            ("/api/continuity/pdks/preview", {"month": "2026-10", "filename": "pdks.csv", "content": content, "mapping": {}}),
        ):
            with self.subTest(path=path):
                status, result = self.json_request(path, "POST", payload)
                self.assertEqual(status, 400, result)
                self.assertIn("UTF-8", result["error"])
                self.assertIn("Windows-1254", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), before)

    def test_pdks_import_refuses_ambiguous_names_without_replacing_saved_source(self):
        from storage import Store

        self.add_person("Ipek Kaya")
        self.add_person("İpek Kaya")
        month = "2026-10"
        previous = {"file": "eski.csv", "records": [{
            "name": "Ipek Kaya", "date": "2026-10-05", "in": "07:00", "out": "15:00",
        }], "imported_at": "once", "actor": "test"}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {month: previous})
        status, result = self.json_request(f"/api/pdks?month={month}&tolerance=5")
        self.assertEqual(status, 400, result)
        self.assertIn("birden fazla personelle", result["error"])
        source = "Personel;Tarih;Giriş;Çıkış\nIpek Kaya;2026-10-05;08:00;16:00\n"
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": month, "filename": "pdks.csv", "tolerance": 5,
            "content": base64.b64encode(source.encode("utf-8-sig")).decode(),
        })
        self.assertEqual(status, 400, result)
        self.assertIn("birden fazla personelle", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {})[month], previous)
            store.set_period_locked(month, True)
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": month, "filename": "pdks.csv", "tolerance": 5,
            "content": base64.b64encode(source.encode("utf-8-sig")).decode(),
        })
        self.assertEqual(status, 200, result)
        self.assertTrue(result["queued"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {})[month], previous)
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM late_pdks_imports WHERE month=? AND status='pending'", (month,)
            ).fetchone()[0], 1)
            queue_id = store.connection.execute(
                "SELECT id FROM late_pdks_imports WHERE month=? AND status='pending'", (month,)
            ).fetchone()[0]
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        status, result, _ = self.cookie_request("/api/pdks/late-imports", "POST",
                                                {"id": queue_id, "note": "Kaynak incelendi"}, cookie=admin)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["status"], "reviewed")

    def test_pdks_normal_import_refuses_distinct_source_names_for_same_person_day(self):
        from storage import Store

        self.add_person("Ayşe Yılmaz")
        month = "2026-10"
        previous = {"file": "eski.csv", "records": [], "imported_at": "once", "actor": "test"}
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("pdks_records", {month: previous})
        source = ("Personel;Tarih;Giriş;Çıkış\n"
                  "Ayşe Yılmaz;2026-10-05;08:00;16:00\n"
                  "Ayse Yilmaz;2026-10-05;09:00;17:00\n")
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": month, "filename": "pdks.csv", "tolerance": 5,
            "content": base64.b64encode(source.encode("utf-8-sig")).decode(),
        })
        self.assertEqual(status, 400, result)
        self.assertIn("aynı kişi ve gün", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {})[month], previous)

    def test_concurrent_pdks_review_saves_one_event(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        import attendance_corrections

        person = self.add_person("Eşzamanlı İnceleme")
        event = {"type": "late", "date": "2026-10-05", "employee_id": person["id"],
                 "name": person["name"], "message": "20 dk geç", "review_fingerprint": "a" * 64}
        payload = {"month": "2026-10", "date": event["date"], "employee_id": person["id"], "kind": "late",
                   "tolerance": 5, "fingerprint": event["review_fingerprint"],
                   "reason": "Bildirilen gerekçe", "decision": "Yönetici inceledi"}
        barrier = threading.Barrier(2)

        def save_review():
            with Store(self.server.data_path) as store:
                handler = SimpleNamespace(_pdks_result=lambda *_: {"items": [event]})
                barrier.wait(timeout=10)
                try:
                    attendance_corrections.review_pdks_event(handler, store, payload)
                    return "saved"
                except ValueError as exc:
                    return str(exc)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: save_review(), range(2)))
        self.assertEqual(results.count("saved"), 1)
        self.assertEqual(sum("zaten incelendi" in result for result in results), 1)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM pdks_event_reviews").fetchone()[0], 1)

    def test_pdks_event_review_rejects_unsafe_person_id(self):
        import attendance_corrections
        from types import SimpleNamespace

        payload = {"month": "2026-10", "date": "2026-10-05", "employee_id": 2**53,
                   "kind": "late", "tolerance": 5, "fingerprint": "a" * 64,
                   "reason": "Bildirilen gerekçe", "decision": "Yönetici inceledi"}
        with Store(self.server.data_path) as store:
            handler = SimpleNamespace(_pdks_result=Mock())
            for employee_id in (2**53, 2**53 + 1):
                with self.subTest(employee_id=employee_id):
                    with self.assertRaisesRegex(ValueError, "güvenle okunamıyor"):
                        attendance_corrections.review_pdks_event(
                            handler, store, {**payload, "employee_id": employee_id})
            handler._pdks_result.assert_not_called()
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM pdks_event_reviews").fetchone()[0], 0)

    def test_pdks_event_review_requires_backup_and_live_authorization(self):
        import attendance_corrections
        from types import SimpleNamespace

        employee_id = self.add_person("PDKS Yetki")["id"]
        payload = {"month": "2026-10", "date": "2026-10-05", "employee_id": employee_id,
                   "kind": "late", "tolerance": 5, "fingerprint": "a" * 64,
                   "reason": "Bildirilen gerekçe", "decision": "Yönetici inceledi"}
        handler = SimpleNamespace(_pdks_result=Mock())
        with Store(self.server.data_path) as store:
            with patch.object(store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                with self.assertRaisesRegex(OSError, "yedek hatası"):
                    attendance_corrections.review_pdks_event(handler, store, payload)
            authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
            with patch.object(store, "_backup_before_change") as backup:
                with self.assertRaisesRegex(ValueError, "yetki değişti"):
                    attendance_corrections.review_pdks_event(handler, store, payload, authorize=authorization)
                backup.assert_called_once()
            self.assertEqual(authorization.call_count, 2)
            handler._pdks_result.assert_not_called()
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM pdks_event_reviews").fetchone()[0], 0)
            store.connection.execute("BEGIN")
            try:
                with self.assertRaisesRegex(ValueError, "Açık işlem"):
                    attendance_corrections.review_pdks_event(handler, store, payload)
            finally:
                store.connection.rollback()

    def test_pdks_event_review_preserves_sources_and_rejects_stale_events(self):
        person = self.add_person("PDKS İnceleme")
        month, day = "2026-10", "2026-10-05"
        entries = [{"row_id": "review", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}}]
        self.assertEqual(self.json_request("/api/schedule", "PUT",
                                          {"month": month, "revision": "", "entries": entries})[0], 200)
        csv_body = f"Personel;Tarih;Giriş;Çıkış\nPDKS İnceleme;{day};08:20;15:40\n"
        status, comparison = self.json_request("/api/pdks/import", "POST", {
            "month": month, "filename": "pdks.csv", "tolerance": 5,
            "content": base64.b64encode(csv_body.encode("utf-8")).decode(),
        })
        self.assertEqual(status, 200, comparison)
        late = next(item for item in comparison["items"] if item["type"] == "late")
        early = next(item for item in comparison["items"] if item["type"] == "early")
        with Store(self.server.data_path) as store:
            before_pdks = store._setting("pdks_records", {})
            before_schedule = store.schedule_month(month)
            before_attendance = store.attendance_month(month)
        payload = {"month": month, "date": day, "employee_id": person["id"], "kind": "late",
                   "tolerance": 5, "fingerprint": late["review_fingerprint"],
                   "reason": "Personel bildirdi: ulaşım gecikmesi", "decision": "Yönetici kayıtları inceledi"}
        import attendance_corrections
        from types import SimpleNamespace
        with Store(self.server.data_path) as store:
            handler = SimpleNamespace(_pdks_result=lambda *_: comparison)
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş yazılamadı")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş yazılamadı"):
                    attendance_corrections.review_pdks_event(handler, store, payload)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM pdks_event_reviews").fetchone()[0], 0)
        status, result = self.json_request("/api/pdks/event-reviews", "POST", payload)
        self.assertEqual(status, 200, result)
        self.assertEqual(self.json_request("/api/pdks/event-reviews", "POST", payload)[0], 400)
        history = self.json_request(f"/api/pdks/event-reviews?month={month}")[1]["items"]
        self.assertEqual(len(history), 1)
        self.assertEqual((history[0]["reason"], history[0]["decision"]), (payload["reason"], payload["decision"]))
        self.assertEqual(history[0]["event"]["message"], late["message"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("pdks_records", {}), before_pdks)
            self.assertEqual(store.schedule_month(month), before_schedule)
            self.assertEqual(store.attendance_month(month), before_attendance)
            with self.assertRaisesRegex(ValueError, "PDKS olay incelemesi"):
                store.delete_person(person["id"], force=True)
        entries[0]["days"][day]["start"] = "08:05"
        self.assertEqual(self.json_request("/api/schedule", "PUT",
                                          {"month": month, "revision": before_schedule["revision"],
                                           "entries": entries})[0], 200)
        stale = {**payload, "kind": "early", "fingerprint": early["review_fingerprint"]}
        self.assertEqual(self.json_request("/api/pdks/event-reviews", "POST", stale)[0], 400)
        refreshed = self.json_request(f"/api/pdks?month={month}&tolerance=5")[1]
        fresh_early = next(item for item in refreshed["items"] if item["type"] == "early")
        altered = csv_body.replace("15:40", "15:30")
        self.assertEqual(self.json_request("/api/pdks/import", "POST", {
            "month": month, "filename": "pdks.csv", "tolerance": 5,
            "content": base64.b64encode(altered.encode("utf-8")).decode(),
        })[0], 200)
        self.assertEqual(self.json_request("/api/pdks/event-reviews", "POST",
                         {**stale, "fingerprint": fresh_early["review_fingerprint"]})[0], 400)
        self.assertEqual(len(self.json_request(f"/api/pdks/event-reviews?month={month}")[1]["items"]), 1)
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        self.assertEqual(self.cookie_request("/api/users", "PUT",
                         {"username": "Viewer", "password": "abcdef", "role": "viewer"}, cookie=admin)[0], 200)
        _, _, viewer = self.cookie_request("/api/auth/login", "POST", {"username": "Viewer", "password": "abcdef"})
        self.assertEqual(self.cookie_request(f"/api/pdks/event-reviews?month={month}", cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request("/api/pdks/event-reviews", "POST", payload, cookie=viewer)[0], 403)
        status, current, _ = self.cookie_request(f"/api/pdks?month={month}&tolerance=5", cookie=admin)
        self.assertEqual(status, 200)
        fresh = next(item for item in current["items"] if item["type"] == "early")
        status, result, _ = self.cookie_request("/api/pdks/event-reviews", "POST",
                                                {**stale, "fingerprint": fresh["review_fingerprint"]}, cookie=admin)
        self.assertEqual(status, 200, result)

    def test_group_a_pdks_reconciliation_late_early_missing_directions_and_unknown_names(self):
        first, second = self.add_person("Ayşe Yılmaz"), self.add_person("Mehmet Can")
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-10", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1, "days": {
                "2026-10-05": {"kind": "work", "start": "08:00", "end": "16:00"},
                "2026-10-06": {"kind": "work", "start": "22:00", "end": "06:00"},
                "2026-10-07": {"kind": "overnight_exit"},
                "2026-10-08": {"kind": "work", "start": "08:00", "end": "16:00"},
                "2026-10-09": {"kind": "work", "start": "08:00", "end": "16:00"},
                "2026-10-10": {"kind": "work", "start": "08:00", "end": "16:00"},
            }},
            {"row_id": "b", "employee_id": second["id"], "section": "MARKET", "slot": 2, "days": {
                "2026-10-05": {"kind": "weekly_off"},
            }},
        ]})[0], 200)
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["PDKS Raporu"])
        sheet.append(["Sicil", "Adı Soyadı", "Tarih", "Giriş Saati", "Çıkış Saati"])
        sheet.append([1, "AYSE YILMAZ", "05.10.2026", "08:17", "15:40"])
        sheet.append([1, "Ayşe Yılmaz", "06.10.2026", "21:58", "06:02"])
        sheet.append([2, "Mehmet Can", "05.10.2026", "09:00", "17:00"])
        sheet.append([3, "Bilinmeyen Kişi", "05.10.2026", "09:00", "17:00"])
        sheet.append([1, "Ayşe Yılmaz", "09.10.2026", "", "16:00"])
        sheet.append([1, "Ayşe Yılmaz", "10.10.2026", "08:00", ""])
        buffer = BytesIO()
        workbook.save(buffer)
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": "2026-10", "filename": "pdks.xlsx", "tolerance": 5,
            "content": base64.b64encode(buffer.getvalue()).decode(),
        })
        self.assertEqual(status, 200, result)
        kinds = {(item["type"], item["date"], item["employee_id"]) for item in result["items"]}
        self.assertIn(("late", "2026-10-05", first["id"]), kinds)
        self.assertIn(("early", "2026-10-05", first["id"]), kinds)
        self.assertIn(("no_show", "2026-10-08", first["id"]), kinds)
        self.assertIn(("missing_entry", "2026-10-09", first["id"]), kinds)
        self.assertIn(("missing_exit", "2026-10-10", first["id"]), kinds)
        self.assertIn(("unplanned", "2026-10-05", second["id"]), kinds)
        self.assertFalse(any(item["date"] in ("2026-10-06", "2026-10-07") for item in result["items"]))
        person = next(item for item in result["people"] if item["employee_id"] == first["id"])
        self.assertEqual((person["late_minutes"], person["early_minutes"]), (17, 20))
        self.assertEqual(result["unknown_names"], [{"name": "Bilinmeyen Kişi", "count": 1}])
        self.assertEqual(
            (result["counts"]["missing_punch"], result["counts"]["missing_entry"],
             result["counts"]["missing_exit"]),
            (2, 1, 1),
        )
        self.assertEqual((person["missing_punch"], person["missing_entry"], person["missing_exit"]), (2, 1, 1))
        first_record = next(item for item in result["punch_records"] if item["date"] == "2026-10-05")
        self.assertEqual([item["time"] for item in first_record["punches"]], ["08:17", "15:40"])
        self.assertEqual(first_record["pairings"], [{"in": "08:17", "out": "15:40", "rows": [3]}])
        durations = {(item["employee_id"], item["date"]): item for item in result["durations"]}
        self.assertEqual(
            (durations[(first["id"], "2026-10-05")]["planned_minutes"],
             durations[(first["id"], "2026-10-05")]["actual_minutes"],
             durations[(first["id"], "2026-10-05")]["difference_minutes"]),
            (480, 443, -37),
        )
        self.assertEqual(
            (durations[(first["id"], "2026-10-06")]["planned_minutes"],
             durations[(first["id"], "2026-10-06")]["actual_minutes"],
             durations[(first["id"], "2026-10-06")]["difference_minutes"]),
            (480, 484, 4),
        )
        refreshed = self.json_request("/api/pdks?month=2026-10&tolerance=30")[1]
        self.assertEqual(refreshed["counts"]["late"], 0)
        self.assertEqual(refreshed["punch_records"], result["punch_records"])

        csv_body = "Personel;Tarih;Saat\nAyşe Yılmaz;2026-10-05;08:00\nAyşe Yılmaz;2026-10-05;16:00\n"
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": "2026-10", "filename": "pdks.csv", "tolerance": 5,
            "content": base64.b64encode(csv_body.encode("utf-8")).decode(),
        })
        self.assertEqual(status, 200, result)
        self.assertFalse(any(item["date"] == "2026-10-05" and item["employee_id"] == first["id"]
                             for item in result["items"]))
        self.assertEqual(
            [item["time"] for item in result["punch_records"][0]["punches"]],
            ["08:00", "16:00"],
        )
        self.assertEqual(result["punch_records"][0]["pairings"][0]["rows"], [2, 3])
        status, result = self.json_request("/api/pdks/import", "POST", {
            "month": "2026-10", "filename": "x.csv", "tolerance": 5,
            "content": base64.b64encode(b"a;b\n1;2\n").decode(),
        })
        self.assertEqual(status, 400)
        self.assertIn("başlık", result["error"])

    def test_group_a_published_plan_diff_overlap_block_and_approval_flow(self):
        first, second = self.add_person("Ayşe Yılmaz"), self.add_person("Mehmet Can")
        entries = [{"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1,
                    "days": {"2026-10-05": {"kind": "work", "start": "08:00", "end": "16:00"}}}]
        revision = self.json_request("/api/schedule", "PUT",
                                     {"month": "2026-10", "revision": "", "entries": entries})[1]["revision"]
        self.assertIsNone(self.json_request("/api/schedule/plan-diff?month=2026-10")[1]["published"])
        _, preview = self.json_request("/api/schedule/plan-diff?month=2026-10")
        status, published = self.json_request("/api/schedule/publish", "POST", {
            "month": "2026-10", "revision": preview["revision"],
        })
        self.assertEqual(status, 200)
        self.assertTrue(published["published"]["at"])

        clash = entries + [{"row_id": "b", "employee_id": first["id"], "section": "ÖSSE", "slot": 1,
                            "days": {"2026-10-05": {"kind": "work", "start": "12:00", "end": "20:00"}}}]
        status, result = self.json_request("/api/schedule", "PUT",
                                           {"month": "2026-10", "revision": revision, "entries": clash})
        self.assertEqual(status, 400)
        self.assertIn("Çift kayıt", result["error"])
        self.assertIn("ÖSSE", result["error"])

        changed = [
            {**entries[0], "days": {"2026-10-05": {"kind": "work", "start": "10:00", "end": "18:00"},
                                    "2026-10-06": {"kind": "annual_leave"}}},
            {"row_id": "b", "employee_id": second["id"], "section": "ÖSSE", "slot": 1,
             "days": {"2026-10-05": {"kind": "work", "start": "12:00", "end": "20:00"}}},
        ]
        status, saved = self.json_request("/api/schedule", "PUT",
                                          {"month": "2026-10", "revision": revision, "entries": changed})
        self.assertEqual(status, 200, saved)
        diff = self.json_request("/api/schedule/plan-diff?month=2026-10")[1]
        changes = {(item["name"], item["date"]): (item["type"], item["before"], item["after"]) for item in diff["changes"]}
        self.assertEqual(changes[("Ayşe Yılmaz", "2026-10-05")], ("changed", "08:00–16:00", "10:00–18:00"))
        self.assertEqual(changes[("Ayşe Yılmaz", "2026-10-06")], ("added", "", "S"))
        self.assertEqual(changes[("Mehmet Can", "2026-10-05")][0], "added")

        status, result = self.json_request("/api/approvals", "POST",
                                           {"month": "2026-10", "step": "approved", "name": "Ali Veli"})
        self.assertEqual(status, 400)
        self.assertIn("Hazırlandı", result["error"])
        for step in ("prepared", "checked", "approved"):
            status, approval = self.json_request("/api/approvals", "POST",
                                                 {"month": "2026-10", "step": step, "name": "Ali Veli"})
            self.assertEqual(status, 200, approval)
        self.assertEqual(approval["current"], "approved")
        self.assertFalse(approval["stale"])
        self.assertTrue(all(step["name"] == "Ali Veli" and step["at"] for step in approval["steps"]))
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": "2026-10", "revision": "", "overrides": {"2026-10-07": {str(first["id"]): "R"}},
        })[0], 200)
        approval = self.json_request("/api/approvals?month=2026-10")[1]
        self.assertTrue(approval["stale"])
        self.assertIn("sonradan değişti", approval["status"])
        status, approval = self.json_request("/api/approvals", "POST",
                                             {"month": "2026-10", "step": "prepared", "name": "Ali Veli"})
        self.assertEqual(status, 200)
        self.assertEqual(approval["current"], "prepared")
        self.assertFalse(approval["stale"])

    def test_group_b_labour_law_checks_and_ubgt_hours(self):
        first, second = self.add_person("Ayşe Yılmaz"), self.add_person("Mehmet Can")
        night = {"kind": "work", "start": "22:00", "end": "06:00"}
        day_shift = {"kind": "work", "start": "08:00", "end": "17:00"}
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-05", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1, "days": {
                "2026-05-01": {"kind": "work", "start": "08:00", "end": "16:00"},
                "2026-05-04": night, "2026-05-11": night, "2026-05-18": night,
                "2026-05-19": {"kind": "work", "start": "14:00", "end": "22:00"},
                "2026-05-26": {"kind": "work", "start": "08:00", "end": "18:00"},
            }},
            {"row_id": "b", "employee_id": second["id"], "section": "MARKET", "slot": 2, "days": {
                f"2026-05-{day:02d}": day_shift for day in range(18, 32)
            }},
        ]})[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": first["id"], "profile": {"special_status": ["pregnant", "bogus"]},
        })[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {
            "employee_id": second["id"], "profile": {"birth_date": "2010-01-01"},
        })[0], 200)
        self.assertEqual(self.json_request("/api/compliance-settings", "PUT", {"balancing_weeks": 5})[0], 400)
        status, settings = self.json_request("/api/compliance-settings", "PUT", {"balancing_weeks": 2})
        self.assertEqual((status, settings["legal_rest_hours"], settings["max_night_weeks"]), (200, 11.0, 2))

        row = next(item for item in self.json_request("/api/attendance?month=2026-05")[1]["attendance"]["rows"]
                   if item["employee_id"] == first["id"])
        self.assertEqual(row["ubgt_days"], {"2026-05-01": 8.0, "2026-05-19": 14.0, "2026-05-26": 5.0})
        self.assertEqual(row["ubgt_hours"], 27.0)

        items = self.json_request("/api/reports/check?month=2026-05")[1]["items"]
        found = {(item["type"], item["employee_id"], item["date"]) for item in items}
        self.assertIn(("legal_rest", first["id"], "2026-05-19"), found)
        legal_rest = next(item for item in items
                          if item["type"] == "legal_rest" and item["employee_id"] == first["id"])
        self.assertIn("19.05 06:00 çıkış → 19.05 14:00 giriş: 8 saat dinlenme; yasal en az 11 saat",
                      legal_rest["message"])
        self.assertIn(("night_rotation", first["id"], "2026-05-18"), found)
        self.assertNotIn(("night_rotation", first["id"], "2026-05-11"), found)
        self.assertIn(("special_night", first["id"], "2026-05-04"), found)
        self.assertIn(("legal_weekly_rest", second["id"], "2026-05-18"), found)
        self.assertIn(("special_daily", second["id"], "2026-05-18"), found)
        self.assertIn(("special_overtime", second["id"], "2026-05-18"), found)
        self.assertIn(("balancing", second["id"], None), found)
        self.assertNotIn(("legal_weekly_rest", first["id"], "2026-05-18"), found)
        holiday = next(item for item in items if item["type"] == "holiday_work")
        self.assertIn("27 saat", holiday["message"])
        self.assertEqual(self.json_request(f"/api/employee-profile?employee_id={first['id']}")[1]["profile"]["special_status"],
                         ["pregnant"])


    def test_leave_sick_and_termination_reject_unsafe_person_ids(self):
        with Store(self.server.data_path) as store, store.connection:
            for employee_id in (2**53 - 1, 2**53, 2**53 + 1):
                store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                         (employee_id, f"Personel {employee_id}"))
        for employee_id in (2**53, 2**53 + 1):
            with self.subTest(employee_id=employee_id):
                for path, payload in (
                    ("/api/leave-requests", {"action": "add", "request": {
                        "employee_id": employee_id, "start": "2026-06-01", "end": "2026-06-03",
                        "code": "S", "status": "pending"}}),
                    ("/api/sick-reports", {"action": "add", "report": {
                        "employee_id": employee_id, "start": "2026-06-01", "end": "2026-06-03",
                        "type": "illness", "report_no": "E-1"}}),
                ):
                    status, result = self.json_request(path, "POST", payload)
                    self.assertEqual(status, 400, result)
                    self.assertIn("güvenle okunamıyor", result["error"])
                self.assertEqual(self.json_request(
                    f"/api/leave/termination?employee_id={employee_id}&exit_date=2026-06-30")[0], 400)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.leave_requests(), [])
            self.assertEqual(store._setting("sick_reports", []), [])
        safe = 2**53 - 1
        self.assertEqual(self.json_request("/api/leave-requests", "POST", {"action": "add", "request": {
            "employee_id": safe, "start": "2026-06-01", "end": "2026-06-03",
            "code": "S", "status": "pending"}})[0], 200)
        self.assertEqual(self.json_request("/api/sick-reports", "POST", {"action": "add", "report": {
            "employee_id": safe, "start": "2026-06-01", "end": "2026-06-03",
            "type": "illness", "report_no": "E-1"}})[0], 200)

    def test_leave_status_history_preserves_unknown_and_rolls_back(self):
        employee = self.add_person("İzin geçmişi")["id"]
        route = "/api/leave-requests"
        request = {"employee_id": employee, "start": "2026-06-01", "end": "2026-06-02",
                   "code": "S", "note": "Özel bilgi"}
        self.assertEqual(self.json_request(route, "POST", {"action": "add", "request": request})[0], 200)
        with Store(self.server.data_path) as store:
            identifier = store.leave_requests()[0]["id"]
        update = {"action": "status", "id": identifier, "status": "approved"}
        with patch.object(Store, "record_change", side_effect=ValueError("geçmiş hatası")):
            self.assertEqual(self.json_request(route, "POST", update)[0], 400)
        with Store(self.server.data_path) as store:
            self.assertEqual(store.leave_requests()[0]["status"], "pending")
        self.assertEqual(self.json_request(route, "POST", update)[0], 200)
        self.assertEqual(self.json_request(route, "POST", {"action": "delete", "id": identifier})[0], 200)
        with Store(self.server.data_path) as store:
            for action, expected in (("leave_request.add", (None, "pending")),
                                     ("leave_request.status", ("pending", "approved")),
                                     ("leave_request.delete", ("approved", None))):
                details = json.loads(store.connection.execute(
                    "SELECT details FROM change_history WHERE action=? ORDER BY id DESC", (action,)
                ).fetchone()[0])
                self.assertEqual((details["previous_status"], details["status"]), expected)
                self.assertEqual(details["id"], identifier)
                self.assertNotIn("note", details)
            with store.connection:
                store._write_setting("leave_requests", [{"id": identifier, "status": ["bozuk"]}])
        self.assertEqual(self.json_request(route, "POST", update)[0], 200)
        with Store(self.server.data_path) as store:
            details = json.loads(store.connection.execute(
                "SELECT details FROM change_history WHERE action='leave_request.status' ORDER BY id DESC"
            ).fetchone()[0])
            self.assertEqual(details["previous_status"], "unknown")
            duplicate = {"id": identifier, "status": "pending", "employee_id": employee}
            with store.connection:
                store._write_setting("leave_requests", [duplicate, {**duplicate, "status": "rejected"}])
        for action in (update, {"action": "delete", "id": identifier}):
            status, result = self.json_request(route, "POST", action)
            self.assertEqual(status, 400, result)
            self.assertIn("hiçbir kayıt değiştirilmedi", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.leave_requests(), [duplicate, {**duplicate, "status": "rejected"}])

    def test_sick_report_history_and_duplicate_id_are_safe(self):
        employee = self.add_person("Rapor geçmişi")["id"]
        route = "/api/sick-reports"
        report = {"employee_id": employee, "start": "2026-06-01", "end": "2026-06-02",
                  "type": "illness", "report_no": "E-1"}
        self.assertEqual(self.json_request(route, "POST", {"action": "add", "report": report})[0], 200)
        with Store(self.server.data_path) as store:
            record = store._setting("sick_reports", [])[0]
            identifier = record["id"]
        deletion = {"action": "delete", "id": identifier}
        with patch.object(Store, "record_change", side_effect=ValueError("geçmiş hatası")):
            self.assertEqual(self.json_request(route, "POST", deletion)[0], 400)
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("sick_reports", []), [record])
        self.assertEqual(self.json_request(route, "POST", deletion)[0], 200)
        with Store(self.server.data_path) as store:
            for action, expected in (("sick_report.add", (None, "active")), ("sick_report.delete", ("active", None))):
                details = json.loads(store.connection.execute(
                    "SELECT details FROM change_history WHERE action=? ORDER BY id DESC", (action,)
                ).fetchone()[0])
                self.assertEqual((details["previous_status"], details["status"]), expected)
                self.assertEqual(details["id"], identifier)
            with store.connection:
                store._write_setting("sick_reports", [record, record])
        status, result = self.json_request(route, "POST", deletion)
        self.assertEqual(status, 400, result)
        self.assertIn("hiçbir kayıt silinmedi", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("sick_reports", []), [record, record])

    def test_leave_and_sick_records_preserve_history_and_recheck_authorization(self):
        requests = [{"id": f"leave-{i}", "status": "pending"} for i in range(3001)]
        reports = [{"id": f"sick-{i}"} for i in range(2001)]
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("leave_requests", requests)
            store._write_setting("sick_reports", reports)
        paths = [
            ("/api/leave-requests", {"action": "add", "request": {}},
             {"action": "status", "id": "leave-0", "status": "approved"}),
            ("/api/sick-reports", {"action": "add", "report": {}},
             {"action": "delete", "id": "sick-0"}),
        ]
        for path, addition, update in paths:
            with self.subTest(path=path):
                with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    self.assertEqual(self.json_request(path, "POST", update)[0], 500)
                authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
                with patch("operations._manager_authorizer", return_value=authorization):
                    with patch.object(Store, "_backup_before_change"):
                        self.assertEqual(self.json_request(path, "POST", update)[0], 400)
                self.assertEqual(authorization.call_count, 2)
                status, result = self.json_request(path, "POST", addition)
                self.assertEqual(status, 400, result)
                self.assertIn("eski kayıtlar silinmedi", result["error"])
                with Store(self.server.data_path) as store:
                    self.assertEqual(store._setting("leave_requests", []), requests)
                    self.assertEqual(store._setting("sick_reports", []), reports)
        status, _, admin = self.cookie_request("/api/users", "PUT",
                                               {"username": "Admin", "password": "abcdef", "role": "admin"})
        self.assertEqual(status, 200)
        for path, _, update in paths:
            self.assertEqual(self.cookie_request(path, "POST", update, cookie=admin)[0], 200)
        with Store(self.server.data_path) as store:
            saved_requests = store._setting("leave_requests", [])
            saved_reports = store._setting("sick_reports", [])
            self.assertEqual(len(saved_requests), 3001)
            self.assertEqual(saved_requests[0]["status"], "approved")
            self.assertEqual(saved_requests[1:], requests[1:])
            self.assertEqual(saved_reports, reports[1:])
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("leave_requests", requests[:3000])
            store._write_setting("sick_reports", reports[:2000])
        for path, addition, _ in paths:
            status, result, _ = self.cookie_request(path, "POST", addition, cookie=admin)
            self.assertEqual(status, 400, result)
            self.assertIn("eski kayıtlar silinmedi", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store._setting("leave_requests", []), requests[:3000])
            self.assertEqual(store._setting("sick_reports", []), reports[:2000])

    def test_leave_and_sick_concurrent_updates_do_not_lose_records(self):
        requests = [{"id": f"leave-{i}", "status": "pending"} for i in range(2)]
        reports = [{"id": f"sick-{i}"} for i in range(3)]
        with Store(self.server.data_path) as store, store.connection:
            store._write_setting("leave_requests", requests)
            store._write_setting("sick_reports", reports)
        for path, payloads in (
            ("/api/leave-requests", [{"action": "status", "id": f"leave-{i}", "status": "approved"} for i in range(2)]),
            ("/api/sick-reports", [{"action": "delete", "id": f"sick-{i}"} for i in range(2)]),
        ):
            barrier = threading.Barrier(2)
            def submit(payload):
                barrier.wait(timeout=10)
                return self.json_request(path, "POST", payload)[0]
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(submit, payloads)), [200, 200])
        with Store(self.server.data_path) as store:
            self.assertEqual([item["status"] for item in store.leave_requests()], ["approved", "approved"])
            self.assertEqual(store._setting("sick_reports", []), [reports[2]])

    def test_group_c_sgk_days_payroll_export_sick_reports_and_leave(self):
        first, second = self.add_person("Ayşe Bordro"), self.add_person("Can Yeni")
        shift = {"kind": "work", "start": "08:00", "end": "18:00"}
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-06", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1, "days": {
                f"2026-06-{day:02d}": shift for day in range(8, 14)
            }},
        ]})[0], 200)
        _, attendance = self.json_request("/api/attendance?month=2026-06")
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": "2026-06", "revision": attendance["revision"], "overrides": {
                "2026-06-02": {str(first["id"]): "R"}, "2026-06-03": {str(first["id"]): "R"},
                "2026-06-20": {str(first["id"]): "Ü"},
            }, "roster": {"added": [second["id"]]},
        })[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "hire_date": "2020-01-01", "exit_date": "2019-01-01"}})[0], 400)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "hire_date": "2020-01-01", "payroll_code": "P001", "monthly_wage": 30000}})[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": second["id"], "profile": {
            "hire_date": "2026-06-15"}})[0], 200)

        status, data = self.json_request("/api/payroll/sgk?month=2026-06")
        self.assertEqual(status, 200)
        sgk = {row["employee_id"]: row for row in data["sgk"]}
        self.assertEqual((sgk[first["id"]]["sgk_days"], sgk[first["id"]]["missing_days"]), (27, 3))
        self.assertEqual(sgk[first["id"]]["missing_by_reason"], {"01": 2, "21": 1})
        self.assertEqual(sgk[first["id"]]["missing_code"], "12")
        self.assertEqual((sgk[second["id"]]["employed_days"], sgk[second["id"]]["sgk_days"]), (16, 16))
        overtime = next(row for row in data["overtime"] if row["employee_id"] == first["id"])
        # Bordro FM = puantajın günlük kuralı: 6 gün x (10 - 8) saat.
        self.assertEqual((overtime["overtime_hours"], overtime["worked_hours"]), (12.0, 60.0))
        self.assertEqual(sum(week["hours"] for week in overtime["weeks"]), 12.0)
        self.assertEqual(data["daily_limit_hours"], 8)

        status, _, content = self.request("/api/reports/payroll-program?month=2026-06&format=logo")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(content)).active
        self.assertEqual(sheet["A1"].value, "Sicil No")
        line = next(row for row in sheet.iter_rows(min_row=2, values_only=True) if row[1] == "Ayşe Bordro")
        self.assertEqual((line[0], line[3], line[5], line[12], line[13]), ("P001", 27, "12", 60, 12))
        self.assertNotIn("%25", " ".join(str(cell.value) for cell in sheet[1]))

        # Mola kuralı ve kişiye özel günlük sınır FM'yi puantaj ve bordroda birlikte değiştirir.
        self.assertEqual(self.json_request("/api/overtime-settings", "PUT", {
            "weekly_limit_hours": 0, "week_start": 0, "daily_limit_hours": 8,
            "break_rules": [[7.5, 60], [4, 30], [4, 15]]})[0], 400)
        self.assertEqual(self.json_request("/api/overtime-settings", "PUT", {
            "weekly_limit_hours": 0, "week_start": 0, "daily_limit_hours": 8,
            "break_rules": [[7.5, 60], [4, 30]]})[0], 200)
        _, attendance = self.json_request("/api/attendance?month=2026-06")
        row = next(item for item in attendance["attendance"]["rows"] if item["employee_id"] == first["id"])
        self.assertEqual((row["overtime_hours"], row["break_hours"]), (6.0, 6.0))
        self.assertEqual(row["overtime_details"]["2026-06-08"],
                         {"worked": 10.0, "break": 1.0, "holiday": 0.0, "limit": 8.0, "overtime": 1.0})
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "daily_limit_hours": 7.5, "break_exempt": True}})[0], 200)
        _, data = self.json_request("/api/payroll/sgk?month=2026-06")
        overtime = next(row for row in data["overtime"] if row["employee_id"] == first["id"])
        self.assertEqual(overtime["overtime_hours"], 15.0)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "daily_limit_hours": 30}})[0], 400)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "daily_limit_hours": 0, "break_exempt": False}})[0], 200)
        self.assertEqual(self.json_request("/api/overtime-settings", "PUT", {
            "weekly_limit_hours": 0, "week_start": 0, "daily_limit_hours": 8, "break_rules": []})[0], 200)
        status, _, content = self.request("/api/reports/payroll-program?month=2026-06&format=netsis")
        self.assertEqual(status, 200)
        text = content.decode("utf-8-sig")
        self.assertTrue(text.startswith("SICIL_NO;AD_SOYAD"))
        self.assertIn("P001;Ayşe Bordro;2026-06;27;3;12;", text)
        self.assertEqual(self.request("/api/reports/payroll-program?month=2026-06&format=bogus")[0], 400)

        self.assertEqual(self.json_request("/api/sick-reports", "POST", {"action": "add", "report": {
            "employee_id": first["id"], "start": "2026-06-03", "end": "2026-06-01"}})[0], 400)
        self.assertEqual(self.json_request("/api/sick-reports", "POST", {"action": "add", "report": {
            "employee_id": first["id"], "start": "2026-06-01", "end": "2026-06-03",
            "type": "illness", "report_no": "E-123"}})[0], 200)
        _, reports_data = self.json_request("/api/sick-reports?month=2026-06")
        report = reports_data["reports"][0]
        self.assertEqual((report["days_in_month"], report["sgk_paid_days"], report["employer_days"]), (3, 1, 2))
        self.assertEqual([(item["date"], item["employee_id"]) for item in reports_data["mismatches"]],
                         [("2026-06-01", first["id"])])
        self.assertEqual(self.json_request("/api/sick-reports", "POST", {"action": "delete", "id": report["id"]})[0], 200)
        self.assertEqual(self.json_request("/api/sick-reports?month=2026-06")[1]["reports"], [])

        self.assertEqual(self.json_request("/api/balances", "PUT", {
            "year": 2025, "employee_id": first["id"], "annual_leave_opening_days": 10, "overtime_opening_hours": 0,
        })[0], 200)
        status, carried = self.json_request("/api/leave/carry-over", "POST", {"year": 2025, "include_entitlement": True})
        self.assertEqual(status, 200)
        self.assertEqual(carried["done"], [{"name": "Ayşe Bordro", "carried": 10.0, "earned": 20, "opening": 30.0}])
        again = self.json_request("/api/leave/carry-over", "POST", {"year": 2025, "include_entitlement": True})[1]
        self.assertEqual(again["done"], [])
        status, pay = self.json_request(f"/api/leave/termination?employee_id={first['id']}&exit_date=2026-06-30")
        self.assertEqual(status, 200)
        self.assertEqual((pay["remaining_days"], pay["daily_wage"], pay["amount"]), (30.0, 1000.0, 30000.0))

    def test_fairness_reports_missing_and_empty_months_without_inventing_history(self):
        person = self.add_person("Dağılım Kişisi")
        for month, day in (("2025-01", "2025-01-01"), ("2026-01", "2026-01-01"), ("2026-03", "2026-03-28")):
            status, result = self.json_request("/api/schedule", "PUT", {
                "month": month, "revision": "", "entries": [{
                    "row_id": "fairness-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {day: {"kind": "work", "start": "22:00", "end": "06:00"}},
                }],
            })
            self.assertEqual(status, 200, result)
        with Store(self.server.data_path) as store:
            store.save_schedule_month("2026-02", [], "")
        status, result = self.json_request("/api/planning/fairness?from=2026-01&to=2026-04")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["months"], ["2026-01", "2026-02", "2026-03", "2026-04"])
        self.assertEqual(result["missing_months"], ["2026-04"])
        self.assertEqual(result["empty_months"], ["2026-02"])
        self.assertEqual((result["people"][0]["shifts"], result["people"][0]["night"],
                          result["people"][0]["weekend"], result["people"][0]["holiday"]), (2, 2, 1, 1))
        monthly = {item["month"]: item for item in result["people"][0]["monthly"]}
        self.assertEqual(
            (monthly["2026-01"]["status"], monthly["2026-01"]["night"], monthly["2026-01"]["holiday"]),
            ("recorded", 1, 1),
        )
        self.assertEqual(
            (monthly["2026-02"]["status"], monthly["2026-02"]["shifts"]),
            ("empty", 0),
        )
        self.assertEqual(monthly["2026-04"]["status"], "missing")
        status, longer = self.json_request("/api/planning/fairness?from=2024-01&to=2026-12")
        self.assertEqual(status, 200, longer)
        self.assertEqual((len(longer["months"]), len(longer["missing_months"])), (36, 32))
        self.assertEqual(longer["empty_months"], ["2026-02"])
        self.assertEqual(longer["people"][0]["holiday"], 2)
        self.assertEqual(self.json_request("/api/planning/fairness?from=2023-12&to=2026-12")[0], 400)
        self.assertEqual(self.json_request("/api/planning/fairness?from=2026-12&to=2026-01")[0], 400)

    def test_group_d_fairness_preferences_skills_leave_requests_borrowed_and_import(self):
        first, second, third = self.add_person("Ayşe Plan"), self.add_person("Bora Gece"), self.add_person("Cem Kasa")
        night = {"kind": "work", "start": "22:00", "end": "06:00"}
        day_shift = {"kind": "work", "start": "08:00", "end": "16:00"}
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-06", "revision": "", "entries": [
            {"row_id": "a", "employee_id": first["id"], "section": "MARKET", "slot": 1, "days": {
                "2026-06-01": day_shift, "2026-06-02": day_shift, "2026-06-06": day_shift}},
            {"row_id": "b", "employee_id": second["id"], "section": "MARKET", "slot": 2, "days": {
                f"2026-06-{day:02d}": night for day in range(1, 8)}},
            {"row_id": "c", "employee_id": first["id"], "section": "ÖSSE", "slot": 1, "days": {
                "2026-06-03": day_shift}},
            {"row_id": "d", "employee_id": third["id"], "section": "ÖSSE", "slot": 2, "days": {
                "2026-06-04": day_shift}},
        ]})[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "preferences": {"unavailable_weekdays": [9]}}})[0], 400)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "home_section": "MARKET", "skills": "Kasa, Forklift, kasa",
            "preferences": {"unavailable_weekdays": [1], "no_weekend": True, "note": "Okul"}}})[0], 200)
        profile = self.json_request(f"/api/employee-profile?employee_id={first['id']}")[1]["profile"]
        self.assertEqual(profile["skills"], ["Kasa", "Forklift"])
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "phone": "555"}})[0], 200)
        profile = self.json_request(f"/api/employee-profile?employee_id={first['id']}")[1]["profile"]
        self.assertEqual((profile["phone"], profile["home_section"]), ("555", "MARKET"))
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": third["id"], "profile": {
            "preferences": {"unavailable_ranges": [{"start": "2026-06-04", "end": "2026-06-04"}]}}})[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": third["id"], "profile": {
            "preferences": {"unavailable_ranges": [{"start": "2026-06-05", "end": "2026-06-04"}]}}})[0], 400)
        preference_report = self.json_request("/api/reports/check?month=2026-06")[1]
        date_conflict = next(item for item in preference_report["items"]
                             if item["type"] == "preference" and item["employee_id"] == third["id"])
        self.assertIn("tarih aralığında çalışmaya uygun değil", date_conflict["message"])

        fair = self.json_request("/api/planning/fairness?from=2026-06&to=2026-06")[1]
        people = {row["employee_id"]: row for row in fair["people"]}
        self.assertEqual((people[second["id"]]["shifts"], people[second["id"]]["night"], people[second["id"]]["weekend"]),
                         (7, 7, 2))
        self.assertEqual(fair["people"][0]["employee_id"], second["id"])
        self.assertIn("night", people[second["id"]]["flags"])
        self.assertEqual(self.json_request("/api/planning/fairness?from=2026-01&to=2027-06")[0], 200)

        self.assertEqual(self.json_request("/api/planning-settings", "PUT", {"daily_limit": 1, "skill_requirements": [
            {"skill": "Kasa", "section": "ÖSSE"}]})[0], 200)
        _, settings = self.json_request("/api/planning-settings")
        self.assertEqual(settings["daily_limit"], 1)
        self.assertIn("Forklift", settings["known_skills"])

        for employee, status_value in ((second, "pending"), (third, "approved")):
            self.assertEqual(self.json_request("/api/leave-requests", "POST", {"action": "add", "request": {
                "employee_id": employee["id"], "start": "2026-06-04", "end": "2026-06-05",
                "code": "S", "status": status_value}})[0], 200)
        self.assertEqual(self.json_request("/api/leave-requests", "POST", {"action": "add", "request": {
            "employee_id": first["id"], "start": "2026-06-05", "end": "2026-06-01"}})[0], 400)
        calendar_data = self.json_request("/api/leave-requests?month=2026-06")[1]
        crowded = {day["date"]: day["count"] for day in calendar_data["days"] if day["over"]}
        self.assertEqual(crowded, {"2026-06-04": 2, "2026-06-05": 2})

        items = self.json_request("/api/reports/check?month=2026-06")[1]["items"]
        found = {(item["type"], item["employee_id"], item["date"]) for item in items}
        self.assertIn(("preference", first["id"], "2026-06-02"), found)
        self.assertIn(("preference", first["id"], "2026-06-06"), found)
        self.assertNotIn(("preference", first["id"], "2026-06-01"), found)
        self.assertIn(("skill_coverage", None, "2026-06-04"), found)
        self.assertNotIn(("skill_coverage", None, "2026-06-03"), found)
        self.assertIn(("leave_request_crowd", None, "2026-06-04"), found)
        self.assertIn(("leave_request_conflict", third["id"], "2026-06-04"), found)
        self.assertNotIn(("leave_request_conflict", second["id"], "2026-06-04"), found)

        pending = next(item for item in calendar_data["requests"] if item["employee_id"] == second["id"])
        self.assertEqual(self.json_request("/api/leave-requests", "POST", {
            "action": "status", "id": pending["id"], "status": "rejected"})[0], 200)
        calendar_data = self.json_request("/api/leave-requests?month=2026-06")[1]
        self.assertFalse(any(day["over"] for day in calendar_data["days"]))

        borrowed = self.json_request("/api/planning/borrowed?month=2026-06")[1]["people"]
        self.assertEqual([(row["employee_id"], row["home_section"], row["borrowed_days"]) for row in borrowed],
                         [(first["id"], "MARKET", 1)])

        workbook = Workbook()
        sheet = workbook.active
        sheet["B3"] = "ADI SOYADI"
        for day in range(1, 31):
            sheet.cell(3, day + 2, day)
        sheet["B4"], sheet["C4"], sheet["D4"], sheet["E4"] = "AYŞE PLAN", "x", "S", "zz!"
        sheet["B5"], sheet["C5"] = "Bilinmeyen Kişi", "X"
        buffer = BytesIO()
        workbook.save(buffer)
        payload = {"month": "2026-06", "filename": "eski.xlsx",
                   "content": base64.b64encode(buffer.getvalue()).decode(), "apply": False}
        status, preview = self.json_request("/api/import/attendance-excel", "POST", payload)
        self.assertEqual(status, 200, preview)
        self.assertEqual((preview["header_row"], preview["name_column"], preview["code_count"]), (3, 2, 2))
        self.assertEqual(preview["overrides"], {"2026-06-01": {str(first["id"]): "X"},
                                                "2026-06-02": {str(first["id"]): "S"}})
        self.assertEqual([item["name"] for item in preview["unknown"]], ["Bilinmeyen Kişi"])
        self.assertEqual([item["day"] for item in preview["invalid"]], [3])
        self.assertFalse(preview["applied"])
        status, applied = self.json_request("/api/import/attendance-excel", "POST",
                                            payload | {"apply": True, "revision": preview["revision"]})
        self.assertEqual(status, 200, applied)
        overrides = self.json_request("/api/attendance?month=2026-06")[1]["overrides"]
        self.assertEqual(overrides["2026-06-02"][str(first["id"])], "S")
        self.assertEqual(self.json_request("/api/import/attendance-excel", "POST",
                                           payload | {"apply": True, "revision": "stale"})[0], 409)

    def test_group_e_manager_summary_absence_patterns_cost_and_year_comparison(self):
        first, second = self.add_person("Ayşe Analiz"), self.add_person("Bora Maliyet")
        a, b = str(first["id"]), str(second["id"])
        overrides = {}
        for day, code in (("01", "R"), ("02", "X"), ("03", "X"), ("04", "X"), ("05", "G"), ("08", "R"), ("10", "R")):
            overrides.setdefault(f"2026-06-{day}", {})[a] = code
        for day, code in (("01", "X"), ("02", "X"), ("03", "X"), ("17", "Ü")):
            overrides.setdefault(f"2026-06-{day}", {})[b] = code
        for month, values in (("2026-06", overrides), ("2025-06", {"2025-06-02": {a: "X"}})):
            status, body = self.json_request("/api/attendance", "PUT", {
                "month": month, "revision": "", "overrides": values, "deductions": {}})
            self.assertEqual(status, 200, body)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": first["id"], "profile": {
            "monthly_wage": 30000}})[0], 200)

        status, data = self.json_request("/api/analytics?month=2026-06")
        self.assertEqual(status, 200, data)
        metrics = data["metrics"]
        self.assertEqual((metrics["people"], metrics["work_days"], metrics["sick_days"], metrics["absence_days"],
                          metrics["unpaid_days"]), (2, 6, 3, 1, 1))
        self.assertEqual(metrics["absence_rate"], 45.5)
        self.assertEqual((metrics["calendar_days"], metrics["normal_weekdays"]), (30, 22))
        self.assertEqual(data["previous"]["calendar_days"], 31)
        self.assertLess(data["last_year"]["normal_weekdays"], metrics["normal_weekdays"])
        self.assertEqual((data["previous_month"], data["last_year_month"]), ("2026-05", "2025-06"))
        self.assertEqual(data["compare_previous"], {})
        self.assertEqual((data["last_year"]["work_days"], data["compare_last_year"]["work_days"]), (1, 5))
        report_context = data["report_context"]
        self.assertTrue(report_context["calculated_at"])
        self.assertIn("2026-06", report_context["source_revisions"])
        self.assertTrue(report_context["has_attendance_records"])
        self.assertIn("Vardiya planı kaydı yok", report_context["missing_sources"])
        self.assertIn("PDKS aktarımı yok (isteğe bağlı kaynak)", report_context["missing_sources"])

        pattern = next(item for item in data["patterns"] if item["employee_id"] == first["id"])
        self.assertEqual((pattern["absence_days"], pattern["pattern_days"], pattern["flagged"]), (4, 3, True))
        self.assertEqual([hit["reason"] for hit in pattern["hits"]], ["Pazartesi", "Cuma", "Pazartesi"])
        self.assertFalse(any(item["employee_id"] == second["id"] for item in data["patterns"]))

        cost = data["cost"]
        self.assertEqual(cost["missing_wage"], ["Bora Maliyet"])
        person = cost["people"][0]
        self.assertEqual(person["hourly_wage"], round(30000 / 225, 2))
        self.assertEqual(person["base"], round(30000 * person["sgk_days"] / 30, 2))
        self.assertAlmostEqual(person["total"], person["base"] + person["overtime"] + person["ubgt"],
                               places=1)
        self.assertEqual(self.json_request("/api/analytics?month=2026-06&hours=100")[0], 400)
        self.assertEqual(self.json_request("/api/analytics?month=2026-06&hours=x")[0], 400)

        status, headers, content = self.request("/api/reports/manager-summary?month=2026-06")
        self.assertEqual(status, 200)
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertEqual(len(re.findall(rb"/Type\s*/Page(?!s)", content)), 1)

    def test_manager_analytics_chart_details_link_to_person_day_and_period_revisions(self):
        person = self.add_person("Grafik Kaynak Personeli")
        entry = {
            "row_id": "analytics-source",
            "employee_id": person["id"],
            "section": "MARKET",
            "slot": 1,
            "days": {"2026-06-02": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }
        status, saved_schedule = self.json_request("/api/schedule", "PUT", {
            "month": "2026-06", "revision": "", "entries": [entry],
        })
        self.assertEqual(status, 200, saved_schedule)
        status, saved_attendance = self.json_request("/api/attendance", "PUT", {
            "month": "2026-06", "revision": "", "overrides": {
                "2026-06-03": {str(person["id"]): "G"},
            }, "deductions": {},
        })
        self.assertEqual(status, 200, saved_attendance)

        status, worked = self.json_request(
            "/api/analytics/details?month=2026-06&metric=worked_hours",
        )
        self.assertEqual(status, 200, worked)
        self.assertEqual(worked["revisions"], {
            "schedule": saved_schedule["revision"], "attendance": saved_attendance["revision"],
        })
        self.assertEqual([(item["name"], item["date"], item["value"], item["source"])
                          for item in worked["items"]],
                         [("Grafik Kaynak Personeli", "2026-06-02", 8.0, "schedule-calculation")])

        status, absence = self.json_request(
            "/api/analytics/details?month=2026-06&metric=absence_days",
        )
        self.assertEqual(status, 200, absence)
        self.assertEqual([(item["employee_id"], item["date"], item["code"], item["source"])
                          for item in absence["items"]],
                         [(person["id"], "2026-06-03", "G", "manual")])

        self.assertEqual(self.json_request(
            "/api/analytics/details?month=2026-06&metric=monthly_wage",
        )[0], 400)
        status, _, script = self.request("/controls.js")
        self.assertEqual(status, 200)
        self.assertIn(b"data-analytics-metric", script)
        self.assertIn(b"/api/analytics/details", script)

    def test_manager_manual_overtime_chart_detail_keeps_unknown_date_period_wide(self):
        person = self.add_person("Dönem Mesaisi Personeli")
        month = date.today().strftime("%Y-%m")
        day = date.today().isoformat()
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": month, "revision": "", "overrides": {
                day: {str(person["id"]): "G"},
            }, "deductions": {}, "overtime": {str(person["id"]): 3.5},
        })
        self.assertEqual(status, 200, saved)

        status, details = self.json_request(
            f"/api/analytics/details?month={month}&metric=overtime_hours",
        )
        self.assertEqual(status, 200, details)
        self.assertEqual(
            [(item["employee_id"], item["date"], item["value"], item["source"])
             for item in details["items"]],
            [(person["id"], None, 3.5, "manual-period-total")],
        )

    def test_manager_chart_notes_reopen_only_for_their_report_version(self):
        from storage import Store

        person = self.add_person("Grafik Açıklama Personeli")
        status, saved = self.json_request("/api/attendance", "PUT", {
            "month": "2026-06", "revision": "", "overrides": {
                "2026-06-02": {str(person["id"]): "X"},
            }, "deductions": {},
        })
        self.assertEqual(status, 200, saved)

        status, report = self.json_request("/api/analytics?month=2026-06")
        self.assertEqual(status, 200, report)
        first_version = report["report_context"]["report_version"]
        self.assertRegex(first_version, r"^manager-v1-[0-9a-f]{24}$")
        self.assertEqual(report["chart_notes"], {})

        note_text = "Bu hafta bakım nedeniyle ek vardiya vardı."
        status, saved_note = self.json_request("/api/analytics/chart-note", "POST", {
            "month": "2026-06", "report_version": first_version,
            "chart_key": "worked_hours", "text": note_text,
        })
        self.assertEqual(status, 200, (first_version, saved_note))
        self.assertEqual(saved_note["note"]["text"], note_text)

        status, reopened = self.json_request("/api/analytics?month=2026-06")
        self.assertEqual(status, 200, reopened)
        self.assertEqual(reopened["report_context"]["report_version"], first_version)
        self.assertEqual(reopened["chart_notes"]["worked_hours"]["text"], note_text)

        status, changed = self.json_request("/api/attendance", "PUT", {
            "month": "2026-06", "revision": saved["revision"], "overrides": {
                "2026-06-02": {str(person["id"]): "X"},
                "2026-06-03": {str(person["id"]): "G"},
            }, "deductions": {},
        })
        self.assertEqual(status, 200, changed)
        status, newer_report = self.json_request("/api/analytics?month=2026-06")
        self.assertEqual(status, 200, newer_report)
        newer_version = newer_report["report_context"]["report_version"]
        self.assertNotEqual(newer_version, first_version)
        self.assertEqual(newer_report["chart_notes"], {})

        status, stale = self.json_request("/api/analytics/chart-note", "POST", {
            "month": "2026-06", "report_version": first_version,
            "chart_key": "worked_hours", "text": "Eski rapora ait açıklama.",
        })
        self.assertEqual(status, 409, stale)
        self.assertEqual(stale["report_version"], newer_version)
        with Store(self.server.data_path) as store:
            self.assertEqual(
                store.manager_chart_notes("2026-06", first_version)["worked_hours"]["text"],
                note_text,
            )

        self.assertEqual(self.json_request("/api/analytics/chart-note", "POST", {
            "month": "2026-06", "report_version": newer_version,
            "chart_key": "monthly_wage", "text": "Geçersiz grafik",
        })[0], 400)

    def test_group_f_person_color_tag_and_photo(self):
        person = self.add_person("Renkli Personel")
        other = self.add_person("Etiketsiz Personel")
        buffer = BytesIO()
        Image.new("RGB", (4, 4), "#12b76a").save(buffer, "PNG")
        photo = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

        def save(profile):
            return self.json_request("/api/employee-profile", "PUT", {"employee_id": person["id"], "profile": profile})

        self.assertEqual(save({"color_tag": "red"})[0], 400)
        self.assertEqual(save({"color_tag": "#12345"})[0], 400)
        self.assertEqual(save({"photo": "data:image/gif;base64,R0lGOD"})[0], 400)
        self.assertEqual(save({"photo": "data:image/png;base64," + base64.b64encode(b"not an image").decode()})[0], 400)
        self.assertEqual(save({"photo": "data:image/png;base64," + "A" * 200_004})[0], 400)

        status, body = save({"title": "Kasiyer", "color_tag": "#12B76A", "photo": photo})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["profile"]["color_tag"], body["profile"]["photo"]), ("#12b76a", photo))
        status, body = save({"phone": "555"})
        self.assertEqual((body["profile"]["color_tag"], body["profile"]["photo"], body["profile"]["title"]),
                         ("#12b76a", photo, "Kasiyer"))

        status, data = self.json_request("/api/person-tags")
        self.assertEqual(status, 200)
        self.assertEqual(data["tags"], {str(person["id"]): {"color": "#12b76a", "photo": photo}})
        self.assertNotIn(str(other["id"]), data["tags"])

        self.assertEqual(save({"color_tag": "", "photo": ""})[0], 200)
        self.assertEqual(self.json_request("/api/person-tags")[1]["tags"], {})

    def cookie_request(self, path, method="GET", body=None, cookie="", headers=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base_url + path, data=data, method=method,
                          headers={"Content-Type": "application/json", "Cookie": cookie, **(headers or {})})
        try:
            with urlopen(request) as response:
                raw, status, set_cookie = response.read(), response.status, response.headers.get("Set-Cookie", "")
        except HTTPError as error:
            raw, status, set_cookie = error.read(), error.code, error.headers.get("Set-Cookie", "")
            error.close()
        token = set_cookie.split(";", 1)[0] if set_cookie else ""
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except ValueError:
            parsed = raw
        return status, parsed, token

    def test_group_g_users_roles_and_session_gate(self):
        self.add_person("Kapı Personeli")
        status, data, _ = self.cookie_request("/api/auth/status")
        self.assertEqual((status, data["enabled"], data["user"]), (200, False, None))
        self.assertEqual(self.cookie_request("/api/users", "PUT", {"username": "izleyici", "password": "123456", "role": "viewer"})[0], 400)
        self.assertEqual(self.cookie_request("/api/users", "PUT", {"username": "yonetici", "password": "123", "role": "admin"})[0], 400)
        status, data, admin_cookie = self.cookie_request("/api/users", "PUT", {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        self.assertEqual(status, 200, data)
        self.assertTrue(admin_cookie.startswith("vp_session="))

        # Oturumsuz istekler kapıdan geçemez; sayfa ve ortam bilgisi açık kalır.
        status, data, _ = self.cookie_request("/api/people")
        self.assertEqual((status, data["auth_required"]), (401, True))
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.cookie_request("/api/environment")[0], 200)
        self.assertEqual(self.cookie_request("/api/auth/login", "POST", {"username": "Yönetici", "password": "yanlis"})[0], 400)

        self.assertEqual(self.cookie_request("/api/people", cookie=admin_cookie)[0], 200)
        status, data, _ = self.cookie_request("/api/users", "PUT", {"username": "izleyici", "password": "okur123", "role": "viewer"}, cookie=admin_cookie)
        self.assertEqual([item["username"] for item in data["users"]], ["Yönetici", "izleyici"])
        self.assertNotIn("hash", json.dumps(data))

        status, data, viewer_cookie = self.cookie_request("/api/auth/login", "POST", {"username": "IZLEYICI".lower(), "password": "okur123"})
        self.assertEqual((status, data["user"]["role"]), (200, "viewer"))
        self.assertEqual(self.cookie_request("/api/people", cookie=viewer_cookie)[0], 200)
        status, data, _ = self.cookie_request("/api/people", "POST", {"name": "Yeni"}, cookie=viewer_cookie)
        self.assertEqual(status, 403, data)
        self.assertEqual(self.cookie_request("/api/users", cookie=viewer_cookie)[0], 403)
        status, _, _ = self.cookie_request("/api/reports/check?month=2026-10", cookie=viewer_cookie)
        self.assertEqual(status, 200)

        # Yönetici değişikliği geçmişe kendi adıyla düşer.
        status, data, _ = self.cookie_request("/api/people", "POST", {"name": "Yönetici Ekledi"}, cookie=admin_cookie)
        self.assertEqual(status, 201, data)
        history = self.cookie_request("/api/history", cookie=admin_cookie)[1]
        entries = history.get("history", history.get("entries", history)) if isinstance(history, dict) else history
        self.assertIn("Yönetici", json.dumps(entries, ensure_ascii=False))

        # Masaüstü Excel kaydı iç anahtarla kapıyı geçer.
        token = {"X-VP-Internal": self.server.internal_token}
        self.assertEqual(self.cookie_request("/api/export?kind=attendance&month=2026-10&week=0", headers=token)[0], 200)
        self.assertEqual(self.cookie_request("/api/export?kind=attendance&month=2026-10&week=0", headers={"X-VP-Internal": "yanlis"})[0], 401)

        self.assertEqual(self.cookie_request("/api/users/delete", "POST", {"username": "Yönetici"}, cookie=admin_cookie)[0], 400)
        status, data, _ = self.cookie_request("/api/users/delete", "POST", {"username": "izleyici"}, cookie=admin_cookie)
        self.assertEqual((status, len(data["users"])), (200, 1))
        self.assertEqual(self.cookie_request("/api/people", cookie=viewer_cookie)[0], 401)
        status, data, cleared = self.cookie_request("/api/users/delete", "POST", {"username": "Yönetici"}, cookie=admin_cookie)
        self.assertEqual((status, data["users"]), (200, []))
        self.assertIn("vp_session=", cleared)
        self.assertEqual(self.cookie_request("/api/people")[0], 200)

    def test_group_g_reset_users_file_disables_passwords(self):
        self.assertEqual(self.cookie_request("/api/users", "PUT", {"username": "admin", "password": "parola1", "role": "admin"})[0], 200)
        data_path = Path(self.temp.name) / "data.sqlite3"
        (data_path.parent / "reset_users.txt").write_text("", encoding="utf-8")
        second = create_server(data_path, ROOT / "web")
        second.server_close()
        self.assertFalse((data_path.parent / "reset_users.txt").exists())
        self.server.users_cache = None
        self.assertEqual(self.cookie_request("/api/auth/status")[1]["enabled"], False)

    def test_group_g_shared_folder_lock_blocks_foreign_writer(self):
        import time as _time
        lock_path = Path(self.temp.name) / "data.lock"
        status, data, _ = self.cookie_request("/api/lock")
        self.assertEqual((status, data["read_only"]), (200, False))
        self.assertTrue(lock_path.exists())
        lock_path.write_text(json.dumps({"host": "BASKA-PC", "user": "mehmet", "pid": 1, "heartbeat": _time.time()}), encoding="utf-8")
        status, data, _ = self.cookie_request("/api/people", "POST", {"name": "Kilitli"})
        self.assertEqual(status, 423)
        self.assertEqual(data["holder"]["user"], "mehmet")
        self.assertIn("mehmet", data["error"])
        self.assertEqual(self.cookie_request("/api/people")[0], 200)
        self.assertTrue(self.cookie_request("/api/lock")[1]["read_only"])

        # Süresi dolmuş kilit kendiliğinden devralınır.
        lock_path.write_text(json.dumps({"host": "BASKA-PC", "user": "mehmet", "pid": 1, "heartbeat": _time.time() - 600}), encoding="utf-8")
        self.assertEqual(self.cookie_request("/api/people", "POST", {"name": "Serbest"})[0], 201)
        lock_path.write_text(json.dumps({"host": "BASKA-PC", "user": "mehmet", "pid": 1, "heartbeat": _time.time()}), encoding="utf-8")
        status, data, _ = self.cookie_request("/api/lock/take-over", "POST", {})
        self.assertEqual((status, data.get("read_only")), (200, False), data)
        self.assertEqual(self.cookie_request("/api/people", "POST", {"name": "Devraldı"})[0], 201)
        # Aynı bilgisayarda kapanmış bir kopyanın taze kilidi beklemeden bırakılır.
        import socket as _socket
        lock_path.write_text(json.dumps({"host": _socket.gethostname(), "user": "eski", "pid": 2_000_000_000, "heartbeat": _time.time()}), encoding="utf-8")
        self.assertFalse(self.cookie_request("/api/lock")[1]["read_only"])
        self.server.lock.release()
        self.assertFalse(lock_path.exists())

    def test_group_g_mail_draft_builds_eml_with_attachment(self):
        from email import policy
        from email.parser import BytesParser
        self.add_person("Posta Personeli")
        opened = []
        self.server.open_file = opened.append
        self.assertEqual(self.cookie_request("/api/mail-draft", "POST", {"kind": "virus", "month": "2026-10"})[0], 400)
        self.assertEqual(self.cookie_request("/api/mail-draft", "POST", {"kind": "attendance", "month": "2026-10", "to": "yanlis-adres"})[0], 400)
        status, data, _ = self.cookie_request("/api/mail-draft", "POST", {
            "kind": "attendance", "month": "2026-10", "to": "ik@ornek.com; muhasebe@ornek.com", "subject": "", "body": "",
        })
        self.assertEqual(status, 200, data)
        self.assertEqual(len(opened), 1)
        path = Path(data["path"])
        try:
            message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
            self.assertEqual(message["X-Unsent"], "1")
            self.assertEqual(message["To"], "ik@ornek.com, muhasebe@ornek.com")
            self.assertIn("EKİM 2026", message["Subject"])
            attachments = list(message.iter_attachments())
            self.assertEqual(attachments[0].get_filename(), "PUANTAJ_2026-10.xlsx")
            workbook = load_workbook(BytesIO(attachments[0].get_content()))
            self.assertTrue(workbook.sheetnames)
        finally:
            path.unlink(missing_ok=True)


    def test_schedule_sections_backup_failure_keeps_active_and_saved_settings(self):
        status, before = self.json_request("/api/schedule-sections")
        self.assertEqual(status, 200)
        sections = [{"name": "MARKET", "rows": 8}, {"name": "TEMİZLİK", "rows": 1},
                    {"name": "ÖSSE", "rows": 11}]
        with patch.object(Store, "_backup_before_change", side_effect=OSError("backup failed")):
            status, _ = self.json_request("/api/schedule-sections", "PUT", {"sections": sections})
        self.assertEqual(status, 500)
        self.assertEqual(self.json_request("/api/schedule-sections")[1], before)
        with Store(self.server.data_path) as store:
            self.assertIsNone(store.schedule_sections())

    def test_settings_import_preview_uses_consistent_snapshot(self):
        import ui_settings
        import workspace_tools
        with Store(self.server.data_path) as store:
            store.connection.execute("PRAGMA journal_mode=WAL")
            with store.connection:
                store._write_setting("ui_settings", {"density": "comfortable"})
                store._write_setting("quick_entries", [])
            original_load = ui_settings.load
            incoming = {"format": workspace_tools.EXPORT_FORMAT, "settings": {
                "ui_settings": original_load(store), "quick_entries": [],
            }}
            changed = []

            def change_after_first_setting(current):
                result = original_load(current)
                if not changed:
                    with closing(sqlite3.connect(self.server.data_path)) as other, other:
                        other.execute("UPDATE app_settings SET payload=? WHERE name='ui_settings'",
                                      (json.dumps({"density": "compact"}),))
                        other.execute("UPDATE app_settings SET payload=? WHERE name='quick_entries'",
                                      (json.dumps([{"label": "changed"}]),))
                    changed.append(True)
                return result

            with patch("ui_settings.load", side_effect=change_after_first_setting):
                preview = workspace_tools.preview_settings_import(store, incoming)
            self.assertEqual(changed, [True])
            self.assertEqual([group["changed"] for group in preview["groups"]], [False, False])
            self.assertEqual(store._setting("quick_entries", []), [{"label": "changed"}])
            self.assertFalse(store.connection.in_transaction)

            store.connection.execute("BEGIN")
            workspace_tools.preview_settings_import(store, incoming)
            self.assertTrue(store.connection.in_transaction)
            store.connection.rollback()

    def test_settings_export_uses_consistent_snapshot_and_preserves_caller_transaction(self):
        import warning_rules
        import workspace_tools
        with Store(self.server.data_path) as store:
            store.connection.execute("PRAGMA journal_mode=WAL")
            with store.connection:
                store._write_setting("ui_settings", {"density": "comfortable"})
                store._write_setting("quick_entries", [])
            original_load = warning_rules.load
            changed = []

            def change_after_first_setting(current):
                result = original_load(current)
                if not changed:
                    with closing(sqlite3.connect(self.server.data_path)) as other, other:
                        other.execute("UPDATE app_settings SET payload=? WHERE name='ui_settings'",
                                      (json.dumps({"density": "compact"}),))
                        other.execute("UPDATE app_settings SET payload=? WHERE name='quick_entries'",
                                      (json.dumps([{"label": "changed"}]),))
                    changed.append(True)
                return result

            with patch("warning_rules.load", side_effect=change_after_first_setting):
                exported = workspace_tools.export_settings(store)
            self.assertEqual(changed, [True])
            self.assertEqual(exported["settings"]["ui_settings"]["density"], "comfortable")
            self.assertEqual(exported["settings"]["quick_entries"], [])
            self.assertEqual(store._setting("ui_settings", {})["density"], "compact")
            self.assertEqual(store._setting("quick_entries", []), [{"label": "changed"}])
            self.assertFalse(store.connection.in_transaction)

            store.connection.execute("BEGIN")
            store._write_setting("ui_settings", {"density": "comfortable"})
            self.assertEqual(workspace_tools.export_settings(store)["settings"]["ui_settings"]["density"],
                             "comfortable")
            with patch("warning_rules.load", side_effect=ValueError("sentetik")):
                with self.assertRaisesRegex(ValueError, "eksik ayar dosyası"):
                    workspace_tools.export_settings(store)
            self.assertTrue(store.connection.in_transaction)
            store.connection.rollback()
            self.assertEqual(store._setting("ui_settings", {})["density"], "compact")

    def test_settings_export_round_trips_all_groups(self):
        status, exported = self.json_request("/api/reports/settings-export")
        self.assertEqual(status, 200)
        status, result = self.json_request("/api/workspace/settings-import", "POST", {"data": exported})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["skipped"], [])
        self.assertEqual(len(result["applied"]), len(exported["settings"]))

    def test_schedule_sections_default_export_round_trips(self):
        status, exported = self.json_request("/api/reports/settings-export")
        self.assertEqual(status, 200)
        sections = exported["settings"]["schedule_sections"]
        self.assertTrue(all(set(section) == {"name", "rows"} for section in sections))
        status, result = self.json_request("/api/workspace/settings-import", "POST", {
            "data": exported, "keys": ["schedule_sections"],
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["skipped"], [])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_sections(), sections)

    def test_schedule_sections_settings_import_updates_active_settings(self):
        sections = [{"name": "MARKET", "rows": 8}, {"name": "TEMİZLİK", "rows": 1},
                    {"name": "ÖSSE", "rows": 11}, {"name": "KASA", "rows": 2}]
        status, result = self.json_request("/api/workspace/settings-import", "POST", {
            "data": {"format": "vardiya-puantaj-ayarlar", "settings": {"schedule_sections": sections}},
            "keys": ["schedule_sections"],
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["skipped"], [])
        status, active = self.json_request("/api/schedule-sections")
        self.assertEqual(status, 200)
        self.assertEqual([item["name"] for item in active["sections"]], [item["name"] for item in sections])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.schedule_sections(), sections)
            self.assertEqual(store.change_history(action="settings.schedule_sections")[0]["details"]["after"], sections)

    def test_schedule_sections_grow_rows_and_add_custom_block_to_export(self):
        status, data = self.json_request("/api/schedule-sections")
        self.assertEqual(status, 200)
        self.assertEqual([(item["name"], item["rows"], item["capacity"]) for item in data["sections"]],
                         [("MARKET", 6, 9), ("TEMİZLİK", 1, 4), ("ÖSSE", 11, 14)])
        bad = [{"name": "TEMİZLİK", "rows": 1}, {"name": "MARKET", "rows": 6}, {"name": "ÖSSE", "rows": 11}]
        self.assertEqual(self.json_request("/api/schedule-sections", "PUT", {"sections": bad})[0], 400)
        too_few = [{"name": "MARKET", "rows": 5}, {"name": "TEMİZLİK", "rows": 1}, {"name": "ÖSSE", "rows": 11}]
        self.assertEqual(self.json_request("/api/schedule-sections", "PUT", {"sections": too_few})[0], 400)
        sections = [{"name": "MARKET", "rows": 8}, {"name": "TEMİZLİK", "rows": 1},
                    {"name": "ÖSSE", "rows": 11}, {"name": "kasa", "rows": 2}]
        status, data = self.json_request("/api/schedule-sections", "PUT", {"sections": sections})
        self.assertEqual(status, 200)
        self.assertEqual(data["sections"][3]["name"], "KASA")
        self.assertEqual(data["sections"][0]["capacity"], 11)
        self.assertTrue(data["sections"][3]["custom"])
        with Store(self.server.data_path) as store:
            details = store.change_history(action="settings.schedule_sections")[0]["details"]
            self.assertIsNone(details["before"])
            self.assertEqual(details["after"], store.schedule_sections())

        status, result = self.json_request("/api/people/bulk", "POST",
                                           {"names": [f"Marketçi {index}" for index in range(1, 9)] + ["Kasiyer"]})
        self.assertEqual(status, 201)
        people = result["people"]
        day = {"2026-11-01": {"kind": "work", "start": "08:00", "end": "16:00"}}
        entries = [{"row_id": f"m{slot}", "employee_id": person["id"], "section": "MARKET", "slot": slot, "days": day}
                   for slot, person in enumerate(people[:8], start=1)]
        entries.append({"row_id": "k1", "employee_id": people[8]["id"], "section": "KASA", "slot": 1, "days": day})
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-11", "revision": "", "entries": entries})
        self.assertEqual(status, 200)

        # Shrinking MARKET or deleting KASA would orphan saved rows, so it is refused.
        status, result = self.json_request("/api/schedule-sections", "PUT", {"sections": sections[:3]})
        self.assertEqual(status, 400)
        self.assertIn("KASA", result["error"])

        status, _, body = self.request("/api/export?kind=schedule&month=2026-11")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[0]
        self.assertEqual([sheet[f"C{row}"].value for row in range(6, 14)], [person["name"] for person in people[:8]])
        self.assertEqual(sheet["B13"].value, 8)
        self.assertEqual(sheet["C15"].value, "TEMİZLİK")
        kasa_header = next(row for row in range(30, sheet.max_row + 1) if sheet[f"C{row}"].value == "KASA")
        header_merges = {str(item) for item in sheet.merged_cells.ranges if item.min_row == kasa_header}
        self.assertTrue(header_merges)
        data_row = kasa_header + 4
        self.assertEqual(sheet[f"B{data_row}"].value, 1)
        self.assertEqual(sheet[f"C{data_row}"].value, "Kasiyer")
        self.assertEqual(sheet[f"P{data_row}"].value.hour, 8)
        self.assertEqual(sheet[f"U{data_row}"].value, f"=SUM(R{data_row}:T{data_row})")
        self.assertIsNone(sheet[f"B{data_row + 1}"].value)
        self.assertIsNone(sheet[f"C{data_row + 1}"].value)
        self.assertEqual(sheet[f"C{data_row + 1}"].border.bottom.style, sheet["C19"].border.bottom.style)
        self.assertEqual(sheet.row_dimensions[data_row].height, sheet.row_dimensions[19].height)
        print_area = sheet.print_area if isinstance(sheet.print_area, str) else ",".join(sheet.print_area)
        self.assertGreater(int(print_area.rsplit("$", 1)[-1]), data_row + 1)

        _, attendance = self.json_request("/api/attendance?month=2026-11")
        codes = {row["name"]: row["codes"].get("2026-11-01") for row in attendance["attendance"]["rows"]}
        self.assertEqual(codes["Kasiyer"], "X")
        self.assertEqual(codes["Marketçi 8"], "X")

    def test_daily_overtime_holiday_column_and_manual_overtime_any_month(self):
        person = self.add_person("Mesai Personeli")
        entry = {
            "row_id": "fm-row", "employee_id": person["id"], "section": "MARKET", "slot": 1,
            "days": {
                "2026-05-01": {"kind": "work", "start": "08:00", "end": "16:00"},
                "2026-05-04": {"kind": "work", "start": "08:00", "end": "18:00"},
                "2026-05-05": {"kind": "work", "start": "08:00", "end": "16:00"},
            },
        }
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-05", "revision": "", "entries": [entry]})
        self.assertEqual(status, 200)
        _, data = self.json_request("/api/attendance?month=2026-05")
        row = next(item for item in data["attendance"]["rows"] if item["employee_id"] == person["id"])
        self.assertEqual(row["holiday_hours"], 8)
        self.assertEqual(row["overtime_hours"], 2)
        self.assertEqual(row["overtime_computed_hours"], 2)
        self.assertFalse(row["overtime_manual"])

        _, schedule = self.json_request("/api/schedule?month=2026-05")
        weeks = schedule["week_totals"][str(person["id"])]
        self.assertEqual(weeks["2026-05-04"][0], 2)

        status, _ = self.json_request("/api/attendance", "PUT", {
            "month": "2026-05", "revision": data["revision"], "overrides": {},
            "overtime": {str(person["id"]): 3.5}, "deductions": {str(person["id"]): 150},
        })
        self.assertEqual(status, 200)
        _, data = self.json_request("/api/attendance?month=2026-05")
        row = next(item for item in data["attendance"]["rows"] if item["employee_id"] == person["id"])
        self.assertEqual(row["overtime_hours"], 3.5)
        self.assertEqual(row["overtime_computed_hours"], 2)
        self.assertTrue(row["overtime_manual"])
        for invalid in ({str(person["id"]): -1}, {str(person["id"]): True}, {"99999": 1}):
            status, _ = self.json_request("/api/attendance", "PUT", {
                "month": "2026-05", "revision": data["revision"], "overrides": {}, "overtime": invalid})
            self.assertEqual(status, 400)

        status, _, body = self.request("/api/export?kind=attendance&month=2026-05")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).worksheets[0]
        headers = [str(sheet.cell(3, col).value or "") for col in range(1, sheet.max_column + 1)]
        self.assertFalse(any("EKİM" in header.upper() for header in headers))
        self.assertIn("RESMİ TATİL MESAİ", headers)
        self.assertIn("FAZLA MESAİ", headers)
        person_row = next(r for r in range(4, sheet.max_row + 1)
                          if any(sheet.cell(r, c).value == "Mesai Personeli" for c in range(1, 4)))
        values = {headers[c - 1]: sheet.cell(person_row, c).value for c in range(1, sheet.max_column + 1)}
        self.assertEqual(values["RESMİ TATİL MESAİ"], 8)
        self.assertEqual(values["FAZLA MESAİ"], 3.5)

    def test_attendance_has_no_normal_hours_column(self):
        person = self.add_person("Kolon Personeli")
        _, data = self.json_request("/api/attendance?month=2026-10")
        self.json_request("/api/attendance", "PUT", {
            "month": "2026-10", "revision": data["revision"], "overrides": {},
            "deductions": {str(person["id"]): 50}})
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(status, 200)
        sheet = load_workbook(BytesIO(body)).active
        original = load_workbook(ROOT / "templates" / "attendance.xlsx").active
        self.assertEqual(sheet.max_column, 36)
        self.assertEqual([sheet.cell(3, col).value for col in range(34, 37)],
                         ["RESMİ TATİL MESAİ", "FAZLA MESAİ", "KESİNTİ"])
        self.assertFalse(any("NORMAL" in str(sheet.cell(3, col).value or "").upper()
                             for col in range(1, sheet.max_column + 1)))
        self.assertEqual(sheet["AJ4"].value, 50)
        for letter, source in (("AH", "AI"), ("AI", "AJ"), ("AJ", "AK")):
            self.assertAlmostEqual(sheet.column_dimensions[letter].width,
                                   original.column_dimensions[source].width)
            self.assertEqual((sheet[f"{letter}3"].border.left.style, sheet[f"{letter}3"].font.b), (original[f"{source}3"].border.left.style, original[f"{source}3"].font.b))
        self.assertIn("A1:AH1", {str(item) for item in sheet.merged_cells.ranges})
        template = self.json_request("/api/template?kind=attendance")[1]
        self.assertEqual(len(template["columns"]), 36)

        status, _, content = self.request("/api/table-templates/download?kind=attendance")
        self.assertEqual(status, 200)
        downloaded = load_workbook(BytesIO(content))
        self.assertEqual(downloaded.active.max_column, 36)
        downloaded.active["B44"] = None
        status, _ = self.upload_table_template("attendance", downloaded)
        self.assertEqual(status, 200)
        status, _ = self.upload_table_template("attendance", load_workbook(ROOT / "templates" / "attendance.xlsx"))
        self.assertEqual(status, 200)
        status, _, body = self.request("/api/export?kind=attendance&month=2026-10")
        self.assertEqual(load_workbook(BytesIO(body)).active.max_column, 36)

    def test_attendance_roster_nonshift_added_removed_and_passive(self):
        scheduled = self.add_person("Vardiyalı Kişi")
        manager = self.add_person("Müdür Bey")
        driver = self.add_person("Tanker Şoförü")
        passive = self.add_person("Pasif Kişi")
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": manager["id"], "profile": {
            "staff_type": "nonshift", "fixed_pattern": ["X", "X", "X", "X", "X", "H", "H"],
            "fixed_start": "09:00", "fixed_end": "18:00"}})[0], 200)
        self.assertEqual(self.json_request("/api/employee-profile", "PUT", {"employee_id": manager["id"], "profile": {
            "staff_type": "nonshift", "fixed_pattern": ["Z"] * 7}})[0], 400)
        self.assertEqual(self.json_request(f"/api/people/{passive['id']}/active", "POST", {"active": False})[0], 200)
        status, _ = self.json_request("/api/schedule", "PUT", {"month": "2026-11", "revision": "", "entries": [{
            "row_id": "r1", "employee_id": scheduled["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-11-02": {"kind": "work", "start": "08:00", "end": "16:00"}}}]})
        self.assertEqual(status, 200)

        _, data = self.json_request("/api/attendance?month=2026-11")
        names = [row["name"] for row in data["attendance"]["rows"]]
        self.assertIn("Vardiyalı Kişi", names)
        self.assertIn("Müdür Bey", names)
        self.assertNotIn("Tanker Şoförü", names)
        self.assertNotIn("Pasif Kişi", names)
        manager_row = next(row for row in data["attendance"]["rows"] if row["name"] == "Müdür Bey")
        self.assertEqual(manager_row["codes"]["2026-11-02"], "X")
        self.assertEqual(manager_row["codes"]["2026-11-07"], "H")
        self.assertEqual(data["roster_sources"][str(scheduled["id"])], "schedule")

        status, _ = self.json_request("/api/attendance", "PUT", {
            "month": "2026-11", "revision": data["revision"], "overrides": {},
            "roster": {"added": [driver["id"]], "removed": [manager["id"], scheduled["id"]]}})
        self.assertEqual(status, 200)
        _, data = self.json_request("/api/attendance?month=2026-11")
        names = [row["name"] for row in data["attendance"]["rows"]]
        self.assertIn("Tanker Şoförü", names)
        self.assertIn("Vardiyalı Kişi", names)
        self.assertNotIn("Müdür Bey", names)
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": "2026-11", "revision": data["revision"], "overrides": {}, "roster": {"added": [123456]}})[0], 400)
        self.assertEqual(self.json_request("/api/attendance", "PUT", {
            "month": "2026-11", "revision": data["revision"], "overrides": {}, "roster": {"bogus": []}})[0], 400)

    def test_person_creation_rejects_unsafe_generated_ids_atomically(self):
        self.add_person("Mevcut")
        with Store(self.server.data_path) as store, store.connection:
            store.connection.execute("UPDATE sqlite_sequence SET seq=? WHERE name='employees'", (2**53 - 2,))
        status, result = self.json_request("/api/people/bulk", "POST", {"names": ["Son Güvenli", "Büyük"]})
        self.assertEqual(status, 400, result)
        self.assertIn("güvenle okunamıyor", result["error"])
        _, people = self.json_request("/api/people")
        self.assertEqual([person["name"] for person in people["people"]], ["Mevcut"])
        status, person = self.json_request("/api/people", "POST", {"name": "Son Güvenli"})
        self.assertEqual(status, 201, person)
        self.assertEqual(person["person"]["id"], 2**53 - 1)
        self.assertEqual(self.json_request("/api/people", "POST", {"name": "Büyük"})[0], 400)
        with Store(self.server.data_path) as store:
            checks = []
            def authorize():
                checks.append(True)
                if len(checks) == 2:
                    raise ValueError("Yetki değişti.")
            with self.assertRaisesRegex(ValueError, "Yetki değişti"):
                store.add_people(["Yetkisiz"], authorize=authorize)
            self.assertEqual(len(checks), 2)
            self.assertFalse(store.connection.in_transaction)
            self.assertEqual({person["name"] for person in store.people()}, {"Mevcut", "Son Güvenli"})

    def test_person_profile_merges_latest_values_and_rechecks_authorization(self):
        person = self.add_person("Kart Yarışı")
        with Store(self.server.data_path) as store:
            store.save_employee_profile(person["id"], {"phone": "eski"})
            def update_during_backup():
                with Store(self.server.data_path) as other:
                    other.save_employee_profile(person["id"], {"phone": "yeni"})
            with patch.object(store, "_backup_before_change", side_effect=update_during_backup):
                result = store.save_employee_profile(person["id"], {"home_section": "MARKET"})
            self.assertEqual((result["phone"], result["home_section"]), ("yeni", "MARKET"))
            history = store.change_history(action="employee.profile")
            self.assertEqual(history[0]["details"]["changes"],
                             {"home_section": {"before": "", "after": "MARKET"}})
            self.assertNotIn("yeni", json.dumps(history[0]["details"], ensure_ascii=False))
            with patch.object(store, "_backup_before_change", side_effect=OSError("Yedek hatası")):
                with self.assertRaisesRegex(OSError, "Yedek hatası"):
                    store.save_employee_profile(person["id"], {"home_section": "DEPO"})
            self.assertEqual(store.employee_profile(person["id"])["home_section"], "MARKET")
            for operation in (
                lambda authorize: store.save_employee_profile(person["id"], {"home_section": "DEPO"}, authorize=authorize),
                lambda authorize: store.set_person_active(person["id"], False, authorize=authorize),
                lambda authorize: store.delete_person(person["id"], authorize=authorize),
            ):
                checks = []
                def authorize():
                    checks.append(True)
                    if len(checks) == 2:
                        raise ValueError("Yetki değişti.")
                with self.assertRaisesRegex(ValueError, "Yetki değişti"):
                    operation(authorize)
                self.assertEqual(len(checks), 2)
                self.assertFalse(store.connection.in_transaction)
            self.assertEqual(store.employee_profile(person["id"])["home_section"], "MARKET")
            self.assertTrue(store.people()[0]["active"])

    def test_detailed_person_creation_is_atomic_and_reuses_profile_validation(self):
        status, result = self.json_request("/api/people", "POST", {
            "name": "  Ayrıntılı   Sentetik  ",
            "profile": {"title": "Vardiya sorumlusu", "home_section": "MARKET",
                        "skills": ["Kasa"], "hire_date": "2025-01-01", "staff_type": "nonshift",
                        "fixed_pattern": ["X", "X", "X", "X", "X", "H", "H"]},
        })
        self.assertEqual(status, 201, result)
        person = result["person"]
        self.assertEqual(person["name"], "Ayrıntılı Sentetik")
        profile = self.json_request(f"/api/employee-profile?employee_id={person['id']}")[1]["profile"]
        self.assertEqual((profile["title"], profile["staff_type"], profile["skills"]),
                         ("Vardiya sorumlusu", "nonshift", ["Kasa"]))
        choices = self.json_request("/api/employee-profile/options")[1]
        self.assertIn("Vardiya sorumlusu", choices["options"]["title"])
        self.assertIn("Kasa", choices["options"]["skills"])
        self.assertIn("MARKET", choices["options"]["home_section"])
        self.assertEqual(choices["profile"]["title"], "")
        with Store(self.server.data_path) as store:
            before = (store.people(), store.employee_profiles(), store.change_history())
        for payload in (
            {"name": "Geçersiz Sentetik", "profile": {"hire_date": "2025-01-02", "exit_date": "2025-01-01"}},
            {"name": "Geçersiz Sentetik", "profile": {"weekly_hours_history": [{"effective_date": "2025-01-01", "hours": -1}]}},
            {"name": "ayrıntılı sentetik", "profile": {"title": "Başka görev"}},
            {"name": "Geçersiz Sentetik", "profile": None},
        ):
            self.assertEqual(self.json_request("/api/people", "POST", payload)[0], 400)
            with Store(self.server.data_path) as store:
                self.assertEqual((store.people(), store.employee_profiles(), store.change_history()), before)

    def test_detailed_person_creation_keeps_permissions_and_rechecks_authorization(self):
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "Yönetici", "password": "test-parola", "role": "admin"})
        self.assertEqual(status, 200)
        self.assertEqual(self.cookie_request("/api/users", "PUT",
            {"username": "Okuyucu", "password": "test-parola", "role": "viewer"}, cookie=admin)[0], 200)
        _, _, viewer = self.cookie_request("/api/auth/login", "POST",
            {"username": "Okuyucu", "password": "test-parola"})
        self.assertEqual(self.cookie_request("/api/people", "POST",
            {"name": "Yetkisiz", "profile": {"title": "Deneme"}}, cookie=viewer)[0], 403)
        self.assertEqual(self.cookie_request("/api/employee-profile/options", cookie=viewer)[0], 403)
        with Store(self.server.data_path) as store:
            calls = []
            def authorize():
                calls.append(True)
                if len(calls) == 2:
                    raise ValueError("Yetki değişti.")
            with self.assertRaisesRegex(ValueError, "Yetki değişti"):
                store.add_person("Yetki Denemesi", authorize=authorize, profile={"title": "Deneme"})
            self.assertEqual(len(calls), 2)
            self.assertEqual(store.people(), [])
            self.assertEqual(store.employee_profiles(), {})
            self.assertFalse(store.connection.in_transaction)

    def test_person_profile_http_rechecks_real_session_after_backup(self):
        person = self.add_person("Kart Yetkisi")
        status, _, admin = self.cookie_request("/api/users", "PUT",
            {"username": "Yönetici", "password": "parola1", "role": "admin"})
        self.assertEqual(status, 200)
        original = Store.save_employee_profile
        def change_user_after_backup(store, employee_id, profile, authorize=None):
            backup = store._backup_before_change
            def backup_then_change():
                backup()
                with Store(self.server.data_path) as other:
                    other.save_user("Yönetici", "yeni-parola", "admin")
            with patch.object(store, "_backup_before_change", side_effect=backup_then_change):
                return original(store, employee_id, profile, authorize=authorize)
        with patch.object(Store, "save_employee_profile", autospec=True, side_effect=change_user_after_backup):
            status, result, _ = self.cookie_request("/api/employee-profile", "PUT",
                {"employee_id": person["id"], "profile": {"home_section": "MARKET"}}, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.employee_profile(person["id"])["home_section"], "")

    def test_person_deletion_activation_and_bulk_reject_unsafe_ids_before_writes(self):
        safe = 2**53 - 1
        unsafe = (2**53, 2**53 + 1)
        with Store(self.server.data_path) as store, store.connection:
            for employee_id in (safe, *unsafe):
                store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                         (employee_id, f"Personel {employee_id}"))
        for employee_id in unsafe:
            for path, payload in (
                (f"/api/people/{employee_id}/delete", {}),
                (f"/api/people/{employee_id}/active", {"active": False}),
                ("/api/personnel/bulk", {"ids": [safe, employee_id], "action": "delete"}),
                ("/api/personnel/bulk", {"ids": [safe, employee_id], "action": "deactivate"}),
                ("/api/personnel/bulk", {"ids": [safe, employee_id], "action": "section", "value": "MARKET"}),
            ):
                with self.subTest(path=path, employee_id=employee_id):
                    status, result = self.json_request(path, "POST", payload)
                    self.assertEqual(status, 400, result)
                    self.assertIn("güvenle okunamıyor", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual([(person["id"], person["active"]) for person in store.people()],
                             [(employee_id, True) for employee_id in (safe, *unsafe)])
        self.assertEqual(self.json_request(f"/api/people/{safe}/active", "POST", {"active": False})[0], 200)
        self.assertEqual(self.json_request("/api/personnel/bulk", "POST", {
            "ids": [safe], "action": "activate"})[0], 200)
        self.assertEqual(self.json_request(f"/api/people/{safe}/delete", "POST", {})[0], 200)

    def test_delete_person_requires_force_when_records_exist(self):
        empty = self.add_person("Kayıtsız Kişi")
        busy = self.add_person("Kayıtlı Kişi")
        status, _ = self.json_request(f"/api/people/{empty['id']}/delete", "POST", {})
        self.assertEqual(status, 200)
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-11", "revision": "", "entries": [{
            "row_id": "r1", "employee_id": busy["id"], "section": "MARKET", "slot": 1,
            "days": {"2026-11-02": {"kind": "work", "start": "08:00", "end": "16:00"}}}]})[0], 200)
        status, result = self.json_request(f"/api/people/{busy['id']}/delete", "POST", {})
        self.assertEqual(status, 409)
        self.assertTrue(result["has_records"])
        self.assertEqual(result["records"]["schedule_months"], 1)
        self.assertEqual(self.json_request(f"/api/people/{busy['id']}/delete", "POST", {"force": "yes"})[0], 400)
        self.assertEqual(self.json_request(f"/api/people/{busy['id']}/delete", "POST", {"force": True})[0], 400)
        status, _ = self.json_request(f"/api/people/{busy['id']}/delete", "POST",
                                      {"force": True, "confirmation": result["confirmation"]})
        self.assertEqual(status, 200)
        _, schedule = self.json_request("/api/schedule?month=2026-11")
        self.assertEqual(schedule["entries"], [])
        _, people = self.json_request("/api/people")
        names = {person["name"] for person in people["people"]}
        self.assertFalse({"Kayıtsız Kişi", "Kayıtlı Kişi"} & names)

    def test_person_deletion_preserves_template_references_and_rechecks_after_backup(self):
        used = self.add_person("Şablondaki Kişi")
        other = self.add_person("Şablonda Olmayan")
        templates = [{"id": "test", "name": "Test", "entries": [
            {"employee_id": used["id"], "section": "MARKET", "slot": 1}]}]
        with Store(self.server.data_path) as store:
            store.save_schedule_templates(templates)
            for force in (False, True):
                with self.assertRaisesRegex(ValueError, "vardiya şablonunda"):
                    store.delete_person(used["id"], force=force)
            self.assertEqual(store.schedule_templates(), templates)
        status, response = self.json_request(f"/api/people/{used['id']}/delete", "POST", {})
        self.assertEqual(status, 400)
        self.assertIn("vardiya şablonunda", response["error"])
        status, _ = self.json_request(f"/api/people/{other['id']}/delete", "POST", {})
        self.assertEqual(status, 200)

        concurrent = self.add_person("Eşzamanlı Şablon")
        new_templates = [{"id": "test", "name": "Test", "entries": [
            {"employee_id": concurrent["id"], "section": "MARKET", "slot": 1}]}]
        def concurrent_write():
            with closing(sqlite3.connect(self.server.data_path)) as connection, connection:
                connection.execute(
                    "UPDATE app_settings SET payload=? WHERE name='schedule_templates'",
                    (json.dumps(new_templates),))
        with Store(self.server.data_path) as store:
            with patch.object(store, "_backup_before_change", side_effect=concurrent_write):
                with self.assertRaisesRegex(ValueError, "vardiya şablonunda"):
                    store.delete_person(concurrent["id"])
            self.assertTrue(any(item["id"] == concurrent["id"] for item in store.people()))
            self.assertEqual(store.schedule_templates(), new_templates)

    def test_person_deletion_rejects_unreadable_templates(self):
        person = self.add_person("Şablon Kontrolü")
        for payload in ("{", json.dumps([{"id": "bad", "entries": [{"employee_id": "1"}]}]),
                        json.dumps([{"id": "bad", "entries": [{"employee_id": 0}]}])):
            with self.subTest(payload=payload), Store(self.server.data_path) as store:
                with store.connection:
                    store.connection.execute(
                        "INSERT OR REPLACE INTO app_settings(name, payload) VALUES ('schedule_templates', ?)",
                        (payload,))
                with self.assertRaisesRegex(ValueError, "şablonları okunamıyor"):
                    store.delete_person(person["id"])
                self.assertTrue(any(item["id"] == person["id"] for item in store.people()))

    def test_person_deletion_rechecks_concurrent_records_and_period_locks(self):
        cases = ("schedule", "locked_schedule", "asset", "forced_schedule")
        for index, case in enumerate(cases):
            with self.subTest(case=case):
                person = self.add_person(f"Eşzamanlı Kişi {index}")
                month = f"2026-{index + 1:02d}"

                def concurrent_write():
                    with closing(sqlite3.connect(self.server.data_path)) as connection, connection:
                        if case == "asset":
                            connection.execute(
                                "INSERT INTO employee_assets(employee_id, category, item, issued_at, issued_by) "
                                "VALUES (?, 'key', 'Anahtar', '2026-01-01', 'Test')", (person["id"],))
                        else:
                            connection.execute(
                                "INSERT INTO schedule_months(period, payload, revision) VALUES (?, ?, ?)",
                                (month, json.dumps([{"employee_id": person["id"]}]), "revision"))
                            if case == "locked_schedule":
                                connection.execute(
                                    "INSERT OR REPLACE INTO app_settings(name, payload) VALUES ('locked_periods', ?)",
                                    (json.dumps([month]),))

                with Store(self.server.data_path) as store:
                    confirmation = store.person_deletion_preview(person["id"])["confirmation"]
                    with patch.object(store, "_backup_before_change", side_effect=concurrent_write):
                        with self.assertRaises(PermissionError if case == "schedule" else ValueError):
                            store.delete_person(person["id"], force=case != "schedule", confirmation=confirmation)
                    self.assertTrue(any(item["id"] == person["id"] for item in store.people()))
                    if case == "asset":
                        self.assertEqual(store.connection.execute(
                            "SELECT COUNT(*) FROM employee_assets WHERE employee_id=?", (person["id"],)
                        ).fetchone()[0], 1)
                    else:
                        self.assertEqual(json.loads(store.connection.execute(
                            "SELECT payload FROM schedule_months WHERE period=?", (month,)
                        ).fetchone()[0]), [{"employee_id": person["id"]}])

    def test_person_deletion_confirmation_rejects_changed_records_individually_and_in_bulk(self):
        first = self.add_person("Onay Bir")
        second = self.add_person("Onay İki")
        with Store(self.server.data_path) as store, store.connection:
            for person in (first, second):
                store.connection.execute(
                    "INSERT INTO employee_balance_openings(employee_id, year, annual_leave_days, overtime_hours) "
                    "VALUES (?, 2026, 1, 0)", (person["id"],))
        route = f"/api/people/{first['id']}/delete"
        status, preview = self.json_request(route, "POST", {})
        self.assertEqual(status, 409)
        with Store(self.server.data_path) as store, store.connection:
            store.connection.execute("UPDATE employee_balance_openings SET annual_leave_days=2 WHERE employee_id=?",
                                     (first["id"],))
        status, failure = self.json_request(route, "POST", {"force": True, "confirmation": preview["confirmation"]})
        self.assertEqual(status, 400)
        self.assertIn("değişti", failure["error"])
        bulk = "/api/personnel/bulk"
        status, preview = self.json_request(bulk, "POST", {"ids": [first["id"], second["id"]], "action": "delete"})
        self.assertEqual(status, 200)
        self.assertEqual(preview["blocked"], [first["id"], second["id"]])
        confirmations = {key: value["confirmation"] for key, value in preview["previews"].items()}
        self.assertEqual(self.json_request(bulk, "POST", {
            "ids": [first["id"], second["id"]], "action": "delete", "force": True})[0], 400)
        with Store(self.server.data_path) as store, store.connection:
            store.connection.execute("UPDATE employee_balance_openings SET annual_leave_days=3 WHERE employee_id=?",
                                     (first["id"],))
        status, result = self.json_request(bulk, "POST", {
            "ids": [first["id"], second["id"]], "action": "delete", "force": True, "confirmations": confirmations})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["done"], [second["id"]])
        self.assertEqual(result["blocked"], [first["id"]])
        self.assertIn("değişti", result["errors"][str(first["id"])])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT annual_leave_days FROM employee_balance_openings WHERE employee_id=?", (first["id"],)
            ).fetchone()[0], 3)

    def test_schedule_export_writes_weekly_overtime_totals(self):
        person = self.add_person("Uzun Vardiya")
        days = {f"2026-11-0{day}": {"kind": "work", "start": "08:00", "end": "18:00"} for day in range(2, 5)}
        self.assertEqual(self.json_request("/api/schedule", "PUT", {"month": "2026-11", "revision": "", "entries": [{
            "row_id": "r1", "employee_id": person["id"], "section": "MARKET", "slot": 1, "days": days}]})[0], 200)
        status, _, body = self.request("/api/export?kind=schedule&month=2026-11")
        self.assertEqual(status, 200)
        workbook = load_workbook(BytesIO(body))
        week_sheet, next_sheet = workbook.worksheets[1], workbook.worksheets[2]
        row = next(r for r in range(6, 12) if week_sheet.cell(r, 3).value == "Uzun Vardiya")
        self.assertEqual(week_sheet[f"R{row}"].value, 6)
        self.assertEqual(week_sheet[f"T{row}"].value, 0)
        self.assertEqual(week_sheet[f"U{row}"].value, f"=SUM(R{row}:T{row})")
        next_row = next(r for r in range(6, 12) if next_sheet.cell(r, 3).value == "Uzun Vardiya")
        self.assertEqual(next_sheet[f"R{next_row}"].value, 0)
        self.assertEqual(next_sheet[f"T{next_row}"].value, 6)

    def test_lifecycle_manager_session_change_is_rejected(self):
        import operations
        person = self.add_person("Personel")
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        original = operations.apply_lifecycle

        def changed_before_action(store, payload, authorize=None):
            store.save_user("Yönetici", "yeni-gizli123", "admin")
            return original(store, payload, authorize=authorize)

        with patch.object(operations, "apply_lifecycle", changed_before_action):
            status, result, _ = self.cookie_request("/api/operations/lifecycle/apply", "POST", {
                "employee_id": person["id"], "action": "exit", "effective_date": "2026-10-12",
                "confirm": True, "revision": "x",
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertTrue(store.people()[0]["active"])
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM operations_lifecycle_events").fetchone()[0], 0)

    def test_temporary_assignment_manager_session_change_is_rejected(self):
        import operations
        person = self.add_person("Geçici Personel")
        _, _, admin = self.cookie_request("/api/users", "PUT",
                                          {"username": "Yönetici", "password": "gizli123", "role": "admin"})
        assignment = {"employee_id": person["id"], "location_type": "branch", "location": "Şube A",
                      "start_date": "2026-10-12", "end_date": "2026-10-12",
                      "start_time": "09:00", "end_time": "17:00", "note": ""}
        original = operations.save_temporary_assignment

        def changed_before_save(store, payload, authorize=None):
            store.save_user("Yönetici", "yeni-gizli123", "admin")
            return original(store, payload, authorize=authorize)

        with patch.object(operations, "save_temporary_assignment", changed_before_save):
            status, result, _ = self.cookie_request("/api/operations/temporary-assignments/preview", "POST", {
                "action": "save", "assignment": assignment, "preview": "x",
            }, cookie=admin)
        self.assertEqual(status, 400, result)
        self.assertIn("oturumu", result["error"])
        with Store(self.server.data_path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM operations_temporary_assignments").fetchone()[0], 0)

    def test_temporary_assignments_preview_conflicts_and_recheck_before_atomic_save(self):
        person = self.add_person("Geçici Görev Personeli")
        route = "/api/operations/temporary-assignments/preview"
        schedule_route = "/api/schedule"
        month = "2026-11"
        entry = {
            "row_id": "temporary-assignment-test",
            "employee_id": person["id"],
            "section": "MARKET",
            "slot": 1,
            "days": {"2026-11-02": {"kind": "work", "start": "09:00", "end": "17:00"}},
        }
        status, saved_schedule = self.json_request(schedule_route, "PUT", {
            "month": month, "revision": "", "entries": [entry],
        })
        self.assertEqual(status, 200, saved_schedule)
        assignment = {
            "employee_id": person["id"], "location_type": "section", "location": "TEMİZLİK",
            "start_date": "2026-11-02", "end_date": "2026-11-02",
            "start_time": "10:00", "end_time": "12:00", "note": "",
        }
        status, conflict = self.json_request(route, "POST", {"action": "preview", "assignment": assignment})
        self.assertEqual(status, 200, conflict)
        self.assertEqual(len(conflict["conflicts"]), 1)
        self.assertEqual((conflict["conflicts"][0]["scheduled_section"],
                          conflict["conflicts"][0]["start"], conflict["conflicts"][0]["end"]),
                         ("MARKET", "10:00", "12:00"))
        status, rejected = self.json_request(route, "POST", {
            "action": "save", "assignment": assignment, "preview": conflict["preview"],
        })
        self.assertEqual(status, 400, rejected)
        self.assertEqual(self.json_request("/api/operations/temporary-assignments?month=2026-11")[1]["items"], [])

        valid = {**assignment, "start_date": "2026-11-03", "end_date": "2026-11-03",
                 "start_time": "20:00", "end_time": "21:00"}
        status, preview = self.json_request(route, "POST", {"action": "preview", "assignment": valid})
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["conflicts"], [])
        changed_entry = {**entry, "days": {
            **entry["days"], "2026-11-03": {"kind": "work", "start": "20:30", "end": "22:00"},
        }}
        status, changed = self.json_request(schedule_route, "PUT", {
            "month": month, "revision": saved_schedule["revision"], "entries": [changed_entry],
        })
        self.assertEqual(status, 200, changed)
        status, stale = self.json_request(route, "POST", {
            "action": "save", "assignment": valid, "preview": preview["preview"],
        })
        self.assertEqual(status, 400, stale)
        self.assertIn("eskidi", stale["error"])
        status, current = self.json_request(route, "POST", {"action": "preview", "assignment": valid})
        self.assertEqual(status, 200, current)
        self.assertEqual(current["conflicts"][0]["start"], "20:30")

        valid["start_time"], valid["end_time"] = "23:00", "23:30"
        status, clear = self.json_request(route, "POST", {"action": "preview", "assignment": valid})
        self.assertEqual(status, 200, clear)
        self.assertEqual(clear["conflicts"], [])
        status, created = self.json_request(route, "POST", {
            "action": "save", "assignment": valid, "preview": clear["preview"],
        })
        self.assertEqual(status, 201, created)
        competing = {**valid, "location_type": "branch", "location": "Şube A",
                     "start_time": "23:15", "end_time": "23:45"}
        status, duplicate = self.json_request(route, "POST", {"action": "preview", "assignment": competing})
        self.assertEqual(status, 200, duplicate)
        self.assertEqual(len(duplicate["conflicts"]), 1)
        self.assertEqual(duplicate["conflicts"][0]["start"], "23:15")
        listed = self.json_request("/api/operations/temporary-assignments?month=2026-11")[1]["items"]
        self.assertEqual(len(listed), 1)
        self.assertEqual((listed[0]["employee_name"], listed[0]["location"], listed[0]["start_time"]),
                         ("Geçici Görev Personeli", "TEMİZLİK", "23:00"))


if __name__ == "__main__":
    unittest.main()
