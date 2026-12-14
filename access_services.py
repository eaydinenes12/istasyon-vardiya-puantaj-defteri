"""Yetkiler, personel bağlantıları ve yerel bildirimler.

Parent integration: initialize(connection), authorize(handler, method, path, query),
handle_get(handler, path, query), handle_write(handler, method, path),
handle_public(handler, rawpath, method), notify_published_in_transaction(store, month, before, after).
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import scheduling


def _backup_portal_change(store):
    try:
        store._backup_before_change()
    except (OSError, sqlite3.Error) as exc:
        logging.getLogger(__name__).exception("Portal veya mobil işlem için günlük yedek alınamadı")
        raise ValueError("Günlük yedek alınamadı; işlem yapılmadı.") from exc


def _begin_portal_change(store, token, employee_id):
    live = _valid_token(store.connection, token)
    if not live or live[0] != employee_id:
        raise ValueError("Personel bağlantısı artık geçerli değil.")
    _backup_portal_change(store)
    store.connection.execute("BEGIN IMMEDIATE")
    live = _valid_token(store.connection, token)
    if not live or live[0] != employee_id:
        raise ValueError("Personel bağlantısı artık geçerli değil.")


PERMISSIONS = {
    "schedule.read": "Vardiya görüntüleme",
    "schedule.write": "Vardiya düzenleme",
    "attendance.read": "Puantaj görüntüleme",
    "attendance.write": "Puantaj düzenleme",
    "portal.manage": "Personel bağlantıları ve duyuruları",
    "portal.review": "Personel taleplerini inceleme",
    "notifications.read": "Bildirimler",
    "backup": "Yedekler",
    "payroll": "Bordro ve ücret",
    "documents": "Belgeler ve kişisel kayıtlar",
    "export": "Dışa aktarma",
    "share": "Paylaşma",
}
PERMISSION_EFFECTS = {
    "schedule.read": {
        "pages": ["Vardiya tablosu", "Güvenli vardiya kontrolleri"],
        "fields": ["Personel adı, bölüm, vardiya türü ve saatleri"],
        "actions": [], "outputs": [],
    },
    "schedule.write": {
        "pages": [], "fields": [],
        "actions": ["Vardiya planını düzenleme ve kaydetme"], "outputs": [],
    },
    "attendance.read": {
        "pages": ["Puantaj tablosu", "Güvenli puantaj kontrolleri"],
        "fields": ["Seçili dönemin puantaj kodları ve güvenli özetleri"],
        "actions": [], "outputs": [],
    },
    "attendance.write": {
        "pages": [], "fields": [],
        "actions": ["Puantaj kayıtlarını düzenleme ve kaydetme"], "outputs": [],
    },
    "portal.manage": {
        "pages": ["Personel bağlantıları", "Personel portalı duyuruları"],
        "fields": ["Bağlı personel, bitiş zamanı ve iptal durumu (bağlantı kodu değil)",
                   "Duyuru hedefi, metni, bitişi ve iptal durumu"],
        "actions": ["Süreli personel bağlantısı oluşturma ve iptal etme",
                    "Personel portalı duyurusu yayımlama ve iptal etme"], "outputs": [],
    },
    "portal.review": {
        "pages": ["Personel talepleri"],
        "fields": ["Talep sahibi, türü, tarihleri ve kullanıcının yazdığı açıklama"],
        "actions": ["Talebi kabul etme veya reddetme"], "outputs": [],
    },
    "notifications.read": {
        "pages": ["Bildirimler"], "fields": ["Kullanıcıya ait bildirim ve okundu durumu"],
        "actions": ["Bildirimi okundu işaretleme"], "outputs": [],
    },
    "backup": {
        "pages": ["Yedekleme ve geri yükleme"],
        "fields": ["Yedeklerin kapsamı ve seçilen dönem karşılaştırması"],
        "actions": ["Yedek oluşturma, doğrulama ve seçili dönem kurtarma"], "outputs": [],
    },
    "payroll": {
        "pages": ["Bordro ve ücret"],
        "fields": ["Ücret, bordro kodu ve ücret hesap ayrıntıları"],
        "actions": [], "outputs": ["Bordro ve ücret çıktıları"],
    },
    "documents": {
        "pages": ["Personel kartları, belgeler ve arşiv"],
        "fields": ["Personel notları, profil bilgileri ve belge içerikleri"],
        "actions": ["Belge ve kişisel kayıtları görüntüleme"], "outputs": ["Belge önizlemeleri"],
    },
    "export": {
        "pages": ["Dışa aktarma ve çıktı önizlemesi"],
        "fields": ["Seçilen dışa aktarma içeriği"],
        "actions": [], "outputs": ["Kullanıcının seçtiği dışa aktarma dosyaları"],
    },
    "share": {
        "pages": ["E-posta taslağı ve otomatik gönderim", "WhatsApp paylaşımı"],
        "fields": ["Alıcı adresleri, SMTP ayarları ve gönderim geçmişi"],
        "actions": ["E-posta planı yönetme ve gönderimi başlatma"], "outputs": ["E-posta ve paylaşılan çıktılar"],
    },
}
SENSITIVE = {"backup", "payroll", "documents", "export", "share", "portal.manage"}

# Exact routes only: unknown endpoints are denied to non-admins.
READ_ROUTES = {
    "/api/schedule/workspace": "schedule.read", "/api/attendance/workspace": "attendance.read",
    "/api/schedule/draft": "schedule.write", "/api/attendance/draft": "attendance.write",
    "/api/schedule/scenarios": "schedule.write",
    "/api/schedule/scenarios/evaluate": "schedule.read",
    "/api/environment": "schedule.read", "/api/lock": "schedule.read",
    "/api/people": "schedule.read", "/api/template": "schedule.read",
    "/api/schedule": "schedule.read", "/api/quick-entries": "schedule.read",
    "/api/import-profiles": "schedule.read",
    "/api/operations/hourly-staffing": "schedule.read",
    "/api/operations/shift-activities": "schedule.read",
    "/api/schedule-templates": "schedule.read", "/api/schedule-sections": "schedule.read",
    "/api/holidays": "schedule.read", "/api/schedule/plan-diff": "schedule.read",
    "/api/workbook-settings": "schedule.read", "/api/ui-settings": "schedule.read",
    "/api/organization": "schedule.read",
    "/api/schedule-validation-settings": "schedule.read", "/api/person-tags": "schedule.read",
    "/api/table-templates": "schedule.read", "/api/user-settings": "schedule.read",
    "/api/attendance": "attendance.read",
    "/api/linked-leave/forecast": "attendance.read",
    "/api/schedule/protection": "schedule.read",
    "/api/attendance/corrections": "attendance.read",
    "/api/reports/check": "attendance.read",
    "/api/backups": "backup", "/api/backup-mirror": "backup",
    "/api/export": "export", "/api/export-preview": "export", "/api/export-name": "export",
    "/api/mail-automation": "share",
    "/api/mail-automation/recipients": "share",
    "/api/employee-profile": "documents", "/api/personnel-overview": "documents",
    "/api/employee-profile/options": "documents",
    "/api/personnel-views": "documents",
    "/api/personnel-assets": "documents",
    "/api/forms": "documents", "/api/forms/template": "documents",
    "/api/archive": "documents", "/api/archive/search": "documents",
    "/api/archive/revisions": "documents", "/api/archive/compare": "documents",
    "/api/payroll-extras": "payroll", "/api/payroll/balancing": "payroll",
    "/api/payroll/sgk": "payroll", "/api/leave/termination": "payroll",
    "/api/access/permissions": "users", "/api/access/portal-links": "portal.manage",
    "/api/access/announcements": "portal.manage",
    "/api/access/device-sessions": "portal.manage",
    "/api/access/requests": "portal.review", "/api/access/preference-windows": "portal.review",
    "/api/access/notifications": "notifications.read",
    "/api/workspace/mobile-diagnostics": "share",
    "/api/diagnostics/errors": "users",
}
WRITE_ROUTES = {
    ("POST", "/api/schedule/presence"): "schedule.read",
    ("POST", "/api/attendance/presence"): "attendance.read",
    ("PUT", "/api/schedule/draft"): "schedule.write",
    ("POST", "/api/schedule/scenarios"): "schedule.write",
    ("POST", "/api/schedule/scenarios/delete"): "schedule.write",
    ("PUT", "/api/attendance/draft"): "attendance.write",
    ("POST", "/api/schedule/draft/discard"): "schedule.write",
    ("POST", "/api/attendance/draft/discard"): "attendance.write",
    ("POST", "/api/schedule/bulk-check"): "schedule.write",
    ("POST", "/api/attendance/bulk-check"): "attendance.write",
    ("POST", "/api/linked-leave/requests/bulk"): "attendance.write",
    ("PUT", "/api/schedule"): "schedule.write",
    ("PUT", "/api/schedule-months"): "schedule.write",
    ("POST", "/api/schedule/restore-cell"): "schedule.write",
    ("POST", "/api/attendance/restore-cell"): "attendance.write",
    ("POST", "/api/schedule/publish"): "schedule.write",
    ("PUT", "/api/attendance"): "attendance.write",
    ("PUT", "/api/mail-automation"): "share",
    ("PUT", "/api/mail-automation/recipients"): "share",
    ("POST", "/api/mail-automation/send-now"): "share",
    ("POST", "/api/mail-automation/preview-recipient"): "share",
    ("POST", "/api/mail-automation/recipients/remove"): "share",
    ("POST", "/api/attendance/corrections"): "attendance.write",
    ("POST", "/api/access/portal-links"): "portal.manage",
    ("POST", "/api/access/portal-links/revoke"): "portal.manage",
    ("POST", "/api/access/announcements"): "portal.manage",
    ("POST", "/api/access/announcements/revoke"): "portal.manage",
    ("POST", "/api/access/device-sessions/revoke"): "portal.manage",
    ("POST", "/api/access/requests/review"): "portal.review",
    ("POST", "/api/access/notifications/read"): "notifications.read",
    ("PUT", "/api/access/permissions"): "users",
    ("POST", "/api/backups"): "backup", ("POST", "/api/backups/verify"): "backup",
    ("POST", "/api/backups/verify-copy"): "backup",
    ("POST", "/api/backups/restore"): "backup",
    ("POST", "/api/backup-retention-preview"): "backup",
    ("POST", "/api/mail-draft"): "share", ("POST", "/api/open-whatsapp"): "share",
    ("POST", "/api/save-jpeg"): "export", ("POST", "/api/save-excel"): "export",
    ("POST", "/api/forms/preview"): "documents",
    ("POST", "/api/forms/template-preview"): "documents",
    ("POST", "/api/forms/editor"): "documents",
    ("POST", "/api/forms/versions"): "documents",
    ("POST", "/api/schedule/suggestion-check"): "schedule.read",
    ("POST", "/api/schedule/compare-plans"): "schedule.read",
    ("POST", "/api/attendance/preview"): "attendance.read",
    ("POST", "/api/import-extract"): "schedule.read",
    ("POST", "/api/import-preview"): "schedule.read",
    ("POST", "/api/import-mapped-preview"): "schedule.read",
    ("PUT", "/api/import-profiles"): "schedule.write",
    ("PUT", "/api/personnel-views"): "documents",
    ("POST", "/api/personnel-assets"): "documents",
}
VIEWER = {"schedule.read", "attendance.read", "notifications.read"}


def initialize(connection):
    for sql in (
        """CREATE TABLE IF NOT EXISTS portal_tokens (
          token_hash TEXT PRIMARY KEY, employee_id INTEGER NOT NULL REFERENCES employees(id),
          expires_at INTEGER NOT NULL, revoked_at INTEGER, created_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS portal_announcements (
          id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id INTEGER REFERENCES employees(id) ON DELETE CASCADE,
          title TEXT NOT NULL, message TEXT NOT NULL, created_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL, created_by TEXT NOT NULL, revoked_at INTEGER)""",
        """CREATE TABLE IF NOT EXISTS portal_requests (
          id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id INTEGER NOT NULL REFERENCES employees(id),
          kind TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
          details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          created_at INTEGER NOT NULL, reviewed_at INTEGER, reviewer TEXT)""",
        """CREATE TABLE IF NOT EXISTS access_notifications (
          id INTEGER PRIMARY KEY AUTOINCREMENT, recipient TEXT NOT NULL, category TEXT NOT NULL,
          message TEXT NOT NULL, created_at INTEGER NOT NULL, delivered_at INTEGER, read_at INTEGER)""",
        """CREATE TABLE IF NOT EXISTS portal_rate (
          key TEXT NOT NULL, bucket INTEGER NOT NULL, count INTEGER NOT NULL,
          PRIMARY KEY(key, bucket))""",
        """CREATE TABLE IF NOT EXISTS portal_plan_views (
          token_hash TEXT NOT NULL, month TEXT NOT NULL, revision TEXT NOT NULL,
          viewed_at INTEGER NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(token_hash, month))""",
        """CREATE TABLE IF NOT EXISTS portal_plan_read_tokens (
          token_hash TEXT NOT NULL, month TEXT NOT NULL, revision TEXT NOT NULL,
          nonce_hash TEXT NOT NULL, expires_at INTEGER NOT NULL,
          PRIMARY KEY(token_hash, month))""",
        """CREATE TABLE IF NOT EXISTS portal_access_activity (
          token_hash TEXT PRIMARY KEY, last_seen_at INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS portal_device_sessions (
          session_id TEXT PRIMARY KEY, session_hash TEXT NOT NULL UNIQUE,
          token_hash TEXT NOT NULL REFERENCES portal_tokens(token_hash),
          employee_id INTEGER NOT NULL REFERENCES employees(id),
          created_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL, revoked_at INTEGER)""",
        """CREATE INDEX IF NOT EXISTS portal_device_sessions_employee
          ON portal_device_sessions(employee_id, created_at DESC)""",
    ):
        connection.execute(sql)
    plan_view_columns = {row[1] for row in connection.execute("PRAGMA table_info(portal_plan_views)")}
    if "confirmed" not in plan_view_columns:
        connection.execute(
            "ALTER TABLE portal_plan_views ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0"
        )


def _perms(user):
    if user.get("role") == "viewer":
        return VIEWER
    if user.get("role") == "operator":
        value = user.get("permissions")
        return set(value) & PERMISSIONS.keys() if isinstance(value, list) and all(isinstance(x, str) for x in value) else set()
    return set()


def permission_preview(permissions):
    if not isinstance(permissions, (list, tuple, set)) or any(
        not isinstance(permission, str) or permission not in PERMISSIONS for permission in permissions
    ):
        raise ValueError("Yetki önizlemesi için bilinen yetkileri seçin.")
    result = {key: [] for key in ("pages", "fields", "actions", "outputs")}
    for permission in permissions:
        for key in result:
            for value in PERMISSION_EFFECTS[permission][key]:
                if value not in result[key]:
                    result[key].append(value)
    return result


READ_ONLY_UPDATE_ROUTES = {("GET", "/api/update"), ("POST", "/api/update/preview")}


def authorize(handler, method, path, query):
    """Return bool; on denial send a response. Refresh the session identity every request."""
    if not path.startswith("/api/"):
        return True
    if handler._is_internal():
        return True
    from storage import ReadOnlySettingsStore, Store
    store_type = ReadOnlySettingsStore if (method, path) in READ_ONLY_UPDATE_ROUTES else Store
    with store_type(handler.server.data_path) as store, store.connection:
        store.connection.execute("BEGIN")
        users = store.users()
        records = store._user_records()
    if not users:
        handler.current_user = None
        return True
    session = handler.server.sessions.get(handler._session_token())
    live = next((u for u in users if session and u["username"].casefold() == session.get("username", "").casefold()), None)
    record = next((item for item in records if live and item["username"].casefold() == live["username"].casefold()), None)
    from access import account_guard
    guard = session.get("_account_guard") if session else None
    if record is None or not isinstance(guard, str) or not secrets.compare_digest(guard, account_guard(record)):
        handler.current_user = None
        handler._json({"error": "Devam etmek için oturum açın.", "auth_required": True}, 401)
        return False
    handler.current_user = live
    if path == "/api/personnel-views":
        handler.personnel_view_guard = guard
    handler.server.sessions[handler._session_token()] = {**live, "_account_guard": guard}
    if live["role"] == "admin":
        return True
    if path in {"/api/assistant/models", "/api/assistant/chat"}:
        if _perms(live).intersection({"schedule.read", "attendance.read"}):
            return True
        handler._json({"error": "Vardiya veya puantaj görüntüleme yetkisi gereklidir."}, 403)
        return False
    required = READ_ROUTES.get(path) if method == "GET" else WRITE_ROUTES.get((method, path))
    if required and required in _perms(live):
        return True
    handler._json({"error": "Bu işlem için yetkiniz yok."}, 403)
    return False


def _now():
    return int(time.time())


def _token_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _valid_token(connection, token):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token or ""):
        return None
    return connection.execute(
        "SELECT t.employee_id FROM portal_tokens t JOIN employees e ON e.id=t.employee_id "
        "WHERE t.token_hash=? AND t.revoked_at IS NULL AND t.expires_at>? AND e.active=1",
        (_token_hash(token), _now())).fetchone()


def _rate(connection, key, maximum, seconds):
    bucket = _now() // seconds
    connection.execute("DELETE FROM portal_rate WHERE key=? AND bucket < ?", (key, bucket - 2))
    connection.execute("INSERT INTO portal_rate VALUES (?, ?, 1) ON CONFLICT(key,bucket) DO UPDATE SET count=count+1", (key, bucket))
    return connection.execute("SELECT count FROM portal_rate WHERE key=? AND bucket=?", (key, bucket)).fetchone()[0] <= maximum


def _recipients(store, permission):
    users = store.users()
    return [u["username"] for u in users
            if u["role"] == "admin" or permission in _perms(u)] if users else [""]


def _notify(store, recipients, category, message):
    for recipient in set(recipients):
        store.connection.execute(
            "INSERT INTO access_notifications(recipient,category,message,created_at) VALUES (?,?,?,?)",
            (recipient, category, message, _now()))


def _employee_plan_changes(plans, employee_id):
    changes = []
    for month in sorted(plans, reverse=True):
        if not isinstance(month, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            continue
        plan = plans[month]
        if not isinstance(plan, dict):
            continue
        for item in plan.get("changes", ()):
            if not isinstance(item, dict) or item.get("employee_id") != employee_id:
                continue
            day = item.get("date")
            if not isinstance(day, str) or not re.fullmatch(re.escape(month) + r"-\d{2}", day):
                continue
            changes.append({
                "month": month, "date": day, "section": str(item.get("section", ""))[:80],
                "before": str(item.get("before", ""))[:80], "after": str(item.get("after", ""))[:80],
            })
    return changes


def _confirm_plan_read(store, token, employee_id, month, revision, plans):
    connection = store.connection
    initialize(connection)
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) \
            or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{32}", revision):
        return False
    plan = plans.get(month)
    if not isinstance(plan, dict) or plan.get("source_revision") != revision or not any(
        isinstance(row, dict) and row.get("employee_id") == employee_id
        for row in plan.get("entries", ())
    ):
        return False
    token_hash = _token_hash(token)
    if not connection.in_transaction:
        raise RuntimeError("Okuma onayı işlem içinde kaydedilmelidir.")
    previous = connection.execute(
        "SELECT revision FROM portal_plan_views WHERE token_hash=? AND month=? AND confirmed=1",
        (token_hash, month),
    ).fetchone()
    connection.execute("SAVEPOINT plan_read_history")
    actor = store.actor
    try:
        connection.execute(
            "INSERT INTO portal_plan_views(token_hash,month,revision,viewed_at,confirmed) VALUES(?,?,?,?,1) "
            "ON CONFLICT(token_hash,month) DO UPDATE SET revision=excluded.revision,"
            "viewed_at=excluded.viewed_at,confirmed=1",
            (token_hash, month, revision, _now()),
        )
        store.actor = f"Personel portalı #{employee_id}"
        store.record_change(
            "access.portal.plan_read", "Personel yayın sürümünü okudu",
            {"month": month, "previous_revision": previous["revision"] if previous else None,
             "revision": revision},
        )
    except Exception:
        connection.execute("ROLLBACK TO plan_read_history")
        connection.execute("RELEASE plan_read_history")
        raise
    finally:
        store.actor = actor
    connection.execute("RELEASE plan_read_history")
    return True


def _new_plan_read_nonce(connection, token, month, revision):
    nonce = secrets.token_urlsafe(24)
    connection.execute(
        "DELETE FROM portal_plan_read_tokens WHERE expires_at<=?", (_now(),),
    )
    connection.execute(
        "INSERT INTO portal_plan_read_tokens(token_hash,month,revision,nonce_hash,expires_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(token_hash,month) DO UPDATE SET revision=excluded.revision,"
        "nonce_hash=excluded.nonce_hash,expires_at=excluded.expires_at",
        (_token_hash(token), month, revision, _token_hash(nonce), _now() + 600),
    )
    return nonce


def _consume_plan_read_nonce(connection, token, month, revision, nonce):
    if not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", nonce):
        return False
    row = connection.execute(
        "SELECT revision,nonce_hash,expires_at FROM portal_plan_read_tokens "
        "WHERE token_hash=? AND month=?",
        (_token_hash(token), month),
    ).fetchone()
    if not row or row["revision"] != revision or row["expires_at"] <= _now() \
            or not secrets.compare_digest(row["nonce_hash"], _token_hash(nonce)):
        return False
    connection.execute(
        "DELETE FROM portal_plan_read_tokens WHERE token_hash=? AND month=?",
        (_token_hash(token), month),
    )
    return True


def _record_portal_activity(connection, token):
    initialize(connection)
    connection.execute(
        "INSERT INTO portal_access_activity(token_hash,last_seen_at) VALUES(?,?) "
        "ON CONFLICT(token_hash) DO UPDATE SET last_seen_at=excluded.last_seen_at",
        (_token_hash(token), _now()),
    )


def _record_device_session(connection, session_id, session_cookie, token, employee_id, expires_at):
    initialize(connection)
    now = _now()
    connection.execute(
        "INSERT INTO portal_device_sessions(session_id,session_hash,token_hash,employee_id,created_at,"
        "last_seen_at,expires_at,revoked_at) VALUES(?,?,?,?,?,?,?,NULL)",
        (session_id, _token_hash(session_cookie), _token_hash(token), employee_id, now, now, expires_at),
    )


def _valid_device_session(connection, session_cookie, token, employee_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", session_cookie or ""):
        return None
    initialize(connection)
    now = _now()
    record = connection.execute(
        "SELECT s.session_id FROM portal_device_sessions s "
        "JOIN portal_tokens t ON t.token_hash=s.token_hash "
        "JOIN employees e ON e.id=s.employee_id "
        "WHERE s.session_hash=? AND s.token_hash=? AND s.employee_id=? "
        "AND s.revoked_at IS NULL AND s.expires_at>? "
        "AND t.revoked_at IS NULL AND t.expires_at>? AND e.active=1",
        (_token_hash(session_cookie), _token_hash(token), employee_id, now, now),
    ).fetchone()
    if record:
        with connection:
            connection.execute(
                "UPDATE portal_device_sessions SET last_seen_at=? WHERE session_id=?",
                (now, record["session_id"]),
            )
    return record


def _plan_version_status(store, token_hash, employee_id):
    initialize(store.connection)
    plans = store._setting("published_plans", {})
    views = {row["month"]: row for row in store.connection.execute(
        "SELECT month,revision,viewed_at FROM portal_plan_views WHERE token_hash=? AND confirmed=1",
        (token_hash,),
    )}
    activity = store.connection.execute(
        "SELECT last_seen_at FROM portal_access_activity WHERE token_hash=?", (token_hash,),
    ).fetchone()
    result = []
    for month in sorted(plans, reverse=True):
        plan = plans[month]
        if not isinstance(plan, dict) or not any(
            isinstance(row, dict) and row.get("employee_id") == employee_id
            for row in plan.get("entries", ())
        ):
            continue
        revision = str(plan.get("source_revision", ""))
        viewed = views.get(month)
        if revision:
            result.append({
                "month": month, "published_revision": revision,
                "viewed_revision": viewed["revision"] if viewed else "",
                "viewed_at": viewed["viewed_at"] if viewed else None,
            })
    return {"versions": result[:12], "last_seen_at": activity["last_seen_at"] if activity else None}


def notify_published_in_transaction(store, month, before, after):
    """No commit/begin: call within the existing publication transaction."""
    old = before.get("entries", []) if isinstance(before, dict) else (before or [])
    new = after.get("entries", []) if isinstance(after, dict) else (after or [])
    def canonical(entries):
        return sorted(
            (int(row["employee_id"]), str(row.get("section", "")), day,
             json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
            for row in entries for day, item in (row.get("days") or {}).items()
            if day.startswith(month + "-") and item
        )
    if canonical(old) != canonical(new):
        _notify(store, _recipients(store, "notifications.read"), "published",
                f"{month} yayınlanan vardiya planı değişti.")


def _request_data(payload):
    required = {"kind", "start_date", "end_date", "details"}
    slot_keys = {
        f"availability_{day}_{edge}"
        for day in range(7) for edge in ("start", "end")
    }
    if not isinstance(payload, dict) or not required.issubset(payload) \
            or set(payload) - required - slot_keys:
        raise ValueError("Talep alanları geçersiz.")
    if payload["kind"] not in ("leave", "swap", "availability", "preference"):
        raise ValueError("Talep türü geçersiz.")
    try:
        start, end = date.fromisoformat(payload["start_date"]), date.fromisoformat(payload["end_date"])
    except (ValueError, TypeError):
        raise ValueError("Tarihleri kontrol edin.") from None
    if end < start or (end - start).days > 365:
        raise ValueError("Tarih aralığı geçersiz.")
    details = payload["details"]
    if not isinstance(details, str) or len(details) > 300 or any(ord(c) < 32 and c not in "\n\t" for c in details):
        raise ValueError("Açıklama en fazla 300 karakter olmalıdır.")
    slots = []
    for day, label in enumerate(("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")):
        start_time = payload.get(f"availability_{day}_start", "")
        end_time = payload.get(f"availability_{day}_end", "")
        if not isinstance(start_time, str) or not isinstance(end_time, str):
            raise ValueError("Takvim saatleri geçersiz.")
        if not start_time and not end_time:
            continue
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start_time) \
                or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", end_time) \
                or end_time <= start_time:
            raise ValueError(f"{label} için geçerli bir başlangıç ve bitiş saati girin.")
        slots.append((label, start_time, end_time))
    if slots:
        if payload["kind"] not in ("availability", "preference"):
            raise ValueError("Haftalık saat takvimi yalnız uygunluk veya vardiya tercihi içindir.")
        if start.weekday() != 0 or (end - start).days != 6:
            raise ValueError("Saat takvimi için başlangıç Pazartesi, bitiş aynı haftanın Pazarı olmalıdır.")
        heading = "Çalışamayacağım saatler" if payload["kind"] == "availability" else "Tercih ettiğim saatler"
        summary = f"{heading}: " + "; ".join(f"{label} {start_time}–{end_time}"
                                               for label, start_time, end_time in slots)
        if details.strip():
            summary += f" · Not: {details.strip()}"
        if len(summary) > 300:
            raise ValueError("Haftalık saat takvimi açıklama sınırını aşıyor; daha az gün seçin veya notu kısaltın.")
        details = summary
    elif payload["kind"] == "preference" and len(details.strip()) < 3:
        raise ValueError("Vardiya tercihinizi en az 3 karakterle açıklayın.")
    return payload["kind"], start.isoformat(), end.isoformat(), details.strip()


def availability_calendar_fields():
    days = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")
    fields = "".join(
        f'<label>{day} · başlangıç<input type="time" name="availability_{index}_start"></label>'
        f'<label>{day} · bitiş<input type="time" name="availability_{index}_end"></label>'
        for index, day in enumerate(days)
    )
    return (
        '<details><summary>Haftalık müsaitlik takvimi (isteğe bağlı)</summary>'
        '<p>Yalnız Uygunluk veya Vardiya tercihi taleplerinde kullanın. Tarihler tek bir Pazartesi–Pazar haftası olmalı. '
        'Uygunluk, çalışamayacağınız; tercih, çalışmak istediğiniz saatleri belirtir. Her gün için tek aralık girilebilir. '
        'Bu talep planı otomatik değiştirmez; yönetici inceler.</p>'
        f'{fields}</details>'
    )


def preference_windows(store):
    try:
        windows = store._setting("preference_windows", [])
    except (ValueError, TypeError):
        raise ValueError("Tercih toplama dönemleri okunamıyor; kayıtlar değiştirilmedi.") from None
    if not isinstance(windows, list) or len(windows) > 520:
        raise ValueError("Tercih toplama dönemleri okunamıyor; kayıtlar değiştirilmedi.")
    seen = set()
    for window in windows:
        try:
            if not isinstance(window, dict) or set(window) != {"week", "opened", "deadline", "after_id"}:
                raise ValueError()
            week = date.fromisoformat(window["week"])
            if (week.isoformat() != window["week"] or week.weekday() != 0 or window["week"] in seen
                    or any(type(window[key]) is not int or window[key] < 0 for key in ("opened", "deadline", "after_id"))
                    or window["deadline"] <= window["opened"]):
                raise ValueError()
            seen.add(window["week"])
        except (ValueError, TypeError, KeyError):
            raise ValueError("Tercih toplama dönemleri okunamıyor; kayıtlar değiştirilmedi.") from None
    return windows


def open_preference_window(store, payload):
    if not isinstance(payload, dict) or set(payload) != {"week", "deadline"}:
        raise ValueError("Hafta ve son tarih gereklidir.")
    try:
        week = date.fromisoformat(payload["week"])
        deadline = datetime.fromisoformat(payload["deadline"])
        if week.isoformat() != payload["week"] or week.weekday() != 0 or deadline.utcoffset() is None:
            raise ValueError()
        deadline_ts = int(deadline.timestamp())
        local_deadline = datetime.fromtimestamp(deadline_ts).astimezone()
    except (ValueError, TypeError, OverflowError, OSError):
        raise ValueError("Pazartesi başlangıcı ve saat dilimi içeren geçerli son tarih gereklidir.") from None
    if not store.connection.in_transaction:
        store.connection.execute("BEGIN IMMEDIATE")
    windows = preference_windows(store)
    now = _now()
    today = datetime.fromtimestamp(now).astimezone().date()
    if week <= today or week > today + timedelta(days=366):
        raise ValueError("Gelecekteki bir yıl içinde başlayan haftayı seçin.")
    if deadline_ts <= now or local_deadline.date() >= week:
        raise ValueError("Son tarih gelecekte ve seçilen haftadan önce olmalıdır.")
    if any(item["week"] == week.isoformat() for item in windows):
        raise ValueError("Bu hafta için toplama dönemi zaten açılmış; son tarih değiştirilemez.")
    if len(windows) >= 520:
        raise ValueError("Tercih toplama dönemi sınırına ulaşıldı.")
    after_id = store.connection.execute("SELECT COALESCE(MAX(id),0) FROM portal_requests").fetchone()[0]
    window = {"week": week.isoformat(), "opened": now, "deadline": deadline_ts, "after_id": after_id}
    windows.append(window)
    store._write_setting("preference_windows", windows)
    store.record_change("access.preference.open", "Tercih toplama dönemi açıldı",
                        {"week": window["week"], "deadline": deadline_ts})
    return window


def preference_classification(windows, kind, start, end, created_at, request_id):
    if kind not in ("preference", "availability"):
        return None
    for window in windows:
        last = (date.fromisoformat(window["week"]) + timedelta(days=6)).isoformat()
        if start <= last and end >= window["week"]:
            if start < window["week"] or end > last:
                return "outside"
            if request_id <= window["after_id"] or created_at < window["opened"]:
                return "before"
            return "collected" if created_at < window["deadline"] else "late"
    return None


def preference_window_data(store):
    windows = preference_windows(store)
    rows = store.connection.execute(
        "SELECT r.id,r.employee_id,r.kind,r.start_date,r.end_date,r.details,r.created_at,e.name "
        "FROM portal_requests r JOIN employees e ON e.id=r.employee_id "
        "WHERE r.kind IN ('preference','availability') ORDER BY r.id"
    )
    grouped = {window["week"]: [] for window in windows}
    by_week = {window["week"]: window for window in windows}
    for row in rows:
        try:
            start = date.fromisoformat(row["start_date"])
        except (ValueError, TypeError):
            raise ValueError("Personel taleplerinde geçersiz tarih var; toplama listesi oluşturulamadı.") from None
        week = (start - timedelta(days=start.weekday())).isoformat()
        window = by_week.get(week)
        if window and preference_classification([window], row["kind"], row["start_date"], row["end_date"],
                                                 row["created_at"], row["id"]) == "collected":
            grouped[week].append(dict(row))
    return [{"week": w["week"], "opened": w["opened"], "deadline": w["deadline"],
             "closed": _now() >= w["deadline"], "submissions": grouped[w["week"]]} for w in windows]


def submit_portal_request(store, employee_id, fields):
    kind, start, end, details = _request_data(fields)
    windows = preference_windows(store)
    now = _now()
    if preference_classification(windows, kind, start, end, now, 2**63 - 1) == "outside":
        raise ValueError("Tercih veya uygunluk tarihleri tek bir toplama haftasının içinde olmalıdır.")
    cursor = store.connection.execute(
        "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,created_at) VALUES(?,?,?,?,?,?)",
        (employee_id, kind, start, end, details, now))
    actor = store.actor
    try:
        store.actor = f"Personel portalı #{employee_id}"
        store.record_change(
            "access.portal.submit", "Personel talebi gönderildi",
            {"request_id": str(cursor.lastrowid), "employee_id": employee_id, "kind": kind,
             "start_date": start, "end_date": end, "previous_status": None, "status": "pending"},
        )
    finally:
        store.actor = actor
    return preference_classification(windows, kind, start, end, now, cursor.lastrowid)


def preference_windows_message(store):
    today = datetime.fromtimestamp(_now()).astimezone().date()
    windows = [window for window in preference_windows(store)
               if date.fromisoformat(window["week"]) + timedelta(days=6) >= today]
    if not windows:
        return "Açılmış gelecek tercih toplama dönemi yok; mevcut talep gönderme işlemi kullanılabilir."
    lines = []
    for window in sorted(windows, key=lambda item: item["week"]):
        deadline = datetime.fromtimestamp(window["deadline"]).astimezone().strftime("%d.%m.%Y %H:%M")
        status = "süre doldu; sonraki istekler ayrı incelemeye gider" if _now() >= window["deadline"] else "toplama açık"
        lines.append(f"{window['week']} haftası · son tarih {deadline} · {status}")
    return " | ".join(lines)


def _attendance_correction_data(payload):
    if set(payload) != {"date", "code", "reason"}:
        raise ValueError("Puantaj düzeltme alanları geçersiz.")
    try:
        day = date.fromisoformat(payload["date"])
    except (ValueError, TypeError):
        raise ValueError("Puantaj tarihini kontrol edin.") from None
    code = scheduling.normalize_attendance_code(payload["code"], allow_custom=False)
    if not code:
        raise ValueError("Yeni bir puantaj kodu seçin.")
    reason = payload["reason"]
    if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500:
        raise ValueError("Düzeltme gerekçesi 3–500 karakter olmalıdır.")
    return day.isoformat(), code, reason.strip()


def period_review_markup(store, employee_id, make_form):
    import attendance_period_reviews

    items = attendance_period_reviews.employee_publications(store, employee_id)
    if not items:
        return "<p>Henüz yayımlanmış puantaj teyidi yok.</p>"
    sections = []
    for item in items:
        person = item["person"]
        rows = "".join(f"<tr><td>{html.escape(day)}</td><td>{html.escape(code)}</td></tr>"
                       for day, code in sorted(person["codes"].items()) if code)
        response = person["response"]
        if response is None:
            fields = (
                f'<input type="hidden" name="id" value="{html.escape(item["id"], quote=True)}">'
                '<label>İtiraz gerekçesi (yalnız itiraz için)'
                '<textarea name="reason" maxlength="500"></textarea></label>'
                '<button name="kind" value="confirm">Bu sürümü teyit et</button> '
                '<button name="kind" value="object">Gerekçeyle itiraz et</button>'
            )
            status = make_form(fields)
        else:
            label = "Teyit edildi" if response["kind"] == "confirm" else "İtiraz gönderildi"
            status = f"<p>{label}: {html.escape(response['reason'])}</p>"
            decision = person["decision"]
            if decision:
                decision_label = "Kabul edildi" if decision["kind"] == "accepted" else "Reddedildi"
                status += f"<p>Yönetici kararı: {decision_label} · {html.escape(decision['note'])}</p>"
            else:
                status += "<p>Yönetici incelemesi bekleniyor.</p>"
        sections.append(
            f'<details><summary>{html.escape(item["month"])} · yayımlanan puantaj</summary>'
            f'<p>Plandan hesaplanan saat: {person["planned_hours"]} · '
            f'Puantaj mesaisi: {person["overtime_hours"]}</p>'
            '<table><thead><tr><th>Tarih</th><th>Puantaj kodu</th></tr></thead>'
            f'<tbody>{rows or "<tr><td colspan=2>Kod yok.</td></tr>"}</tbody></table>{status}</details>'
        )
    return "".join(sections)


def _public_page(store, employee_id, token, message=""):
    import operations
    person = store.connection.execute("SELECT name FROM employees WHERE id=? AND active=1", (employee_id,)).fetchone()
    if not person:
        return None
    published = store._setting("published_plans", {})
    lines = []
    valid_months = sorted(
        (month for month, plan in published.items()
         if isinstance(month, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month)
         and isinstance(plan, dict)), reverse=True)[:12]
    for month in valid_months:
        plan = published[month]
        for row in plan.get("entries", []):
            if row.get("employee_id") != employee_id:
                continue
            for day, item in sorted((row.get("days") or {}).items()):
                if not isinstance(day, str) or not re.fullmatch(re.escape(month) + r"-\d{2}", day):
                    continue
                if isinstance(item, dict) and item.get("kind") == "work" and all(
                        re.fullmatch(r"\d{2}:\d{2}", str(item.get(k, ""))) for k in ("start", "end")):
                    label = f"{item.get('start', '')}–{item.get('end', '')}"
                elif isinstance(item, dict) and item.get("kind") == "weekly_off":
                    label = "Hafta tatili"
                else:
                    continue
                lines.append(f"<tr><td>{html.escape(day)}</td><td>{html.escape(label)}</td></tr>")
    changes = _employee_plan_changes(published, employee_id)
    change_rows = "".join(
        f"<tr><td>{html.escape(item['date'])}</td><td>{html.escape(item['section'])}</td>"
        f"<td>{html.escape(item['before'] or 'Yeni vardiya')}</td>"
        f"<td>{html.escape(item['after'] or 'Kaldırıldı')}</td></tr>"
        for item in changes[:80]
    )
    announcements = store.connection.execute(
        "SELECT title,message,expires_at FROM portal_announcements "
        "WHERE revoked_at IS NULL AND expires_at>? AND (employee_id IS NULL OR employee_id=?) "
        "ORDER BY created_at DESC,id DESC LIMIT 50",
        (_now(), employee_id),
    ).fetchall()
    announcement_markup = "".join(
        f'<article><h3>{html.escape(row["title"])}</h3>'
        f'<p>{html.escape(row["message"]).replace(chr(10), "<br>")}</p>'
        f'<p>Geçerlilik sonu: {html.escape(datetime.fromtimestamp(row["expires_at"]).date().isoformat())}</p></article>'
        for row in announcements
    )
    receipt_rows = []
    receipts = {row["month"]: row for row in store.connection.execute(
        "SELECT month,revision FROM portal_plan_views WHERE token_hash=? AND confirmed=1",
        (_token_hash(token),),
    )}
    for month in valid_months:
        plan = published[month]
        revision = plan.get("source_revision")
        if not isinstance(revision, str) or not revision or not any(
            isinstance(row, dict) and row.get("employee_id") == employee_id
            for row in plan.get("entries", ())
        ):
            continue
        receipt = receipts.get(month)
        if receipt and receipt["revision"] == revision:
            receipt_rows.append(
                f"<p role=\"status\">{html.escape(month)} yayınının bu sürümünü okudunuz.</p>"
            )
        else:
            nonce = _new_plan_read_nonce(store.connection, token, month, revision)
            receipt_rows.append(
                f'<form method="post" action="/employee-portal/{token}/read">'
                f'<input type="hidden" name="month" value="{html.escape(month, quote=True)}">'
                f'<input type="hidden" name="revision" value="{html.escape(revision, quote=True)}">'
                f'<input type="hidden" name="csrf" value="{html.escape(nonce, quote=True)}">'
                f'<button>Bu yayın sürümünü okudum</button></form>'
            )
    requests = store.connection.execute(
        "SELECT kind,start_date,end_date,status FROM portal_requests WHERE employee_id=? ORDER BY id DESC LIMIT 50",
        (employee_id,)).fetchall()
    labels = {"leave": "İzin", "swap": "Takas", "availability": "Uygunluk", "preference": "Vardiya tercihi",
              "pending": "Bekliyor", "accepted": "Kabul edildi; otomatik işlenmez", "rejected": "Reddedildi"}
    history_items = [
        html.escape(f"{labels.get(r[0], '')}: {r[1]} – {r[2]} · {labels.get(r[3], '')}")
        for r in requests
    ]
    corrections = store.connection.execute(
        "SELECT day,code,reason,status FROM attendance_corrections "
        "WHERE employee_id=? AND requested_by=? ORDER BY created_at DESC LIMIT 50",
        (employee_id, f"Personel portalı #{employee_id}"),
    ).fetchall()
    correction_statuses = {"pending": "Yönetici incelemesi bekleniyor",
                           "approved": "Yönetici onayladı", "rejected": "Yönetici reddetti"}
    history_items.extend(
        html.escape(f"Puantaj düzeltmesi: {row[0]} · {row[1]} · {row[2]} · {correction_statuses.get(row[3], row[3])}")
        for row in corrections
    )
    history = "".join(f"<li>{item}</li>" for item in history_items)
    swaps = []
    for item in operations.mutual_swaps(store, employee_id=employee_id):
        if item["status"] != "pending":
            continue
        index = item["employees"].index(employee_id)
        old, new = (item["pair"][i]["shift"] for i in (index, 1 - index))
        summary = html.escape(f"{item['date']} · {old['start']}–{old['end']} → {new['start']}–{new['end']}")
        accepted = employee_id in item["accepted"]
        swaps.append(f"""<li><p>{summary}</p>
<form method="post" action="/employee-portal/{token}/swaps">
<input type="hidden" name="id" value="{html.escape(item['id'], quote=True)}">
{'<p>Yanıtınız kaydedildi. Son karar yöneticiye aittir.</p>' if accepted else '<button name="decision" value="accept">Kabul et</button>'}
<button name="decision" value="decline">{'Kabulü geri çek' if accepted else 'Reddet'}</button>
</form></li>""")
    period_reviews = period_review_markup(
        store, employee_id,
        lambda fields: f'<form method="post" action="/employee-portal/{token}/period-review">{fields}</form>',
    )
    import open_shifts
    vacancies = open_shifts.employee_markup(
        store, employee_id,
        lambda fields: f'<form method="post" action="/employee-portal/{token}/open-shifts">{fields}</form>',
    )
    return f"""<!doctype html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="referrer" content="no-referrer"><title>Personel alanı</title><style>
body{{font:16px 'Segoe UI',sans-serif;max-width:48rem;margin:auto;padding:1rem;color:#1c2a22;background:#f4f7f4}}
table{{border-collapse:collapse;background:white;width:100%}}td,th{{border:1px solid #ccd7cf;padding:.6rem;text-align:left}}
label{{display:block;margin:.7rem 0}}input,select,textarea,button{{font:inherit;min-height:44px;max-width:100%;box-sizing:border-box}}
button{{background:#174b31;color:white;border:0;padding:0 1rem}}textarea{{width:100%}}</style></head>
<body><h1>Personel alanı</h1><p>{html.escape(person[0])}</p>
<p role="status">{html.escape(message)}</p><h2>Yayınlanan programım</h2><p>Son 12 yayınlanan ay gösterilir.</p>
<h2>Duyurular</h2>{announcement_markup or '<p>Etkin duyuru yok.</p>'}
<table><thead><tr><th>Tarih</th><th>Saat</th></tr></thead><tbody>{''.join(lines) or '<tr><td colspan="2">Yayınlanan çalışma saati yok.</td></tr>'}</tbody></table>
<h2>Programımdaki son değişiklikler</h2><p>Eski ve yeni yayınlanan vardiya bilgisi.</p>
<table class="change-table"><thead><tr><th>Tarih</th><th>Bölüm</th><th>Önceki vardiya</th><th>Yeni yayınlanan vardiya</th></tr></thead>
<tbody>{change_rows or '<tr><td colspan="4">Yayımlanmış değişiklik yok.</td></tr>'}</tbody></table>
<h2>Yayın sürümü onayı</h2><p>Her yeni yayın sürümü için ayrı okuma onayı gerekir.</p>{''.join(receipt_rows)}
<h2>Dönemlik puantaj incelemem</h2>
<p>Çalışma saati plandan hesaplanır; gerçek giriş-çıkış ölçümü değildir. Teyit veya itiraz puantajı değiştirmez; son karar yöneticinindir.</p>{period_reviews}
<h2>Talep gönder</h2><p>{html.escape(preference_windows_message(store))}</p><p>Sağlık veya ücret bilgisi yazmayın. Vardiya tercihi esnek bir istektir, zorunlu uygunluk veya izin değildir. Kabul edilen talepler ayrıca işlenir; plan otomatik değişmez.</p>
<form method="post" action="/employee-portal/{token}/requests">
<label>Tür <select name="kind"><option value="leave">İzin</option><option value="swap">Takas</option><option value="availability">Uygunluk</option><option value="preference">Vardiya tercihi</option></select></label>
<label>Başlangıç <input type="date" name="start_date" required></label><label>Bitiş <input type="date" name="end_date" required></label>
{availability_calendar_fields()}<label>Açıklama <textarea name="details" maxlength="300"></textarea></label><button>Talep gönder</button></form>
<h2>Kendi puantaj günüm için düzeltme iste</h2>
<p>Yalnız kendi gününüz için talep oluşturabilirsiniz. Yönetici kaynakları inceleyip onaylamadan puantaj değişmez.</p>
<form method="post" action="/employee-portal/{token}/attendance-corrections">
<label>Tarih <input type="date" name="date" required></label>
<label>Önerilen kod <select name="code" required><option value="">Kod seçin</option>
<option value="X">Çalışma · X</option><option value="H">Hafta tatili · H</option><option value="G.Ç">Geceden çıkış · G.Ç</option>
<option value="S">Senelik izin · S</option><option value="R">Rapor · R</option><option value="Ü">Ücretsiz izin · Ü</option>
<option value="G">İşe gelmedi · G</option><option value="İST.">İstifa · İST.</option><option value="E">Evlilik izni · E</option>
<option value="K">Karantina · K</option><option value="Y">Yarım gün · Y</option></select></label>
<label>Gerekçe <textarea name="reason" minlength="3" maxlength="500" required></textarea></label>
<button>Düzeltme iste</button></form>
<h2>Taleplerim</h2><ul>{history or '<li>Henüz talep yok.</li>'}</ul>
<h2>Karşılıklı vardiya takası</h2><ul>{''.join(swaps) or '<li>Bekleyen takas yok.</li>'}</ul>
<h2>Açık vardiyalar</h2>{vacancies}</body></html>"""


def _public_send(handler, status, body):
    data = body.encode("utf-8")
    handler.send_response(status)
    for key, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))),
                       ("Cache-Control", "no-store"), ("Referrer-Policy", "same-origin"),
                       ("X-Content-Type-Options", "nosniff"),
                       ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")):
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(data)


def _public_redirect(handler, path):
    handler.send_response(303)
    handler.send_header("Location", path)
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()


def _same_origin_post(headers) -> bool:
    host = headers.get("Host", "")
    if not host:
        return False
    expected = {"http://" + host, "https://" + host}
    origin = headers.get("Origin", "")
    if origin and origin != "null":
        return origin in expected
    if headers.get("Sec-Fetch-Site", "").lower() == "same-origin":
        return True
    referer = headers.get("Referer", "")
    parsed = urlsplit(referer)
    return bool(referer) and parsed.scheme + "://" + parsed.netloc in expected


_PUBLIC_PORTAL_PATH = re.compile(
    r"/employee-portal/([A-Za-z0-9_-]{43})(/requests|/swaps|/read|/attendance-corrections|/period-review|/open-shifts)?"
)


def is_public_path(path):
    return _PUBLIC_PORTAL_PATH.fullmatch(path) is not None


def handle_public(handler, rawpath, method):
    parsed = urlsplit(rawpath)
    match = _PUBLIC_PORTAL_PATH.fullmatch(parsed.path)
    if not match:
        return False
    suffix = match.group(2)
    if parsed.query or (method == "GET" and suffix not in (None, "/read")) \
            or (method == "POST" and suffix is None) or method not in ("GET", "POST"):
        _public_send(handler, 404, "Bağlantı kullanılamıyor.")
        return True
    token = match.group(1)
    from storage import Store
    with Store(handler.server.data_path) as store:
        import operations
        operations.process_due_lifecycle(store)
        with store.connection:
            identity = _valid_token(store.connection, token)
            ip = str(getattr(handler, "client_address", ("",))[0])[:80]
            allowed = _rate(store.connection, "ip:" + ip, 120, 60)
            if not identity or not allowed:
                _public_send(handler, 404 if not identity else 429, "Bağlantı kullanılamıyor.")
                return True
            employee_id = identity[0]
            _record_portal_activity(store.connection, token)
            plans = store._setting("published_plans", {})
            if method == "POST":
                if not _same_origin_post(handler.headers):
                    _public_send(handler, 403, "İstek doğrulanamadı.")
                    return True
                try:
                    length = int(handler.headers.get("Content-Length", "0"))
                    if not 0 < length <= 2048 or handler.headers.get("Content-Type", "").split(";")[0] != "application/x-www-form-urlencoded":
                        raise ValueError("İstek geçersiz.")
                    body = handler.rfile.read(length).decode("utf-8")
                    form = parse_qs(body, keep_blank_values=True, max_num_fields=20, strict_parsing=True)
                    if any(len(values) != 1 for values in form.values()):
                        raise ValueError("İstek geçersiz.")
                    if not _valid_token(store.connection, token):
                        _public_send(handler, 404, "Bağlantı kullanılamıyor.")
                        return True
                    fields = {key: values[0] for key, values in form.items()}
                    if match.group(2) == "/read":
                        if set(fields) != {"month", "revision", "csrf"}:
                            raise ValueError("Yayın onayı geçersiz.")
                        if not _rate(store.connection, "read:" + _token_hash(token), 120, 86400):
                            _public_send(handler, 429, "Okuma onayı sınırına ulaşıldı.")
                            return True
                        if not _consume_plan_read_nonce(
                            store.connection, token, fields["month"], fields["revision"], fields["csrf"],
                        ):
                            _public_send(handler, 403, "Okuma onayı doğrulanamadı; güncel programı yenileyin.")
                            return True
                        if not _confirm_plan_read(
                            store, token, employee_id, fields["month"], fields["revision"], plans,
                        ):
                            page = _public_page(
                                store, employee_id, token,
                                "Yayın sürümü değişti; güncel programı açıp yeniden onaylayın.",
                            )
                            _public_send(handler, 409, page)
                            return True
                        _public_redirect(handler, "/employee-portal/" + token)
                        return True
                    elif not _rate(store.connection, "post:" + _token_hash(token), 20, 86400):
                        _public_send(handler, 429, "Talep sınırına ulaşıldı.")
                        return True
                    elif match.group(2) == "/swaps":
                        if set(fields) != {"id", "decision"} or not re.fullmatch(r"[a-f0-9]{24}", fields["id"]):
                            raise ValueError("Takas yanıtı geçersiz.")
                        operations.respond_mutual_swap(store, employee_id, fields["id"], fields["decision"])
                        page = _public_page(store, employee_id, token, "Takas yanıtınız kaydedildi.")
                    elif match.group(2) == "/open-shifts":
                        import open_shifts
                        if set(fields) != {"id", "decision"}:
                            raise ValueError("Açık vardiya başvurusu geçersiz.")
                        store.connection.commit()
                        _begin_portal_change(store, token, employee_id)
                        store.connection.execute("SAVEPOINT open_shift_response")
                        try:
                            store.actor = f"Personel portalı #{employee_id}"
                            open_shifts.respond(store, employee_id, fields["id"], fields["decision"])
                            _notify(store, _recipients(store, "portal.review"), "request",
                                    "Açık vardiya başvurusu güncellendi.")
                            page = _public_page(store, employee_id, token, "Açık vardiya yanıtınız kaydedildi.")
                        except Exception:
                            store.connection.execute("ROLLBACK TO open_shift_response")
                            store.connection.execute("RELEASE open_shift_response")
                            raise
                        store.connection.execute("RELEASE open_shift_response")
                    elif match.group(2) == "/period-review":
                        import attendance_period_reviews
                        store.connection.commit()
                        _begin_portal_change(store, token, employee_id)
                        store.connection.execute("SAVEPOINT period_review")
                        try:
                            store.actor = f"Personel portalı #{employee_id}"
                            attendance_period_reviews.respond(handler, store, employee_id, fields)
                            _notify(store, _recipients(store, "portal.review"), "request",
                                    "Yeni dönemlik puantaj yanıtı yönetici incelemesini bekliyor.")
                            page = _public_page(store, employee_id, token, "Puantaj yanıtınız kaydedildi.")
                        except Exception:
                            store.connection.execute("ROLLBACK TO period_review")
                            store.connection.execute("RELEASE period_review")
                            raise
                        store.connection.execute("RELEASE period_review")
                    elif match.group(2) == "/attendance-corrections":
                        day, code, reason = _attendance_correction_data(fields)
                        import attendance_corrections

                        month = day[:7]
                        current = attendance_corrections.evidence(handler, store, month, day, employee_id)
                        store.connection.commit()
                        store.actor = f"Personel portalı #{employee_id}"
                        def authorize():
                            live = _valid_token(store.connection, token)
                            if not live or live[0] != employee_id:
                                raise ValueError("Personel bağlantısı artık geçerli değil.")

                        authorize()
                        store._backup_before_change()
                        attendance_corrections.create(handler, store, {
                            "month": month, "date": day, "employee_id": employee_id, "code": code,
                            "reason": reason, "fingerprint": current["fingerprint"],
                        }, authorize=authorize)
                        _notify(store, _recipients(store, "portal.review"), "request",
                                "Yeni puantaj düzeltmesi yönetici incelemesini bekliyor.")
                        page = _public_page(store, employee_id, token, "Puantaj düzeltme talebiniz yöneticiye iletildi.")
                    else:
                        store.connection.commit()
                        _begin_portal_change(store, token, employee_id)
                        store.connection.execute("SAVEPOINT portal_request")
                        try:
                            classification = submit_portal_request(store, employee_id, fields)
                            _notify(store, _recipients(store, "portal.review"), "request",
                                    "Yeni personel talebi incelenmeyi bekliyor.")
                        except Exception:
                            store.connection.execute("ROLLBACK TO portal_request")
                            store.connection.execute("RELEASE portal_request")
                            raise
                        store.connection.execute("RELEASE portal_request")
                        message = ("Toplama süresi doldu; değişiklik talebiniz yönetici incelemesine gönderildi."
                                   if classification == "late" else "Talebiniz gönderildi.")
                        page = _public_page(store, employee_id, token, message)
                except (ValueError, UnicodeError) as exc:
                    if not _valid_token(store.connection, token):
                        _public_send(handler, 404, "Bağlantı kullanılamıyor.")
                        return True
                    page = _public_page(store, employee_id, token, str(exc))
            else:
                page = _public_page(store, employee_id, token)
            _public_send(handler, 200 if page else 404, page or "Bağlantı kullanılamıyor.")
    return True


def handle_get(handler, path, query):
        if path == "/api/reports/check":
            user = handler.current_user
            if not user or user.get("role") == "admin" or "documents" in _perms(user):
                return False
            month = scheduling.validate_month(query.get("month", [""])[0])
            with handler._store() as store:
                attendance, entries = handler._month_attendance(store, month)
                report = handler._check_report(store, month, attendance, entries, handler._balance_summary(store, month))
            safe_types = {"no_records", "empty_days", "overtime", "holiday_work", "weekly_rest",
                          "overlap", "rest", "legal_weekly", "legal_night", "legal_yearly_overtime"}
            items = [item for item in report.get("items", []) if item.get("type") in safe_types]
            ignored = [item for item in report.get("ignored_items", []) if item.get("type") in safe_types]
            counts = {severity: sum(item.get("severity") == severity for item in items)
                      for severity in ("error", "warning", "info")}
            handler._json({"month": report["month"], "people": report["people"], "items": items,
                           "counts": counts, "ignored": len(ignored), "ignored_items": ignored, "redacted": True})
            return True
        if path not in {"/api/access/permissions", "/api/access/portal-links", "/api/access/announcements",
                        "/api/access/device-sessions",
                        "/api/access/requests", "/api/access/preference-windows", "/api/access/notifications"}:
            return False
        with handler._store() as store:
            if path == "/api/access/permissions":
                handler._json({"permissions": PERMISSIONS, "sensitive": sorted(SENSITIVE),
                               "effects": PERMISSION_EFFECTS, "users": store.users()})
            elif path == "/api/access/portal-links":
                rows = store.connection.execute(
                    "SELECT t.token_hash,t.employee_id,e.name,t.expires_at,t.revoked_at "
                    "FROM portal_tokens t JOIN employees e ON e.id=t.employee_id ORDER BY t.created_at DESC LIMIT 500").fetchall()
                links = []
                for row in rows:
                    link = dict(row)
                    activity = _plan_version_status(store, link["token_hash"], link["employee_id"])
                    link["plan_versions"] = activity["versions"]
                    link["last_seen_at"] = activity["last_seen_at"]
                    links.append(link)
                handler._json({"links": links})
            elif path == "/api/access/announcements":
                rows = store.connection.execute(
                    "SELECT a.id,a.employee_id,COALESCE(e.name,'Tüm aktif personel') AS audience,"
                    "a.title,a.message,a.created_at,a.expires_at,a.created_by,a.revoked_at "
                    "FROM portal_announcements a LEFT JOIN employees e ON e.id=a.employee_id "
                    "ORDER BY a.created_at DESC,a.id DESC LIMIT 500"
                ).fetchall()
                handler._json({"announcements": [{**dict(row), "id_text": str(row["id"])} for row in rows]})
            elif path == "/api/access/device-sessions":
                now = _now()
                rows = store.connection.execute(
                    "SELECT s.session_id,s.employee_id,e.name,s.created_at,s.last_seen_at,s.expires_at,s.revoked_at,"
                    "CASE WHEN s.revoked_at IS NULL AND s.expires_at>? AND e.active=1 "
                    "AND t.revoked_at IS NULL AND t.expires_at>? THEN 1 ELSE 0 END AS active "
                    "FROM portal_device_sessions s JOIN employees e ON e.id=s.employee_id "
                    "JOIN portal_tokens t ON t.token_hash=s.token_hash "
                    "ORDER BY s.created_at DESC LIMIT 500",
                    (now, now),
                )
                handler._json({"sessions": [dict(row) for row in rows]})
            elif path == "/api/access/requests":
                if set(query) - {"before"} or ("before" in query and (
                        len(query["before"]) != 1
                        or not re.fullmatch(r"[1-9][0-9]{0,18}", query["before"][0])
                        or int(query["before"][0]) > 2**63 - 1)):
                    raise ValueError("Talep sayfası geçersiz; listeyi yeniden açın.")
                before = int(query["before"][0]) if "before" in query else None
                rows = store.connection.execute(
                    "SELECT r.*,e.name FROM portal_requests r JOIN employees e ON e.id=r.employee_id "
                    + ("WHERE r.id<? " if before is not None else "")
                    + "ORDER BY r.id DESC LIMIT 501", (before,) if before is not None else ()).fetchall()
                next_before = str(rows[499]["id"]) if len(rows) > 500 else None
                rows = rows[:500]
                windows = preference_windows(store)
                requests = [dict(row) for row in rows]
                for request in requests:
                    request["preference_collection"] = preference_classification(
                        windows, request["kind"], request["start_date"], request["end_date"],
                        request["created_at"], request["id"])
                    request["id_text"] = str(request["id"])
                handler._json({"requests": requests, "next_before": next_before})
            elif path == "/api/access/preference-windows":
                handler._json({"windows": preference_window_data(store),
                               "can_open": not handler.current_user or handler.current_user.get("role") == "admin"})
            else:
                recipient = (handler.current_user or {}).get("username", "")
                with store.connection:
                    store.connection.execute(
                        "UPDATE access_notifications SET delivered_at=? WHERE recipient=? AND delivered_at IS NULL",
                        (_now(), recipient))
                    rows = store.connection.execute(
                        "SELECT id,category,message,created_at,delivered_at,read_at FROM access_notifications "
                        "WHERE recipient=? ORDER BY id DESC LIMIT 200", (recipient,)).fetchall()
                handler._json({"notifications": [{**dict(row), "id_text": str(row["id"])} for row in rows]})
        return True


def handle_write(handler, method, path):
        routes = {("PUT", "/api/access/permissions"), ("POST", "/api/access/portal-links"),
                  ("POST", "/api/access/portal-links/revoke"), ("POST", "/api/access/requests/review"),
                  ("POST", "/api/access/announcements"), ("POST", "/api/access/announcements/revoke"),
                  ("POST", "/api/access/device-sessions/revoke"), ("POST", "/api/access/preference-windows"),
                  ("POST", "/api/access/notifications/read")}
        if (method, path) not in routes:
            return False
        payload = handler._read_json(8192)
        with handler._store() as store, store.connection:
            if path in ("/api/access/announcements", "/api/access/announcements/revoke",
                        "/api/access/portal-links", "/api/access/portal-links/revoke",
                        "/api/access/device-sessions/revoke"):
                import operations
                authorize = operations._session_authorizer(handler, store, "portal.manage")
                authorize()
                if path in ("/api/access/announcements", "/api/access/announcements/revoke"):
                    store._backup_before_change()
                store.connection.execute("BEGIN IMMEDIATE")
                authorize()
            if path == "/api/access/preference-windows":
                if handler.current_user and handler.current_user.get("role") != "admin":
                    raise ValueError("Tercih toplama dönemi yalnız yönetici tarafından açılabilir.")
                import operations
                authorize = operations._manager_authorizer(handler, store)
                authorize()
                store._backup_before_change()
                store.connection.execute("BEGIN IMMEDIATE")
                authorize()
                result = {"window": open_preference_window(store, payload)}
            elif path == "/api/access/permissions":
                if set(payload) != {"username", "permissions", "confirm_sensitive"} or not isinstance(payload["username"], str):
                    raise ValueError("Yetki bilgisi geçersiz.")
                permissions = payload["permissions"]
                if not isinstance(permissions, list) or not all(isinstance(p, str) for p in permissions) \
                        or len(permissions) != len(set(permissions)) or set(permissions) - PERMISSIONS.keys() \
                        or not isinstance(payload["confirm_sensitive"], bool):
                    raise ValueError("Yetki listesi geçersiz.")
                import operations
                authorize = operations._manager_authorizer(handler, store)
                authorize()
                store.connection.execute("BEGIN IMMEDIATE")
                authorize()
                records = store._user_records()
                record = next ( (r for r in records if r["username"].casefold() == payload["username"].strip().casefold()), None)
                if not record or record.get("role") != "operator":
                    raise ValueError("Özel yetkili kullanıcı seçin.")
                previous = set(record.get("permissions", []))
                if (set(permissions) - previous) & SENSITIVE and not payload["confirm_sensitive"]:
                    raise ValueError("Hassas yetkileri ayrıca onaylayın.")
                record["permissions"] = sorted(permissions)
                store._write_setting("users", records)
                store.record_change("access.permissions", f"{record['username']} yetkileri değiştirildi",
                                    {"before": sorted(previous), "after": record["permissions"]})
                result = {"users": store.users()}
            elif path == "/api/access/portal-links":
                if set(payload) != {"employee_id", "days"} or type(payload["employee_id"]) is not int \
                        or type(payload["days"]) is not int or not 1 <= payload["days"] <= 90:
                    raise ValueError("Personel veya süre geçersiz.")
                if payload["employee_id"] > 2**53 - 1:
                    raise ValueError("Personel kimliği güvenle okunamadı; bağlantı oluşturulmadı.")
                if not store.connection.execute("SELECT 1 FROM employees WHERE id=? AND active=1", (payload["employee_id"],)).fetchone():
                    raise ValueError("Aktif personel bulunamadı.")
                token = secrets.token_urlsafe(32)
                expiry = _now() + payload["days"] * 86400
                store.connection.execute("INSERT INTO portal_tokens VALUES (?,?,?,?,?)",
                                         (_token_hash(token), payload["employee_id"], expiry, None, _now()))
                store.record_change("access.portal.create", f"Personel bağlantısı oluşturuldu: {payload['employee_id']}")
                phone = getattr(handler.server, "phone", None)
                addresses = phone.status().get("urls", []) if phone else []
                origins = []
                for address in addresses:
                    parsed = urlsplit(address)
                    if parsed.scheme in ("http", "https") and parsed.netloc:
                        origins.append(f"{parsed.scheme}://{parsed.netloc}")
                result = {"path": "/employee-portal/" + token, "expires_at": expiry, "origins": origins}
            elif path == "/api/access/announcements":
                if set(payload) != {"employee_id", "title", "message", "days"}:
                    raise ValueError("Duyuru bilgileri geçersiz.")
                employee_id = payload["employee_id"]
                if type(employee_id) is int and employee_id > 2**53 - 1:
                    raise ValueError("Personel kimliği güvenle okunamadı; duyuru oluşturulmadı.")
                if employee_id is not None and (type(employee_id) is not int or employee_id < 1
                        or not store.connection.execute(
                            "SELECT 1 FROM employees WHERE id=? AND active=1", (employee_id,)
                        ).fetchone()):
                    raise ValueError("Etkin personel seçin veya tüm aktif personeli hedefleyin.")
                title = " ".join(payload["title"].split()) if isinstance(payload["title"], str) else ""
                message = payload["message"].strip() if isinstance(payload["message"], str) else ""
                days = payload["days"]
                if (not 1 <= len(title) <= 100 or not 1 <= len(message) <= 1000
                        or type(days) is not int or not 1 <= days <= 90):
                    raise ValueError("Duyuru başlığı, metni veya geçerlilik süresi geçersiz.")
                now = _now()
                cursor = store.connection.execute(
                    "INSERT INTO portal_announcements "
                    "(employee_id,title,message,created_at,expires_at,created_by) VALUES (?,?,?,?,?,?)",
                    (employee_id, title, message, now, now + days * 86400,
                     (handler.current_user or {}).get("username", "")),
                )
                announcement_id = cursor.lastrowid
                store.record_change(
                    "access.portal.announcement.create", f"Personel portalı duyurusu oluşturuldu: {announcement_id}",
                    {"announcement_id": announcement_id, "employee_id": employee_id, "days": days},
                )
                result = {"id": announcement_id, "id_text": str(announcement_id), "expires_at": now + days * 86400}
            elif path == "/api/access/announcements/revoke":
                if set(payload) != {"id"}:
                    raise ValueError("Duyuru seçimi geçersiz.")
                identifier = payload["id"]
                if type(identifier) is int and identifier > 2**53 - 1:
                    raise ValueError("Duyuru kimliği güvenle okunamadı; duyuru iptal edilmedi.")
                if isinstance(identifier, str) and re.fullmatch(r"[1-9][0-9]{0,18}", identifier):
                    identifier = int(identifier)
                if type(identifier) is not int or not 1 <= identifier <= 2**63 - 1:
                    raise ValueError("Duyuru seçimi geçersiz.")
                changed = store.connection.execute(
                    "UPDATE portal_announcements SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                    (_now(), identifier),
                ).rowcount
                if not changed:
                    raise ValueError("Etkin duyuru bulunamadı.")
                store.record_change("access.portal.announcement.revoke",
                                    f"Personel portalı duyurusu iptal edildi: {identifier}",
                                    {"announcement_id": identifier})
                result = {"ok": True}
            elif path == "/api/access/portal-links/revoke":
                if set(payload) != {"token_hash"} or not isinstance(payload["token_hash"], str) \
                        or not re.fullmatch(r"[a-f0-9]{64}", payload["token_hash"]):
                    raise ValueError("Bağlantı geçersiz.")
                changed = store.connection.execute(
                    "UPDATE portal_tokens SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL", (_now(), payload["token_hash"])).rowcount
                if not changed:
                    raise ValueError("Bağlantı bulunamadı veya iptal edilmiş.")
                store.connection.execute(
                    "UPDATE portal_device_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                    (_now(), payload["token_hash"]),
                )
                store.record_change("access.portal.revoke", "Personel bağlantısı iptal edildi")
                result = {"ok": True}
            elif path == "/api/access/device-sessions/revoke":
                if set(payload) != {"session_id"} or not isinstance(payload["session_id"], str) \
                        or not re.fullmatch(r"[a-f0-9]{24}", payload["session_id"]):
                    raise ValueError("Cihaz oturumu geçersiz.")
                changed = store.connection.execute(
                    "UPDATE portal_device_sessions SET revoked_at=? "
                    "WHERE session_id=? AND revoked_at IS NULL AND expires_at>?",
                    (_now(), payload["session_id"], _now()),
                ).rowcount
                if not changed:
                    raise ValueError("Cihaz oturumu bulunamadı veya zaten kapalı.")
                store.record_change("access.portal.device_revoke", "Personel cihaz oturumu kapatıldı")
                result = {"ok": True}
            elif path == "/api/access/requests/review":
                if set(payload) != {"id", "decision"} or payload["decision"] not in ("accepted", "rejected"):
                    raise ValueError("İnceleme bilgisi geçersiz.")
                identifier = payload["id"]
                if type(identifier) is int and identifier > 2**53 - 1:
                    raise ValueError("Büyük talep kimliği metin olarak gönderilmelidir; listeyi yenileyin.")
                if isinstance(identifier, str) and re.fullmatch(r"[1-9][0-9]{0,18}", identifier):
                    identifier = int(identifier)
                if type(identifier) is not int or not 1 <= identifier <= 2**63 - 1:
                    raise ValueError("Talep kimliği geçersiz.")
                import operations
                authorize = operations._session_authorizer(handler, store, "portal.review")
                authorize()
                store._backup_before_change()
                store.connection.execute("BEGIN IMMEDIATE")
                authorize()
                changed = store.connection.execute(
                    "UPDATE portal_requests SET status=?,reviewed_at=?,reviewer=? WHERE id=? AND status='pending'",
                    (payload["decision"], _now(), (handler.current_user or {}).get("username", ""), identifier)).rowcount
                if not changed:
                    raise ValueError("Talep bulunamadı veya daha önce incelendi.")
                store.record_change("access.portal.review", f"Personel talebi incelendi: {identifier}",
                                    {"request_id": str(identifier), "decision": payload["decision"], "previous_status": "pending",
                                     "status": payload["decision"]})
                result = {"ok": True, "status": payload["decision"], "processed": False}
            else:
                if set(payload) != {"id"}:
                    raise ValueError("Bildirim geçersiz.")
                identifier = payload["id"]
                if type(identifier) is int and identifier > 2**53 - 1:
                    raise ValueError("Bildirim kimliği güvenle okunamadı; bildirim değiştirilmedi.")
                if isinstance(identifier, str) and re.fullmatch(r"[1-9][0-9]{0,18}", identifier):
                    identifier = int(identifier)
                if type(identifier) is not int or not 1 <= identifier <= 2**63 - 1:
                    raise ValueError("Bildirim geçersiz.")
                changed = store.connection.execute(
                    "UPDATE access_notifications SET read_at=COALESCE(read_at,?) WHERE id=? AND recipient=?",
                    (_now(), identifier, (handler.current_user or {}).get("username", ""))).rowcount
                if not changed:
                    raise ValueError("Bildirim bulunamadı.")
                result = {"ok": True}
        handler._json(result)
        return True
