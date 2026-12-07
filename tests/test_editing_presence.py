import unittest

import access
from schedule_collaboration import EditingPresence


class EditingPresenceTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.presence = EditingPresence(clock=lambda: self.now)
        self.records = [
            {"username": "Yönetici", "role": "admin", "salt": "a", "hash": "a"},
            {"username": "İkinci", "role": "admin", "salt": "b", "hash": "b"},
            {"username": "İzleyici", "role": "viewer", "salt": "c", "hash": "c"},
        ]
        self.sessions = {str(i): {"username": record["username"], "_account_guard": access.account_guard(record)}
                         for i, record in enumerate(self.records)}

    def update(self, index, kind="schedule", month="2026-10", editing=False, client=None):
        return self.presence.update(
            str(index), self.records[index], self.sessions, self.records, kind,
            {"client": client or str(index) * 32, "month": month, "editing": editing},
        )

    def test_scoped_live_notices_expire_and_do_not_disclose_names_to_viewer(self):
        self.update(1, editing=True)
        self.assertEqual(self.update(0)["names"], ["İkinci"])
        self.assertEqual(self.update(0, month="2026-11")["count"], 0)
        self.assertEqual(self.update(0, kind="attendance")["count"], 0)
        viewer = self.update(2)
        self.assertEqual((viewer["count"], viewer["names"]), (1, []))
        with self.assertRaises(PermissionError):
            self.update(2, editing=True)
        self.now = 45.0
        self.assertEqual(self.update(0)["count"], 0)

    def test_logout_permission_changes_and_bad_inputs_fail_closed(self):
        self.update(1, editing=True)
        self.sessions.pop("1")
        self.assertEqual(self.update(0)["count"], 0)
        with self.assertRaises(PermissionError):
            self.update(1, editing=True)
        with self.assertRaises(ValueError):
            self.update(0, client="invalid")
        self.assertFalse(self.presence.update(
            "", None, {}, [], "schedule", {"client": "a" * 32, "month": "2026-10", "editing": False}
        )["available"])

    def test_demoted_user_cannot_see_names_with_stale_request_identity(self):
        self.update(1, editing=True)
        stale_user = dict(self.records[0])
        self.records[0]["role"] = "viewer"
        result = self.presence.update("0", stale_user, self.sessions, self.records, "schedule",
            {"client": "0" * 32, "month": "2026-10", "editing": False})
        self.assertEqual((result["count"], result["names"]), (1, []))

