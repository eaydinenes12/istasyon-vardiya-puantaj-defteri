from __future__ import annotations

import argparse
import hashlib
import json
import math
import tempfile
from pathlib import Path


_COLUMN_FIELDS = {"name", "type", "notnull", "default", "pk"}
_OBJECT_FIELDS = {"type", "name", "table", "sql"}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def unique_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Şema bildiriminde yinelenen JSON anahtarı var: {key}")
        result[key] = value
    return result


def inventory_from_connection(connection) -> dict:
    schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    tables = {}
    table_names = [
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    for table in table_names:
        quoted = table.replace('"', '""')
        columns = connection.execute(f'PRAGMA table_info("{quoted}")').fetchall()
        tables[table] = [
            {
                "name": row[1],
                "type": row[2] or "",
                "notnull": int(row[3]),
                "default": row[4],
                "pk": int(row[5]),
            }
            for row in columns
        ]
    objects = [
        {"type": row[0], "name": row[1], "table": row[2], "sql": row[3]}
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE type IN ('index','trigger','view') AND sql IS NOT NULL ORDER BY type,name"
        )
    ]
    return {"schema_version": schema_version, "tables": tables, "objects": objects}


def validate_inventory(inventory: object) -> bool:
    if not isinstance(inventory, dict) or set(inventory) != {"schema_version", "tables", "objects"}:
        return False
    version = inventory["schema_version"]
    tables = inventory["tables"]
    objects = inventory["objects"]
    if type(version) is not int or version < 0 or not isinstance(tables, dict) or len(tables) > 1000:
        return False
    table_names = set()
    for table, columns in tables.items():
        if not isinstance(table, str) or not table or len(table) > 255 \
                or not isinstance(columns, list) or len(columns) > 500:
            return False
        table_name = table.translate(_ASCII_LOWER)
        if table_name in table_names:
            return False
        table_names.add(table_name)
        column_names = set()
        for column in columns:
            if not isinstance(column, dict) or set(column) != _COLUMN_FIELDS \
                    or not isinstance(column["name"], str) or not column["name"] \
                    or len(column["name"]) > 255 or not isinstance(column["type"], str) \
                    or len(column["type"]) > 255 or type(column["notnull"]) is not int \
                    or column["notnull"] not in (0, 1) or type(column["pk"]) is not int \
                    or column["pk"] < 0:
                return False
            default = column["default"]
            if default is not None and not isinstance(default, (str, int, float)):
                return False
            if isinstance(default, float) and not math.isfinite(default):
                return False
            column_name = column["name"].translate(_ASCII_LOWER)
            if column_name in column_names:
                return False
            column_names.add(column_name)
    if not isinstance(objects, list) or len(objects) > 5000:
        return False
    object_keys = set()
    for item in objects:
        if not isinstance(item, dict) or set(item) != _OBJECT_FIELDS \
                or not isinstance(item["type"], str) \
                or item["type"] not in {"index", "trigger", "view"} \
                or any(not isinstance(item[key], str) or len(item[key]) > 20000
                       for key in ("name", "table", "sql")):
            return False
        key = (item["type"], item["name"].translate(_ASCII_LOWER))
        if not item["name"] or not item["table"] or not item["sql"] or key in object_keys:
            return False
        object_keys.add(key)
    return True


def preview_changes(current: dict, target: dict) -> dict:
    if not validate_inventory(current) or not validate_inventory(target):
        raise ValueError("Şema envanteri geçersiz; önizleme hazırlanmadı.")
    current_tables = {name.translate(_ASCII_LOWER): (name, columns)
                      for name, columns in current["tables"].items()}
    target_tables = {name.translate(_ASCII_LOWER): (name, columns)
                     for name, columns in target["tables"].items()}
    added_tables = sorted(target_tables[key][0] for key in set(target_tables) - set(current_tables))
    added_columns = []
    changed_columns = []
    columns_not_in_target = []
    for key in sorted(set(current_tables) & set(target_tables)):
        current_name, current_columns = current_tables[key]
        target_name, target_columns = target_tables[key]
        before = {column["name"].translate(_ASCII_LOWER): column for column in current_columns}
        after = {column["name"].translate(_ASCII_LOWER): column for column in target_columns}
        additions = sorted(after[name]["name"] for name in set(after) - set(before))
        if additions:
            added_columns.append({"table": target_name, "columns": additions})
        changed = sorted(
            after[name]["name"] for name in set(before) & set(after)
            if any(before[name][field] != after[name][field] for field in _COLUMN_FIELDS - {"name"})
        )
        if changed:
            changed_columns.append({"table": target_name, "columns": changed})
        missing = sorted(before[name]["name"] for name in set(before) - set(after))
        if missing:
            columns_not_in_target.append({"table": current_name, "columns": missing})

    before_objects = {(item["type"], item["name"].translate(_ASCII_LOWER)): item
                      for item in current["objects"]}
    after_objects = {(item["type"], item["name"].translate(_ASCII_LOWER)): item
                     for item in target["objects"]}
    added_objects = [
        after_objects[key] for key in sorted(set(after_objects) - set(before_objects))
    ]
    changed_objects = [
        after_objects[key] for key in sorted(set(after_objects) & set(before_objects))
        if before_objects[key] != after_objects[key]
    ]
    return {
        "database_schema": current["schema_version"],
        "target_schema": target["schema_version"],
        "added_tables": added_tables,
        "added_columns": added_columns,
        "changed_columns": changed_columns,
        "columns_not_in_target": columns_not_in_target,
        "added_objects": added_objects,
        "changed_objects": changed_objects,
        "tables_not_in_target": sorted(current_tables[key][0] for key in set(current_tables) - set(target_tables)),
        "read_only": True,
        "notice": (
            "Önizleme aday EXE'ye eşlenmiş şema envanterini karşılaştırır; "
            "veri satırları okunmaz veya değiştirilmez. Envanterde olmayan nesneler "
            "silinme olarak yorumlanmaz."
        ),
    }


def write_manifest(executable: str | Path, minimum_schema: int = 0) -> dict:
    from storage import SCHEMA_VERSION, Store

    executable = Path(executable).expanduser().resolve()
    if not executable.is_file():
        raise ValueError("EXE dosyası bulunamadı.")
    if type(minimum_schema) is not int or minimum_schema < 0 or minimum_schema > SCHEMA_VERSION:
        raise ValueError("Asgari veritabanı şeması geçersiz.")
    with tempfile.TemporaryDirectory(prefix="vardiya-schema-manifest-") as folder:
        with Store(Path(folder) / "schema.sqlite3") as store:
            inventory = inventory_from_connection(store.connection)
    if inventory["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Şema envanteri beklenen uygulama sürümüyle eşleşmiyor.")
    digest = hashlib.sha256()
    with executable.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    compatibility = {
        "format": "vardiya-schema-compatibility",
        "version": 1,
        "executable_sha256": digest.hexdigest(),
        "minimum_schema": minimum_schema,
        "maximum_schema": SCHEMA_VERSION,
    }
    if not validate_inventory(inventory):
        raise ValueError("EXE için şema envanteri doğrulanamadı.")
    inventory_manifest = {
        "format": "vardiya-schema-inventory",
        "version": 1,
        "executable_sha256": digest.hexdigest(),
        "schema_inventory": inventory,
    }
    _write_json_atomically(Path(f"{executable}.schema.json"), compatibility)
    _write_json_atomically(Path(f"{executable}.schema-inventory.json"), inventory_manifest)
    return {"compatibility": compatibility, "inventory": inventory_manifest}


def _write_json_atomically(path: Path, payload: dict) -> None:
    temporary_path = path.with_name(path.name + ".tmp")
    try:
        temporary_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an EXE schema compatibility manifest.")
    parser.add_argument("executable", type=Path)
    parser.add_argument("--minimum-schema", type=int, default=0)
    args = parser.parse_args()
    manifests = write_manifest(args.executable, args.minimum_schema)
    manifest = manifests["compatibility"]
    print(json.dumps({
        "executable_sha256": manifest["executable_sha256"],
        "schema_range": [manifest["minimum_schema"], manifest["maximum_schema"]],
        "schema_inventory_objects": len(manifests["inventory"]["schema_inventory"]["tables"]),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
