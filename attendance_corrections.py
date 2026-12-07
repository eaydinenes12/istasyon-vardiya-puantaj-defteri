from __future__ import annotations

import json
import re
import secrets
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import controls
import operations
import scheduling


def initialize(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS attendance_corrections (
            id TEXT PRIMARY KEY, month TEXT NOT NULL, day TEXT NOT NULL, employee_id INTEGER NOT NULL,
            code TEXT NOT NULL, reason TEXT NOT NULL, evidence TEXT NOT NULL, requested_by TEXT NOT NULL,
            created_at TEXT NOT NULL, status TEXT NOT NULL, decided_by TEXT, decided_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS attendance_corrections_pending
            ON attendance_corrections(month,day,employee_id) WHERE status='pending';
        CREATE TABLE IF NOT EXISTS late_pdks_imports (
            id TEXT PRIMARY KEY, month TEXT NOT NULL, file TEXT NOT NULL, imported_at TEXT NOT NULL,
            imported_by TEXT NOT NULL, records TEXT NOT NULL, record_count INTEGER NOT NULL,
            source_health TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','reviewed')),
            reviewed_by TEXT, reviewed_at TEXT, review_note TEXT
        );
        CREATE INDEX IF NOT EXISTS late_pdks_imports_month
            ON late_pdks_imports(month, imported_at DESC);
        CREATE TABLE IF NOT EXISTS pdks_event_reviews (
            id TEXT PRIMARY KEY, month TEXT NOT NULL, day TEXT NOT NULL,
            employee_id INTEGER NOT NULL REFERENCES employees(id),
            kind TEXT NOT NULL CHECK(kind IN ('late','early')),
            fingerprint TEXT NOT NULL UNIQUE, event_json TEXT NOT NULL,
            reason TEXT NOT NULL, decision TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS pdks_event_reviews_month ON pdks_event_reviews(month, created_at);
    """)


def queue_late_pdks_import_in_transaction(store, month, filename, records, source_health, *, preview_id=None):
    month = scheduling.validate_month(month)
    if not isinstance(filename, str) or not isinstance(records, list) or not records:
        raise ValueError("Geç PDKS aktarım kaydı geçersiz.")
    if not isinstance(source_health, dict):
        raise ValueError("PDKS kaynak sağlık bilgisi geçersiz.")
    connection = store.connection
    if not connection.in_transaction:
        raise RuntimeError("Geç PDKS kuyruğu yazımı etkin işlem gerektirir.")
    if month not in store.locked_periods():
        raise ValueError("Dönem kilidi kaldırılmış; PDKS kaynağını normal aktarım akışında kaydedin.")
    identifier = secrets.token_hex(16)
    imported_at = datetime.now(timezone.utc).isoformat()
    source_file = Path(filename).name[:120]
    connection.execute(
        "INSERT INTO late_pdks_imports "
        "(id,month,file,imported_at,imported_by,records,record_count,source_health,status,"
        "reviewed_by,reviewed_at,review_note) VALUES (?,?,?,?,?,?,?,?,'pending',NULL,NULL,NULL)",
        (identifier, month, source_file, imported_at, store.actor or store.user_name(),
         json.dumps(records, ensure_ascii=False, separators=(",", ":")),
         len(records),
         json.dumps(source_health, ensure_ascii=False, separators=(",", ":"))),
    )
    store.record_change("pdks.late_import_queued", "Kilitli döneme geç PDKS kaydı incelemeye alındı", {
        "id": identifier, "month": month, "file": source_file, "records": len(records),
        "previous_status": None, "status": "pending",
    })
    if preview_id is not None:
        connection.execute(
            "DELETE FROM continuity_previews WHERE id=? AND kind='pdks'", (preview_id,),
        )
    return {
        "queued": True, "queue_id": identifier, "month": month,
        "records": len(records), "attendance_changed": False,
    }


def queue_late_pdks_import(store, month, filename, records, source_health, *, preview_id=None):
    connection = store.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        result = queue_late_pdks_import_in_transaction(
            store, month, filename, records, source_health, preview_id=preview_id,
        )
        connection.commit()
        return result
    except Exception:
        connection.rollback()
        raise


def list_late_pdks_imports(store, month):
    month = scheduling.validate_month(month)
    return [dict(row) for row in store.connection.execute(
        "SELECT id,month,file,imported_at,imported_by,status,reviewed_by,reviewed_at,review_note,"
        "record_count "
        "FROM late_pdks_imports WHERE month=? ORDER BY imported_at DESC",
        (month,),
    )]


def late_pdks_import_details(store, identifier):
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise ValueError("Geç PDKS kayıt kimliği geçersiz.")
    row = store.connection.execute(
        "SELECT id,month,file,imported_at,imported_by,status,reviewed_by,reviewed_at,review_note,"
        "records,source_health FROM late_pdks_imports WHERE id=?",
        (identifier,),
    ).fetchone()
    if row is None:
        raise ValueError("Geç PDKS aktarımı bulunamadı.")
    result = dict(row)
    result["records"] = json.loads(result["records"])
    result["source_health"] = json.loads(result["source_health"])
    return result


def review_late_pdks_import(store, payload, authorize=None):
    if (not isinstance(payload, dict) or set(payload) != {"id", "note"}
            or not isinstance(payload["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", payload["id"])
            or not isinstance(payload["note"], str) or not 3 <= len(payload["note"].strip()) <= 500):
        raise ValueError("Geç PDKS inceleme bilgileri geçersiz.")
    connection = store.connection
    if connection.in_transaction:
        raise ValueError("Açık işlem içinde geç PDKS incelemesi yedeklenemez.")
    if authorize:
        authorize()
    store._backup_before_change()
    connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        row = connection.execute(
            "SELECT month FROM late_pdks_imports WHERE id=? AND status='pending'", (payload["id"],),
        ).fetchone()
        if row is None:
            raise ValueError("Bekleyen geç PDKS aktarımı bulunamadı.")
        reviewed_at = datetime.now(timezone.utc).isoformat()
        actor = store.actor or store.user_name()
        connection.execute(
            "UPDATE late_pdks_imports SET status='reviewed',reviewed_by=?,reviewed_at=?,review_note=? "
            "WHERE id=? AND status='pending'",
            (actor, reviewed_at, payload["note"].strip(), payload["id"]),
        )
        store.record_change("pdks.late_import_reviewed", "Geç PDKS aktarımı incelendi", {
            "id": payload["id"], "month": row["month"], "previous_status": "pending", "status": "reviewed",
        })
        connection.commit()
        return {"id": payload["id"], "status": "reviewed", "reviewed_at": reviewed_at}
    except Exception:
        connection.rollback()
        raise


def pdks_event_fingerprints(result, source, schedule_revision):
    source_hash = operations._fingerprint(source)
    for item in result.get("items", []):
        if item["type"] in ("late", "early"):
            item["review_fingerprint"] = operations._fingerprint({
                "source": source_hash, "schedule": schedule_revision,
                "tolerance": result["tolerance_minutes"], "event": item,
            })


def list_pdks_event_reviews(store, month):
    month = scheduling.validate_month(month)
    rows = store.connection.execute(
        "SELECT id,month,day,employee_id,kind,fingerprint,event_json,reason,decision,actor,created_at "
        "FROM pdks_event_reviews WHERE month=? ORDER BY created_at DESC,id DESC", (month,),
    )
    items = []
    for row in rows:
        item = dict(row)
        item["event"] = json.loads(item.pop("event_json"))
        items.append(item)
    return items


def review_pdks_event(handler, store, payload, authorize=None):
    required = {"month", "date", "employee_id", "kind", "tolerance", "fingerprint", "reason", "decision"}
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValueError("PDKS olay incelemesi alanları geçersiz.")
    month = scheduling.validate_month(payload["month"])
    if not isinstance(payload["date"], str):
        raise ValueError("PDKS olay tarihi geçersiz.")
    validate_cell(month, payload["date"], payload["employee_id"])
    validate_safe_employee_id(payload["employee_id"])
    if (payload["kind"] not in ("late", "early") or type(payload["tolerance"]) is not int
            or not 0 <= payload["tolerance"] <= 120
            or not isinstance(payload["fingerprint"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", payload["fingerprint"])):
        raise ValueError("PDKS olay seçimi geçersiz.")
    for field in ("reason", "decision"):
        if not isinstance(payload[field], str) or not 3 <= len(payload[field].strip()) <= 500:
            raise ValueError("Gerekçe ve inceleme sonucu 3–500 karakter olmalıdır.")
    connection = store.connection
    if connection.in_transaction:
        raise ValueError("Açık işlem içinde PDKS incelemesi yedeklenemez.")
    if authorize:
        authorize()
    store._backup_before_change()
    connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        result = handler._pdks_result(store, month, payload["tolerance"])
        event = next((item for item in result.get("items", [])
                      if item["type"] == payload["kind"] and item["date"] == payload["date"]
                      and item["employee_id"] == payload["employee_id"]
                      and item.get("review_fingerprint") == payload["fingerprint"]), None)
        if event is None:
            raise ValueError("PDKS kaynağı, plan veya bulgu değişti; karşılaştırmayı yenileyin.")
        if connection.execute("SELECT 1 FROM pdks_event_reviews WHERE fingerprint=?",
                              (payload["fingerprint"],)).fetchone():
            raise ValueError("Bu kaynak sürümündeki olay zaten incelendi; geçmişi yenileyin.")
        identifier = secrets.token_hex(16)
        now = datetime.now(timezone.utc).isoformat()
        connection.execute(
            "INSERT INTO pdks_event_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (identifier, month, payload["date"], payload["employee_id"], payload["kind"],
             payload["fingerprint"], json.dumps(event, ensure_ascii=False), payload["reason"].strip(),
             payload["decision"].strip(), store.actor or store.user_name(), now),
        )
        store.record_change("pdks.event_review", "PDKS olay incelemesi kaydedildi", {
            "id": identifier, "month": month, "employee_id": payload["employee_id"], "date": payload["date"],
            "kind": payload["kind"],
        })
        connection.commit()
        return {"id": identifier}
    except Exception:
        connection.rollback()
        raise


def evidence(handler, store, month, day, employee_id, proposed_code=None):
    attendance, entries, saved = handler._attendance_for(store, month)
    person = next((row for row in attendance["rows"] if row["employee_id"] == employee_id), None)
    if person is None:
        raise ValueError("Personel seçilen ayın puantajında bulunamadı.")
    plan = [{"section": row["section"], "value": controls.day_label(row["days"][day])}
            for row in entries if row["employee_id"] == employee_id and day in row["days"]]
    key = controls.name_key(person["name"])
    people = store.people()
    matched = [row for row in people if controls.name_key(row["name"]) == key]
    pdks = store._setting("pdks_records", {}).get(month, {})
    records = [row for row in pdks.get("records", []) if row["date"] == day]
    legacy_matches = [row for row in records
                      if "employee_id" not in row and controls.name_key(row["name"]) == key]
    ambiguous = len(matched) != 1 and bool(legacy_matches)
    punches = [{"in": row["in"], "out": row["out"]} for row in records
               if (type(row.get("employee_id")) is int and row["employee_id"] == employee_id) or (
                   "employee_id" not in row and len(matched) == 1 and controls.name_key(row["name"]) == key
               )]
    manual = saved["overrides"].get(day, {}).get(str(employee_id))
    imports = [
        {"occurred_at": item["occurred_at"], "actor": item["actor"],
         "file": item["details"].get("file", ""), "codes": item["details"].get("codes")}
        for item in store.change_history(500, action="attendance.import_excel")
        if item["details"].get("month") == month
    ]
    corrections = [
        {key: row[key] for key in ("id", "code", "reason", "requested_by", "created_at",
                                    "status", "decided_by", "decided_at")}
        for row in store.connection.execute(
            "SELECT id,code,reason,requested_by,created_at,status,decided_by,decided_at "
            "FROM attendance_corrections WHERE month=? AND day=? AND employee_id=? "
            "ORDER BY created_at DESC LIMIT 50",
            (month, day, employee_id),
        )
    ]
    schedule_source = store.schedule_month(month)
    history = store.archive_revisions("attendance", month)
    pdks_source = {
        key: pdks.get(key, "") for key in ("file", "imported_at", "actor") if pdks.get(key)
    }
    result = {
        "name": person["name"], "plan": plan, "schedule_revision": schedule_source["revision"],
        "punches": punches, "pdks_source": pdks_source, "ambiguous": ambiguous,
        "code": person["codes"].get(day, ""), "manual": manual,
        "attendance_revision": saved["revision"], "attendance_revisions": history["revisions"][:20],
        "imports": imports, "corrections": corrections,
        "monthly_code_totals": {
            "before": dict(sorted(Counter(code for code in person["codes"].values() if code).items())),
        },
    }
    if proposed_code is not None:
        normalized_code = scheduling.normalize_attendance_code(proposed_code)
        if not normalized_code:
            raise ValueError("Önerilen puantaj kodu geçersiz.")
        proposed_codes = dict(person["codes"])
        proposed_codes[day] = normalized_code
        result["monthly_code_totals"]["after"] = dict(sorted(
            Counter(code for code in proposed_codes.values() if code).items()
        ))
    source = {
        key: value for key, value in result.items()
        if key not in {"corrections", "monthly_code_totals"}
    }
    return {**result, "fingerprint": operations._fingerprint(source)}


def create(handler, store, payload, authorize=None):
    required = {"month", "date", "employee_id", "code", "reason", "fingerprint"}
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValueError("Puantaj düzeltme isteği geçersiz.")
    month = scheduling.validate_month(payload["month"])
    day, employee_id = payload["date"], payload["employee_id"]
    validate_cell(month, day, employee_id)
    validate_safe_employee_id(employee_id)
    reason = payload["reason"]
    if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 500:
        raise ValueError("Düzeltme gerekçesi 3–500 karakter olmalıdır.")
    code = scheduling.normalize_attendance_code(payload["code"])
    if not code:
        raise ValueError("Yeni bir puantaj kodu girin.")
    connection = store.connection
    connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        store.assert_periods_unlocked([month])
        current = evidence(handler, store, month, day, employee_id)
        if current["fingerprint"] != payload["fingerprint"] or code == current["code"]:
            raise ValueError("Kaynak değişti veya yeni kod mevcut kodla aynı.")
        if connection.execute(
            "SELECT 1 FROM attendance_corrections WHERE month=? AND day=? AND employee_id=? AND status='pending'",
            (month, day, employee_id),
        ).fetchone():
            raise ValueError("Bu gün için zaten bekleyen bir düzeltme var.")
        identifier = secrets.token_hex(16)
        connection.execute(
            "INSERT INTO attendance_corrections VALUES (?,?,?,?,?,?,?,?,?,'pending',NULL,NULL)",
            (identifier, month, day, employee_id, code, reason.strip(), current["fingerprint"],
             store.actor or store.user_name(),
             datetime.now(timezone.utc).isoformat()),
        )
        store.record_change("attendance.correction_request", "Puantaj düzeltmesi beklemeye alındı",
                            {"id": identifier, "previous_status": None, "status": "pending"})
        connection.commit()
        return {"id": identifier}
    except Exception:
        connection.rollback()
        raise


def validate_safe_employee_id(employee_id):
    if type(employee_id) is not int or not 1 <= employee_id < 2**53:
        raise ValueError("Personel kimliği güvenle okunamıyor; işlem yapılmadı.")


def validate_cell(month, day, employee_id):
    if type(employee_id) is not int or employee_id <= 0 or day not in {
        value.isoformat() for value in scheduling.month_dates(month)
    }:
        raise ValueError("Personel veya puantaj tarihi geçersiz.")


def list_requests(store, month, *, admin):
    query = "SELECT * FROM attendance_corrections WHERE month=?"
    args = (month,) if admin else (month, store.actor or store.user_name())
    if not admin:
        query += " AND requested_by=?"
    return [dict(row) for row in store.connection.execute(query + " ORDER BY created_at DESC LIMIT 200", args)]


def decide(handler, store, payload, authorize=None):
    if (not isinstance(payload, dict) or set(payload) != {"month", "id", "approve"}
            or type(payload["approve"]) is not bool or not isinstance(payload["id"], str)):
        raise ValueError("Düzeltme kararı geçersiz.")
    month = scheduling.validate_month(payload["month"])
    identifier = payload["id"]
    if authorize:
        authorize()

    def update():
        if authorize:
            authorize()
        request = store.connection.execute(
            "SELECT * FROM attendance_corrections WHERE id=? AND month=? AND status='pending'", (identifier, month),
        ).fetchone()
        if request is None:
            raise ValueError("Bekleyen düzeltme bulunamadı.")
        if payload["approve"]:
            validate_safe_employee_id(request["employee_id"])
            current = evidence(handler, store, month, request["day"], request["employee_id"])
            if request["evidence"] != current["fingerprint"]:
                raise ValueError("Plan, PDKS veya puantaj değişti; talebi reddedip yeniden oluşturun.")
        status = "approved" if payload["approve"] else "rejected"
        store.connection.execute(
            "UPDATE attendance_corrections SET status=?, decided_by=?, decided_at=? WHERE id=?",
            (status, store.actor or store.user_name(), datetime.now(timezone.utc).isoformat(), identifier),
        )
        if not payload["approve"]:
            store.record_change("attendance.correction_reject", "Puantaj düzeltmesi reddedildi",
                                {"id": identifier, "previous_status": "pending", "status": "rejected"})
            return None
        saved = store.attendance_month(month)
        saved.pop("revision")
        saved["overrides"].setdefault(request["day"], {})[str(request["employee_id"])] = request["code"]
        return saved

    if payload["approve"]:
        revision = store._save_month(
            "attendance_months", month, None, store.attendance_month(month)["revision"],
            change_action="attendance.correction_approve", change_summary="Puantaj düzeltmesi onaylandı",
            change_details={"id": identifier, "previous_status": "pending", "status": "approved"},
            prepare_payload=update,
        )
        if revision is None:
            raise ValueError("Puantaj yeniden değişti; tekrar inceleyin.")
    else:
        store._backup_before_change()
        store.connection.execute("BEGIN IMMEDIATE")
        try:
            update()
            store.connection.commit()
        except Exception:
            store.connection.rollback()
            raise
    return {"id": identifier, "status": "approved" if payload["approve"] else "rejected"}
