import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import schema_manifest
from storage import SCHEMA_VERSION, Store


class SchemaManifestTests(unittest.TestCase):
    def test_inventory_diff_reports_additions_and_preserves_unmapped_tables(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "schema.sqlite3"
            with Store(path) as store:
                before = schema_manifest.inventory_from_connection(store.connection)
                store.connection.execute(
                    "CREATE TABLE future_feature (id INTEGER PRIMARY KEY, label TEXT NOT NULL)"
                )
                store.connection.execute("CREATE INDEX future_feature_label ON future_feature(label)")
                after = schema_manifest.inventory_from_connection(store.connection)

            preview = schema_manifest.preview_changes(before, after)
            self.assertEqual(preview["database_schema"], SCHEMA_VERSION)
            self.assertEqual(preview["target_schema"], SCHEMA_VERSION)
            self.assertEqual(preview["added_tables"], ["future_feature"])
            self.assertEqual(
                [(item["type"], item["name"]) for item in preview["added_objects"]],
                [("index", "future_feature_label")],
            )
            self.assertTrue(preview["read_only"])

    def test_inventory_diff_matches_sqlite_names_case_insensitively(self):
        column = {"name": "ID", "type": "INTEGER", "notnull": 0, "default": None, "pk": 1}
        index = {"type": "index", "name": "IDX", "table": "Items", "sql": "CREATE INDEX IDX ON Items(ID)"}
        before = {"schema_version": 1, "tables": {"Items": [
            column, dict(column, name="Removed", pk=0), dict(column, name="Amount", pk=0)
        ]}, "objects": [index]}
        after = {
            "schema_version": 2,
            "tables": {"items": [dict(column, name="id"),
                                  dict(column, name="Added", pk=0),
                                  dict(column, name="amount", pk=0, type="REAL")]},
            "objects": [dict(index, name="idx", table="items",
                             sql="CREATE INDEX idx ON items(id)")],
        }
        preview = schema_manifest.preview_changes(before, after)
        self.assertEqual(preview["added_tables"], [])
        self.assertEqual(preview["tables_not_in_target"], [])
        self.assertEqual(preview["added_columns"], [{"table": "items", "columns": ["Added"]}])
        self.assertEqual(preview["changed_columns"], [{"table": "items", "columns": ["amount"]}])
        self.assertEqual(preview["columns_not_in_target"], [{"table": "Items", "columns": ["Removed"]}])
        self.assertEqual(preview["added_objects"], [])
        self.assertEqual([item["name"] for item in preview["changed_objects"]], ["idx"])

    def test_inventory_diff_with_real_sqlite_case_variants(self):
        with sqlite3.connect(":memory:") as first, sqlite3.connect(":memory:") as second:
            first.execute('CREATE TABLE "Items" ("ID" INTEGER PRIMARY KEY)')
            second.execute('CREATE TABLE "items" ("id" INTEGER PRIMARY KEY, "value" TEXT)')
            preview = schema_manifest.preview_changes(
                schema_manifest.inventory_from_connection(first),
                schema_manifest.inventory_from_connection(second),
            )
        self.assertEqual(preview["added_tables"], [])
        self.assertEqual(preview["tables_not_in_target"], [])
        self.assertEqual(preview["added_columns"], [{"table": "items", "columns": ["value"]}])
        self.assertEqual(preview["changed_columns"], [])
        self.assertEqual(preview["columns_not_in_target"], [])

    def test_inventory_diff_does_not_casefold_non_ascii_sqlite_identifiers(self):
        with sqlite3.connect(":memory:") as first, sqlite3.connect(":memory:") as second:
            first.execute('CREATE TABLE "İsim" (id INTEGER)')
            second.execute('CREATE TABLE "isim" (id INTEGER)')
            preview = schema_manifest.preview_changes(
                schema_manifest.inventory_from_connection(first),
                schema_manifest.inventory_from_connection(second),
            )
        self.assertEqual(preview["added_tables"], ["isim"])
        self.assertEqual(preview["tables_not_in_target"], ["İsim"])

    def test_generated_manifest_contains_hash_and_valid_schema_inventory(self):
        with tempfile.TemporaryDirectory() as folder:
            executable = Path(folder) / "VardiyaPuantaj.exe"
            executable.write_bytes(b"synthetic executable")
            manifests = schema_manifest.write_manifest(executable)
            manifest = manifests["compatibility"]
            inventory_manifest = manifests["inventory"]

            self.assertEqual(manifest["version"], 1)
            self.assertEqual(manifest["maximum_schema"], SCHEMA_VERSION)
            self.assertTrue(schema_manifest.validate_inventory(inventory_manifest["schema_inventory"]))
            from server import ScheduleRequestHandler
            validated = ScheduleRequestHandler._read_update_schema_manifest(executable)
            self.assertEqual(validated, manifest)
            self.assertEqual(
                ScheduleRequestHandler._read_update_schema_inventory(executable),
                inventory_manifest["schema_inventory"],
            )

    def test_inventory_validator_rejects_malformed_object_types(self):
        valid = {
            "schema_version": 1,
            "tables": {},
            "objects": [{"type": [], "name": "idx", "table": "items", "sql": "CREATE INDEX"}],
        }
        self.assertFalse(schema_manifest.validate_inventory(valid))

    def test_compatibility_manifest_rejects_duplicate_json_keys(self):
        from server import ScheduleRequestHandler
        with tempfile.TemporaryDirectory() as folder:
            executable = Path(folder) / "VardiyaPuantaj.exe"
            executable.write_bytes(b"synthetic executable")
            manifests = schema_manifest.write_manifest(executable)
            serialized = json.dumps(manifests["compatibility"])
            path = Path(f"{executable}.schema.json")
            path.write_text(serialized.replace('"maximum_schema":', '"maximum_schema": 0, "maximum_schema":', 1),
                            encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "yinelenen JSON anahtarı"):
                ScheduleRequestHandler._read_update_schema_manifest(executable)

    def test_inventory_diff_rejects_ambiguous_duplicate_names(self):
        column = {"name": "id", "type": "INTEGER", "notnull": 0, "default": None, "pk": 1}
        index = {"type": "index", "name": "idx", "table": "items", "sql": "CREATE INDEX idx ON items(id)"}
        valid = {"schema_version": 1, "tables": {"items": [column]}, "objects": [index]}
        duplicate_columns = {"schema_version": 1, "tables": {"items": [column, dict(column)]}, "objects": []}
        duplicate_indexes = {"schema_version": 1, "tables": {}, "objects": [index, dict(index)]}
        case_duplicate_columns = {"schema_version": 1, "tables": {"items": [column, dict(column, name="ID")]}, "objects": []}
        case_duplicate_indexes = {"schema_version": 1, "tables": {}, "objects": [index, dict(index, name="IDX")]}
        case_duplicate_tables = {"schema_version": 1, "tables": {"items": [column], "ITEMS": [column]}, "objects": []}
        self.assertTrue(schema_manifest.validate_inventory(valid))
        for invalid in (duplicate_columns, duplicate_indexes, case_duplicate_columns, case_duplicate_indexes, case_duplicate_tables):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "envanteri geçersiz"):
                    schema_manifest.preview_changes(valid, invalid)


if __name__ == "__main__":
    unittest.main()
