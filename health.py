"""Veri sağlığı denetimi ve güvenli onarım (başlangıç kontrolü)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

JSON_TABLES = ("schedule_months", "attendance_months", "app_settings", "archive_revisions")
CLOUD_SYNC_ENV = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")


def cloud_sync_root(path: Any) -> str:
    """Return a detected OneDrive root containing ``path``, without checking sync status."""
    try:
        target = Path(path).resolve()
    except (OSError, TypeError, ValueError):
        return ""
    for name in CLOUD_SYNC_ENV:
        root = os.environ.get(name)
        if not root:
            continue
        try:
            resolved = Path(root).resolve()
            target.relative_to(resolved)
        except (OSError, ValueError):
            continue
        return str(resolved)
    for parent in (target, *target.parents):
        if parent.name.casefold().startswith("onedrive"):
            return str(parent)
    return ""


def _issue(code: str, level: str, message: str, count: int = 1, repairable: bool = False) -> dict[str, Any]:
    return {"code": code, "level": level, "message": message, "count": count, "repairable": repairable}


def _bad_json_rows(connection, table: str) -> list[Any]:
    key = "name" if table == "app_settings" else ("id" if table == "archive_revisions" else "period")
    bad = []
    for row in connection.execute(f"SELECT {key} AS k, payload FROM {table}"):
        try:
            json.loads(row["payload"])
        except (TypeError, ValueError):
            bad.append(row["k"])
    return bad


def _employee_ids(connection) -> set[int]:
    return {int(row["id"]) for row in connection.execute("SELECT id FROM employees")}


def _orphan_profiles(store) -> list[str]:
    profiles = store._setting("employee_profiles", {})
    if not isinstance(profiles, dict):
        return []
    ids = _employee_ids(store.connection)
    return [key for key in profiles if not str(key).isdigit() or int(key) not in ids]


def _orphan_rows(connection, table: str) -> int:
    return int(connection.execute(
        f"SELECT COUNT(*) FROM {table} WHERE employee_id NOT IN (SELECT id FROM employees)"
    ).fetchone()[0])


def _integration_health(store) -> list[dict[str, Any]]:
    connection = store.connection
    tables = {
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    results: list[dict[str, Any]] = []

    mail_settings = None
    mail_history: list[Any] = []
    if "mail_delivery_settings" in tables:
        mail_settings = connection.execute(
            "SELECT enabled FROM mail_delivery_settings WHERE id=1"
        ).fetchone()
    if "mail_delivery_history" in tables:
        mail_history = connection.execute(
            "SELECT attempted_at,status FROM mail_delivery_history ORDER BY id DESC LIMIT 200"
        ).fetchall()
    last_mail_success = next(
        (row["attempted_at"] for row in mail_history if row["status"] == "sent"), None
    )
    latest_mail = mail_history[0] if mail_history else None
    mail_failures = sum(1 for row in mail_history if row["status"] != "sent")
    if mail_settings is None:
        mail_status = "unknown"
        mail_message = "E-posta ayar kaydı bulunamadı; sağlayıcı bağlantısı doğrulanmadı."
    elif not mail_settings["enabled"]:
        mail_status = "info"
        mail_message = "E-posta gönderimi kapalı; canlı bağlantı denetimi yapılmadı."
    elif latest_mail is None:
        mail_status = "unknown"
        mail_message = "Kayıtlı teslim denemesi yok; SMTP bağlantısı doğrulanmadı."
    elif latest_mail["status"] == "sent":
        mail_status = "ok"
        mail_message = "Son kayıtlı gönderim denemesi başarılı; alıcıya teslim doğrulanmış değildir."
    else:
        mail_status = "error" if latest_mail["status"] in {"failed", "partial"} else "warning"
        mail_message = "Son kayıtlı gönderim denemesi tamamlanmadı; hata ayrıntısı gizlilik için gösterilmez."
    results.append({
        "id": "email-delivery",
        "name": "E-posta gönderim kayıtları",
        "status": mail_status,
        "message": mail_message,
        "last_attempt_at": latest_mail["attempted_at"] if latest_mail else None,
        "last_success_at": last_mail_success,
        "non_successful_attempts_in_last_200": mail_failures,
        "history_limit": 200,
        "latency_measured": False,
    })

    try:
        saved_pdks = store._setting("pdks_records", {})
    except (TypeError, json.JSONDecodeError):
        saved_pdks = None
    pdks_sources = []
    malformed_pdks = not isinstance(saved_pdks, dict)
    if isinstance(saved_pdks, dict):
        for month, item in saved_pdks.items():
            if not isinstance(item, dict):
                malformed_pdks = True
                continue
            records = item.get("records")
            source_health = item.get("source_health")
            counts = source_health.get("counts", {}) if isinstance(source_health, dict) else {}
            counts = counts if isinstance(counts, dict) else {}
            clean_counts = {
                key: value for key, value in counts.items()
                if key in {"duplicate", "missing", "midnight"}
                and isinstance(value, int) and not isinstance(value, bool) and value >= 0
            }
            imported_at = item.get("imported_at") if isinstance(item.get("imported_at"), str) else ""
            try:
                imported_timestamp = datetime.fromisoformat(imported_at).timestamp()
            except (ValueError, OSError, OverflowError):
                imported_timestamp = None
            pdks_sources.append({
                "month": str(month),
                "imported_at": imported_at,
                "imported_timestamp": imported_timestamp,
                "record_count": len(records) if isinstance(records, list) else None,
                "findings": clean_counts,
                "health_complete": isinstance(records, list) and set(clean_counts) == {"duplicate", "missing", "midnight"},
            })
    latest_pdks = max(
        pdks_sources, key=lambda item: (item["imported_timestamp"] is not None,
                                       item["imported_timestamp"] or 0, item["month"]), default=None
    )
    unknown_pdks_order = malformed_pdks or any(item["imported_timestamp"] is None for item in pdks_sources)
    unknown_time_findings = any(
        item["imported_timestamp"] is None and any(item["findings"].values())
        for item in pdks_sources
    )
    pdks_findings = sum(latest_pdks["findings"].values()) if latest_pdks else 0
    results.append({
        "id": "pdks-file-import",
        "name": "PDKS dosya aktarımları",
        "status": ("unknown" if latest_pdks is None else "warning" if pdks_findings or unknown_time_findings else
                   "ok" if latest_pdks["health_complete"] and not unknown_pdks_order else "unknown"),
        "message": (
            "PDKS kayıtları okunamıyor; aktarım sağlığı doğrulanmadı."
            if latest_pdks is None and malformed_pdks else
            "Kayıtlı PDKS aktarımı yok; cihaz bağlantısı ve aktarım sağlığı doğrulanmadı."
            if latest_pdks is None else
            "Zamanı okunamayan bir aktarımda kaynak uyarıları var; en son aktarım doğrulanmadı."
            if unknown_time_findings else
            "Seçilen aktarımda kaynak uyarıları var." if pdks_findings else
            "Bazı aktarım kayıtları veya zamanları okunamadı; en son aktarım doğrulanmadı."
            if unknown_pdks_order else
            "Son aktarımın kaynak inceleme bilgileri eksik; aktarım sağlığı doğrulanmadı."
            if not latest_pdks["health_complete"] else
            "Son kayıtlı dosya aktarımında kaynak uyarısı görünmüyor; cihaz bağlantısı doğrulanmış değildir."
        ),
        "last_attempt_at": latest_pdks["imported_at"] or None if latest_pdks else None,
        "last_success_at": (latest_pdks["imported_at"] or None
                            if latest_pdks and latest_pdks["health_complete"]
                            and not pdks_findings and not unknown_pdks_order else None),
        "month": latest_pdks["month"] if latest_pdks else None,
        "record_count": latest_pdks["record_count"] if latest_pdks else None,
        "findings": latest_pdks["findings"] if latest_pdks else {},
        "latency_measured": False,
    })

    if "late_pdks_imports" in tables:
        queue = connection.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending, "
            "MAX(imported_at) AS latest FROM late_pdks_imports"
        ).fetchone()
        total, pending = int(queue["total"] or 0), int(queue["pending"] or 0)
        results.append({
            "id": "pdks-late-review",
            "name": "PDKS geç aktarım incelemesi",
            "status": "warning" if pending else ("ok" if total else "info"),
            "message": (
                f"Yönetici incelemesi bekleyen {pending} kayıt var."
                if pending else "Bekleyen inceleme yok." if total else
                "Henüz geç aktarım inceleme kaydı yok."
            ),
            "last_attempt_at": queue["latest"],
            "last_success_at": None,
            "pending_count": pending,
            "latency_measured": False,
        })
    return results


def check(store) -> dict[str, Any]:
    connection = store.connection
    issues: list[dict[str, Any]] = []
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        issues.append(_issue("integrity", "error", f"Veritabanı bütünlük denetimi başarısız: {integrity}. Son sağlam yedeği geri yükleyin."))
    for table in JSON_TABLES:
        bad = _bad_json_rows(connection, table)
        if bad:
            issues.append(_issue(f"json:{table}", "error", f"{table} tablosunda okunamayan {len(bad)} kayıt var ({', '.join(map(str, bad[:5]))}).", len(bad), True))
    for table, label in (("attendance_events", "izin/rapor kaydı"), ("employee_balance_openings", "devir bakiyesi")):
        count = _orphan_rows(connection, table)
        if count:
            issues.append(_issue(f"orphan:{table}", "warning", f"Silinmiş personele ait {count} {label} kaldı.", count, True))
    orphans = _orphan_profiles(store)
    if orphans:
        issues.append(_issue("orphan:profiles", "warning", f"Silinmiş personele ait {len(orphans)} personel kartı kaldı.", len(orphans), True))
    names = [row["name"] for row in connection.execute("SELECT name FROM employees")]
    folded: dict[str, int] = {}
    for name in names:
        key = " ".join(name.split()).casefold()
        folded[key] = folded.get(key, 0) + 1
    duplicates = [name for name, count in folded.items() if count > 1]
    if duplicates:
        issues.append(_issue("duplicate-names", "warning", f"Aynı adı taşıyan personel kayıtları: {', '.join(duplicates[:5])}. Birini yeniden adlandırın veya silin.", len(duplicates)))
    backups = store.backups()
    mirror = store.backup_mirror_folder()
    if not backups:
        issues.append(_issue("no-backup", "warning", "Henüz hiç yedek alınmamış. Arşiv › Yedekler bölümünden yedek alın.", 1, True))
    else:
        latest = datetime.fromisoformat(backups[0]["created_at"])
        age = (datetime.now(timezone.utc) - latest).days
        if age > 7:
            issues.append(_issue("old-backup", "warning", f"Son yedek {age} gün önce alınmış.", 1, True))
        if mirror:
            mirror_backup = Path(mirror) / backups[0]["id"]
            try:
                mirror_valid = mirror_backup.is_file() and (
                    mirror_backup.stat().st_size == backups[0]["size_bytes"]
                )
                if mirror_valid and backups[0]["template_count"] is not None:
                    mirror_templates = store._template_backup_path(mirror_backup)
                    mirror_valid = mirror_templates.is_dir() and sum(
                        1 for item in mirror_templates.iterdir()
                        if item.is_file() and item.suffix.lower() == ".xlsx"
                    ) == backups[0]["template_count"]
            except OSError:
                mirror_valid = False
            if not mirror_valid:
                issues.append(_issue(
                    "backup-mirror", "warning",
                    "En son yerel yedeğin kopyası eksik veya güncel değil.",
                ))
            else:
                issues.append(_issue(
                    "backup-mirror-unverified", "info",
                    "Yedek kopyasında yalnız dosya boyutu ve varsa şablon sayısı kontrol edildi; "
                    "içerik veya bulut eşitlemesi doğrulanmadı. İçerik için Yedekler'de Kopyayı karşılaştır'ı kullanın.",
                ))
    synced = cloud_sync_root(store.path)
    if synced:
        # Inspect names only; a similar filename is not proof of a sync conflict.
        stem = store.path.stem.casefold()
        siblings = (p for p in store.path.parent.iterdir() if p.suffix.casefold() == store.path.suffix.casefold())
        possible_copies = sum(1 for p in siblings if p.is_file() and
                              p.stem.casefold().startswith((stem + "-", stem + " (", stem + " - ")))
        if possible_copies:
            issues.append(_issue("possible-sync-copy", "warning",
                                 "Aynı klasörde benzer adlı veritabanı dosyaları var. Bu tek başına eşitleme "
                                 "çakışması kanıtı değildir. Dosyaları birleştirmeyin veya silmeyin. Önce çalışan "
                                 "şubeyi ve yolu Uygulama bilgisi ekranından kontrol edin; Arşiv › Yedekler'den "
                                 "yedek alıp doğrulayın. Uygulamayı normal şekilde kapattıktan sonra OneDrive "
                                 "eşitleme durumunu ve kopyaları inceleyin.", possible_copies))
    if synced and (not mirror or cloud_sync_root(mirror)):
        issues.append(_issue(
            "cloud-sync", "info",
            f"Veritabanı OneDrive klasörü olarak algılanan konumda ({synced}); bulut eşitlemesi doğrulanmadı. Uygulama açıkken OneDrive dosyayı eşitlerse "
            "çakışma kopyaları oluşabilir. Arşiv › Yedekler › Yedek kopya klasörü bölümünden OneDrive dışında "
            "bir klasör seçerek yedeklerin ikinci kopyasını alın. Veritabanı kilidi tek başına eşitleme "
            "hatası anlamına gelmez; aynı veriyi başka bir açık uygulamanın kullanıp kullanmadığını kontrol edin.",
        ))
    level = "error" if any(item["level"] == "error" for item in issues) else (
        "warning" if any(item["level"] == "warning" for item in issues) else "ok")
    return {
        "status": level,
        "issues": issues,
        "last_backup": backups[0] if backups else None,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "people": len(names),
        "size_bytes": store.path.stat().st_size if store.path.exists() else 0,
        "integrations": _integration_health(store),
    }


def repair(store) -> dict[str, Any]:
    """Onarılabilir sorunları giderir; önce yedek alır. Sonuç denetimini döner."""
    before = check(store)
    if any(item["code"] == "integrity" for item in before["issues"]):
        raise ValueError("Veritabanı bütünlüğü bozuk; otomatik onarım yapılmadı. Yedekten geri yükleyin.")
    if not any(item["repairable"] for item in before["issues"]):
        return {"repaired": [], "backup": None, "health": before}
    backup = store.create_backup("before-repair")
    connection = store.connection
    repaired: list[str] = []
    with connection:
        for table in JSON_TABLES:
            bad = _bad_json_rows(connection, table)
            if bad:
                key = "name" if table == "app_settings" else ("id" if table == "archive_revisions" else "period")
                connection.executemany(f"DELETE FROM {table} WHERE {key}=?", [(item,) for item in bad])
                repaired.append(f"{table}: {len(bad)} okunamayan kayıt kaldırıldı")
        for table in ("attendance_events", "employee_balance_openings"):
            cursor = connection.execute(f"DELETE FROM {table} WHERE employee_id NOT IN (SELECT id FROM employees)")
            if cursor.rowcount:
                repaired.append(f"{table}: {cursor.rowcount} sahipsiz kayıt kaldırıldı")
        orphans = _orphan_profiles(store)
        if orphans:
            profiles = store._setting("employee_profiles", {})
            for key in orphans:
                profiles.pop(key, None)
            store._write_setting("employee_profiles", profiles)
            repaired.append(f"personel kartı: {len(orphans)} sahipsiz kart kaldırıldı")
        if repaired:
            store.record_change("data.repair", "Veri onarımı yapıldı", {"items": repaired, "backup": backup["id"]})
    if any(item["code"] in ("no-backup", "old-backup") for item in before["issues"]):
        repaired.append(f"yeni yedek alındı: {backup['id']}")
    connection.execute("PRAGMA optimize")
    return {"repaired": repaired, "backup": backup["id"], "health": check(store)}
