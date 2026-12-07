import io
import json
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode
from unittest.mock import Mock, patch

import access_services as service
import access
from storage import Store


class Handler:
    def __init__(self, path, user=None, payload=None):
        self.server = SimpleNamespace(data_path=path, sessions={"session": user} if user else {})
        self.current_user = user
        self.payload = payload
        self.result = None
        self.headers = {}
        self.rfile = io.BytesIO()
        self.wfile = io.BytesIO()
        self.client_address = ("127.0.0.1", 1)

    def _is_internal(self):
        return False

    def _session_token(self):
        return "session"

    def _store(self):
        store = Store(self.server.data_path)
        store.actor = (self.current_user or {}).get("username", "")
        return store

    def _json(self, value, status=200):
        self.result = (status, value)

    def _read_json(self, maximum):
        return self.payload

    def _attendance_for(self, store, month):
        from server import ScheduleRequestHandler

        return ScheduleRequestHandler._attendance_for(object.__new__(ScheduleRequestHandler), store, month)

    def send_response(self, code):
        self.status = code

    def send_header(self, *args):
        pass

    def end_headers(self):
        pass


class AccessServicesTest(unittest.TestCase):
    def test_plan_read_history_transitions_and_rollback(self):
        token, month = "secret-token", "2026-10"
        old, new = "a" * 32, "b" * 32
        plan = lambda revision: {month: {"source_revision": revision, "entries": [{"employee_id": 1}]}}
        with Store(self.path) as store:
            service.initialize(store.connection)
            store.connection.commit()
            store.actor = "original"
            with store.connection:
                store.connection.execute("BEGIN")
                self.assertTrue(service._confirm_plan_read(store, token, 1, month, old, plan(old)))
                with patch.object(store, "record_change", side_effect=ValueError("history failed")):
                    with self.assertRaises(ValueError):
                        service._confirm_plan_read(store, token, 1, month, new, plan(new))
                row = store.connection.execute("SELECT revision FROM portal_plan_views").fetchone()
                self.assertEqual(row["revision"], old)
                self.assertTrue(service._confirm_plan_read(store, token, 1, month, new, plan(new)))
                self.assertFalse(service._confirm_plan_read(store, token, 1, month, old, plan(new)))
                self.assertEqual(store.actor, "original")
            rows = store.connection.execute(
                "SELECT actor,details FROM change_history WHERE action='access.portal.plan_read' ORDER BY id"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(json.loads(rows[0]["details"]), {
                "month": month, "previous_revision": None, "revision": old})
            self.assertEqual(json.loads(rows[1]["details"]), {
                "month": month, "previous_revision": old, "revision": new})
            self.assertEqual(rows[1]["actor"], "Personel portalı #1")
            self.assertNotIn(token, "".join(row["details"] for row in rows))

    def test_public_post_requires_exact_same_origin_or_same_origin_referer(self):
        self.assertTrue(service._same_origin_post({
            "Host": "localhost:8000", "Origin": "http://localhost:8000",
        }))
        self.assertTrue(service._same_origin_post({
            "Host": "localhost:8000", "Referer": "http://localhost:8000/employee-portal/token",
        }))
        self.assertTrue(service._same_origin_post({
            "Host": "localhost:8000", "Sec-Fetch-Site": "same-origin",
        }))
        self.assertTrue(service._same_origin_post({
            "Host": "localhost:8000", "Origin": "null", "Sec-Fetch-Site": "same-origin",
        }))
        self.assertFalse(service._same_origin_post({
            "Host": "localhost:8000", "Origin": "http://attacker.example",
        }))
        self.assertFalse(service._same_origin_post({
            "Host": "localhost:8000", "Referer": "http://attacker.example/employee-portal/token",
        }))
        self.assertFalse(service._same_origin_post({"Host": "localhost:8000"}))

    def test_attendance_evidence_keeps_month_sources_and_cell_correction_history_distinct(self):
        import attendance_corrections
        import operations
        import scheduling

        day = "2026-10-12"
        with Store(self.path) as store:
            operations.initialize(store.connection)
            attendance_corrections.initialize(store.connection)
            employee_id = store.people()[0]["id"]
            entries = scheduling.normalize_schedule_entries("2026-10", [{
                "row_id": "evidence-ada", "employee_id": employee_id, "section": "MARKET",
                "days": {day: {"kind": "work", "start": "09:00", "end": "17:00"}},
            }], store.people())
            schedule_revision = store.save_schedule_month("2026-10", entries, "")
            attendance_seed_revision = store.save_attendance_month(
                "2026-10", {day: {str(employee_id): "H"}}, {},
                store.attendance_month("2026-10")["revision"],
            )
            attendance_revision = store.save_attendance_month(
                "2026-10", {day: {str(employee_id): "X"}}, {}, attendance_seed_revision,
            )
            store._write_setting("pdks_records", {"2026-10": {
                "file": "synthetic-pdks.csv", "imported_at": "2026-10-12T08:00:00",
                "actor": "Kabul aktarıcısı",
                "records": [{"name": "Ali", "date": day, "in": "09:00", "out": "17:00"}],
            }})
            store.actor = "Kabul içe aktarıcısı"
            store.record_change("attendance.import_excel", "2026-10 puantajı Excel'den içe aktarıldı", {
                "month": "2026-10", "file": "synthetic-attendance.xlsx", "codes": 1,
            })
            with store.connection:
                store.connection.execute(
                    "INSERT INTO attendance_corrections "
                    "(id,month,day,employee_id,code,reason,evidence,requested_by,created_at,status,decided_by,decided_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,'approved',?,?)",
                    ("synthetic-correction", "2026-10", day, employee_id, "X",
                     "Kabul düzeltme gerekçesi", "fingerprint", "Kabul personeli",
                     "2026-10-12T09:00:00", "Kabul yöneticisi", "2026-10-12T10:00:00"),
                )
            result = attendance_corrections.evidence(Handler(self.path), store, "2026-10", day, employee_id)

        self.assertEqual(result["pdks_source"]["file"], "synthetic-pdks.csv")
        self.assertEqual(result["punches"], [{"in": "09:00", "out": "17:00"}])
        self.assertEqual(result["imports"], [{
            "occurred_at": result["imports"][0]["occurred_at"],
            "actor": "Kabul içe aktarıcısı", "file": "synthetic-attendance.xlsx", "codes": 1,
        }])
        self.assertEqual(result["corrections"][0]["reason"], "Kabul düzeltme gerekçesi")
        self.assertEqual(result["corrections"][0]["decided_by"], "Kabul yöneticisi")
        self.assertEqual(result["manual"], "X")
        self.assertEqual(result["schedule_revision"], schedule_revision)
        self.assertEqual(result["attendance_revision"], attendance_revision)
        self.assertEqual(len(result["attendance_revisions"]), 1)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.path = Path(self.directory.name) / "data.sqlite3"
        with Store(self.path) as store:
            service.initialize(store.connection)
            store.connection.execute("INSERT INTO employees(name) VALUES ('Ali'),('Ayşe')")
            store.save_user("Admin", "abcdef", "admin")
            store.save_user("Viewer", "abcdef", "viewer")
            store.save_user("Operator", "abcdef", "operator")

    def tearDown(self):
        self.directory.cleanup()

    def handler(self, name="Admin", payload=None):
        with Store(self.path) as store:
            user = next(u for u in store.users() if u["username"] == name)
            record = next(u for u in store._user_records() if u["username"] == name)
        handler = Handler(self.path, user, payload)
        handler.server.sessions["session"] = {**user, "_account_guard": access.account_guard(record)}
        return handler

    def write(self, route, payload, name="Admin", method="POST"):
        handler = self.handler(name, payload)
        self.assertTrue(service.handle_write(handler, method, route))
        return handler.result[1]

    def token(self, person=1):
        return self.write("/api/access/portal-links", {"employee_id": person, "days": 7})["path"].split("/")[-1]

    def test_large_notification_ids_read_only_the_requested_recipient_record(self):
        ids = (2**53, 2**53 + 1)
        safe_id = 2**53 - 1
        with Store(self.path) as store, store.connection:
            store.connection.executemany(
                "INSERT INTO access_notifications(id,recipient,category,message,created_at) VALUES(?,'Admin','test','Sentetik',1)",
                [(identifier,) for identifier in (safe_id, *ids)],
            )
        for identifier in ids:
            with self.assertRaisesRegex(ValueError, "güvenle okunamadı"):
                self.write("/api/access/notifications/read", {"id": identifier})
        for invalid in ("0", "01", "9223372036854775808", True, None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Bildirim geçersiz"):
                self.write("/api/access/notifications/read", {"id": invalid})
        handler = self.handler()
        service.handle_get(handler, "/api/access/notifications", {})
        self.assertEqual({row["id_text"] for row in handler.result[1]["notifications"]},
                         {str(identifier) for identifier in (safe_id, *ids)})
        with self.assertRaisesRegex(ValueError, "bulunamadı"):
            self.write("/api/access/notifications/read", {"id": str(ids[1])}, name="Viewer")
        self.write("/api/access/notifications/read", {"id": str(ids[1])})
        self.write("/api/access/notifications/read", {"id": safe_id})
        with Store(self.path) as store:
            states = [row["read_at"] is not None for row in store.connection.execute(
                "SELECT read_at FROM access_notifications WHERE id IN (?,?) ORDER BY id", ids
            )]
        self.assertEqual(states, [False, True])

    def test_portal_access_rejects_unsafe_numeric_identity_without_writes(self):
        unsafe_ids = (2**53, 2**53 + 1)
        with Store(self.path) as store, store.connection:
            store.connection.executemany(
                "INSERT INTO employees(id,name,active) VALUES(?,?,1)",
                [(identifier, f"Sentetik {identifier}") for identifier in (2**53 - 1, *unsafe_ids)],
            )
            store.connection.executemany(
                "INSERT INTO portal_announcements(id,employee_id,title,message,created_at,expires_at,created_by) "
                "VALUES(?,1,'Duyuru','Sentetik',1,9999999999,'Admin')",
                [(identifier,) for identifier in unsafe_ids],
            )
            history_before = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        for identifier in unsafe_ids:
            for route, payload in (
                ("/api/access/portal-links", {"employee_id": identifier, "days": 7}),
                ("/api/access/announcements", {"employee_id": identifier, "title": "Test", "message": "Test", "days": 7}),
                ("/api/access/announcements/revoke", {"id": identifier}),
            ):
                with self.subTest(identifier=identifier, route=route), self.assertRaisesRegex(ValueError, "güvenle okunamadı"):
                    self.write(route, payload)
        for invalid in ("0", "01", "9223372036854775808", True, None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "Duyuru seçimi geçersiz"):
                self.write("/api/access/announcements/revoke", {"id": invalid})
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_tokens").fetchone()[0], 0)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_announcements").fetchone()[0], 2)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_announcements WHERE revoked_at IS NOT NULL").fetchone()[0], 0)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history_before)
        admin = self.handler()
        service.handle_get(admin, "/api/access/announcements", {})
        self.assertEqual({item["id_text"] for item in admin.result[1]["announcements"]},
                         {str(identifier) for identifier in unsafe_ids})
        self.write("/api/access/announcements/revoke", {"id": str(unsafe_ids[1])})
        with Store(self.path) as store:
            rows = store.connection.execute(
                "SELECT id,revoked_at FROM portal_announcements ORDER BY id"
            ).fetchall()
            self.assertIsNone(rows[0]["revoked_at"])
            self.assertIsNotNone(rows[1]["revoked_at"])
        self.assertIn("path", self.write("/api/access/portal-links", {"employee_id": 2**53 - 1, "days": 1}))
        created = self.write("/api/access/announcements", {
            "employee_id": 2**53 - 1, "title": "Test", "message": "Test", "days": 1,
        })
        self.assertEqual(created["id_text"], str(created["id"]))

    def test_permission_changes_recheck_manager_session_under_lock(self):
        import operations
        payload = {"username": "Operator", "permissions": ["schedule.write"], "confirm_sensitive": False}
        handler = self.handler(payload=payload)
        original_authorizer = operations._manager_authorizer
        def revoke_inside_transaction(request, store):
            check = original_authorizer(request, store)
            def authorize():
                if store.connection.in_transaction:
                    request.server.sessions.clear()
                check()
            return authorize
        with Store(self.path) as store:
            before = store._user_records()
            history = store.change_history(action="access.permissions")
        with patch("operations._manager_authorizer", side_effect=revoke_inside_transaction):
            with self.assertRaisesRegex(ValueError, "Yönetici oturumu artık geçerli değil"):
                service.handle_write(handler, "PUT", "/api/access/permissions")
        with Store(self.path) as store:
            self.assertEqual(store._user_records(), before)
            self.assertEqual(store.change_history(action="access.permissions"), history)
        with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            self.write("/api/access/permissions", payload, method="PUT")
            self.write("/api/access/permissions", {
                **payload, "permissions": [],
            }, method="PUT")

    def test_portal_security_writes_recheck_session_and_revocation_needs_no_backup(self):
        import operations
        token = self.token(1)
        token_hash = service._token_hash(token)
        session_id = "a" * 24
        with Store(self.path) as store, store.connection:
            now = service._now()
            store.connection.execute(
                "INSERT INTO portal_device_sessions VALUES (?,?,?,?,?,?,?,NULL)",
                (session_id, "b" * 64, token_hash, 1, now, now, now + 3600),
            )
        original_authorizer = operations._session_authorizer
        def revoke_inside_transaction(handler, store, permission=None):
            check = original_authorizer(handler, store, permission)
            def authorize():
                if store.connection.in_transaction:
                    handler.server.sessions.clear()
                check()
            return authorize
        routes = (
            ("/api/access/portal-links", {"employee_id": 1, "days": 1}),
            ("/api/access/portal-links/revoke", {"token_hash": token_hash}),
            ("/api/access/device-sessions/revoke", {"session_id": session_id}),
        )
        for route, payload in routes:
            handler = self.handler(payload=payload)
            with patch("operations._session_authorizer", side_effect=revoke_inside_transaction):
                with self.assertRaisesRegex(ValueError, "Oturum veya işlem yetkisi"):
                    service.handle_write(handler, "POST", route)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_tokens").fetchone()[0], 1)
            self.assertIsNone(store.connection.execute(
                "SELECT revoked_at FROM portal_tokens WHERE token_hash=?", (token_hash,)).fetchone()[0])
            self.assertIsNone(store.connection.execute(
                "SELECT revoked_at FROM portal_device_sessions WHERE session_id=?", (session_id,)).fetchone()[0])
        with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            self.write("/api/access/device-sessions/revoke", {"session_id": session_id})
            self.write("/api/access/portal-links/revoke", {"token_hash": token_hash})
        with Store(self.path) as store:
            self.assertIsNotNone(store.connection.execute(
                "SELECT revoked_at FROM portal_tokens WHERE token_hash=?", (token_hash,)).fetchone()[0])
            self.assertIsNotNone(store.connection.execute(
                "SELECT revoked_at FROM portal_device_sessions WHERE session_id=?", (session_id,)).fetchone()[0])

    def test_announcement_writes_require_backup_and_live_permission(self):
        create = {"employee_id": None, "title": "Bilgi", "message": "Test", "days": 1}
        created = self.write("/api/access/announcements", create)
        for route, payload in (
            ("/api/access/announcements", create),
            ("/api/access/announcements/revoke", {"id": created["id"]}),
        ):
            with Store(self.path) as store:
                before = [tuple(row) for row in store.connection.execute(
                    "SELECT id,revoked_at FROM portal_announcements ORDER BY id")]
                history = store.change_history(action="access.portal.announcement")
            with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                with self.assertRaises(OSError):
                    self.write(route, payload)
            authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
            with patch("operations._session_authorizer", return_value=authorization):
                with patch.object(Store, "_backup_before_change"):
                    with self.assertRaisesRegex(ValueError, "yetki değişti"):
                        self.write(route, payload)
            self.assertEqual(authorization.call_count, 2)
            with Store(self.path) as store:
                self.assertEqual([tuple(row) for row in store.connection.execute(
                    "SELECT id,revoked_at FROM portal_announcements ORDER BY id")], before)
                self.assertEqual(store.change_history(action="access.portal.announcement"), history)
        self.write("/api/access/announcements/revoke", {"id": created["id"]})

    def test_announcement_rechecks_revoked_session_after_backup(self):
        payload = {"employee_id": None, "title": "Bilgi", "message": "Test", "days": 1}
        handler = self.handler(payload=payload)
        original_backup = Store._backup_before_change
        def backup_then_revoke(store):
            original_backup(store)
            handler.server.sessions.clear()
        with patch.object(Store, "_backup_before_change", backup_then_revoke):
            with self.assertRaisesRegex(ValueError, "Oturum veya işlem yetkisi"):
                service.handle_write(handler, "POST", "/api/access/announcements")
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_announcements").fetchone()[0], 0)
            self.assertEqual(store.change_history(action="access.portal.announcement"), [])
        self.assertIn("id", self.write("/api/access/announcements", payload))

    def test_portal_announcements_are_scoped_escaped_expiring_and_revocable(self):
        first_token, second_token = self.token(1), self.token(2)
        targeted = self.write("/api/access/announcements", {
            "employee_id": 1, "title": "Plan <güncellemesi>", "message": "Saat 09:00\n<script>alert(1)</script>",
            "days": 7,
        })
        general = self.write("/api/access/announcements", {
            "employee_id": None, "title": "Genel bilgi", "message": "Tüm personele", "days": 1,
        })
        expired = self.write("/api/access/announcements", {
            "employee_id": 2, "title": "Eski bilgi", "message": "Gösterilmemeli", "days": 7,
        })
        with Store(self.path) as store:
            with store.connection:
                store.connection.execute(
                    "UPDATE portal_announcements SET expires_at=? WHERE id=?",
                    (service._now() - 1, expired["id"]),
                )

        first_page = self.public(first_token)[1]
        second_page = self.public(second_token)[1]
        self.assertIn("Plan &lt;güncellemesi&gt;", first_page)
        self.assertIn("Saat 09:00<br>&lt;script&gt;alert(1)&lt;/script&gt;", first_page)
        self.assertNotIn("<script>alert(1)</script>", first_page)
        self.assertNotIn("Plan &lt;güncellemesi&gt;", second_page)
        self.assertIn("Genel bilgi", first_page)
        self.assertIn("Genel bilgi", second_page)
        self.assertNotIn("Gösterilmemeli", second_page)

        admin = self.handler()
        self.assertTrue(service.handle_get(admin, "/api/access/announcements", {}))
        items = admin.result[1]["announcements"]
        self.assertEqual(next(item for item in items if item["id"] == targeted["id"])["audience"], "Ali")
        self.assertFalse(service.authorize(self.handler("Operator"), "GET", "/api/access/announcements", {}))
        self.write("/api/access/announcements/revoke", {"id": targeted["id"]})
        self.assertNotIn("Plan &lt;güncellemesi&gt;", self.public(first_token)[1])

    def test_permission_preview_lists_pages_fields_actions_and_outputs(self):
        preview = service.permission_preview(["schedule.read", "payroll"])
        self.assertIn("Vardiya tablosu", preview["pages"])
        self.assertIn("Personel adı, bölüm, vardiya türü ve saatleri", preview["fields"])
        self.assertIn("Bordro ve ücret çıktıları", preview["outputs"])
        with self.assertRaises(ValueError):
            service.permission_preview(["unknown"])
        handler = self.handler()
        self.assertTrue(service.handle_get(handler, "/api/access/permissions", {}))
        self.assertIn("effects", handler.result[1])

    def public(self, token, body=None, origin="http://localhost", suffix="/requests"):
        handler = Handler(self.path)
        path = "/employee-portal/" + token
        if body is None:
            method = "GET"
        else:
            method = "POST"
            path += suffix
            encoded = urlencode(body).encode()
            handler.rfile = io.BytesIO(encoded)
            handler.headers = {"Origin": origin, "Host": "localhost", "Content-Length": str(len(encoded)),
                               "Content-Type": "application/x-www-form-urlencoded"}
        self.assertTrue(service.handle_public(handler, path, method))
        return handler.status, handler.wfile.getvalue().decode()

    def test_public_request_history_is_atomic_and_omits_private_text(self):
        token = self.token(1)
        body = {"kind": "leave", "start_date": "2026-10-12", "end_date": "2026-10-12",
                "details": "Özel sentetik açıklama"}
        with patch.object(Store, "record_change", side_effect=ValueError("sentetik geçmiş hatası")):
            status, page = self.public(token, body)
        self.assertEqual(status, 200)
        self.assertIn("sentetik geçmiş hatası", page)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_requests").fetchone()[0], 0)
        self.assertEqual(self.public(token, body)[0], 200)
        with Store(self.path) as store:
            history = store.change_history(action="access.portal.submit")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["actor"], "Personel portalı #1")
        self.assertEqual((history[0]["details"]["previous_status"], history[0]["details"]["status"]),
                         (None, "pending"))
        self.assertEqual(history[0]["details"]["start_date"], "2026-10-12")
        self.assertNotIn(body["details"], str(history))
        self.assertNotIn(token, str(history))

    def test_public_open_shift_response_is_private_and_atomic(self):
        import open_shifts
        token = self.token(1)
        day = (date.today() + timedelta(days=10)).isoformat()
        with Store(self.path) as store:
            offer = open_shifts.create(store, {"date": day, "section": "MARKET", "start": "09:00", "end": "17:00"})
        status, page = self.public(token)
        self.assertEqual(status, 200)
        self.assertIn("Açık vardiyalar", page)
        self.assertIn(day, page)
        self.assertNotIn("Ayşe", page)
        body = {"id": offer["id"], "decision": "volunteer"}
        self.assertEqual(self.public(token, body, origin="https://other.invalid", suffix="/open-shifts")[0], 403)
        with patch.object(service, "_notify", side_effect=ValueError("sentetik bildirim hatası")):
            status, page = self.public(token, body, suffix="/open-shifts")
        self.assertEqual(status, 200)
        self.assertIn("sentetik bildirim hatası", page)
        with Store(self.path) as store:
            self.assertEqual(open_shifts.manager_offers(store, day[:7])[0]["applicants"], [])
        status, page = self.public(token, body, suffix="/open-shifts")
        self.assertEqual(status, 200)
        self.assertIn("yönetici kararını bekliyor", page)
        with Store(self.path) as store:
            self.assertEqual(open_shifts.manager_offers(store, day[:7])[0]["applicants"][0]["employee_id"], 1)

    def test_public_request_requires_backup_and_rechecks_link(self):
        token = self.token(1)
        body = {"kind": "leave", "start_date": "2026-10-12", "end_date": "2026-10-12", "details": "Deneme"}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page = self.public(token, body)
        self.assertEqual(status, 200)
        self.assertIn("Günlük yedek alınamadı", page)
        with patch.object(service, "_notify", side_effect=ValueError("bildirim hatası")):
            status, page = self.public(token, body)
        self.assertEqual(status, 200)
        self.assertIn("bildirim hatası", page)

        def revoke(store):
            store.connection.execute("UPDATE portal_tokens SET revoked_at=? WHERE token_hash=?",
                                     (service._now(), service._token_hash(token)))
            store.connection.commit()

        with patch.object(Store, "_backup_before_change", revoke):
            status, page = self.public(token, body)
        self.assertEqual(status, 404)
        self.assertNotIn("Açık vardiyalar", page)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM portal_requests").fetchone()[0], 0)

    def test_public_open_shift_requires_backup_and_rechecks_link(self):
        import open_shifts
        token = self.token(1)
        day = (date.today() + timedelta(days=10)).isoformat()
        with Store(self.path) as store:
            offer = open_shifts.create(store, {"date": day, "section": "MARKET", "start": "09:00", "end": "17:00"})
        body = {"id": offer["id"], "decision": "volunteer"}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                status, page = self.public(token, body, suffix="/open-shifts")
        self.assertEqual(status, 200)
        self.assertIn("Günlük yedek alınamadı", page)
        self.assertNotIn("sentetik disk hatası", page)

        def revoke(store):
            store.connection.execute("UPDATE portal_tokens SET revoked_at=? WHERE token_hash=?",
                                     (service._now(), service._token_hash(token)))
            store.connection.commit()

        with patch.object(Store, "_backup_before_change", revoke):
            status, page = self.public(token, body, suffix="/open-shifts")
        self.assertEqual(status, 404)
        self.assertNotIn("Açık vardiyalar", page)
        with Store(self.path) as store:
            self.assertEqual(open_shifts.manager_offers(store, day[:7])[0]["applicants"], [])

    def test_permissions_live_revoke_and_fail_closed(self):
        viewer = self.handler("Viewer")
        self.assertTrue(service.authorize(viewer, "GET", "/api/schedule", {}))
        self.assertFalse(service.authorize(viewer, "GET", "/api/schedule/scenarios", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/schedule/scenarios", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/schedule/scenarios/delete", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/operations/absence-simulation", {}))
        self.assertTrue(service.authorize(viewer, "GET", "/api/import-profiles", {}))
        self.assertTrue(service.authorize(viewer, "POST", "/api/import-extract", {}))
        self.assertTrue(service.authorize(viewer, "POST", "/api/import-preview", {}))
        self.assertTrue(service.authorize(viewer, "POST", "/api/import-mapped-preview", {}))
        self.assertFalse(service.authorize(viewer, "PUT", "/api/import-profiles", {}))
        self.assertTrue(service.authorize(viewer, "GET", "/api/assistant/models", {}))
        self.assertTrue(service.authorize(viewer, "POST", "/api/assistant/chat", {}))
        self.assertTrue(service.authorize(viewer, "GET", "/api/reports/check", {"month": ["2026-10"]}))
        self.assertFalse(service.authorize(viewer, "GET", "/api/reports/payroll", {}))
        self.assertFalse(service.authorize(viewer, "GET", "/api/custom-reports", {}))
        self.assertFalse(service.authorize(viewer, "GET", "/api/custom-reports/run", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/custom-reports", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/backup-retention-preview", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/backups/verify-copy", {}))
        self.assertFalse(service.authorize(viewer, "GET", "/api/archive", {}))
        self.assertFalse(service.authorize(viewer, "GET", "/api/personnel-assets", {"employee_id": ["1"]}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/personnel-assets", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/forms/preview", {}))
        self.assertFalse(service.authorize(viewer, "POST", "/api/schedule", {}))
        operator = self.handler("Operator")
        self.assertFalse(service.authorize(operator, "GET", "/api/schedule", {}))
        self.assertFalse(service.authorize(operator, "GET", "/api/assistant/models", {}))
        self.write("/api/access/permissions", {"username": "Operator", "permissions": ["schedule.read", "schedule.write"],
                                               "confirm_sensitive": False}, method="PUT")
        self.assertTrue(service.authorize(operator, "GET", "/api/schedule", {}))
        self.assertTrue(service.authorize(operator, "GET", "/api/schedule/scenarios", {}))
        self.assertTrue(service.authorize(operator, "POST", "/api/schedule/scenarios", {}))
        self.assertTrue(service.authorize(operator, "POST", "/api/schedule/scenarios/delete", {}))
        self.assertFalse(service.authorize(operator, "POST", "/api/operations/absence-simulation", {}))
        self.assertTrue(service.authorize(operator, "GET", "/api/import-profiles", {}))
        self.assertTrue(service.authorize(operator, "POST", "/api/import-extract", {}))
        self.assertTrue(service.authorize(operator, "POST", "/api/import-preview", {}))
        self.assertTrue(service.authorize(operator, "POST", "/api/import-mapped-preview", {}))
        self.assertTrue(service.authorize(operator, "PUT", "/api/import-profiles", {}))
        self.assertTrue(service.authorize(operator, "GET", "/api/assistant/models", {}))
        self.assertTrue(service.authorize(operator, "PUT", "/api/schedule", {}))
        self.assertFalse(service.authorize(operator, "GET", "/api/reports/person-pdf", {}))
        self.assertFalse(service.authorize(operator, "GET", "/api/custom-reports/run", {}))
        self.assertFalse(service.authorize(operator, "POST", "/api/backup-retention-preview", {}))
        self.assertFalse(service.authorize(operator, "POST", "/api/backups/verify-copy", {}))
        self.assertFalse(service.authorize(operator, "GET", "/api/unknown", {}))
        self.assertFalse(service.authorize(operator, "GET", "/api/personnel-assets", {"employee_id": ["1"]}))
        self.write("/api/access/permissions", {"username": "Operator", "permissions": ["attendance.write"],
                                               "confirm_sensitive": True}, method="PUT")
        self.assertTrue(service.authorize(operator, "POST", "/api/linked-leave/requests/bulk", {}))
        self.assertFalse(service.authorize(operator, "POST", "/api/linked-leave/overlap-preview", {}))
        self.write("/api/access/permissions", {"username": "Operator", "permissions": ["documents"],
                                               "confirm_sensitive": True}, method="PUT")
        self.assertTrue(service.authorize(operator, "GET", "/api/personnel-assets", {"employee_id": ["1"]}))
        self.assertTrue(service.authorize(operator, "POST", "/api/personnel-assets", {}))
        self.write("/api/access/permissions", {"username": "Operator", "permissions": [], "confirm_sensitive": False}, method="PUT")
        self.assertFalse(service.authorize(operator, "GET", "/api/schedule", {}))
        self.assertTrue(service.authorize(self.handler(), "GET", "/api/archive", {}))
        with self.assertRaises(ValueError):
            self.write("/api/access/permissions", {"username": "Operator", "permissions": ["payroll"], "confirm_sensitive": False}, method="PUT")
        with self.assertRaises(ValueError):
            self.write("/api/access/permissions", {"username": "Operator", "permissions": ["bogus"], "confirm_sensitive": True}, method="PUT")
        with Store(self.path) as store:
            store.delete_user("Operator")
        self.assertFalse(service.authorize(operator, "GET", "/api/schedule", {}))
        self.assertEqual(operator.result[0], 401)

    def test_check_report_filters_sensitive_and_ignored_items(self):
        viewer = self.handler("Viewer")
        viewer._month_attendance = lambda store, month: ({}, [])
        viewer._balance_summary = lambda store, month: {}
        viewer._check_report = lambda store, month, attendance, entries, balances: {
            "month": month, "people": 1,
            "items": [
                {"type": "overtime", "severity": "info", "message": "3 saat"},
                {"type": "document_expiry", "severity": "warning", "message": "özel belge"},
                {"type": "special_night", "severity": "warning", "message": "gebelik"},
                {"type": "preference", "severity": "warning", "message": "özel not"},
                {"type": "manual_change", "severity": "info", "message": "Rapor"},
            ],
            "ignored_items": [{"type": "special_overtime", "severity": "error", "message": "sağlık"},
                              {"type": "weekly_rest", "severity": "warning", "message": "dinlenme"}],
        }
        self.assertTrue(service.handle_get(viewer, "/api/reports/check", {"month": ["2026-10"]}))
        report = viewer.result[1]
        self.assertEqual([item["type"] for item in report["items"]], ["overtime"])
        self.assertEqual([item["type"] for item in report["ignored_items"]], ["weekly_rest"])
        self.assertEqual(report["counts"], {"error": 0, "warning": 0, "info": 1})
        self.assertEqual(report["ignored"], 1)
        self.assertTrue(report["redacted"])
        self.assertFalse(service.handle_get(self.handler(), "/api/reports/check", {"month": ["2026-10"]}))

    def test_portal_isolation_expiry_revocation_and_requests(self):
        token = self.token()
        with Store(self.path) as store, store.connection:
            store._write_setting("published_plans", {"2026-10": {"entries": [
                {"employee_id": 1, "days": {"2026-10-01": {"kind": "work", "start": "09:00", "end": "17:00"},
                                               "2026-10-02": {"kind": "sick_leave", "notes": "GİZLİ"}}},
                {"employee_id": 2, "days": {"2026-10-01": {"kind": "work", "start": "12:00", "end": "20:00"}}}]}})
        status, page = self.public(token)
        self.assertEqual(status, 200)
        self.assertIn("09:00–17:00", page)
        for secret in ("Ayşe", "12:00", "GİZLİ", "sick_leave"):
            self.assertNotIn(secret, page)
        request = {"kind": "leave", "start_date": "2026-10-10", "end_date": "2026-10-11", "details": "İstek"}
        self.assertEqual(self.public(token, request, "http://evil.example")[0], 403)
        self.assertEqual(self.public(token, request)[0], 200)
        self.assertNotIn("İstek", self.public(self.token(2))[1])
        request["end_date"] = "2026-09-10"
        self.assertIn("Tarih", self.public(token, request)[1])
        request["end_date"] = "2026-10-10"
        request["details"] = "x" * 301
        self.assertIn("300", self.public(token, request)[1])
        with Store(self.path) as store, store.connection:
            store.connection.execute("UPDATE portal_tokens SET expires_at=0 WHERE token_hash=?", (service._token_hash(token),))
        self.assertEqual(self.public(token)[0], 404)
        token2 = self.token()
        unrelated = self.token(2)
        self.write("/api/access/portal-links/revoke", {"token_hash": service._token_hash(token2)})
        self.assertEqual(self.public(token2)[0], 404)
        self.assertEqual(self.public(unrelated)[0], 200)

    def test_leave_request_status_is_private_and_does_not_claim_attendance_was_updated(self):
        first, second = self.token(1), self.token(2)
        request = {"kind": "leave", "start_date": "2026-10-10",
                   "end_date": "2026-10-11", "details": "Sentetik izin"}
        self.assertEqual(self.public(first, request)[0], 200)
        self.assertIn("İzin: 2026-10-10 – 2026-10-11 · Bekliyor", self.public(first)[1])
        self.assertNotIn("2026-10-10 – 2026-10-11", self.public(second)[1])
        with Store(self.path) as store:
            request_id = store.connection.execute(
                "SELECT id FROM portal_requests WHERE employee_id=1 AND kind='leave'"
            ).fetchone()["id"]
            before = store.attendance_month("2026-10")
        payload = {"id": request_id, "decision": "accepted"}
        with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            with self.assertRaisesRegex(OSError, "yedek hatası"):
                self.write("/api/access/requests/review", payload)
        authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
        with patch("operations._session_authorizer", return_value=authorization):
            with patch.object(Store, "_backup_before_change"):
                with self.assertRaisesRegex(ValueError, "yetki değişti"):
                    self.write("/api/access/requests/review", payload)
        self.assertEqual(authorization.call_count, 2)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT status FROM portal_requests WHERE id=?",
                                                       (request_id,)).fetchone()[0], "pending")
        with patch.object(Store, "record_change", side_effect=ValueError("geçmiş hatası")):
            with self.assertRaisesRegex(ValueError, "geçmiş hatası"):
                self.write("/api/access/requests/review", payload)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT status FROM portal_requests WHERE id=?",
                                                       (request_id,)).fetchone()[0], "pending")
        result = self.write("/api/access/requests/review", {"id": request_id, "decision": "accepted"})
        self.assertEqual((result["status"], result["processed"]), ("accepted", False))
        with Store(self.path) as store:
            details = json.loads(store.connection.execute(
                "SELECT details FROM change_history WHERE action='access.portal.review' ORDER BY id DESC"
            ).fetchone()[0])
            self.assertEqual(details["request_id"], str(request_id))
            self.assertEqual((details["previous_status"], details["status"]), ("pending", "accepted"))
        self.assertIn("İzin: 2026-10-10 – 2026-10-11 · Kabul edildi; otomatik işlenmez", self.public(first)[1])
        self.assertNotIn("2026-10-10 – 2026-10-11", self.public(second)[1])
        with Store(self.path) as store:
            self.assertEqual(store.attendance_month("2026-10"), before)
        rejected = {**request, "start_date": "2026-10-12", "end_date": "2026-10-12"}
        self.assertEqual(self.public(first, rejected)[0], 200)
        with Store(self.path) as store:
            rejected_id = store.connection.execute(
                "SELECT max(id) FROM portal_requests WHERE employee_id=1 AND kind='leave'"
            ).fetchone()[0]
        self.write("/api/access/requests/review", {"id": rejected_id, "decision": "rejected"})
        self.assertIn("İzin: 2026-10-12 – 2026-10-12 · Reddedildi", self.public(first)[1])
        self.assertNotIn("2026-10-12 – 2026-10-12", self.public(second)[1])
        with Store(self.path) as store:
            self.assertEqual(store.attendance_month("2026-10"), before)

    def test_request_review_rechecks_operator_permission_after_backup(self):
        self.write("/api/access/permissions", {"username": "Operator", "permissions": ["portal.review"],
                                               "confirm_sensitive": True}, method="PUT")
        with Store(self.path) as store, store.connection:
            request_id = store.connection.execute(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                "VALUES(1,'leave','2026-10-10','2026-10-10','Deneme','pending',1)"
            ).lastrowid
        handler = self.handler("Operator", {"id": request_id, "decision": "accepted"})

        def revoke(store):
            records = store._user_records()
            next(record for record in records if record["username"] == "Operator")["permissions"] = []
            store._write_setting("users", records)
            store.connection.commit()

        with patch.object(Store, "_backup_before_change", revoke):
            with self.assertRaisesRegex(ValueError, "yetkisi"):
                service.handle_write(handler, "POST", "/api/access/requests/review")
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT status FROM portal_requests WHERE id=?",
                                                       (request_id,)).fetchone()[0], "pending")
            self.assertEqual(store.connection.execute(
                "SELECT COUNT(*) FROM change_history WHERE action='access.portal.review'"
            ).fetchone()[0], 0)

    def test_period_review_portal_is_person_scoped_and_atomic(self):
        import attendance_period_reviews as reviews
        import scheduling
        from unittest.mock import patch

        with Store(self.path) as store:
            people = store.people()
            entries = scheduling.normalize_schedule_entries("2026-10", [
                {"row_id": "ali", "employee_id": 1, "section": "MARKET",
                 "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}}},
                {"row_id": "ayse", "employee_id": 2, "section": "MARKET",
                 "days": {"2026-10-12": {"kind": "work", "start": "17:00", "end": "24:00"}}},
            ], people)
            store.save_schedule_month("2026-10", entries, "")
            handler = self.handler()
            store.connection.execute("BEGIN IMMEDIATE")
            with store.connection:
                preview = reviews.preview(handler, store, "2026-10")
                item = reviews.publish(handler, store, {"month": "2026-10", "fingerprint": preview["fingerprint"]})
        token = self.token(1)
        status, page = self.public(token)
        self.assertEqual(status, 200)
        self.assertIn("Dönemlik puantaj incelemem", page)
        self.assertNotIn("Ayşe", page)
        fields = {"id": item["id"], "kind": "object", "reason": "Kod hatalı"}
        self.assertEqual(self.public(token, fields, origin="http://bad.example", suffix="/period-review")[0], 403)
        with patch.object(Store, "_backup_before_change", side_effect=OSError("sentetik disk hatası")):
            with self.assertLogs("access_services", level="ERROR"):
                _, page = self.public(token, fields, suffix="/period-review")
        self.assertIn("Günlük yedek alınamadı", page)
        with patch.object(service, "_notify", side_effect=ValueError("bildirim hatası")):
            self.assertIn("bildirim hatası", self.public(token, fields, suffix="/period-review")[1])
        with Store(self.path) as store:
            self.assertIsNone(reviews.employee_publications(store, 1)[0]["person"]["response"])
        self.assertIn("Puantaj yanıtınız kaydedildi", self.public(token, fields, suffix="/period-review")[1])
        self.assertIn("daha önce", self.public(token, fields, suffix="/period-review")[1])
        self.assertNotIn("Kod hatalı", self.public(self.token(2))[1])

    def test_request_pagination_preserves_older_items_and_rejects_bad_cursors(self):
        with Store(self.path) as store, store.connection:
            store.connection.executemany(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                "VALUES(1,'leave','2026-10-10','2026-10-10',?,'pending',1)",
                [(f"Talep {index}",) for index in range(501)],
            )
        handler = self.handler()
        service.handle_get(handler, "/api/access/requests", {})
        first = handler.result[1]
        self.assertEqual(len(first["requests"]), 500)
        self.assertEqual(first["next_before"], "2")
        with Store(self.path) as store, store.connection:
            store.connection.execute(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                "VALUES(1,'leave','2026-10-10','2026-10-10','Yeni','pending',1)"
            )
        service.handle_get(handler, "/api/access/requests", {"before": [str(first["next_before"])]})
        second = handler.result[1]
        self.assertEqual([item["id"] for item in second["requests"]], [1])
        self.assertIsNone(second["next_before"])
        for value in ("0", "-1", "abc", str(2**63), "1.5"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "sayfası"):
                service.handle_get(handler, "/api/access/requests", {"before": [value]})
        with self.assertRaisesRegex(ValueError, "sayfası"):
            service.handle_get(handler, "/api/access/requests", {"before": ["1", "2"]})

    def test_large_request_ids_are_exact_and_unsafe_numeric_writes_are_rejected(self):
        ids = (2**53 - 1, 2**53, 2**53 + 1)
        with Store(self.path) as store, store.connection:
            store.connection.executemany(
                "INSERT INTO portal_requests(id,employee_id,kind,start_date,end_date,details,status,created_at) "
                "VALUES(?,1,'leave','2026-10-10','2026-10-10','Talep','pending',1)",
                [(identifier,) for identifier in ids],
            )
        handler = self.handler()
        service.handle_get(handler, "/api/access/requests", {})
        self.assertEqual([item["id_text"] for item in handler.result[1]["requests"]],
                         [str(identifier) for identifier in reversed(ids)])
        for invalid in (ids[1], True, "0", "01", str(2**63), "1.5"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.write("/api/access/requests/review", {"id": invalid, "decision": "accepted"})
        self.write("/api/access/requests/review", {"id": ids[0], "decision": "accepted"})
        self.write("/api/access/requests/review", {"id": str(ids[2]), "decision": "accepted"})
        with Store(self.path) as store:
            states = [row["status"] for row in store.connection.execute(
                "SELECT status FROM portal_requests ORDER BY id"
            )]
        self.assertEqual(states, ["accepted", "pending", "accepted"])

    def test_preference_request_is_distinct_and_review_does_not_change_schedule(self):
        token = self.token()
        status, page = self.public(token)
        self.assertEqual(status, 200)
        self.assertIn('value="preference"', page)
        self.assertIn("zorunlu uygunluk veya izin değildir", page)
        self.assertIn("availability_0_start", page)
        with Store(self.path) as store:
            before = store.schedule_month("2026-10")
        status, page = self.public(token, {"kind": "preference", "start_date": "2026-10-10",
                                          "end_date": "2026-10-11", "details": "  "})
        self.assertIn("en az 3 karakter", page)
        status, page = self.public(token, {"kind": "preference", "start_date": "2026-10-10",
                                          "end_date": "2026-10-11", "details": "Sabahı tercih ederim"})
        self.assertEqual(status, 200)
        self.assertIn("Vardiya tercihi", page)
        with Store(self.path) as store:
            row = store.connection.execute("SELECT id,kind FROM portal_requests").fetchone()
            self.assertEqual(row["kind"], "preference")
        result = self.write("/api/access/requests/review", {"id": row["id"], "decision": "accepted"})
        self.assertEqual((result["status"], result["processed"]), ("accepted", False))
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month("2026-10"), before)

    def test_structured_availability_calendar_is_validated_and_review_only(self):
        token = self.token()
        fields = {
            "kind": "availability", "start_date": "2026-10-05", "end_date": "2026-10-11",
            "details": "",
            **{f"availability_{day}_{edge}": "" for day in range(7) for edge in ("start", "end")},
            "availability_0_start": "08:00", "availability_0_end": "12:00",
            "availability_2_start": "14:00", "availability_2_end": "18:00",
        }
        for invalid in (
            {**fields, "availability_0_end": ""},
            {**fields, "availability_2_start": "18:00"},
            {**fields, "start_date": "2026-10-06"},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    service._request_data(invalid)
        status, page = self.public(token, fields)
        self.assertEqual(status, 200, page)
        self.assertIn("Talebiniz gönderildi", page)
        with Store(self.path) as store:
            row = store.connection.execute(
                "SELECT id,details FROM portal_requests WHERE kind='availability'"
            ).fetchone()
            before = store.schedule_month("2026-10")
        self.assertIn("Çalışamayacağım saatler", row["details"])
        self.assertIn("Pazartesi 08:00–12:00", row["details"])
        self.assertIn("Çarşamba 14:00–18:00", row["details"])
        result = self.write("/api/access/requests/review", {"id": row["id"], "decision": "accepted"})
        self.assertEqual((result["status"], result["processed"]), ("accepted", False))
        with Store(self.path) as store:
            self.assertEqual(store.schedule_month("2026-10"), before)

    def test_preference_collection_freezes_submissions_and_separates_late_requests(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        opened = int(datetime(2026, 1, 1, 9, tzinfo=timezone.utc).timestamp())
        deadline = int(datetime(2026, 1, 3, 9, tzinfo=timezone.utc).timestamp())
        window_route = "/api/access/preference-windows"
        request = {"kind": "preference", "start_date": "2026-01-05", "end_date": "2026-01-06",
                   "details": "Sabah"}
        with patch.object(service, "_now", return_value=opened):
            token = self.token()
            self.assertEqual(self.public(token, request)[0], 200)
            self.write(window_route, {"week": "2026-01-05", "deadline": "2026-01-03T09:00:00+00:00"})
            with self.assertRaisesRegex(ValueError, "zaten açılmış"):
                self.write(window_route, {"week": "2026-01-05", "deadline": "2026-01-04T09:00:00+00:00"})
        with patch.object(service, "_now", return_value=opened + 10):
            self.assertEqual(self.public(token, {**request, "details": "Akşam"})[0], 200)
            self.assertEqual(self.public(token, {**request, "kind": "availability", "details": ""})[0], 200)
            _, page = self.public(token, {**request, "end_date": "2026-01-12"})
            self.assertIn("tek bir toplama haftasının içinde", page)
            handler = self.handler()
            service.handle_get(handler, window_route, {})
            snapshot = handler.result[1]["windows"][0]["submissions"]
            self.assertEqual([row["details"] for row in snapshot], ["Akşam", ""])
        with patch.object(service, "_now", return_value=deadline):
            status, page = self.public(token, {**request, "details": "Geç değişiklik"})
            self.assertEqual(status, 200)
            self.assertIn("değişiklik talebiniz yönetici incelemesine", page)
            handler = self.handler()
            service.handle_get(handler, window_route, {})
            closed = handler.result[1]["windows"][0]
            self.assertTrue(closed["closed"])
            self.assertEqual(closed["submissions"], snapshot)
            service.handle_get(handler, "/api/access/requests", {})
            late = next(row for row in handler.result[1]["requests"] if row["details"] == "Geç değişiklik")
            self.assertEqual(late["preference_collection"], "late")
            self.write("/api/access/requests/review", {"id": late["id"], "decision": "accepted"})
            service.handle_get(handler, window_route, {})
            self.assertEqual(handler.result[1]["windows"][0]["submissions"], snapshot)

    def test_preference_collection_validation_authorization_and_atomic_history(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        now = int(datetime(2026, 1, 1, 9, tzinfo=timezone.utc).timestamp())
        payload = {"week": "2026-01-05", "deadline": "2026-01-03T09:00:00+00:00"}
        with patch.object(service, "_now", return_value=now):
            with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                with self.assertRaisesRegex(OSError, "yedek hatası"):
                    self.write("/api/access/preference-windows", payload)
            authorization = Mock(side_effect=[None, ValueError("yetki değişti")])
            with patch("operations._manager_authorizer", return_value=authorization):
                with patch.object(Store, "_backup_before_change"):
                    with self.assertRaisesRegex(ValueError, "yetki değişti"):
                        self.write("/api/access/preference-windows", payload)
            self.assertEqual(authorization.call_count, 2)
            for bad in ({"week": "2026-01-06", "deadline": payload["deadline"]},
                        {"week": payload["week"], "deadline": "2026-01-03T09:00:00"},
                        {"week": payload["week"], "deadline": "2026-01-01T08:00:00+00:00"}):
                with self.assertRaises(ValueError):
                    self.write("/api/access/preference-windows", bad)
            handler = self.handler("Operator", payload)
            self.assertFalse(service.authorize(handler, "POST", "/api/access/preference-windows", {}))
            self.assertEqual(handler.result[0], 403)
            with Store(self.path) as store:
                with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                    with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"), store.connection:
                        service.open_preference_window(store, payload)
                self.assertEqual(service.preference_windows(store), [])

    def test_rate_review_and_notification_semantics(self):
        token = self.token()
        request = {"kind": "availability", "start_date": "2026-10-10", "end_date": "2026-10-10", "details": ""}
        for _ in range(20):
            self.assertEqual(self.public(token, request)[0], 200)
        self.assertEqual(self.public(token, request)[0], 429)
        with Store(self.path) as store:
            first = store.connection.execute("SELECT id FROM portal_requests ORDER BY id LIMIT 1").fetchone()[0]
        result = self.write("/api/access/requests/review", {"id": first, "decision": "accepted"})
        self.assertEqual((result["status"], result["processed"]), ("accepted", False))
        with self.assertRaises(ValueError):
            self.write("/api/access/requests/review", {"id": first, "decision": "approved"})
        handler = self.handler()
        service.handle_get(handler, "/api/access/notifications", {})
        notice = handler.result[1]["notifications"][0]
        self.assertIsNotNone(notice["delivered_at"])
        self.assertIsNone(notice["read_at"])
        self.write("/api/access/notifications/read", {"id": notice["id"]})
        service.handle_get(handler, "/api/access/notifications", {})
        self.assertIsNotNone(handler.result[1]["notifications"][0]["read_at"])
        with Store(self.path) as store, store.connection:
            before = len(store.connection.execute("SELECT id FROM access_notifications").fetchall())
            service.notify_published_in_transaction(store, "2026-10", [], [])
            self.assertEqual(before, len(store.connection.execute("SELECT id FROM access_notifications").fetchall()))
            after = [{"employee_id": 1, "days": {"2026-10-01": {"kind": "work", "start": "09:00", "end": "17:00"}}}]
            service.notify_published_in_transaction(store, "2026-10", [], after)
            self.assertGreater(len(store.connection.execute("SELECT id FROM access_notifications").fetchall()), before)
        with Store(self.path) as store:
            before = store.connection.execute("SELECT count(*) FROM access_notifications").fetchone()[0]
            store.connection.execute("BEGIN")
            service.notify_published_in_transaction(store, "2026-10", [], after)
            store.connection.rollback()
            self.assertEqual(store.connection.execute("SELECT count(*) FROM access_notifications").fetchone()[0], before)

    def test_inactive_employee_and_exact_public_routes(self):
        token = self.token()
        handler = Handler(self.path)
        path = "/employee-portal/" + token
        self.assertFalse(service.handle_public(handler, path + "/requests/extra", "POST"))
        self.assertFalse(service.handle_public(handler, path + "/", "GET"))
        self.assertTrue(service.handle_public(handler, path + "?other=1", "GET"))
        self.assertEqual(handler.status, 404)
        with Store(self.path) as store, store.connection:
            store.connection.execute("UPDATE employees SET active=0 WHERE id=1")
        payload = {"kind": "leave", "start_date": "2026-10-10", "end_date": "2026-10-10", "details": ""}
        self.assertEqual(self.public(token, payload)[0], 404)
        self.assertEqual(self.public(token)[0], 404)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute("SELECT count(*) FROM portal_requests").fetchone()[0], 0)
            self.assertEqual(store.connection.execute("SELECT count(*) FROM access_notifications").fetchone()[0], 0)

    def test_portal_shows_only_latest_twelve_and_safe_weekly_off(self):
        token = self.token()
        plans = {}
        for index in range(13):
            year, month = 2025 + index // 12, 1 + index % 12
            period = f"{year:04d}-{month:02d}"
            plans[period] = {"entries": [{"employee_id": 1, "days": {
                period + "-01": {"kind": "weekly_off", "note": "PRIVATE"},
                period + "-02": {"kind": "sick_leave", "note": "MEDICAL"}}}]}
        with Store(self.path) as store, store.connection:
            store._write_setting("published_plans", plans)
        page = self.public(token)[1]
        self.assertNotIn("2025-01-01", page)
        self.assertIn("2026-01-01", page)
        published_schedule = page.split("<h2>Yayınlanan programım</h2>", 1)[1].split("</table>", 1)[0]
        schedule_rows = published_schedule.split("<tbody>", 1)[1]
        self.assertEqual(schedule_rows.count("<tr>"), 12)
        self.assertEqual(schedule_rows.count("Hafta tatili"), 12)
        self.assertNotIn("PRIVATE", page)
        self.assertNotIn("MEDICAL", page)

    def test_public_portal_requires_revision_specific_read_confirmation(self):
        token = self.token()
        revision = "a" * 32
        with Store(self.path) as store, store.connection:
            store._write_setting("published_plans", {"2026-10": {
                "source_revision": revision,
                "entries": [{"employee_id": 1, "section": "MARKET", "days": {
                    "2026-10-12": {"kind": "work", "start": "09:00", "end": "17:00"}}}],
                "changes": [
                    {"employee_id": 1, "date": "2026-10-12", "section": "MARKET",
                     "before": "08:00–16:00", "after": "09:00–17:00"},
                    {"employee_id": 2, "date": "2026-10-12", "section": "SECRET",
                     "before": "PRIVATE", "after": "PRIVATE"},
                ],
            }})
        status, page = self.public(token)
        self.assertEqual(status, 200)
        self.assertIn("<th>Önceki vardiya</th>", page)
        self.assertIn("<th>Yeni yayınlanan vardiya</th>", page)
        self.assertIn("08:00–16:00", page)
        self.assertIn("09:00–17:00", page)
        self.assertIn("Bu yayın sürümünü okudum", page)
        self.assertNotIn("SECRET", page)
        with Store(self.path) as store:
            status = service._plan_version_status(store, service._token_hash(token), 1)
            self.assertEqual(status["versions"][0]["published_revision"], revision)
            self.assertEqual(status["versions"][0]["viewed_revision"], "")
            self.assertIsNotNone(status["last_seen_at"])
        csrf = re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"', page)[1]
        self.assertEqual(self.public(token, {
            "month": "2026-10", "revision": revision, "csrf": csrf,
        }, suffix="/read")[0], 303)
        with Store(self.path) as store:
            status = service._plan_version_status(store, service._token_hash(token), 1)
            self.assertEqual(status["versions"][0]["viewed_revision"], revision)
        self.assertNotIn("Bu yayın sürümünü okudum", self.public(token)[1])

    def test_published_changes_include_section_but_ignore_order_and_row_ids(self):
        day = {"kind": "work", "start": "09:00", "end": "17:00"}
        entries = [
            {"employee_id": 1, "section": "MARKET", "row_id": "a", "days": {"2026-10-01": day}},
            {"employee_id": 2, "section": "MARKET", "row_id": "b", "days": {"2026-10-01": day}},
        ]
        reordered = [{**entry, "row_id": "changed"} for entry in reversed(entries)]
        moved = [{**entry, "section": "TEMİZLİK" if entry["employee_id"] == 1 else entry["section"]}
                 for entry in reordered]
        with Store(self.path) as store, store.connection:
            service.notify_published_in_transaction(store, "2026-10", entries, reordered)
            self.assertEqual(store.connection.execute("SELECT count(*) FROM access_notifications").fetchone()[0], 0)
            service.notify_published_in_transaction(store, "2026-10", entries, moved)
            self.assertGreater(store.connection.execute("SELECT count(*) FROM access_notifications").fetchone()[0], 0)

    def test_portal_correction_rechecks_revoked_token_under_write_lock(self):
        import attendance_corrections

        with Store(self.path) as store:
            employee_id = store.people()[0]["id"]
            store.save_attendance_month(
                "2026-10", {"2026-10-12": {str(employee_id): "X"}}, {}, "",
                roster={"added": [employee_id], "removed": [], "order": [employee_id]},
            )
        token = self.token(employee_id)
        original_create = attendance_corrections.create

        def revoke_before_create(handler, store, payload, authorize=None):
            with Store(self.path) as other, other.connection:
                other.connection.execute(
                    "UPDATE portal_tokens SET revoked_at=1 WHERE token_hash=?", (service._token_hash(token),)
                )
            return original_create(handler, store, payload, authorize=authorize)

        with patch.object(attendance_corrections, "create", side_effect=revoke_before_create) as create:
            status, page = self.public(
                token, {"date": "2026-10-12", "code": "R", "reason": "Kaynak kontrolü"},
                suffix="/attendance-corrections")
        create.assert_called_once()
        self.assertEqual(status, 404)
        self.assertNotIn("yöneticiye iletildi", page)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT count(*) FROM attendance_corrections WHERE employee_id=?", (employee_id,)
            ).fetchone()[0], 0)

    def test_portal_correction_backup_failure_leaves_no_request(self):
        with Store(self.path) as store:
            employee_id = store.people()[0]["id"]
            store.save_attendance_month(
                "2026-10", {"2026-10-12": {str(employee_id): "X"}}, {}, "",
                roster={"added": [employee_id], "removed": [], "order": [employee_id]},
            )
        token = self.token(employee_id)
        with patch.object(Store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            with self.assertRaisesRegex(OSError, "yedek hatası"):
                self.public(token, {"date": "2026-10-12", "code": "R", "reason": "Kaynak kontrolü"},
                            suffix="/attendance-corrections")
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT count(*) FROM attendance_corrections WHERE employee_id=?", (employee_id,)
            ).fetchone()[0], 0)

    def test_portal_attendance_correction_is_self_scoped_and_changes_only_after_manager_approval(self):
        import attendance_corrections

        with Store(self.path) as store:
            people = store.people()
            employee_id, other_id = people[0]["id"], people[1]["id"]
            day, month = "2026-10-12", "2026-10"
            original = {day: {str(employee_id): "X", str(other_id): "H"}}
            store.save_attendance_month(
                month, original, {}, "", roster={
                    "added": [employee_id, other_id], "removed": [], "order": [employee_id, other_id],
                },
            )

        token = self.token(employee_id)
        status, page = self.public(token)
        self.assertEqual(status, 200)
        self.assertIn(f'action="/employee-portal/{token}/attendance-corrections"', page)
        self.assertIn("Yönetici kaynakları inceleyip onaylamadan puantaj değişmez", page)

        with patch.object(Store, "_backup_before_change", autospec=True,
                          side_effect=Store._backup_before_change) as backup:
            status, page = self.public(
                token, {"date": day, "code": "R", "reason": "Kaynak kayıtla eşleşti"},
                suffix="/attendance-corrections",
            )
        backup.assert_called_once()
        self.assertEqual(status, 200)
        self.assertIn("yöneticiye iletildi", page)
        self.assertIn("R · Kaynak kayıtla eşleşti · Yönetici incelemesi bekleniyor", page)

        with Store(self.path) as store:
            pending = store.connection.execute(
                "SELECT * FROM attendance_corrections WHERE month=? AND employee_id=?",
                (month, employee_id),
            ).fetchone()
            self.assertIsNotNone(pending)
            self.assertEqual(pending["requested_by"], f"Personel portalı #{employee_id}")
            self.assertEqual(pending["status"], "pending")
            self.assertEqual(store.attendance_month(month)["overrides"], original)
            self.assertEqual(
                store.connection.execute("SELECT count(*) FROM attendance_corrections WHERE employee_id=?",
                                         (other_id,)).fetchone()[0],
                0,
            )
            preview = attendance_corrections.evidence(Handler(self.path), store, month, day, employee_id)
            self.assertEqual(preview["code"], "X")
            self.assertEqual(preview["fingerprint"], pending["evidence"])
            manager = Handler(self.path)
            store.actor = "Admin"
            result = attendance_corrections.decide(
                manager, store, {"month": month, "id": pending["id"], "approve": True},
            )
            self.assertEqual(result["status"], "approved")

        with Store(self.path) as store:
            saved = store.attendance_month(month)["overrides"]
            self.assertEqual(saved, {day: {str(employee_id): "R", str(other_id): "H"}})
        self.assertIn("Yönetici onayladı", self.public(token)[1])

        status, page = self.public(
            token, {"date": day, "code": "S", "reason": "Başka gün", "employee_id": str(other_id)},
            suffix="/attendance-corrections",
        )
        self.assertIn("alanları geçersiz", page)
        with Store(self.path) as store:
            self.assertEqual(store.connection.execute(
                "SELECT count(*) FROM attendance_corrections WHERE employee_id=?", (other_id,),
            ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
