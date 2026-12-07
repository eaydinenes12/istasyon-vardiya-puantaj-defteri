import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import workspace_tools


class BranchRegistrySafetyTests(unittest.TestCase):
    def test_missing_registry_can_be_created(self):
        with tempfile.TemporaryDirectory() as directory:
            data_path = Path(directory) / workspace_tools.DATA_FILE_NAME
            result = workspace_tools.change_branches(data_path, {"action": "add", "name": "Sentetik"})
            self.assertTrue(any(branch["name"] == "Sentetik" for branch in result["branches"]))

    def test_corrupt_or_unreadable_registry_is_not_replaced(self):
        cases = [
            b"{broken",
            b"{}",
            json.dumps({"active": "ana", "branches": [{"id": "ana", "name": "Ana"}, None]}).encode(),
            json.dumps({"active": "missing", "branches": [{"id": "ana", "name": "Ana"}]}).encode(),
            json.dumps({"active": "ana", "branches": [{"id": "ana", "name": "Ana"}], "extra": 1}).encode(),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / workspace_tools.BRANCH_FILE
            for content in cases:
                with self.subTest(content=content):
                    path.write_bytes(content)
                    with self.assertRaisesRegex(ValueError, "kayıtlar değiştirilmedi"):
                        workspace_tools.change_branches(root / workspace_tools.DATA_FILE_NAME,
                                                        {"action": "add", "name": "Sentetik"})
                    self.assertEqual(path.read_bytes(), content)
            original = b'{"active":"ana","branches":[{"id":"ana","name":"Ana"}]}'
            path.write_bytes(original)
            with patch.object(Path, "read_text", side_effect=PermissionError("test")):
                with self.assertRaisesRegex(ValueError, "kayıtlar değiştirilmedi"):
                    workspace_tools.change_branches(root / workspace_tools.DATA_FILE_NAME,
                                                    {"action": "add", "name": "Sentetik"})
            self.assertEqual(path.read_bytes(), original)
