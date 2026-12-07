import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import attendance_period_reviews as reviews
import data_continuity
import operations
import scheduling
from server import ScheduleRequestHandler
from storage import Store


class AttendancePeriodReviewTests(unittest.TestCase):
    month = "2026-10"

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "data.sqlite3"
        self.handler = object.__new__(ScheduleRequestHandler)
        with Store(self.path) as store:
            people = store.add_people(["Birinci personel", "İkinci personel"])
            self.first, self.second = (person["id"] for person in people)
            entries = scheduling.normalize_schedule_entries(self.month, [
                {"row_id": "first", "employee_id": self.first, "section": "MARKET",
                 "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}}},
                {"row_id": "second", "employee_id": self.second, "section": "MARKET",
                 "days": {"2026-10-12": {"kind": "work", "start": "17:00", "end": "24:00"}}},
            ], store.people())
            store.save_schedule_month(self.month, entries, "")

    def publish(self, store):
        store.connection.execute("BEGIN IMMEDIATE")
        with store.connection:
            preview = reviews.preview(self.handler, store, self.month)
            return reviews.publish(self.handler, store, {"month": self.month, "fingerprint": preview["fingerprint"]})

    def test_isolation_stale_response_and_historical_manager_decision(self):
        with Store(self.path) as store:
            published = self.publish(store)
            own = reviews.employee_publications(store, self.first)
            self.assertEqual(len(own), 1)
            self.assertEqual(own[0]["person"]["name"], "Birinci personel")
            self.assertNotIn("İkinci personel", str(own))
            with store.connection:
                store.connection.execute("BEGIN IMMEDIATE")
                reviews.respond(self.handler, store, self.first,
                    {"id": published["id"], "kind": "object", "reason": "Kod hatalı"})
            with self.assertRaisesRegex(ValueError, "daha önce"):
                with store.connection:
                    store.connection.execute("BEGIN IMMEDIATE")
                    reviews.respond(self.handler, store, self.first,
                        {"id": published["id"], "kind": "confirm", "reason": ""})
            previous = store.schedule_month(self.month)
            entries = copy.deepcopy(previous["entries"])
            entries[0]["days"]["2026-10-12"]["start"] = "09:00"
            store.save_schedule_month(self.month, entries, previous["revision"])
            with self.assertRaisesRegex(ValueError, "değişti"):
                with store.connection:
                    store.connection.execute("BEGIN IMMEDIATE")
                    reviews.respond(self.handler, store, self.second,
                        {"id": published["id"], "kind": "confirm", "reason": ""})
            newer = self.publish(store)
            with self.assertRaisesRegex(ValueError, "yeni"):
                with store.connection:
                    store.connection.execute("BEGIN IMMEDIATE")
                    reviews.respond(self.handler, store, self.second,
                        {"id": published["id"], "kind": "confirm", "reason": ""})
            with store.connection:
                store.connection.execute("BEGIN IMMEDIATE")
                reviews.decide(store, {"id": published["id"], "employee_id": self.first,
                                       "kind": "accepted", "note": "Ayrıca incelenecek"})
            old, current = reviews.publications(store)
            self.assertEqual(old["people"][0]["decision"]["note"], "Ayrıca incelenecek")
            for action, expected in (("attendance.period_review.respond", ("unanswered", "object")),
                                     ("attendance.period_review.decide", ("pending", "accepted"))):
                details = json.loads(store.connection.execute(
                    "SELECT details FROM change_history WHERE action=? ORDER BY id DESC", (action,)
                ).fetchone()[0])
                self.assertEqual((details["previous_status"], details["status"]), expected)
                self.assertNotIn("reason", details)
                self.assertNotIn("note", details)
            self.assertEqual(current["id"], newer["id"])
            self.assertIsNone(current["people"][0]["response"])
            self.assertEqual(store.schedule_month(self.month)["entries"], entries)
            self.assertEqual(store.attendance_month(self.month)["revision"], "")
            with self.assertRaisesRegex(ValueError, "pasife alın"):
                store.delete_person(self.first, force=True, confirmation=store.person_deletion_preview(self.first)["confirmation"])

    def test_decision_rejects_unsafe_person_ids_without_changing_other_records(self):
        with Store(self.path) as store:
            published = self.publish(store)
            records = reviews.publications(store)
            template = records[0]["people"][0]
            people = []
            for number in (2**53 - 1, 2**53, 2**53 + 1):
                person = copy.deepcopy(template)
                person.update({"id": number, "name": f"Sentetik {number}",
                               "response": {"kind": "confirm", "reason": "", "at": reviews._now()}})
                people.append(person)
            records[0]["people"] = people
            source = {"month": records[0]["month"], "attendance_revision": records[0]["attendance_revision"],
                      "people": [{key: value for key, value in person.items()
                                  if key not in {"response", "decision"}} for person in people]}
            records[0]["fingerprint"] = operations._fingerprint(source)
            with store.connection:
                store._write_setting(reviews.SETTING, records)
            for number in (2**53, 2**53 + 1):
                with self.assertRaisesRegex(ValueError, "güvenle okunamıyor"):
                    with store.connection:
                        store.connection.execute("BEGIN IMMEDIATE")
                        reviews.decide(store, {"id": published["id"], "employee_id": number,
                                               "kind": "accepted", "note": "Kontrol edildi"})
            self.assertTrue(all(person["decision"] is None for person in reviews.publications(store)[0]["people"]))
            with store.connection:
                store.connection.execute("BEGIN IMMEDIATE")
                reviews.decide(store, {"id": published["id"], "employee_id": 2**53 - 1,
                                       "kind": "accepted", "note": "Kontrol edildi"})
            people = reviews.publications(store)[0]["people"]
            self.assertEqual(people[0]["decision"]["kind"], "accepted")
            self.assertIsNone(people[1]["decision"])
            self.assertIsNone(people[2]["decision"])

    def test_preview_conflict_duplicate_and_atomic_history_failure(self):
        with Store(self.path) as store:
            preview = reviews.preview(self.handler, store, self.month)
            with self.assertRaisesRegex(ValueError, "değişti"):
                with store.connection:
                    store.connection.execute("BEGIN IMMEDIATE")
                    reviews.publish(self.handler, store, {"month": self.month, "fingerprint": "bad"})
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    self.publish(store)
            self.assertEqual(reviews.publications(store), [])
            published = self.publish(store)
            with self.assertRaisesRegex(ValueError, "zaten"):
                self.publish(store)
            with patch.object(store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    with store.connection:
                        store.connection.execute("BEGIN IMMEDIATE")
                        reviews.respond(self.handler, store, self.first,
                            {"id": published["id"], "kind": "confirm", "reason": ""})
            self.assertIsNone(reviews.employee_publications(store, self.first)[0]["person"]["response"])
            self.assertTrue(preview["fingerprint"])

    def test_transfer_validates_reviews_and_person_references(self):
        with Store(self.path) as store:
            self.publish(store)
            snapshot = data_continuity._snapshot(store.connection)
            data_continuity._validate_snapshot(snapshot)
            malformed = copy.deepcopy(snapshot)
            row = next(item for item in malformed["app_settings"] if item["name"] == reviews.SETTING)
            row["payload"] = '[{"id": "invalid"}]'
            with self.assertRaisesRegex(ValueError, "teyitleri okunamıyor"):
                data_continuity._validate_snapshot(malformed)
            malformed = copy.deepcopy(snapshot)
            row = next(item for item in malformed["app_settings"] if item["name"] == reviews.SETTING)
            payload = json.loads(row["payload"])
            payload[0]["people"][0]["planned_hours"] += 1
            row["payload"] = json.dumps(payload)
            with self.assertRaisesRegex(ValueError, "teyitleri okunamıyor"):
                data_continuity._validate_snapshot(malformed)
            malformed = copy.deepcopy(snapshot)
            malformed["employees"] = [item for item in malformed["employees"] if item["id"] != self.first]
            with self.assertRaises(ValueError):
                data_continuity._validate_snapshot(malformed)

    def test_public_response_reaches_real_server_and_respects_edit_lock(self):
        import http.client
        import secrets
        import select
        import threading
        from urllib.parse import urlencode
        import access_services
        import http_request_safety
        from server import create_server

        token = secrets.token_urlsafe(32)
        with Store(self.path) as store:
            item = self.publish(store)
            now = access_services._now()
            with store.connection:
                store.connection.execute("INSERT INTO portal_tokens VALUES (?,?,?,?,?)",
                    (access_services._token_hash(token), self.first, now + 3600, None, now))
        server = create_server(self.path, Path(__file__).resolve().parents[1] / "web")
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        port = server.server_port
        body = urlencode({"id": item["id"], "kind": "object", "reason": "Kod hatalı"}).encode("utf-8")

        def send(delayed_body=False):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                headers = {"Origin": f"http://127.0.0.1:{port}",
                           "Content-Type": "application/x-www-form-urlencoded"}
                if delayed_body:
                    conn.putrequest("POST", f"/employee-portal/{token}/period-review")
                    for name, value in headers.items():
                        conn.putheader(name, value)
                    conn.putheader("Content-Length", str(len(body)))
                    conn.endheaders()
                    self.assertTrue(draining.wait(5), "Sunucu reddedilen gövdeyi okumaya başlamadı.")
                    self.assertFalse(select.select([conn.sock], [], [], 0.1)[0])
                    conn.send(body)
                else:
                    conn.request("POST", f"/employee-portal/{token}/period-review", body, headers)
                response = conn.getresponse()
                return response.status, response.read().decode("utf-8")
            finally:
                conn.close()

        draining = threading.Event()
        original_discard = http_request_safety.discard_rejected_body
        def observed_discard(handler):
            draining.set()
            return original_discard(handler)

        with patch.object(server.lock, "status", return_value={"read_only": True, "holder": {}}), \
                patch.object(http_request_safety, "discard_rejected_body",
                             side_effect=observed_discard) as discard:
            self.assertEqual(send(delayed_body=True)[0], 423)
            discard.assert_called_once()
        with Store(self.path) as store:
            self.assertIsNone(reviews.publications(store)[0]["people"][0]["response"])
        status, page = send()
        self.assertEqual(status, 200, page)
        self.assertIn("Puantaj yanıtınız kaydedildi", page)
        with Store(self.path) as store:
            self.assertEqual(reviews.publications(store)[0]["people"][0]["response"]["reason"], "Kod hatalı")


if __name__ == "__main__":
    unittest.main()
