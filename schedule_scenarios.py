"""Durable, manager-reviewed schedule scenarios; never writes the live plan."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import Any

import scheduling


def _key(month: str) -> str:
    return f"schedule_scenarios:{scheduling.validate_month(month)}"


def _items(store, month: str) -> list[dict[str, Any]]:
    try:
        value = store._setting(_key(month), [])
    except json.JSONDecodeError as error:
        raise ValueError("Kaydedilmiş senaryolar okunamıyor; mevcut kayıt korunuyor.") from error
    if not isinstance(value, list) or len(value) > 20 or any(
        not isinstance(item, dict)
        or not isinstance(item.get("id"), str)
        or not isinstance(item.get("name"), str)
        or not isinstance(item.get("created_at"), str)
        or not isinstance(item.get("entries"), list)
        or any(
            not isinstance(row, dict)
            or not isinstance(row.get("row_id"), str)
            or not isinstance(row.get("days", {}), dict)
            or any(not isinstance(day, dict) for day in row.get("days", {}).values())
            for row in item["entries"]
        )
        for item in value
    ):
        raise ValueError("Kaydedilmiş senaryolar okunamıyor; mevcut kayıt korunuyor.")
    return value


def list_scenarios(store, month: str) -> list[dict[str, Any]]:
    return _items(store, month)


def create_scenario(store, payload: Any, authorize=None) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != {"month", "name", "entries"}:
        raise ValueError("Senaryo bilgileri geçersiz.")
    month = scheduling.validate_month(payload["month"])
    name = payload["name"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
        raise ValueError("Senaryo adı 1-60 karakter olmalıdır.")
    connection = store.connection
    if authorize:
        authorize()
    store._backup_before_change()
    connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        items = _items(store, month)
        if len(items) >= 20:
            raise ValueError("Bu ay için en fazla 20 kalıcı senaryo saklanabilir.")
        scheduling.normalize_schedule_entries(month, payload["entries"], store.people())
        item = {
            "id": secrets.token_hex(16),
            "name": name.strip(),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "entries": payload["entries"],
        }
        store._write_setting(_key(month), [*items, item])
        store.record_change("schedule.scenario.create", f"{month} için alternatif senaryo kaydedildi",
                            {"month": month, "scenario_id": item["id"],
                             "previous_rows": None, "rows": len(item["entries"])})
        connection.commit()
        return item
    except Exception:
        connection.rollback()
        raise


def delete_scenario(store, payload: Any, authorize=None) -> None:
    if not isinstance(payload, dict) or set(payload) != {"month", "id"}:
        raise ValueError("Senaryo silme bilgisi geçersiz.")
    month = scheduling.validate_month(payload["month"])
    scenario_id = payload["id"]
    if not isinstance(scenario_id, str) or len(scenario_id) != 32:
        raise ValueError("Senaryo kimliği geçersiz.")
    connection = store.connection
    if authorize:
        authorize()
    store._backup_before_change()
    connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        items = _items(store, month)
        remaining = [item for item in items if item["id"] != scenario_id]
        if len(remaining) != len(items) - 1:
            raise ValueError("Senaryo bulunamadı veya kimliği yineleniyor.")
        deleted = next(item for item in items if item["id"] == scenario_id)
        store._write_setting(_key(month), remaining)
        store.record_change("schedule.scenario.delete", f"{month} için alternatif senaryo silindi",
                            {"month": month, "scenario_id": scenario_id,
                             "previous_rows": len(deleted["entries"]), "rows": None})
        connection.commit()
    except Exception:
        connection.rollback()
        raise
