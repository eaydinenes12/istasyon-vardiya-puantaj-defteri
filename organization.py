"""Kurum adı: uygulama verisinde (app_settings) saklanan, tüm cihaz ve belgelerde ortak kimlik."""

from __future__ import annotations

from typing import Any

SETTING_NAME = "organization_identity"
MAX_NAME = 60


def clean_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Kurum adı metin olmalıdır.")
    name = " ".join(value.split())
    if len(name) > MAX_NAME or any(ord(char) < 32 for char in value if char not in "\t\n\r"):
        raise ValueError(f"Kurum adı en fazla {MAX_NAME} karakter olabilir.")
    return name


def load(store) -> dict[str, Any]:
    saved = store._setting(SETTING_NAME, None)
    name = saved.get("name", "") if isinstance(saved, dict) else ""
    return {"name": name if isinstance(name, str) else "", "configured": isinstance(saved, dict)}


def name_of(store) -> str:
    return load(store)["name"]


def save(store, payload: Any, authorize=None) -> dict[str, Any]:
    """Save the shared name. ``from_device`` only adopts a device value when nothing was ever saved."""
    if not isinstance(payload, dict) or not set(payload) <= {"name", "from_device"} or "name" not in payload:
        raise ValueError("Kurum bilgisi geçersiz.")
    from_device = payload.get("from_device", False)
    if not isinstance(from_device, bool):
        raise ValueError("Kurum bilgisi geçersiz.")
    name = clean_name(payload["name"])
    if authorize:
        authorize()
    with store.connection:
        if not store.connection.in_transaction:
            store.connection.execute("BEGIN IMMEDIATE")
        current = load(store)
        if from_device and (current["configured"] or not name):
            return {**current, "adopted": False}
        store._write_setting(SETTING_NAME, {"name": name})
        if current["name"] != name:
            store.record_change(
                "settings.organization",
                "Kurum adı bu cihazdan ortak ayara taşındı" if from_device else "Kurum adı değiştirildi",
                {"before": current["name"], "after": name},
            )
    return {"name": name, "configured": True, "adopted": from_device}
