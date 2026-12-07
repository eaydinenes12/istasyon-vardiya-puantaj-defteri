"""Kullanıcıya özel personel listeleri ve eşzamanlı düzenleme koruması."""
from __future__ import annotations

import hashlib
import json
import re
import secrets

from access import account_guard
import ui_settings

PREFIX = "personnel_view_scope_"


def _account(store):
    records = store._user_records()
    if not records:
        if store.actor is not None:
            raise ValueError("Kullanıcı oturumu artık geçerli değil; kayıt değiştirilmedi.")
        return records, None
    actor = store.actor
    record = next((item for item in records if isinstance(actor, str)
                   and item["username"].casefold() == actor.casefold()), None)
    if record is None:
        raise ValueError("Kişisel liste için geçerli bir kullanıcı oturumu gerekir.")
    guard = getattr(store, "personnel_view_guard", None)
    if not isinstance(guard, str) or not secrets.compare_digest(guard, account_guard(record)):
        raise ValueError("Kullanıcı hesabı değişti; tekrar oturum açın.")
    permissions = record.get("permissions")
    if record.get("role") != "admin" and not (
        record.get("role") == "operator" and isinstance(permissions, list)
        and all(isinstance(item, str) for item in permissions) and "documents" in permissions
    ):
        raise ValueError("Personel listesi yetkisi artık bulunmuyor.")
    return records, record


def _scope(record):
    if record is None:
        return "local"
    value = record.get("personnel_view_scope")
    if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value)):
        raise ValueError("Kişisel liste kimliği bozuk; kayıt değiştirilmedi.")
    return value


def _revision(views):
    encoded = json.dumps(views, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load(store, record):
    scope = _scope(record)
    row = store.connection.execute("SELECT payload FROM app_settings WHERE name=?", (PREFIX + scope,)).fetchone() if scope else None
    if row:
        raw = json.loads(row["payload"])
    elif record is not None and scope:
        raise ValueError("Kişisel liste kaydı bulunamadı; kayıt değiştirilmedi.")
    else:
        raw = ui_settings.load(store)["personnel_views"]
    views = ui_settings.normalize({"personnel_views": raw})["personnel_views"]
    return {"views": views, "revision": _revision(views)}


def load(store):
    _, record = _account(store)
    return _load(store, record)


def save(store, payload):
    if not isinstance(payload, dict) or set(payload) != {"views", "revision"}:
        raise ValueError("Kişisel liste isteği geçersiz.")
    if not isinstance(payload["revision"], str) or not re.fullmatch(r"[a-f0-9]{64}", payload["revision"]):
        raise ValueError("Kişisel liste sürümü geçersiz; listeyi yeniden açın.")
    views = ui_settings.normalize({"personnel_views": payload["views"]})["personnel_views"]
    with store.connection:
        store.connection.execute("BEGIN IMMEDIATE")
        records, record = _account(store)
        if not secrets.compare_digest(_load(store, record)["revision"], payload["revision"]):
            raise ValueError("Kayıtlı listeler değişti; listeleri yenileyip işlemi tekrar edin.")
        scope = _scope(record)
        if record is not None and scope is None:
            scope = secrets.token_hex(16)
            record["personnel_view_scope"] = scope
            store._write_setting("users", records)
        store._write_setting(PREFIX + scope, views)
    return {"views": views, "revision": _revision(views)}
