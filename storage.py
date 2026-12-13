from __future__ import annotations
import base64
import errno
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

import access
import compliance
import planning
import forms
import scheduling

# Version 11 also guards the week-scoped and manual-overtime JSON record format.
SCHEMA_VERSION = 11


class PersonDeletionChanged(ValueError):
    pass


_TECHNICAL_ERROR_STEPS = (
    "request_received",
    "route_resolved",
    "authorization_passed",
    "operation_started",
    "operation_failed",
    "error_code_assigned",
    "diagnostic_record_prepared",
)


def ensure_disk_space(directory: str | Path, required_bytes: int, purpose: str) -> None:
    if (not isinstance(required_bytes, int) or isinstance(required_bytes, bool)
            or required_bytes < 0 or not isinstance(purpose, str) or not purpose):
        raise ValueError("Disk alanı ön kontrolü geçersiz.")
    if shutil.disk_usage(directory).free < required_bytes:
        raise OSError(errno.ENOSPC, f"{purpose} için yeterli disk alanı yok.")


class Store:
    _BACKUP_ID = re.compile(
        r"^(?:automatic-\d{4}-\d{2}-\d{2}|"
        r"(?:manual|before-restore|before-update|before-repair|before-settings-import)-\d{8}T\d{6}Z-[a-f0-9]{8})\.sqlite3$"
    )
    _REQUIRED_BACKUP_TABLES = {
        "employees", "schedule_months", "attendance_months", "app_settings",
        "attendance_events",
    }
    _initialized_paths: set[str] = set()
    _initialize_lock = threading.Lock()
    _schedule_protection_lock = threading.RLock()
    _schedule_sections_lock = threading.RLock()
    _custom_holidays_lock = threading.RLock()
    _automatic_backup_cache_lock = threading.Lock()
    _automatic_backup_verified: dict[str, tuple[int, int, int, int, int]] = {}

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.history_batch_id: str | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=15)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=15000")
        # Schema setup takes a write lock; doing it on every request serializes
        # concurrent page loads, so run it once per database file per process.
        key = str(self.path.resolve())
        if key not in Store._initialized_paths or not self._schema_present():
            with Store._initialize_lock:
                if key not in Store._initialized_paths or not self._schema_present():
                    try:
                        self._initialize()
                    except Exception:
                        self.connection.close()
                        raise
                    Store._initialized_paths.add(key)
        try:
            import open_shifts
            import task_points
            self.connection.execute("BEGIN")
            try:
                open_shifts.validate_connection(self.connection)
                task_points.validate_connection(self.connection)
            finally:
                self.connection.rollback()
        except Exception:
            self.connection.close()
            raise

    def _schema_present(self) -> bool:
        return int(self.connection.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION and all(
            self.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
            is not None for name in ("form_templates", "pdks_event_reviews", "app_settings", "employees")
        ) and self.connection.execute(
            "SELECT 1 FROM app_settings WHERE name='open_shift_offers'"
        ).fetchone() is not None and self.connection.execute(
            "SELECT 1 FROM app_settings WHERE name='task_point_assignments'"
        ).fetchone() is not None

    def close(self) -> None:
        self.connection.close()

    @property
    def backup_directory(self) -> Path:
        return self.path.parent / "backups"

    def _backup_path(self, backup_id: str) -> Path:
        if not isinstance(backup_id, str) or not self._BACKUP_ID.fullmatch(backup_id):
            raise ValueError("Yedek seçimi geçersiz.")
        directory = self.backup_directory.resolve()
        path = (directory / backup_id).resolve()
        if path.parent != directory:
            raise ValueError("Yedek seçimi geçersiz.")
        return path

    @property
    def template_directory(self) -> Path:
        return self.path.parent / "table_templates"

    @staticmethod
    def _template_backup_path(path: Path) -> Path:
        return path.with_name(path.name + ".templates")

    def _copy_templates(self, source: Path, destination: Path, *, replace_existing: bool = True) -> int:
        if replace_existing:
            if destination.exists():
                shutil.rmtree(destination)
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.mkdir(parents=True, exist_ok=False)
        count = 0
        if source.is_dir():
            for item in source.iterdir():
                if item.is_file() and item.suffix.lower() == ".xlsx":
                    shutil.copy2(item, destination / item.name)
                    count += 1
        return count

    def _verify_template_copy(self, source: Path, destination: Path) -> None:
        def templates(directory: Path) -> dict[str, Path]:
            if not directory.is_dir():
                return {}
            return {item.name: item for item in directory.iterdir()
                    if item.is_file() and item.suffix.lower() == ".xlsx"}

        if not destination.is_dir():
            raise ValueError("Yedek şablon klasörü doğrulanamadı; yedek tamamlanmadı.")
        source_files = templates(source)
        destination_files = templates(destination)
        if source_files.keys() != destination_files.keys():
            raise ValueError("Yedek şablon listesi doğrulanamadı; yedek tamamlanmadı.")
        def identity(stat):
            return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        for name, original in source_files.items():
            before = original.stat()
            with original.open("rb") as stream:
                original_hash = hashlib.file_digest(stream, "sha256").digest()
            after = original.stat()
            copied_before = destination_files[name].stat()
            with destination_files[name].open("rb") as stream:
                saved_hash = hashlib.file_digest(stream, "sha256").digest()
            copied_after = destination_files[name].stat()
            if (identity(before) != identity(after) or identity(copied_before) != identity(copied_after)
                    or original_hash != saved_hash):
                raise ValueError("Yedek şablonu doğrulanamadı; yedek tamamlanmadı.")
        if templates(source).keys() != source_files.keys():
            raise ValueError("Şablon listesi yedek doğrulaması sırasında değişti; yedek tamamlanmadı.")

    def _backup_metadata(self, path: Path) -> dict[str, Any]:
        stat = path.stat()
        templates = self._template_backup_path(path)
        return {
            "id": path.name,
            "created_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            "size_bytes": stat.st_size,
            "template_count": (
                sum(1 for item in templates.iterdir() if item.is_file() and item.suffix.lower() == ".xlsx")
                if templates.is_dir() else None
            ),
        }

    def backups(self) -> list[dict[str, Any]]:
        if not self.backup_directory.is_dir():
            return []
        items = []
        for path in self.backup_directory.iterdir():
            if path.is_file() and self._BACKUP_ID.fullmatch(path.name):
                items.append(self._backup_metadata(path))
        return sorted(items, key=lambda item: item["created_at"], reverse=True)

    def _backup_space_required(self) -> int:
        page_count = self.connection.execute("PRAGMA page_count").fetchone()[0]
        page_size = self.connection.execute("PRAGMA page_size").fetchone()[0]
        database_bytes = int(page_count) * int(page_size)
        template_bytes = sum(
            item.stat().st_size
            for item in self.template_directory.iterdir()
            if item.is_file() and item.suffix.lower() == ".xlsx"
        ) if self.template_directory.is_dir() else 0
        return database_bytes + template_bytes + 1024 * 1024

    def _ensure_backup_space(self, directory: str | Path | None = None) -> None:
        ensure_disk_space(
            self.backup_directory if directory is None else directory,
            self._backup_space_required(),
            "Yedek",
        )

    @contextmanager
    def _automatic_backup_lock(self):
        identity = str(self.backup_directory.resolve())
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            name = "Local\\VardiyaPuantajBackup-" + hashlib.sha256(
                identity.casefold().encode("utf-8")
            ).hexdigest()
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = kernel.CreateMutexW
            create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
            create.restype = wintypes.HANDLE
            wait = kernel.WaitForSingleObject
            wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            wait.restype = wintypes.DWORD
            release = kernel.ReleaseMutex
            release.argtypes = (wintypes.HANDLE,)
            release.restype = wintypes.BOOL
            close = kernel.CloseHandle
            close.argtypes = (wintypes.HANDLE,)
            close.restype = wintypes.BOOL
            handle = create(None, False, name)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            acquired = False
            try:
                result = wait(handle, 60000)
                if result == 258:
                    raise TimeoutError("Otomatik yedek başka bir işlemde devam ediyor; tekrar deneyin.")
                if result not in (0, 0x80):
                    raise ctypes.WinError(ctypes.get_last_error())
                acquired = True
                yield
            finally:
                try:
                    if acquired and not release(handle):
                        raise ctypes.WinError(ctypes.get_last_error())
                finally:
                    if not close(handle):
                        raise ctypes.WinError(ctypes.get_last_error())
        else:
            import fcntl
            self.backup_directory.mkdir(parents=True, exist_ok=True)
            with (self.backup_directory / ".automatic-backup.lock").open("a+b") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _require_backup_outside_transaction(self) -> None:
        if self.connection.in_transaction:
            raise ValueError("Açık işlem sırasında yedek alınamaz; önce işlemi tamamlayın.")

    def create_backup(self, reason: str = "manual") -> dict[str, Any]:
        self._require_backup_outside_transaction()
        if reason == "automatic":
            with self._automatic_backup_lock():
                return self._create_backup(reason)
        return self._create_backup(reason)

    def _create_backup(self, reason: str) -> dict[str, Any]:
        if reason == "automatic":
            backup_id = f"automatic-{date.today().isoformat()}.sqlite3"
            destination = self._backup_path(backup_id)
            if destination.with_name(destination.name + ".incomplete").exists():
                raise ValueError(f"Günlük yedek tamamlanmamış ({backup_id}); yedeği ve şablonlarını kontrol edin.")
            if destination.exists():
                return self._backup_metadata(destination)
        elif reason in ("manual", "before-restore", "before-update", "before-repair", "before-settings-import"):
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_id = f"{reason}-{timestamp}-{secrets.token_hex(4)}.sqlite3"
            destination = self._backup_path(backup_id)
        else:
            raise ValueError("Yedek türü geçersiz.")

        self.backup_directory.mkdir(parents=True, exist_ok=True)
        self._ensure_backup_space()
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.backup_directory, prefix=".backup-", suffix=".tmp"
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            target = sqlite3.connect(temporary)
            try:
                self.connection.backup(target)
                result = target.execute("PRAGMA integrity_check").fetchone()[0]
                if result != "ok":
                    raise RuntimeError(f"Oluşturulan yedek doğrulanamadı: {result}")
            finally:
                target.close()
            incomplete = destination.with_name(destination.name + ".incomplete")
            with incomplete.open("x", encoding="utf-8"):
                pass
            os.replace(temporary, destination)
            self._copy_templates(self.template_directory, self._template_backup_path(destination), replace_existing=False)
            self._verify_template_copy(self.template_directory, self._template_backup_path(destination))
            incomplete.unlink()
        finally:
            if temporary.exists():
                temporary.unlink()
        mirror_status = self._mirror_backup(destination)
        metadata = self._backup_metadata(destination)
        metadata["mirror_status"] = mirror_status
        return metadata

    def _mirror_backup(self, path: Path) -> str:
        folder = self.backup_mirror_folder()
        if not folder:
            return "disabled"
        try:
            target = Path(folder)
            target.mkdir(parents=True, exist_ok=True)
            templates = self._template_backup_path(path)
            template_bytes = sum(item.stat().st_size for item in templates.iterdir() if item.is_file()) \
                if templates.is_dir() else 0
            ensure_disk_space(
                target,
                path.stat().st_size + template_bytes + 1024 * 1024,
                "Yedek kopyası",
            )
            shutil.copy2(path, target / path.name)
            if templates.is_dir():
                self._copy_templates(templates, target / templates.name)
            return "copied"
        except OSError as exc:
            # A missing OneDrive folder must never block the local backup.
            return "insufficient_space" if exc.errno == errno.ENOSPC else "unavailable"

    def _setting(self, name: str, default: Any) -> Any:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name=?", (name,)
        ).fetchone()
        return json.loads(row["payload"]) if row else default

    def _write_setting(self, name: str, payload: Any) -> None:
        self.connection.execute(
            "INSERT INTO app_settings(name, payload) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
            (name, json.dumps(payload, ensure_ascii=False)),
        )

    def manager_chart_notes(self, month: str, report_version: str) -> dict[str, dict[str, str]]:
        return {
            row["chart_key"]: {"text": row["text"], "updated_at": row["updated_at"]}
            for row in self.connection.execute(
                "SELECT chart_key, text, updated_at FROM manager_chart_notes "
                "WHERE month=? AND report_version=? ORDER BY chart_key",
                (month, report_version),
            )
        }

    def save_manager_chart_note(
        self, month: str, report_version: str, chart_key: str, text: str,
    ) -> dict[str, str]:
        with self.connection:
            if not self.connection.in_transaction:
                self.connection.execute("BEGIN IMMEDIATE")
            updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            previous = self.connection.execute(
                "SELECT text FROM manager_chart_notes WHERE month=? AND report_version=? AND chart_key=?",
                (month, report_version, chart_key),
            ).fetchone()
            self.connection.execute(
                "INSERT INTO manager_chart_notes(month, report_version, chart_key, text, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(month, report_version, chart_key) "
                "DO UPDATE SET text=excluded.text, updated_at=excluded.updated_at",
                (month, report_version, chart_key, text, updated_at),
            )
            previous_text = previous["text"] if previous else None
            if previous_text != text:
                self.record_change(
                    "analytics.chart_note", "Yönetici grafik açıklaması değiştirildi",
                    {"month": month, "report_version": report_version, "chart_key": chart_key,
                     "before": previous_text, "after": text},
                )
        return {"text": text, "updated_at": updated_at}

    def backup_mirror_folder(self) -> str:
        value = self._setting("backup_mirror", {}).get("folder", "")
        return value if isinstance(value, str) else ""

    def save_backup_mirror_folder(self, folder: Any) -> dict[str, Any]:
        if not isinstance(folder, str):
            raise ValueError("Klasör yolu metin olmalıdır.")
        folder = folder.strip().strip('"')
        if folder:
            path = Path(folder)
            if not path.is_absolute():
                raise ValueError("Bulut yedek klasörü tam yol olmalıdır (ör. C:\\Users\\...\\OneDrive\\Yedek).")
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"Klasör oluşturulamadı: {exc}") from exc
        with self.connection:
            if not self.connection.in_transaction:
                self.connection.execute("BEGIN IMMEDIATE")
            try:
                previous = self._setting("backup_mirror", {})
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("Önceki yedek klasörü ayarı okunamıyor; ayar değiştirilmedi.") from exc
            if not isinstance(previous, dict) or not isinstance(previous.get("folder", ""), str):
                raise ValueError("Önceki yedek klasörü ayarı okunamıyor; ayar değiştirilmedi.")
            previous_folder = previous.get("folder", "")
            self._write_setting("backup_mirror", {"folder": folder})
            self.record_change(
                "settings.backup_mirror",
                f"Bulut yedek klasörü: {folder}" if folder else "Bulut yedek klasörü kapatıldı",
                {"before": previous_folder, "after": folder},
            )
        copied = 0
        failed = 0
        if folder:
            for item in self.backups():
                source = self.backup_directory / item["id"]
                if not (Path(folder) / item["id"]).exists():
                    status = self._mirror_backup(source)
                    if status == "copied":
                        copied += 1
                    else:
                        failed += 1
        return {"folder": folder, "copied": copied, "failed": failed}

    def default_mirror_folder(self) -> str:
        root = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer") or ""
        return str(Path(root) / "VardiyaPuantaj Yedekleri") if root else ""

    def local_mirror_folder(self) -> str:
        """Suggest a backup copy folder that OneDrive does not synchronise."""
        from health import cloud_sync_root

        home = os.environ.get("USERPROFILE") or str(Path.home())
        candidate = Path(home) / "VardiyaPuantaj Yedekleri"
        if cloud_sync_root(candidate):
            candidate = Path(Path(home).anchor or "C:\\") / "VardiyaPuantaj Yedekleri"
        return str(candidate)

    def _user_records(self) -> list[dict[str, Any]]:
        value = self._setting("users", [])
        return [item for item in value if isinstance(item, dict) and item.get("username")] if isinstance(value, list) else []

    def users(self) -> list[dict[str, str]]:
        return [{"username": item["username"], "role": item.get("role", "viewer"),
                 "permissions": item.get("permissions", []) if item.get("role") == "operator" else []}
                for item in self._user_records()]

    def users_enabled(self) -> bool:
        return bool(self._user_records())

    def authenticate(self, username: Any, password: Any) -> dict[str, str] | None:
        user, _ = self.authenticate_with_guard(username, password)
        return user

    def authenticate_with_guard(self, username: Any, password: Any) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(username, str) or not isinstance(password, str):
            return None, None
        wanted = username.strip().casefold()
        for item in self._user_records():
            if item["username"].casefold() == wanted and access.verify_password(password, item):
                return ({"username": item["username"], "role": item.get("role", "viewer"),
                         "permissions": item.get("permissions", []) if item.get("role") == "operator" else []},
                        access.account_guard(item))
        return None, None

    def save_user(self, username: Any, password: Any, role: Any, authorize=None) -> list[dict[str, str]]:
        name = access.normalize_username(username)
        if role not in access.ROLES:
            raise ValueError("Rol yönetici veya yalnız görüntüleme olmalıdır.")
        started = not self.connection.in_transaction
        if started:
            self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            records = self._user_records()
            existing = next((item for item in records if item["username"].casefold() == name.casefold()), None)
            if not records and role != "admin":
                raise ValueError("İlk kullanıcı yönetici olmalıdır.")
            if existing is None or password:
                secret = access.hash_password(access.validate_password(password))
            else:
                secret = {key: existing[key] for key in ("salt", "hash", "iterations")}
            if existing is not None and existing.get("role") == "admin" and role != "admin" \
                    and sum(item.get("role") == "admin" for item in records) == 1:
                raise ValueError("Son yönetici hesabının rolü değiştirilemez.")
            record = {"username": existing["username"] if existing else name, "role": role} | secret
            if existing is not None and "personnel_view_scope" in existing:
                record["personnel_view_scope"] = existing["personnel_view_scope"]
            if role == "operator":
                record["permissions"] = (existing or {}).get("permissions", []) if (existing or {}).get("role") == "operator" else []
            records = [record if item is existing else item for item in records] if existing else records + [record]
        except Exception:
            if started:
                self.connection.rollback()
            raise
        with self.connection:
            self._write_setting("users", records)
            self.record_change("settings.users", f"Kullanıcı {'güncellendi' if existing else 'eklendi'}: {record['username']} ({access.ROLES[role]})",
                               {"previous_role": existing.get("role", "viewer") or "invalid" if existing else None,
                                "role": role, **({"password_updated": True} if existing and password else {})})
        return self.users()

    def delete_user(self, username: Any, authorize=None) -> list[dict[str, str]]:
        started = not self.connection.in_transaction
        if started:
            self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            records = self._user_records()
            target = next((item for item in records if isinstance(username, str) and item["username"].casefold() == username.strip().casefold()), None)
            if target is None:
                raise ValueError("Kullanıcı bulunamadı.")
            remaining = [item for item in records if item is not target]
            if remaining and not any(item.get("role") == "admin" for item in remaining):
                raise ValueError("Son yönetici hesabı silinemez; önce başka bir yönetici ekleyin.")
        except Exception:
            if started:
                self.connection.rollback()
            raise
        with self.connection:
            self._write_setting("users", remaining)
            self.record_change("settings.users", f"Kullanıcı silindi: {target['username']}" + ("" if remaining else " (parola koruması kapandı)"),
                               {"previous_role": target.get("role", "viewer") or "invalid", "role": None})
        return self.users()

    _PROFILE_FIELDS = ("title", "phone", "hire_date", "birth_date", "notes", "payroll_code", "exit_date", "monthly_wage", "home_section", "rotation", "special_status", "preferences", "skills", "experienced_skills", "training_skills", "duty_required_fields", "fixed_pattern_exceptions", "fixed_pattern_changes", "title_history", "weekly_hours_history", "color_tag", "photo", "documents")
    _PHOTO_LIMIT = 150_000

    @classmethod
    def _clean_photo(cls, value: Any) -> str:
        if not value:
            return ""
        match = re.fullmatch(r"data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)", value) if isinstance(value, str) else None
        if match is None or len(value) > cls._PHOTO_LIMIT:
            raise ValueError("Fotoğraf JPEG/PNG olmalı ve 100 KB'ı aşmamalıdır.")
        try:
            from PIL import Image
            with Image.open(BytesIO(base64.b64decode(match.group(2), validate=True))) as image:
                image.verify()
        except Exception as exc:
            raise ValueError("Fotoğraf dosyası okunamadı.") from exc
        return value

    @staticmethod
    def _clean_documents(value: Any) -> list[dict[str, Any]]:
        if value in (None, ""):
            return []
        if not isinstance(value, list) or len(value) > 20:
            raise ValueError("Personel kartına en fazla 20 belge eklenebilir.")
        documents = []
        seen_ids = set()
        for item in value:
            if not isinstance(item, dict):
                raise ValueError("Belge kaydı geçersiz.")
            name = item.get("name", "")
            expires = item.get("expires", "") or ""
            note = item.get("note", "") or ""
            document_id = item.get("id") or secrets.token_hex(12)
            supersedes = item.get("supersedes", "") or ""
            stage = item.get("renewal_stage", "") or ""
            if (not isinstance(name, str) or not isinstance(expires, str) or not isinstance(note, str)
                    or not isinstance(document_id, str) or not isinstance(supersedes, str)
                    or not isinstance(stage, str)):
                raise ValueError("Belge alanları metin olmalıdır.")
            if (not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", document_id)
                    or document_id in seen_ids
                    or supersedes and not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", supersedes)):
                raise ValueError("Belge kimliği veya sürüm bağlantısı geçersiz.")
            if stage not in ("", "requested", "received", "checked", "renewed"):
                raise ValueError("Belge yenileme aşaması geçersiz.")
            name, note = " ".join(name.split()), " ".join(note.split())
            if not name and not expires and not note:
                continue
            if not name or len(name) > 60:
                raise ValueError("Belge adı 1-60 karakter olmalıdır.")
            if len(note) > 80:
                raise ValueError("Belge açıklaması en fazla 80 karakter olabilir.")
            if expires:
                try:
                    date.fromisoformat(expires)
                except ValueError as exc:
                    raise ValueError("Belge geçerlilik tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
            seen_ids.add(document_id)
            documents.append({
                "id": document_id, "name": name, "expires": expires, "note": note,
                "renewal_stage": stage, "supersedes": supersedes,
            })
        by_id = {item["id"]: item for item in documents}
        successors = {}
        for item in documents:
            previous_id = item["supersedes"]
            if not previous_id:
                continue
            previous = by_id.get(previous_id)
            if previous is None or previous_id == item["id"]:
                raise ValueError("Yeni belge sürümü önceki belge kaydını bulmalıdır.")
            if previous["renewal_stage"] != "renewed" or not item["expires"]:
                raise ValueError("Yenilenen belge eski kayda bağlanmalı ve geçerlilik tarihi içermelidir.")
            if previous_id in successors:
                raise ValueError("Bir belge için yalnızca bir yeni sürüm bağlanabilir.")
            successors[previous_id] = item["id"]
        if any(item["renewal_stage"] == "renewed" and item["id"] not in successors for item in documents):
            raise ValueError("Yenilendi aşaması için yeni belge sürümü ekleyin.")
        return sorted(documents, key=lambda item: (item["expires"] or "9999", item["name"], item["id"]))

    def person_history(self, employee_id: int, name: str, limit: int = 30) -> list[dict[str, Any]]:
        """Change-log entries that mention the person by id (details) or by name (summary)."""
        found = []
        for row in self.connection.execute(
            "SELECT id, occurred_at, actor, action, summary, details FROM change_history "
            "WHERE details LIKE ? OR summary LIKE ? ORDER BY id DESC LIMIT 2000",
            (f"%{employee_id}%", f"%{name}%"),
        ):
            try:
                details = json.loads(row["details"])
            except ValueError:
                details = {}
            ids = details.get("employee_ids") if isinstance(details, dict) else None
            if not (
                (isinstance(details, dict) and details.get("employee_id") == employee_id)
                or (isinstance(ids, list) and employee_id in ids)
                or (name and name in row["summary"])
            ):
                continue
            found.append({
                "id": int(row["id"]), "occurred_at": row["occurred_at"], "actor": row["actor"],
                "action": row["action"], "summary": row["summary"],
            })
            if len(found) >= limit:
                break
        return found

    _HANDOVER_LIMIT = 2000

    def handover_checklist_templates(self) -> list[dict[str, Any]]:
        templates = self._setting("handover_checklist_templates", [])
        if not isinstance(templates, list) or len(templates) > 50:
            raise ValueError("Görev şablonları okunamıyor; mevcut kayıtlar değiştirilmedi.")
        ids = set()
        for item in templates:
            if (not isinstance(item, dict) or set(item) != {"id", "name", "steps"}
                    or not isinstance(item["id"], str) or not item["id"] or item["id"] in ids
                    or not isinstance(item["name"], str) or not item["name"].strip() or len(item["name"]) > 80
                    or not isinstance(item["steps"], list) or not 1 <= len(item["steps"]) <= 20
                    or any(not isinstance(step, str) or not step.strip() or len(step) > 100 for step in item["steps"])):
                raise ValueError("Görev şablonları okunamıyor; mevcut kayıtlar değiştirilmedi.")
            ids.add(item["id"])
        return templates

    def add_handover_checklist_template(self, name: Any, steps: Any, authorize=None) -> dict[str, Any]:
        if (not isinstance(name, str) or not name.strip() or len(name.strip()) > 80
                or not isinstance(steps, list) or not 1 <= len(steps) <= 20
                or any(not isinstance(step, str) or not step.strip() or len(step.strip()) > 100 for step in steps)):
            raise ValueError("Şablon adı ve 1–20 geçerli kontrol adımı gereklidir.")
        template = {"id": secrets.token_hex(8), "name": name.strip(), "steps": [step.strip() for step in steps]}
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            templates = self.handover_checklist_templates()
            if len(templates) >= 50:
                raise ValueError("Görev şablonu sınırına ulaşıldı.")
            if any(item["id"] == template["id"] for item in templates):
                raise ValueError("Yeni görev şablonu kimliği mevcut bir kayıtla çakıştı; tekrar deneyin.")
            if any(item["name"].casefold() == template["name"].casefold() for item in templates):
                raise ValueError("Bu adla bir görev şablonu zaten var.")
            templates.append(template)
            self._write_setting("handover_checklist_templates", templates)
            self.record_change("handover.template.add", "Görev kontrol şablonu eklendi",
                               {"id": template["id"], "name": template["name"], "step_count": len(template["steps"])})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return template

    def delete_handover_checklist_template(self, template_id: Any, authorize=None) -> None:
        if not isinstance(template_id, str) or not template_id:
            raise ValueError("Görev şablonu seçimi geçersiz.")
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            templates = self.handover_checklist_templates()
            removed = next((item for item in templates if item["id"] == template_id), None)
            remaining = [item for item in templates if item["id"] != template_id]
            if removed is None:
                raise ValueError("Görev şablonu bulunamadı; panoyu yenileyin.")
            self._write_setting("handover_checklist_templates", remaining)
            self.record_change("handover.template.delete", "Görev kontrol şablonu silindi",
                               {"id": template_id, "name": removed["name"], "step_count": len(removed["steps"])})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def recurring_handover_templates(self) -> list[dict[str, Any]]:
        templates = self._setting("handover_recurring_templates", [])
        if not isinstance(templates, list) or len(templates) > 50:
            raise ValueError("Tekrarlanan görev şablonları okunamıyor; mevcut kayıtlar değiştirilmedi.")
        ids, names = set(), set()
        for item in templates:
            if (not isinstance(item, dict)
                    or set(item) != {"id", "name", "section", "shift", "text", "repeat", "checklist"}
                    or not isinstance(item["id"], str) or not re.fullmatch(r"[a-f0-9]{16}", item["id"])
                    or item["id"] in ids
                    or not isinstance(item["name"], str) or not 1 <= len(item["name"].strip()) <= 80
                    or item["name"] != item["name"].strip()
                    or item["name"].casefold() in names
                    or item["repeat"] not in ("daily", "weekly")
                    or not isinstance(item["checklist"], list)
                    or len(item["checklist"]) > 20):
                raise ValueError("Tekrarlanan görev şablonları okunamıyor; mevcut kayıtlar değiştirilmedi.")
            clean = self._clean_handover({
                "date": "2000-01-01", "kind": "task", "section": item["section"],
                "shift": item["shift"], "text": item["text"], "assignee_id": 1,
                "due_date": "2000-01-01", "checklist": item["checklist"] or None,
            })
            if (clean["section"] != item["section"] or clean["shift"] != item["shift"]
                    or clean["text"] != item["text"]
                    or [step["text"] for step in clean.get("checklist", [])] != item["checklist"]):
                raise ValueError("Tekrarlanan görev şablonları okunamıyor; mevcut kayıtlar değiştirilmedi.")
            ids.add(item["id"])
            names.add(item["name"].casefold())
        return templates

    def save_recurring_handover_template(self, payload: Any, authorize=None) -> dict[str, Any]:
        if (not isinstance(payload, dict)
                or set(payload) != {"name", "section", "shift", "text", "repeat", "checklist"}):
            raise ValueError("Tekrarlanan görev şablonu isteği geçersiz.")
        name = payload["name"]
        checklist = payload["checklist"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError("Şablon adı 1–80 karakter olmalıdır.")
        if payload["repeat"] not in ("daily", "weekly"):
            raise ValueError("Tekrar türü geçersiz.")
        if not isinstance(checklist, list) or len(checklist) > 20:
            raise ValueError("Kontrol listesi en fazla 20 adımdan oluşabilir.")
        clean = self._clean_handover({
            "date": "2000-01-01", "kind": "task", "section": payload["section"],
            "shift": payload["shift"], "text": payload["text"], "assignee_id": 1,
            "due_date": "2000-01-01", "checklist": checklist or None,
        })
        template = {
            "id": secrets.token_hex(8), "name": name.strip(), "section": clean["section"],
            "shift": clean["shift"], "text": clean["text"], "repeat": payload["repeat"],
            "checklist": [step["text"] for step in clean.get("checklist", [])],
        }
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            templates = self.recurring_handover_templates()
            if len(templates) >= 50:
                raise ValueError("Tekrarlanan görev şablonu sınırına ulaşıldı.")
            if any(item["id"] == template["id"] for item in templates):
                raise ValueError("Yeni görev şablonu kimliği mevcut bir kayıtla çakıştı; tekrar deneyin.")
            if any(item["name"].casefold() == template["name"].casefold() for item in templates):
                raise ValueError("Bu adla bir tekrarlanan görev şablonu zaten var.")
            templates.append(template)
            self._write_setting("handover_recurring_templates", templates)
            self.record_change("handover.recurring_template.add", "Tekrarlanan görev şablonu eklendi",
                               {key: template[key] for key in ("id", "name", "repeat", "section", "shift")})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return template

    def delete_recurring_handover_template(self, template_id: Any, authorize=None) -> None:
        if not isinstance(template_id, str) or not re.fullmatch(r"[a-f0-9]{16}", template_id):
            raise ValueError("Tekrarlanan görev şablonu seçimi geçersiz.")
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            templates = self.recurring_handover_templates()
            removed = next((item for item in templates if item["id"] == template_id), None)
            remaining = [item for item in templates if item["id"] != template_id]
            if removed is None:
                raise ValueError("Tekrarlanan görev şablonu bulunamadı; panoyu yenileyin.")
            self._write_setting("handover_recurring_templates", remaining)
            self.record_change("handover.recurring_template.delete", "Tekrarlanan görev şablonu silindi",
                               {key: removed[key] for key in ("id", "name", "repeat", "section", "shift")})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def handover_notes(self, start: str = "", end: str = "") -> list[dict[str, Any]]:
        value = self._setting("handover_notes", [])
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            raise ValueError("Devir notları okunamıyor; mevcut kayıtlar değiştirilmedi.")
        notes = []
        for item in value:
            note = dict(item)
            self._handover_checklist(note)
            note.setdefault("status", "completed" if note.get("done") else "open")
            note.setdefault("claimed_by", "")
            note.setdefault("assignee_id", None)
            note.setdefault("due_date", "")
            note["done"] = note["status"] == "completed"
            notes.append(note)
        return sorted(
            (
                item for item in notes
                if (not end or item.get("date", "") <= end)
                and (
                    not start
                    or item.get("date", "") >= start
                    or item.get("status") != "completed"
                )
            ),
            key=lambda item: (item.get("date", ""), item.get("created_at", "")),
        )

    @staticmethod
    def _clean_handover(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Devir notu geçersiz.")
        if set(payload) - {"date", "section", "shift", "text", "assignee_id", "due_date", "kind", "shift_link", "checklist", "template_id"}:
            raise ValueError("Devir notu isteği geçersiz.")
        kind = payload.get("kind", "note")
        if kind not in ("note", "task"):
            raise ValueError("Devir kaydı türü geçersiz.")
        day = payload.get("date", "")
        try:
            task_date = date.fromisoformat(day)
        except (TypeError, ValueError) as exc:
            raise ValueError("Devir notu tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
        if task_date.isoformat() != day:
            raise ValueError("Devir notu tarihi YYYY-AA-GG biçiminde olmalıdır.")
        clean = {"date": day}
        for field, limit in (("section", 60), ("shift", 40), ("text", 500)):
            value = payload.get(field, "") or ""
            if not isinstance(value, str) or len(value.strip()) > limit:
                raise ValueError(f"Devir notu alanı en fazla {limit} karakter olabilir.")
            clean[field] = value.strip()
        if not clean["text"]:
            raise ValueError("Devir notu boş olamaz.")
        assignee_id = payload.get("assignee_id")
        if assignee_id == "":
            assignee_id = None
        if assignee_id is not None and (type(assignee_id) is not int or not 1 <= assignee_id <= 2**53 - 1):
            raise ValueError("Sorumlu personel seçimi geçersiz.")
        due_date = payload.get("due_date", "") or ""
        if not isinstance(due_date, str) or len(due_date) > 10:
            raise ValueError("Son tarih YYYY-AA-GG biçiminde olmalıdır.")
        if due_date:
            try:
                parsed_due_date = date.fromisoformat(due_date)
            except ValueError as exc:
                raise ValueError("Son tarih YYYY-AA-GG biçiminde olmalıdır.") from exc
            if parsed_due_date.isoformat() != due_date or parsed_due_date < task_date:
                raise ValueError("Son tarih görev tarihinden önce olamaz.")
        clean["assignee_id"] = assignee_id
        clean["due_date"] = due_date
        clean["kind"] = kind
        template_id = payload.get("template_id")
        if template_id is not None:
            if (kind != "task" or not isinstance(template_id, str) or not template_id
                    or payload.get("checklist") is not None):
                raise ValueError("Görev şablonu seçimi geçersiz.")
            clean["template_id"] = template_id
        checklist = payload.get("checklist")
        if checklist is not None:
            if (kind != "task" or not isinstance(checklist, list) or not 1 <= len(checklist) <= 20
                    or any(not isinstance(item, str) or not item.strip() or len(item.strip()) > 100
                           for item in checklist)):
                raise ValueError("Görev kontrol listesi 1–20 adet, en fazla 100 karakterlik adımdan oluşmalıdır.")
            clean["checklist"] = [{"text": item.strip(), "checked": False} for item in checklist]
        link = payload.get("shift_link")
        if link is not None:
            if (kind != "task" or not isinstance(link, dict)
                    or set(link) not in ({"row_id", "employee_id", "start", "end"},
                                         {"row_id", "employee_id", "start", "end", "date"})):
                raise ValueError("Vardiya bağlantısı geçersiz.")
            if (not isinstance(link["row_id"], str) or not link["row_id"] or len(link["row_id"]) > 80
                    or type(link["employee_id"]) is not int or not 1 <= link["employee_id"] <= 2**53 - 1
                    or not isinstance(link["start"], str) or not isinstance(link["end"], str)):
                raise ValueError("Vardiya bağlantısı geçersiz.")
            link_day = link.get("date", day)
            try:
                parsed_link_day = date.fromisoformat(link_day)
            except (TypeError, ValueError) as exc:
                raise ValueError("Vardiya bağlantısı tarihi geçersiz.") from exc
            if (parsed_link_day.isoformat() != link_day
                    or task_date - parsed_link_day not in (timedelta(0), timedelta(days=1))):
                raise ValueError("Vardiya bağlantısı seçili gün veya önceki geceden olmalıdır.")
            clean["shift_link"] = dict(link, date=link_day)
        if kind == "task" and (not clean["section"] or not clean["shift"] or
                               assignee_id is None or not due_date):
            raise ValueError("Görev için bölüm, vardiya, sorumlu ve son tarih gereklidir.")
        return clean

    def handover_shift_is_current(self, note: dict[str, Any], schedules: dict | None = None) -> bool:
        link = note.get("shift_link")
        if not isinstance(link, dict):
            return False
        day = link.get("date", note["date"])
        month = day[:7]
        if schedules is None:
            rows = self.schedule_month(month)["entries"]
        else:
            if month not in schedules:
                schedules[month] = self.schedule_month(month)["entries"]
            rows = schedules[month]
        for row in rows:
            if (row.get("row_id") == link.get("row_id")
                    and row.get("employee_id") == link.get("employee_id")
                    and (row.get("section") or "Diğer") == note.get("section")):
                shift = row.get("days", {}).get(day, {})
                return (shift.get("kind") == "work" and shift.get("start") == link.get("start")
                        and shift.get("end") == link.get("end")
                        and (day == note["date"] or
                             ("00:00" < shift.get("end", "") < shift.get("start", ""))))
        return False

    def add_handover_note(self, payload: Any, authorize=None) -> dict[str, Any]:
        clean = self._clean_handover(payload)
        assignee_id = clean["assignee_id"]
        note = clean | {
            "id": secrets.token_hex(6), "author": self.actor or self.user_name(),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "status": "open", "claimed_by": "", "done": False,
        }
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            if "template_id" in clean:
                template = next((item for item in self.handover_checklist_templates()
                                 if item["id"] == clean["template_id"]), None)
                if template is None:
                    raise ValueError("Görev şablonu değişmiş veya silinmiş; panoyu yenileyin.")
                note["template_name"] = template["name"]
                note["checklist"] = [{"text": step, "checked": False} for step in template["steps"]]
            if assignee_id is not None and not any(
                person["id"] == assignee_id and person.get("active", True) for person in self.people()
            ):
                raise ValueError("Sorumlu personel bulunamadı veya etkin değil.")
            if clean.get("shift_link") is not None and not self.handover_shift_is_current(clean):
                raise ValueError("Seçilen vardiya değişmiş veya kaldırılmış; panoyu yenileyip tekrar seçin.")
            notes = self.handover_notes()
            if len(notes) >= self._HANDOVER_LIMIT:
                raise ValueError("Devir notu sınırına ulaşıldı; mevcut kayıtlar silinmedi.")
            if any(item.get("id") == note["id"] for item in notes):
                raise ValueError("Yeni devir notu kimliği mevcut bir kayıtla çakıştı; tekrar deneyin.")
            notes.append(note)
            self._write_setting("handover_notes", notes)
            self.record_change("handover.add", f"{note['date']} devir notu eklendi",
                               {"date": note["date"], "note_id": note["id"],
                                "previous_status": None, "status": note["status"]})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return note

    def _handover_recurring_requests(self) -> dict[str, Any]:
        requests = self._setting("handover_recurring_requests", {})
        if (not isinstance(requests, dict) or len(requests) > 1000
                or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9-]{16,80}", key)
                       or not isinstance(value, dict) or set(value) != {"digest", "ids"}
                       or not isinstance(value["digest"], str)
                       or not re.fullmatch(r"[0-9a-f]{64}", value["digest"])
                       or not isinstance(value["ids"], list) or not 2 <= len(value["ids"]) <= 31
                       or any(not isinstance(note_id, str) or not note_id for note_id in value["ids"])
                       or len(set(value["ids"])) != len(value["ids"])
                       for key, value in requests.items())):
            raise ValueError("Tekrarlanan görev işlem kayıtları okunamıyor; mevcut kayıtlar değiştirilmedi.")
        return requests

    @staticmethod
    def _recurring_handover_dates(clean: dict[str, Any], repeat: str, until_value: Any) -> list[tuple[str, str]]:
        if repeat not in ("daily", "weekly"):
            raise ValueError("Tekrarlanan görev isteği geçersiz.")
        try:
            start = date.fromisoformat(clean["date"])
            until = date.fromisoformat(until_value)
            due = date.fromisoformat(clean["due_date"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Tekrar bitiş tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
        if until.isoformat() != until_value or not 0 <= (until - start).days <= 90:
            raise ValueError("Tekrar bitişi başlangıçtan itibaren en fazla 90 gün içinde olmalıdır.")
        step = 1 if repeat == "daily" else 7
        offsets = list(range(0, (until - start).days + 1, step))
        if len(offsets) < 2 or len(offsets) > 31:
            raise ValueError("Bir seride 2–31 görev oluşturulabilir.")
        try:
            return [((start + timedelta(days=offset)).isoformat(),
                     (due + timedelta(days=offset)).isoformat()) for offset in offsets]
        except OverflowError as exc:
            raise ValueError("Görev veya son tarih takvim sınırını aşıyor.") from exc

    def suggest_recurring_handover_assignees(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) != {"task", "repeat", "until"}:
            raise ValueError("Tekrarlanan görev önizlemesi geçersiz.")
        clean = self._clean_handover(payload["task"])
        link = clean.get("shift_link")
        if clean["kind"] != "task" or not link or clean["assignee_id"] != link["employee_id"]:
            raise ValueError("Önce sorumlusu seçili, kayıtlı bir vardiyaya bağlı görev seçin.")
        dates = self._recurring_handover_dates(clean, payload["repeat"], payload["until"])
        self.connection.execute("BEGIN")
        try:
            schedules = {}
            if not self.handover_shift_is_current(clean, schedules):
                raise ValueError("Seçilen vardiya değişmiş veya kaldırılmış; panoyu yenileyin.")
            people = {item["id"]: item["name"] for item in self.people() if item["active"]}
            offset = (date.fromisoformat(clean["date"]) - date.fromisoformat(link["date"])).days
            results = []
            for task_date, _ in dates:
                shift_date = (date.fromisoformat(task_date) - timedelta(days=offset)).isoformat()
                month = shift_date[:7]
                if month not in schedules:
                    schedules[month] = self.schedule_month(month)["entries"]
                matches = [row for row in schedules[month]
                           if row.get("employee_id") in people
                           and (row.get("section") or "Diğer") == clean["section"]
                           and all((row.get("days") or {}).get(shift_date, {}).get(key) == value
                                   for key, value in (("kind", "work"), ("start", link["start"]),
                                                      ("end", link["end"])))]
                if task_date == clean["date"]:
                    matches = [row for row in matches if row.get("employee_id") == clean["assignee_id"]]
                    if len(matches) == 1 and matches[0].get("row_id") != link["row_id"]:
                        matches = []
                candidate = matches[0]["employee_id"] if len(matches) == 1 else None
                if candidate is not None and not 1 <= candidate <= 2**53 - 1:
                    candidate = None
                results.append({"date": task_date, "employee_id": candidate,
                                "name": people.get(candidate) if candidate is not None else None,
                                "matches": len(matches)})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return {"dates": results}

    def add_recurring_handover_tasks(self, payload: Any, authorize=None) -> dict[str, Any]:
        required = {"request_id", "task", "repeat", "until"}
        if (not isinstance(payload, dict) or not required <= set(payload)
                or set(payload) - required - {"assignees_by_date"}
                or not isinstance(payload["request_id"], str)
                or not re.fullmatch(r"[A-Za-z0-9-]{16,80}", payload["request_id"])
                or payload["repeat"] not in ("daily", "weekly")):
            raise ValueError("Tekrarlanan görev isteği geçersiz.")
        clean = self._clean_handover(payload["task"])
        if clean["kind"] != "task":
            raise ValueError("Tekrarlanan kayıt görev olmalıdır.")
        seed_link = clean.get("shift_link")
        if seed_link and seed_link["employee_id"] != clean["assignee_id"]:
            raise ValueError("Tekrarlanan bağlı görevde sorumlu, seçilen vardiyadaki personel olmalıdır.")
        dates = self._recurring_handover_dates(clean, payload["repeat"], payload["until"])
        start = date.fromisoformat(clean["date"])
        assignees = payload.get("assignees_by_date")
        if "assignees_by_date" not in payload:
            assignees = {task_date: clean["assignee_id"] for task_date, _ in dates}
        elif (not isinstance(assignees, dict)
              or set(assignees) != {task_date for task_date, _ in dates}
              or any(type(value) is not int or not 1 <= value <= 2**53 - 1
                     for value in assignees.values())
              or assignees[clean["date"]] != clean["assignee_id"]):
            raise ValueError("Her görev tarihi için geçerli bir sorumlu seçin; ilk tarih ana sorumlu ile eşleşmelidir.")
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                            separators=(",", ":")).encode("utf-8")).hexdigest()
        if authorize:
            authorize()
        backup_taken = False
        backup_error = None
        if payload["request_id"] not in self._handover_recurring_requests():
            try:
                self._backup_before_change()
                backup_taken = True
            except (OSError, sqlite3.Error, ValueError) as exc:
                backup_error = exc
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            requests = self._handover_recurring_requests()
            previous = requests.get(payload["request_id"])
            if previous:
                if previous["digest"] != digest:
                    raise ValueError("Bu işlem kimliği farklı bir görev için kullanılmış; yeni işlem başlatın.")
                self.connection.commit()
                return {"ids": previous["ids"], "replayed": True}
            if backup_error is not None:
                raise backup_error
            if not backup_taken:
                raise ValueError("Tekrarlanan görev işlem kaydı değişti; panoyu yenileyip tekrar deneyin.")
            if len(requests) >= 1000:
                raise ValueError("Tekrarlanan görev işlem sınırına ulaşıldı; mevcut kayıtlar silinmedi.")
            active_ids = {person["id"] for person in self.people() if person["active"]}
            if not set(assignees.values()) <= active_ids:
                raise ValueError("Sorumlu personel bulunamadı veya etkin değil.")
            shift_links = {}
            if seed_link:
                if not self.handover_shift_is_current(clean):
                    raise ValueError("Seçilen vardiya değişmiş veya kaldırılmış; panoyu yenileyin.")
                shift_offset = (start - date.fromisoformat(seed_link["date"])).days
                schedules = {}
                for task_date, _ in dates:
                    shift_date = (date.fromisoformat(task_date) - timedelta(days=shift_offset)).isoformat()
                    month = shift_date[:7]
                    if month not in schedules:
                        schedules[month] = self.schedule_month(month)["entries"]
                    matches = [row for row in schedules[month]
                               if row.get("employee_id") == assignees[task_date]
                               and (row.get("section") or "Diğer") == clean["section"]
                               and all((row.get("days") or {}).get(shift_date, {}).get(key) == value
                                       for key, value in (("kind", "work"), ("start", seed_link["start"]),
                                                          ("end", seed_link["end"])))]
                    if len(matches) != 1:
                        raise ValueError(
                            f"{task_date} görevi için seçilen personelin aynı bölüm ve saatlerde "
                            "tek bir kayıtlı vardiyası bulunamadı; hiçbir görev oluşturulmadı."
                        )
                    shift_links[task_date] = {
                        "row_id": matches[0]["row_id"], "employee_id": assignees[task_date],
                        "start": seed_link["start"], "end": seed_link["end"], "date": shift_date,
                    }
            template = None
            if "template_id" in clean:
                template = next((item for item in self.handover_checklist_templates()
                                 if item["id"] == clean["template_id"]), None)
                if template is None:
                    raise ValueError("Görev şablonu değişmiş veya silinmiş; panoyu yenileyin.")
            notes = self.handover_notes()
            if len(notes) + len(dates) > self._HANDOVER_LIMIT:
                raise ValueError("Devir notu sınırına ulaşılır; hiçbir görev oluşturulmadı.")
            ids = []
            existing_ids = {item["id"] for item in notes if isinstance(item.get("id"), str)}
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for task_date, due_date in dates:
                note = clean | {
                    "id": secrets.token_hex(6), "date": task_date, "due_date": due_date,
                    "assignee_id": assignees[task_date],
                    "author": self.actor or self.user_name(), "created_at": now,
                    "status": "open", "claimed_by": "", "done": False,
                    "recurring_request_id": payload["request_id"],
                }
                if note["id"] in existing_ids:
                    raise ValueError("Yeni görev kimliği mevcut bir kayıtla çakıştı; hiçbir görev oluşturulmadı.")
                existing_ids.add(note["id"])
                if seed_link:
                    note["shift_link"] = shift_links[task_date]
                if template:
                    note["template_name"] = template["name"]
                    note["checklist"] = [{"text": item, "checked": False} for item in template["steps"]]
                elif "checklist" in clean:
                    note["checklist"] = [dict(item) for item in clean["checklist"]]
                ids.append(note["id"])
                notes.append(note)
            requests[payload["request_id"]] = {"digest": digest, "ids": ids}
            self._write_setting("handover_notes", notes)
            self._write_setting("handover_recurring_requests", requests)
            self.record_change("handover.recurring.add", "Tekrarlanan görevler eklendi",
                               {"start": clean["date"], "until": payload["until"], "count": len(ids),
                                "assignee_id": clean["assignee_id"], "recurring_request_id": payload["request_id"],
                                "tasks": [{"id": task_id, "date": task_date, "due_date": due_date,
                                           **({"assignee_id": assignees[task_date]}
                                              if "assignees_by_date" in payload else {})}
                                          for task_id, (task_date, due_date) in zip(ids, dates)]})
            self.connection.commit()
            return {"ids": ids, "replayed": False}
        except Exception:
            self.connection.rollback()
            raise

    @staticmethod
    def _handover_checklist(note: dict[str, Any]) -> list[dict[str, Any]]:
        items = note.get("checklist", [])
        if (not isinstance(items, list) or len(items) > 20
                or any(not isinstance(item, dict) or not isinstance(item.get("text"), str)
                       or not item["text"].strip() or len(item["text"]) > 100
                       or type(item.get("checked")) is not bool for item in items)):
            raise ValueError("Görev kontrol listesi okunamıyor; mevcut kayıt değiştirilmedi.")
        return items

    def update_handover_note(
        self, note_id: Any, done: Any = None, delete: bool = False, status: Any = None,
        checklist_index: Any = None, checked: Any = None, expected_checked: Any = None, receive: bool = False,
        authorize=None,
    ) -> None:
        if not isinstance(note_id, str) or not note_id:
            raise ValueError("Devir notu seçimi geçersiz.")
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            if authorize:
                authorize()
            notes = self.handover_notes()
            matches = [item for item in notes if item.get("id") == note_id]
            if not matches:
                raise ValueError("Devir notu bulunamadı.")
            if len(matches) != 1:
                raise ValueError("Devir notu kimliği birden fazla kayıtta kullanılıyor; hiçbir kayıt değiştirilmedi.")
            target = matches[0]
            checklist = self._handover_checklist(target)
            previous_status = target["status"]
            if delete:
                notes.remove(target)
                action = "handover.delete"
            elif checklist_index is not None:
                if (type(checklist_index) is not int or not 0 <= checklist_index < len(checklist)
                        or type(checked) is not bool or type(expected_checked) is not bool
                        or checked == expected_checked
                        or target["status"] == "completed"):
                    raise ValueError("Kontrol adımı seçimi geçersiz.")
                item = checklist[checklist_index]
                if item["checked"] != expected_checked:
                    raise ValueError("Kontrol adımı başka bir işlemde değişti; panoyu yenileyin.")
                item["checked"] = checked
                if checked:
                    item["checked_by"] = self.actor or self.user_name()
                    item["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                else:
                    item.pop("checked_by", None)
                    item.pop("checked_at", None)
                target.pop("received_by", None)
                target.pop("received_at", None)
                action = "handover.checklist"
            elif receive:
                if target.get("kind") != "task" or target["status"] != "claimed" or not checklist:
                    raise ValueError("Teslim teyidi için kontrol listeli görevi önce üstlenin.")
                if not all(item["checked"] for item in checklist):
                    raise ValueError("Teslim teyidinden önce bütün kontrol adımlarını tamamlayın.")
                if target.get("received_at"):
                    raise ValueError("Teslim daha önce teyit edildi; panoyu yenileyin.")
                target["received_by"] = self.actor or self.user_name()
                target["received_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                action = "handover.receive"
            elif status is not None:
                transitions = {
                    "open": {"read", "claimed"},
                    "read": {"claimed"},
                    "claimed": {"completed"},
                    "completed": set(),
                }
                current = target.get("status", "completed" if target.get("done") else "open")
                if not isinstance(status, str) or status not in transitions:
                    raise ValueError("Devir işi durumu geçersiz.")
                if status != current and status not in transitions.get(current, set()):
                    raise ValueError("Devir işi okunabilir, üstlenilebilir ve yalnız üstlenildikten sonra tamamlanabilir.")
                if status == "completed" and checklist and (
                        not all(item["checked"] for item in checklist) or not target.get("received_at")):
                    raise ValueError("Tamamlamadan önce kontrol adımlarını ve teslim teyidini tamamlayın.")
                target["status"] = status
                target["done"] = status == "completed"
                if status == "read":
                    target["read_by"] = self.actor or self.user_name()
                    target["read_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                if status == "claimed" and target.get("claimed_by") not in ("", self.actor or self.user_name()):
                    target.pop("received_by", None)
                    target.pop("received_at", None)
                target["claimed_by"] = (
                    (self.actor or self.user_name()) if status == "claimed"
                    else target.get("claimed_by", "") if status == "completed" else ""
                )
                action = f"handover.{status}"
            else:
                if not isinstance(done, bool):
                    raise ValueError("Devir notu durumu geçersiz.")
                if done and checklist and (
                        not all(item["checked"] for item in checklist) or not target.get("received_at")):
                    raise ValueError("Tamamlamadan önce kontrol adımlarını ve teslim teyidini tamamlayın.")
                target["done"] = done
                target["status"] = "completed" if done else "open"
                target["claimed_by"] = ""
                if not done:
                    target.pop("read_by", None)
                    target.pop("read_at", None)
                    target.pop("received_by", None)
                    target.pop("received_at", None)
                action = "handover.done"
            self._write_setting("handover_notes", notes)
            details = {"date": target["date"], "note_id": note_id,
                       "previous_status": previous_status, "status": None if delete else target["status"]}
            if target.get("recurring_request_id"):
                details["recurring_request_id"] = target["recurring_request_id"]
            if action == "handover.checklist":
                details.update({"checklist_index": checklist_index, "checked": checked})
            self.record_change(action, f"{target['date']} devir notu güncellendi", details)

    def person_tags(self) -> dict[str, dict[str, str]]:
        return {
            employee_id: {"color": profile.get("color_tag", ""), "photo": profile.get("photo", "")}
            for employee_id, profile in self.employee_profiles().items()
            if profile.get("color_tag") or profile.get("photo")
        }

    def employee_profiles(self) -> dict[str, dict[str, Any]]:
        value = self._setting("employee_profiles", {})
        return value if isinstance(value, dict) else {}

    @classmethod
    def employee_profile_defaults(cls) -> dict[str, Any]:
        return {field: "" for field in cls._PROFILE_FIELDS} | {
            "monthly_wage": 0, "rotation": [], "rotation_anchor": "", "rotation_resume_mode": "calendar",
            "special_status": [], "skills": [], "documents": [],
            "experienced_skills": [], "training_skills": [], "duty_required_fields": [],
            "fixed_pattern_exceptions": [], "fixed_pattern_changes": [], "title_history": [],
            "weekly_hours_history": [],
            "preferences": planning.normalize_preferences({}),
            "staff_type": "shift", "fixed_pattern": list(scheduling.DEFAULT_FIXED_PATTERN),
            "fixed_start": "08:00", "fixed_end": "16:00",
            "daily_limit_hours": 0, "break_exempt": False,
        }

    def employee_profile(self, employee_id: int) -> dict[str, Any]:
        return self.employee_profile_defaults() | self.employee_profiles().get(str(employee_id), {})

    def employee_profile_options(self) -> dict[str, list[str]]:
        profiles = list(self.employee_profiles().values())
        options = {
            field: {profile.get(field, "") for profile in profiles} - {""}
            for field in ("title", "home_section")
        }
        options["home_section"].update(section["name"] for section in scheduling.schedule_sections())
        options["skills"] = {
            skill for profile in profiles
            for field in ("skills", "experienced_skills", "training_skills")
            for skill in profile.get(field, [])
        }
        options["documents"] = {
            item["name"] for profile in profiles for item in profile.get("documents", [])
        }
        return {field: sorted(values, key=str.casefold) for field, values in options.items()}

    def save_employee_profile(self, employee_id: Any, profile: Any, authorize=None) -> dict[str, Any]:
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            result = self._save_employee_profile_locked(employee_id, profile)
            self.connection.commit()
            return result
        except Exception:
            self.connection.rollback()
            raise

    def _save_employee_profile_locked(self, employee_id: Any, profile: Any) -> dict[str, Any]:
        if not isinstance(employee_id, int) or isinstance(employee_id, bool):
            raise ValueError("Personel seçimi geçersiz.")
        person = self.connection.execute(
            "SELECT name FROM employees WHERE id=?", (employee_id,)
        ).fetchone()
        if person is None:
            raise ValueError("Personel bulunamadı.")
        if not isinstance(profile, dict):
            raise ValueError("Personel kartı geçersiz.")
        # Fields missing from the request keep their saved values (partial updates).
        saved_profile = self.employee_profiles().get(str(employee_id), {})
        profile = saved_profile | profile
        clean: dict[str, Any] = {}
        for field in ("title", "phone", "notes", "payroll_code", "home_section"):
            value = profile.get(field, "")
            if not isinstance(value, str):
                raise ValueError("Personel kartı alanları metin olmalıdır.")
            limit = 500 if field == "notes" else 80
            if len(value.strip()) > limit:
                raise ValueError(f"Alan en fazla {limit} karakter olabilir.")
            clean[field] = value.strip()
        for field in ("hire_date", "birth_date", "exit_date"):
            value = profile.get(field, "") or ""
            if value:
                try:
                    date.fromisoformat(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError("Tarihler YYYY-AA-GG biçiminde olmalıdır.") from exc
            clean[field] = value
        title_history = profile.get("title_history", [])
        if not isinstance(title_history, list) or len(title_history) > 100:
            raise ValueError("En fazla 100 tarihli unvan değişikliği saklanabilir.")
        clean_title_history = []
        seen_title_dates = set()
        for item in title_history:
            if not isinstance(item, dict) or set(item) != {"effective_date", "title"}:
                raise ValueError("Tarihli unvan değişikliği geçersiz.")
            effective_text, title = item["effective_date"], item["title"]
            try:
                effective = date.fromisoformat(effective_text)
                if effective.isoformat() != effective_text:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Unvan yürürlük tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
            if (effective_text in seen_title_dates or not isinstance(title, str)
                    or len(title.strip()) > 80):
                raise ValueError("Tarih başına tek, 80 karakteri aşmayan bir unvan kaydedilebilir.")
            seen_title_dates.add(effective_text)
            clean_title_history.append({"effective_date": effective_text, "title": title.strip()})
        if clean["title"] != saved_profile.get("title", ""):
            effective_text = profile.get("title_effective_date") or date.today().isoformat()
            try:
                effective = date.fromisoformat(effective_text)
                if effective.isoformat() != effective_text:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Unvan yürürlük tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
            if effective > date.today():
                raise ValueError("Gelecekteki unvan değişikliğini yürürlüğe girdiğinde kaydedin.")
            clean_title_history = [
                item for item in clean_title_history if item["effective_date"] != effective_text
            ]
            clean_title_history.append({"effective_date": effective_text, "title": clean["title"]})
        clean["title_history"] = sorted(clean_title_history, key=lambda item: item["effective_date"])
        wage = profile.get("monthly_wage", 0) or 0
        try:
            wage = round(float(wage), 2)
        except (TypeError, ValueError) as exc:
            raise ValueError("Aylık ücret sayı olmalıdır.") from exc
        if not math.isfinite(wage) or not 0 <= wage <= 10_000_000:
            raise ValueError("Aylık ücret 0 ile 10.000.000 arasında olmalıdır.")
        clean["monthly_wage"] = wage
        if clean["hire_date"] and clean["exit_date"] and clean["exit_date"] < clean["hire_date"]:
            raise ValueError("Çıkış tarihi işe giriş tarihinden önce olamaz.")
        rotation = profile.get("rotation", [])
        if not isinstance(rotation, list) or len(rotation) > 42:
            raise ValueError("Vardiya döngüsü en fazla 42 adım olabilir.")
        clean["rotation"] = [str(item)[:40] for item in rotation if isinstance(item, str)]
        anchor = profile.get("rotation_anchor", "")
        if anchor:
            try:
                if date.fromisoformat(anchor).isoformat() != anchor:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Döngü başlangıcı YYYY-AA-GG biçiminde olmalıdır.") from exc
        elif anchor != "":
            raise ValueError("Döngü başlangıcı geçersiz.")
        clean["rotation_anchor"] = anchor
        resume_mode = profile.get("rotation_resume_mode", "calendar") or "calendar"
        if resume_mode not in ("calendar", "continue"):
            raise ValueError("İzin istisnası sonrası döngü takvimden veya kaldığı adımdan sürmelidir.")
        clean["rotation_resume_mode"] = resume_mode
        clean["special_status"] = compliance.normalize_statuses(profile.get("special_status", []))
        clean["preferences"] = planning.normalize_preferences(profile.get("preferences"))
        clean["skills"] = planning.normalize_skills(profile.get("skills"))
        clean["experienced_skills"] = planning.normalize_skills(profile.get("experienced_skills"))
        clean["training_skills"] = planning.normalize_skills(profile.get("training_skills"))
        required_fields = profile.get("duty_required_fields", [])
        allowed_required_fields = {
            "home_section", "payroll_code", "skills", "experienced_skills", "training_skills", "documents",
        }
        if (not isinstance(required_fields, list)
                or any(not isinstance(field, str) or field not in allowed_required_fields for field in required_fields)):
            raise ValueError("Görev için zorunlu kart alanları geçersiz.")
        clean["duty_required_fields"] = sorted(set(required_fields))
        color = profile.get("color_tag", "") or ""
        if not isinstance(color, str) or (color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
            raise ValueError("Renk etiketi #RRGGBB biçiminde olmalıdır.")
        clean["color_tag"] = color.lower()
        clean["photo"] = self._clean_photo(profile.get("photo", ""))
        clean["documents"] = self._clean_documents(profile.get("documents", []))
        previous_documents = self.employee_profiles().get(str(employee_id), {}).get("documents", [])
        previous_by_id = {
            item.get("id"): item for item in previous_documents
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        stage_order = {"": 0, "requested": 1, "received": 2, "checked": 3, "renewed": 4}
        for item in clean["documents"]:
            previous = previous_by_id.get(item["id"])
            if previous is None:
                continue
            old_stage = previous.get("renewal_stage", "")
            new_stage = item["renewal_stage"]
            if stage_order.get(new_stage, -1) < stage_order.get(old_stage, -1):
                raise ValueError("Belge yenileme aşaması geriye alınamaz.")
            if stage_order.get(new_stage, 0) > stage_order.get(old_stage, 0) + 1:
                raise ValueError("Belge yenileme aşamaları sırayla kaydedilmelidir.")
        staff_type = profile.get("staff_type", "shift") or "shift"
        if staff_type not in ("shift", "nonshift"):
            raise ValueError("Personel türü vardiyalı veya vardiya dışı olmalıdır.")
        clean["staff_type"] = staff_type
        pattern = profile.get("fixed_pattern") or list(scheduling.DEFAULT_FIXED_PATTERN)
        if (not isinstance(pattern, list) or len(pattern) != 7
                or any(code not in scheduling.FIXED_PATTERN_CODES for code in pattern)):
            raise ValueError("Sabit haftalık düzen 7 gün için X, H veya boş olmalıdır.")
        clean["fixed_pattern"] = list(pattern)
        exceptions = profile.get("fixed_pattern_exceptions", [])
        if not isinstance(exceptions, list) or len(exceptions) > 20:
            raise ValueError("En fazla 20 haftalık sabit düzen istisnası eklenebilir.")
        clean_exceptions = []
        seen_weeks = set()
        for item in exceptions:
            if not isinstance(item, dict) or set(item) != {"start_date", "pattern"}:
                raise ValueError("Haftalık sabit düzen istisnası geçersiz.")
            start_text, exception_pattern = item["start_date"], item["pattern"]
            try:
                start = date.fromisoformat(start_text)
                if start.isoformat() != start_text or start.weekday() != 0:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("İstisna haftası pazartesi başlamalıdır.") from exc
            if (start_text in seen_weeks or not isinstance(exception_pattern, list)
                    or len(exception_pattern) != 7
                    or any(code not in scheduling.FIXED_PATTERN_CODES for code in exception_pattern)):
                raise ValueError("İstisna haftası 7 günlük geçerli X, H veya boş düzene sahip olmalıdır.")
            seen_weeks.add(start_text)
            clean_exceptions.append({"start_date": start_text, "pattern": list(exception_pattern)})
        clean["fixed_pattern_exceptions"] = sorted(clean_exceptions, key=lambda item: item["start_date"])
        pattern_changes = profile.get("fixed_pattern_changes", [])
        if not isinstance(pattern_changes, list) or len(pattern_changes) > 100:
            raise ValueError("En fazla 100 tarihli sabit düzen değişikliği saklanabilir.")
        clean_changes = []
        seen_dates = set()
        for item in pattern_changes:
            if not isinstance(item, dict) or set(item) != {"effective_date", "pattern"}:
                raise ValueError("Tarihli sabit düzen değişikliği geçersiz.")
            effective_text, changed_pattern = item["effective_date"], item["pattern"]
            try:
                effective = date.fromisoformat(effective_text)
                if effective.isoformat() != effective_text:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Sabit düzen yürürlük tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
            if (effective_text in seen_dates or not isinstance(changed_pattern, list)
                    or len(changed_pattern) != 7
                    or any(code not in scheduling.FIXED_PATTERN_CODES for code in changed_pattern)):
                raise ValueError("Sabit düzen değişikliği 7 günlük geçerli X, H veya boş düzene sahip olmalıdır.")
            seen_dates.add(effective_text)
            clean_changes.append({"effective_date": effective_text, "pattern": list(changed_pattern)})
        clean["fixed_pattern_changes"] = sorted(clean_changes, key=lambda item: item["effective_date"])
        weekly_hours_history = profile.get("weekly_hours_history", [])
        if not isinstance(weekly_hours_history, list) or len(weekly_hours_history) > 100:
            raise ValueError("En fazla 100 tarihli haftalık çalışma süresi kaydedilebilir.")
        clean_weekly_hours = []
        seen_weekly_dates = set()
        for item in weekly_hours_history:
            if not isinstance(item, dict) or set(item) != {"effective_date", "hours"}:
                raise ValueError("Tarihli haftalık çalışma süresi geçersiz.")
            effective_text, hours = item["effective_date"], item["hours"]
            try:
                effective = date.fromisoformat(effective_text)
                if effective.isoformat() != effective_text:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ValueError("Haftalık çalışma süresi yürürlük tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
            if (effective_text in seen_weekly_dates or not isinstance(hours, (int, float))
                    or isinstance(hours, bool) or not math.isfinite(hours) or not 0 < hours <= 168):
                raise ValueError("Her tarihte tek, 0-168 saat aralığında pozitif haftalık süre kaydedilebilir.")
            seen_weekly_dates.add(effective_text)
            clean_weekly_hours.append({"effective_date": effective_text, "hours": round(float(hours), 2)})
        clean["weekly_hours_history"] = sorted(clean_weekly_hours, key=lambda item: item["effective_date"])
        for field, default in (("fixed_start", "08:00"), ("fixed_end", "16:00")):
            value = profile.get(field) or default
            if not isinstance(value, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                raise ValueError("Sabit mesai saatleri SS:DD biçiminde olmalıdır.")
            clean[field] = value
        limit = profile.get("daily_limit_hours", 0) or 0
        if (not isinstance(limit, (int, float)) or isinstance(limit, bool)
                or not math.isfinite(limit) or not 0 <= limit <= 24):
            raise ValueError("Kişiye özel günlük sınır 0-24 saat arasında olmalıdır (0 = genel kural).")
        clean["daily_limit_hours"] = round(float(limit), 2)
        clean["break_exempt"] = bool(profile.get("break_exempt", False))
        self.assert_employment_dates_unlocked(saved_profile, clean)
        profiles = self.employee_profiles()
        profiles[str(employee_id)] = clean
        self._write_setting("employee_profiles", profiles)
        defaults = {"home_section": "", "staff_type": "shift", "color_tag": ""}
        changes = {
            field: {"before": saved_profile.get(field, default), "after": clean[field]}
            for field, default in defaults.items()
            if saved_profile.get(field, default) != clean[field]
        }
        self.record_change(
            "employee.profile", f"{person['name']} personel kartı güncellendi",
            {"employee_id": employee_id, **({"changes": changes} if changes else {})},
        )
        return self.employee_profile(employee_id)

    def assert_employment_dates_unlocked(self, before, after) -> None:
        changed = [key for key in ("hire_date", "exit_date") if before.get(key, "") != after.get(key, "")]
        if not changed:
            return
        affected = []
        for period in self.locked_periods():
            if any((profile.get(key) or "")[:7] == period for key in changed for profile in (before, after)):
                affected.append(period)
                continue
            def employed(profile, day):
                return (profile.get("hire_date") or "0001-01-01") <= day <= (profile.get("exit_date") or "9999-12-31")
            if any(employed(before, day.isoformat()) != employed(after, day.isoformat())
                   for day in scheduling.month_dates(period)):
                affected.append(period)
        self.assert_periods_unlocked(affected)

    def planning_settings(self) -> dict[str, Any]:
        try:
            leave = planning.normalize_leave_settings(self._setting("leave_request_settings", None))
        except ValueError:
            leave = dict(planning.DEFAULT_LEAVE_SETTINGS)
        try:
            skills = planning.normalize_skill_requirements(self._setting("skill_requirements", []))
        except ValueError:
            skills = []
        return {"daily_limit": leave["daily_limit"], "skill_requirements": skills}

    def save_planning_settings(self, value: Any, authorize=None) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) != {"daily_limit", "skill_requirements"}:
            raise ValueError("Planlama ayarları geçersiz.")
        leave = planning.normalize_leave_settings({"daily_limit": value["daily_limit"]})
        skills = planning.normalize_skill_requirements(value["skill_requirements"])
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            try:
                previous_leave = self._setting("leave_request_settings", None)
                if previous_leave is not None and not isinstance(previous_leave, dict):
                    raise ValueError("İzin ayarları geçersiz.")
                previous = {
                    "daily_limit": planning.normalize_leave_settings(previous_leave)["daily_limit"],
                    "skill_requirements": planning.normalize_skill_requirements(
                        self._setting("skill_requirements", [])),
                }
            except (TypeError, ValueError) as exc:
                raise ValueError("Önceki planlama ayarları okunamıyor; değişiklik kaydedilmedi.") from exc
            self._write_setting("leave_request_settings", leave)
            self._write_setting("skill_requirements", skills)
            self.record_change("settings.planning", "Planlama kuralları güncellendi",
                               {"daily_limit": leave["daily_limit"], "skill_rules": len(skills),
                                "before": previous,
                                "after": {"daily_limit": leave["daily_limit"], "skill_requirements": skills}})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return {"daily_limit": leave["daily_limit"], "skill_requirements": skills}

    def leave_requests(self) -> list[dict[str, Any]]:
        value = self._setting("leave_requests", [])
        return value if isinstance(value, list) else []

    def compliance_settings(self) -> dict[str, Any]:
        try:
            return compliance.normalize_settings(self._setting("compliance_settings", None))
        except ValueError:
            return dict(compliance.DEFAULT_SETTINGS)

    def save_compliance_settings(self, value: Any, authorize=None) -> dict[str, Any]:
        if self.connection.in_transaction:
            raise ValueError("Açık işlem içinde uyum ayarları yedeklenemez.")
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            try:
                previous = compliance.normalize_settings(self._setting("compliance_settings", None))
            except (TypeError, ValueError) as exc:
                raise ValueError("Önceki uyum ayarları okunamıyor; değişiklik kaydedilmedi.") from exc
            clean = compliance.normalize_settings({**previous, **value} if isinstance(value, dict) else value)
            self._write_setting("compliance_settings", clean)
            self.record_change("settings.compliance", "Yasal uyum ayarları güncellendi",
                               {**clean, "before": previous, "after": clean})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return clean

    def schedule_sections(self) -> list[dict[str, Any]] | None:
        value = self._setting("schedule_sections", None)
        return value if isinstance(value, list) else None

    def save_schedule_sections(self, sections: list[dict[str, Any]], capacities: dict[str, int],
                               authorize=None) -> list[dict[str, Any]]:
        """Persist normalized sections; refuse when a stored month still uses a removed row."""
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            previous = self._setting("schedule_sections", None)
            if previous is not None and not isinstance(previous, list):
                raise ValueError("Kayıtlı bölüm ayarları okunamıyor; değişiklik kaydedilmedi.")
            if previous is not None:
                try:
                    scheduling.normalize_schedule_sections(previous)
                except (TypeError, ValueError) as exc:
                    raise ValueError("Kayıtlı bölüm ayarları okunamıyor; değişiklik kaydedilmedi.") from exc
            conflicts: dict[tuple[str, str], int] = {}
            for period, payload, _revision in self.connection.execute(
                "SELECT period, payload, revision FROM schedule_months"
            ):
                try:
                    entries = json.loads(payload)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{period} vardiya kaydı okunamıyor; bölüm değişikliği yapılmadı.") from exc
                if not isinstance(entries, list):
                    raise ValueError(f"{period} vardiya kaydı geçersiz; bölüm değişikliği yapılmadı.")
                section_counts: dict[str, int] = {}
                occupied_slots: dict[str, set[int]] = {}
                for entry in entries:
                    if not isinstance(entry, dict) or not isinstance(entry.get("section"), str):
                        raise ValueError(f"{period} vardiya satırı geçersiz; bölüm değişikliği yapılmadı.")
                    section, slot = entry["section"], entry.get("slot")
                    capacity = capacities.get(section, 0)
                    key = (period, section)
                    section_counts[section] = section_counts.get(section, 0) + 1
                    if slot is not None:
                        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 1:
                            raise ValueError(f"{period} vardiya satır numarası geçersiz; bölüm değişikliği yapılmadı.")
                        used = occupied_slots.setdefault(section, set())
                        if slot in used:
                            raise ValueError(f"{period} vardiya satır numarası yineleniyor; bölüm değişikliği yapılmadı.")
                        used.add(slot)
                        if slot > capacity:
                            conflicts[key] = conflicts.get(key, 0) + 1
                    excess = section_counts[section] - capacity
                    if excess > 0:
                        conflicts[key] = max(conflicts.get(key, 0), excess)
            if conflicts:
                detail = ", ".join(f"{period} {section} ({count} kişi)" for (period, section), count in sorted(conflicts.items())[:6])
                raise ValueError(
                    "Bu değişiklik kayıtlı vardiyalarda kullanılan satırları kaldırıyor: "
                    f"{detail}. Önce bu kişileri tablodan çıkarın veya başka bölüme taşıyın."
                )
            try:
                templates = self.schedule_templates()
            except (TypeError, ValueError) as exc:
                raise ValueError("Vardiya şablonları okunamıyor; bölüm değişikliği yapılmadı.") from exc
            if not isinstance(templates, list):
                raise ValueError("Vardiya şablonları okunamıyor; bölüm değişikliği yapılmadı.")
            for template in templates:
                if (not isinstance(template, dict) or not isinstance(template.get("name"), str)
                        or not isinstance(template.get("entries"), list)):
                    raise ValueError("Vardiya şablonları okunamıyor; bölüm değişikliği yapılmadı.")
                for entry in template["entries"]:
                    if (not isinstance(entry, dict) or not isinstance(entry.get("section"), str)
                            or type(entry.get("slot")) is not int or entry["slot"] < 1):
                        raise ValueError("Vardiya şablon satırı geçersiz; bölüm değişikliği yapılmadı.")
                    if entry["slot"] > capacities.get(entry["section"], 0):
                        raise ValueError(
                            f"“{template['name']}” vardiya şablonu {entry['section']} bölümünün "
                            "kaldırılacak satırını kullanıyor; önce şablonu düzenleyin."
                        )
            self._write_setting("schedule_sections", sections)
            self.record_change(
                "settings.schedule_sections",
                "Bölümler güncellendi: " + ", ".join(f"{item['name']} {item['rows']} satır" for item in sections),
                {"before": previous, "after": sections},
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return sections

    def custom_holidays(self) -> list[dict[str, Any]]:
        value = self._setting("custom_holidays", [])
        return value if isinstance(value, list) else []

    def save_custom_holidays(self, holidays: Any, authorize=None) -> list[dict[str, Any]]:
        if not isinstance(holidays, list) or len(holidays) > 400:
            raise ValueError("Tatil listesi geçersiz.")
        clean = []
        seen = set()
        for item in holidays:
            if not isinstance(item, dict):
                raise ValueError("Tatil kaydı geçersiz.")
            try:
                day = date.fromisoformat(str(item.get("date", "")))
            except ValueError as exc:
                raise ValueError("Tatil tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
            kind = item.get("kind", "public")
            if kind not in ("public", "religious", "eve", "workday"):
                raise ValueError("Tatil türü geçersiz.")
            name = " ".join(str(item.get("name", "")).split())[:80]
            if day.isoformat() in seen:
                raise ValueError(f"{day.isoformat()} tarihi iki kez girilmiş.")
            seen.add(day.isoformat())
            clean.append({"date": day.isoformat(), "kind": kind, "name": name})
        clean.sort(key=lambda item: item["date"])
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        with self.connection:
            if authorize:
                authorize()
            previous = self._setting("custom_holidays", [])
            if not isinstance(previous, list):
                raise ValueError("Kayıtlı tatil takvimi okunamıyor; kayıtlar değiştirilmedi.")
            self._write_setting("custom_holidays", clean)
            self.record_change("settings.holidays", f"Tatil takvimi güncellendi ({len(clean)} gün)",
                               {"before": previous, "after": clean})
        return clean

    def shift_swaps(self) -> list[dict[str, Any]]:
        value = self._setting("shift_swaps", [])
        return value if isinstance(value, list) else []

    def log_shift_swap(self, swap: dict[str, Any]) -> None:
        swaps = self.shift_swaps()
        swaps.insert(0, swap)
        self._write_setting("shift_swaps", swaps[:500])

    def _verify_backup_file(self, path: Path) -> None:
        if path.with_name(path.name + ".incomplete").exists():
            raise ValueError("Yedek veya şablon kopyası tamamlanmamış; geri yüklenmedi.")
        if not path.is_file():
            raise ValueError("Yedek dosyası bulunamadı.")
        backup = None
        try:
            backup = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            integrity = backup.execute("PRAGMA integrity_check").fetchone()[0]
            schema_version = int(backup.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                row[0] for row in backup.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if schema_version >= 8 and {"app_settings", "employees"} <= tables:
                import open_shifts
                open_shifts.validate_connection(backup)
            if schema_version >= 9 and {"app_settings", "employees"} <= tables:
                import task_points
                task_points.validate_connection(backup)
        except sqlite3.DatabaseError as exc:
            raise ValueError("Yedek dosyası okunamıyor veya bozuk.") from exc
        finally:
            if backup is not None:
                backup.close()
        if integrity != "ok" or not self._REQUIRED_BACKUP_TABLES.issubset(tables):
            raise ValueError("Yedek doğrulaması başarısız; veriler geri yüklenmedi.")
        if schema_version > SCHEMA_VERSION:
            raise ValueError("Yedek bu uygulamanın desteklediğinden daha yeni bir veri şeması kullanıyor.")
        if schema_version >= 7 and "pdks_event_reviews" not in tables:
            raise ValueError("Yedekte PDKS inceleme tablosu eksik; geri yüklenmedi.")

    def verify_backup(self, backup_id: str) -> dict[str, Any]:
        path = self._backup_path(backup_id)
        self._verify_backup_file(path)
        backup = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tables = {row[0] for row in backup.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            attachment_count = (backup.execute("SELECT count(*) FROM workflow_attachments").fetchone()[0]
                                if "workflow_attachments" in tables else None)
            ui_settings = (backup.execute("SELECT 1 FROM app_settings WHERE name='ui_settings'").fetchone()
                           is not None) if "app_settings" in tables else False
        finally:
            backup.close()
        return {**self._backup_metadata(path), "valid": True,
                "contents": {"attachment_count": attachment_count, "ui_settings": ui_settings}}

    @staticmethod
    def _backup_copy_digest(path: Path) -> tuple[str, tuple[int, int, int, int, int]]:
        if path.is_symlink() or not path.is_file():
            raise ValueError("Yedek kopyası veya şablonu eksik ya da sembolik bağlantı.")
        def identity(stat: os.stat_result) -> tuple[int, int, int, int, int]:
            return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        digest = hashlib.sha256()
        path_before = identity(path.stat())
        with path.open("rb") as stream:
            before = identity(os.fstat(stream.fileno()))
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
            after = identity(os.fstat(stream.fileno()))
        if before != after or before[:4] != path_before[:4] or path_before != identity(path.stat()):
            raise ValueError("Yedek dosyası karşılaştırma sırasında değişti; yeniden deneyin.")
        return digest.hexdigest(), path_before

    def verify_backup_copy(self, backup_id: str) -> dict[str, Any]:
        if not isinstance(backup_id, str) or not self._BACKUP_ID.fullmatch(backup_id):
            raise ValueError("Yedek seçimi geçersiz.")
        folder = self.backup_mirror_folder()
        if not folder:
            raise ValueError("Yedek kopyası klasörü seçilmemiş.")
        source = self.backup_directory / backup_id
        copy = Path(folder) / backup_id
        try:
            if source.is_symlink() or copy.is_symlink() or source.resolve() == copy.resolve():
                raise ValueError("Yedek ve kopyası farklı, sembolik bağlantı olmayan dosyalar olmalıdır.")
            source_digest, source_state = self._backup_copy_digest(source)
            copy_digest, copy_state = self._backup_copy_digest(copy)
            if not source_state[1] or not copy_state[1]:
                raise ValueError("Yedek dosyalarının ayrı kimlikleri doğrulanamadı.")
            if source_state[:2] == copy_state[:2]:
                raise ValueError("Yedek ve kopyası aynı dosyayı gösteriyor; bağımsız kopya seçin.")
            if source_digest != copy_digest:
                raise ValueError("Yedek kopyasının içeriği yerel yedekle eşleşmiyor.")
            states = [(source, source_state), (copy, copy_state)]
            self._verify_backup_file(source)
            source_templates = self._template_backup_path(source)
            copy_templates = self._template_backup_path(copy)
            if source_templates.is_symlink() or copy_templates.is_symlink():
                raise ValueError("Şablon klasörü sembolik bağlantı olamaz.")
            if source_templates.is_dir() != copy_templates.is_dir():
                raise ValueError("Yedek kopyasının şablon klasörü eksik veya farklı.")
            def templates(directory: Path) -> dict[str, Path]:
                return {item.name: item for item in directory.iterdir() if item.suffix.lower() == ".xlsx"}
            source_items = templates(source_templates) if source_templates.is_dir() else {}
            copy_items = templates(copy_templates) if copy_templates.is_dir() else {}
            if source_items.keys() != copy_items.keys():
                raise ValueError("Yedek kopyasının şablon dosyaları eşleşmiyor.")
            for name in source_items:
                source_digest, source_state = self._backup_copy_digest(source_items[name])
                copy_digest, copy_state = self._backup_copy_digest(copy_items[name])
                states.extend(((source_items[name], source_state), (copy_items[name], copy_state)))
                if not source_state[1] or not copy_state[1]:
                    raise ValueError("Şablon dosyalarının ayrı kimlikleri doğrulanamadı.")
                if source_state[:2] == copy_state[:2]:
                    raise ValueError("Yedek şablonu ve kopyası aynı dosyayı gösteriyor.")
                if source_digest != copy_digest:
                    raise ValueError("Yedek kopyasının şablon içeriği eşleşmiyor.")
            if ((source_templates.is_dir() and templates(source_templates).keys() != source_items.keys())
                    or (copy_templates.is_dir() and templates(copy_templates).keys() != copy_items.keys())):
                raise ValueError("Şablon listesi karşılaştırma sırasında değişti; yeniden deneyin.")
            for path, state in states:
                stat = path.stat()
                if path.is_symlink() or state != (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns):
                    raise ValueError("Yedek dosyası karşılaştırma sırasında değişti; yeniden deneyin.")
        except OSError as exc:
            raise ValueError("Yedek veya kopyası okunamadı; dosyaları ve klasör erişimini kontrol edin.") from exc
        return {"id": backup_id, "local_copy_matches": True, "template_count": len(source_items),
                "cloud_sync": "unknown"}

    def restore_backup(self, backup_id: str) -> dict[str, Any]:
        import schedule_protection
        with self._schedule_protection_lock:
            if self.connection.execute("SELECT 1 FROM schedule_protection LIMIT 1").fetchone():
                raise ValueError(schedule_protection.ERROR)
            return self._restore_backup(backup_id)

    def _restore_backup(self, backup_id: str) -> dict[str, Any]:
        path = self._backup_path(backup_id)
        self._verify_backup_file(path)
        safety_backup = self.create_backup("before-restore")
        if self.connection.in_transaction:
            raise RuntimeError("Veritabanı işlemi sürerken yedek geri yüklenemez.")
        source = None
        try:
            source = sqlite3.connect(path)
            source.backup(self.connection)
            self.connection.commit()
            self._initialize()
            templates = self._template_backup_path(path)
            templates_restored = templates.is_dir()
            if templates_restored:
                self._copy_templates(templates, self.template_directory)
            self.record_change(
                "backup.restore",
                "Yedek geri yüklendi",
                {"backup_id": backup_id, "templates_restored": templates_restored},
            )
            self.connection.commit()
        except Exception:
            raise
        finally:
            if source is not None:
                source.close()
        return {
            "restored": self._backup_metadata(path),
            "safety_backup": safety_backup,
        }

    def _backup_before_change(self) -> None:
        self._require_backup_outside_transaction()
        with self._automatic_backup_lock():
            backup_id = f"automatic-{date.today().isoformat()}.sqlite3"
            is_new = not self._backup_path(backup_id).exists()
            self._create_backup("automatic")
            path = self.backup_directory / backup_id
            if path.with_name(path.name + ".incomplete").exists():
                raise ValueError(f"Günlük yedek tamamlanmamış ({backup_id}); değişiklik yapılmadı.")
            if path.is_symlink() or not path.is_file():
                raise ValueError("Günlük yedek dosyası güvenli değil; değişiklik yapılmadı.")
            def identity() -> tuple[int, int, int, int, int]:
                stat = path.stat()
                return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            before = identity()
            key = os.path.normcase(str(path.resolve()))
            with self._automatic_backup_cache_lock:
                cached = self._automatic_backup_verified.get(key) == before
            if not cached:
                try:
                    self._verify_backup_file(path)
                except (ValueError, sqlite3.Error) as exc:
                    raise ValueError(f"Günlük yedek doğrulanamadı ({backup_id}); değişiklik yapılmadı.") from exc
                if path.is_symlink() or identity() != before:
                    raise ValueError("Günlük yedek doğrulama sırasında değişti; değişiklik yapılmadı.")
                with self._automatic_backup_cache_lock:
                    if len(self._automatic_backup_verified) >= 128:
                        self._automatic_backup_verified.clear()
                    self._automatic_backup_verified[key] = before
            if is_new:
                self.prune_automatic_backups()

    def backup_settings(self) -> dict[str, int]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='backup_settings'"
        ).fetchone()
        keep = json.loads(row["payload"]).get("keep_automatic", 0) if row else 0
        return {"keep_automatic": int(keep)}

    def preview_backup_tiers(self, policy: Any, today: date | None = None) -> dict[str, Any]:
        limits = {"days": 3650, "weeks": 520, "months": 120}
        if (not isinstance(policy, dict) or set(policy) != set(limits)
                or any(type(policy[key]) is not int or not 0 <= policy[key] <= limit
                       for key, limit in limits.items())):
            raise ValueError("Günlük, haftalık ve aylık süreler geçerli tam sayılar olmalıdır.")
        today = today or date.today()
        week_start = today - timedelta(days=today.weekday())
        month_index = today.year * 12 + today.month
        candidates, protected = [], []
        if self.backup_directory.is_dir():
            for path in self.backup_directory.iterdir():
                if not path.name.startswith("automatic-") or not self._BACKUP_ID.fullmatch(path.name):
                    continue
                if path.is_symlink() or not path.is_file():
                    protected.append(path.name)
                    continue
                try:
                    day = date.fromisoformat(path.name[len("automatic-"):-len(".sqlite3")])
                except ValueError:
                    protected.append(path.name)
                    continue
                if day > today:
                    protected.append(path.name)
                else:
                    candidates.append((day, path.name))
        candidates.sort(reverse=True)
        keep, remove = [], []
        weeks, months = set(), set()
        for index, (day, name) in enumerate(candidates):
            week = day - timedelta(days=day.weekday())
            month = day.year * 12 + day.month
            weekly = 0 <= (week_start - week).days // 7 < policy["weeks"] and week not in weeks
            monthly = 0 <= month_index - month < policy["months"] and month not in months
            if weekly:
                weeks.add(week)
            if monthly:
                months.add(month)
            if index == 0 or (today - day).days < policy["days"] or weekly or monthly:
                keep.append(name)
            else:
                remove.append(name)
        return {"keep": keep, "candidates": remove, "protected": sorted(protected)}

    def save_backup_settings(self, keep_automatic: Any, authorize=None) -> dict[str, Any]:
        if (not isinstance(keep_automatic, int) or isinstance(keep_automatic, bool)
                or not 0 <= keep_automatic <= 3650):
            raise ValueError("Saklanacak otomatik yedek sayısı 0 ile 3650 arasında tam sayı olmalıdır.")
        if keep_automatic and keep_automatic < 7:
            raise ValueError("Güvenlik için en az 7 otomatik yedek saklanmalıdır (sınırsız için 0).")
        if authorize:
            authorize()
        with self._automatic_backup_lock():
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                if authorize:
                    authorize()
                previous = self.backup_settings()["keep_automatic"]
                self.connection.execute(
                    "INSERT INTO app_settings(name, payload) VALUES ('backup_settings', ?) "
                    "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                    (json.dumps({"keep_automatic": keep_automatic}),),
                )
                self.record_change(
                    "settings.backup",
                    "Otomatik yedek saklama: " + (f"son {keep_automatic}" if keep_automatic else "sınırsız"),
                    {"previous_keep_automatic": previous, "keep_automatic": keep_automatic},
                )
                self.connection.commit()
            except Exception:
                self.connection.rollback()
                raise
            removed = self.prune_automatic_backups()
        return {**self.backup_settings(), "removed": removed}

    def prune_automatic_backups(self) -> list[str]:
        keep = self.backup_settings()["keep_automatic"]
        if not keep or not self.backup_directory.is_dir():
            return []
        automatic = sorted(
            (path for path in self.backup_directory.iterdir()
             if path.is_file() and path.name.startswith("automatic-")
             and self._BACKUP_ID.fullmatch(path.name)),
            key=lambda path: path.name, reverse=True,
        )
        removed = []
        for path in automatic[keep:]:
            templates = self._template_backup_path(path)
            if templates.is_dir():
                shutil.rmtree(templates)
            path.unlink()
            removed.append(path.name)
        return removed

    DEFAULT_USER_NAME = "Yerel kullanıcı"
    actor: str | None = None

    def user_name(self) -> str:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='user_settings'"
        ).fetchone()
        name = json.loads(row["payload"]).get("user_name", "") if row else ""
        return name or self.DEFAULT_USER_NAME

    def save_user_name(self, name: Any) -> str:
        if not isinstance(name, str):
            raise ValueError("Kullanıcı adı metin olmalıdır.")
        name = " ".join(name.split())
        if len(name) > 60:
            raise ValueError("Kullanıcı adı en fazla 60 karakter olabilir.")
        with self.connection:
            if not self.connection.in_transaction:
                self.connection.execute("BEGIN IMMEDIATE")
            previous = self.user_name()
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('user_settings', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps({"user_name": name}, ensure_ascii=False),),
            )
            current = self.user_name()
            if current != previous:
                self.record_change(
                    "settings.user", f"Kullanıcı adı “{current}” olarak ayarlandı",
                    {"previous": previous, "current": current},
                )
        return self.user_name()

    def record_change(
        self, action: str, summary: str, details: dict[str, Any] | None = None
    ) -> None:
        details = dict(details or {})
        batch_id = self.history_batch_id
        if batch_id is not None:
            if "batch_id" in details:
                raise ValueError("İşlem geçmişi grup kimliği çakışıyor.")
            details["batch_id"] = batch_id
        self.connection.execute(
            "INSERT INTO change_history(occurred_at, actor, action, summary, details) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                self.actor or self.user_name(),
                action,
                summary,
                json.dumps(details, ensure_ascii=False, separators=(",", ":")),
            ),
        )

    def change_history(
        self, limit: int = 100, query: str = "", action: str = "", actor: str = "",
        date_from: str = "", date_to: str = "", period: str = "",
    ) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
            raise ValueError("Geçmiş kayıt sayısı 1-500 arasında olmalıdır.")
        if not isinstance(actor, str) or len(actor) > 80:
            raise ValueError("Geçmiş kullanıcı filtresi geçersiz.")
        date_bounds = []
        for value in (date_from, date_to):
            if not isinstance(value, str) or len(value) > 10:
                raise ValueError("Geçmiş tarih filtresi geçersiz.")
            if value:
                try:
                    parsed = date.fromisoformat(value)
                except ValueError as exc:
                    raise ValueError("Geçmiş tarihi YYYY-AA-GG biçiminde olmalıdır.") from exc
                if parsed.isoformat() != value:
                    raise ValueError("Geçmiş tarihi YYYY-AA-GG biçiminde olmalıdır.")
                date_bounds.append(parsed)
            else:
                date_bounds.append(None)
        if date_bounds[0] and date_bounds[1] and date_bounds[0] > date_bounds[1]:
            raise ValueError("Geçmiş başlangıç tarihi bitiş tarihinden sonra olamaz.")
        if period:
            period = scheduling.validate_month(period)
        conditions, parameters = [], []
        if query:
            conditions.append("(summary LIKE ? OR actor LIKE ? OR details LIKE ?)")
            parameters += [f"%{query}%"] * 3
        if action:
            conditions.append("action LIKE ? ESCAPE '\\'")
            literal_action = action.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            parameters.append(f"{literal_action}%")
        if actor:
            conditions.append("actor LIKE ?")
            parameters.append(f"%{actor}%")
        if date_bounds[0]:
            conditions.append("occurred_at >= ?")
            parameters.append(f"{date_bounds[0].isoformat()}T00:00:00")
        if date_bounds[1] and date_bounds[1] < date.max:
            conditions.append("occurred_at < ?")
            parameters.append(f"{(date_bounds[1] + timedelta(days=1)).isoformat()}T00:00:00")
        if period:
            period_start = date.fromisoformat(f"{period}-01")
            conditions.append("occurred_at >= ?")
            parameters.append(f"{period_start.isoformat()}T00:00:00")
            if period_start < date(9999, 12, 1):
                if period_start.month == 12:
                    next_period = date(period_start.year + 1, 1, 1)
                else:
                    next_period = date(period_start.year, period_start.month + 1, 1)
                conditions.append("occurred_at < ?")
                parameters.append(f"{next_period.isoformat()}T00:00:00")
        where = f"WHERE {' AND '.join(conditions)} " if conditions else ""
        return [
            {
                "id": int(row["id"]),
                "occurred_at": row["occurred_at"],
                "actor": row["actor"],
                "action": row["action"],
                "summary": row["summary"],
                "details": json.loads(row["details"]),
            }
            for row in self.connection.execute(
                "SELECT id, occurred_at, actor, action, summary, details "
                f"FROM change_history {where}ORDER BY id DESC LIMIT ?",
                (*parameters, limit),
            )
        ]

    def record_technical_error(
        self, operation_id: str, app_version: str, stage: str, error_code: str, error_type: str,
        steps: list[str] | tuple[str, ...] = (),
    ) -> None:
        if not all(isinstance(value, str) and value for value in
                   (operation_id, app_version, stage, error_code, error_type)):
            raise ValueError("Teknik hata kaydı alanları geçersiz.")
        if not isinstance(steps, (list, tuple)) or any(
            not isinstance(step, str) or step not in _TECHNICAL_ERROR_STEPS for step in steps
        ) or len(steps) != len(set(steps)) or list(steps) != sorted(
            steps, key=_TECHNICAL_ERROR_STEPS.index,
        ):
            raise ValueError("Teknik hata işlem adımları geçersiz.")
        self.connection.execute(
            "INSERT INTO technical_error_events "
            "(operation_id, occurred_at, app_version, stage, error_code, error_type, steps_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (operation_id, datetime.now(timezone.utc).isoformat(timespec="seconds"),
             app_version, stage[:80], error_code[:32], error_type[:40],
             json.dumps(list(steps), separators=(",", ":"))),
        )
        self.connection.execute(
            "DELETE FROM technical_error_events WHERE id NOT IN "
            "(SELECT id FROM technical_error_events ORDER BY id DESC LIMIT 200)"
        )

    def technical_error_history(self, limit: int = 50) -> list[dict[str, Any]]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError("Teknik hata sayısı 1-200 arasında olmalıdır.")
        return [
            dict(row) | {"steps": json.loads(row["steps_json"])}
            for row in self.connection.execute(
                "SELECT operation_id, occurred_at, app_version, stage, error_code, error_type, steps_json "
                "FROM technical_error_events ORDER BY id DESC LIMIT ?", (limit,),
            )
        ]

    def __enter__(self) -> Store:
        return self

    def __exit__(self, exception_type, exception, traceback) -> None:
        self.close()

    def _initialize(self) -> None:
        version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise ValueError("Veritabanı şeması bu uygulamanın desteklediğinden daha yenidir.")
        if version >= 7 and self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pdks_event_reviews'"
        ).fetchone() is None:
            raise ValueError("PDKS olay inceleme tablosu eksik; veritabanı açılmadı.")
        if version >= 8:
            if any(self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone() is None for name in ("app_settings", "employees")):
                raise ValueError("Açık vardiya kayıtları için gerekli tablolar eksik; veritabanı açılmadı.")
            import open_shifts
            self.connection.execute("BEGIN")
            try:
                open_shifts.validate_connection(self.connection)
            finally:
                self.connection.rollback()
        has_settings = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'"
        ).fetchone() is not None
        has_task_points = has_settings and self.connection.execute(
            "SELECT 1 FROM app_settings WHERE name='task_point_assignments'"
        ).fetchone() is not None
        if version >= 9 or has_task_points:
            if self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='employees'"
            ).fetchone() is None:
                raise ValueError("Görev noktası kayıtları için personel tablosu eksik; veritabanı açılmadı.")
            import task_points
            self.connection.execute("BEGIN")
            try:
                task_points.validate_connection(self.connection)
            finally:
                self.connection.rollback()
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS employees (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS schedule_months (
                period TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                revision TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS archive_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL CHECK(kind IN ('schedule', 'attendance')),
                period TEXT NOT NULL,
                payload TEXT NOT NULL,
                revision TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS archive_revisions_period
                ON archive_revisions(kind, period, id DESC);
            CREATE TABLE IF NOT EXISTS attendance_months (
                period TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                revision TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                name TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manager_chart_notes (
                month TEXT NOT NULL,
                report_version TEXT NOT NULL,
                chart_key TEXT NOT NULL,
                text TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (month, report_version, chart_key)
            );
            CREATE TABLE IF NOT EXISTS attendance_events (
                id TEXT PRIMARY KEY,
                employee_id INTEGER NOT NULL REFERENCES employees(id),
                kind TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                document TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS employee_balance_openings (
                employee_id INTEGER NOT NULL REFERENCES employees(id),
                year INTEGER NOT NULL,
                annual_leave_days REAL NOT NULL DEFAULT 0,
                overtime_hours REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (employee_id, year)
            );
            CREATE TABLE IF NOT EXISTS balance_opening_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employee_id INTEGER NOT NULL REFERENCES employees(id),
                year INTEGER NOT NULL,
                previous_annual_leave_days REAL NOT NULL,
                new_annual_leave_days REAL NOT NULL,
                actor TEXT NOT NULL,
                occurred_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS balance_opening_history_person_year
                ON balance_opening_history(employee_id, year, id);
            CREATE TABLE IF NOT EXISTS change_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                summary TEXT NOT NULL,
                details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS technical_error_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operation_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                app_version TEXT NOT NULL,
                stage TEXT NOT NULL,
                error_code TEXT NOT NULL,
                error_type TEXT NOT NULL,
                steps_json TEXT NOT NULL DEFAULT '[]'
            );
            CREATE INDEX IF NOT EXISTS change_history_occurred
                ON change_history(occurred_at);
            CREATE INDEX IF NOT EXISTS technical_error_events_occurred
                ON technical_error_events(id DESC);
            CREATE INDEX IF NOT EXISTS attendance_events_period
                ON attendance_events(start_date, end_date);
            """
        )
        error_columns = {row[1] for row in self.connection.execute(
            "PRAGMA table_info(technical_error_events)"
        )}
        if "steps_json" not in error_columns:
            self.connection.execute(
                "ALTER TABLE technical_error_events ADD COLUMN steps_json TEXT NOT NULL DEFAULT '[]'"
            )
        forms.initialize(self.connection)
        import linked_leave
        import document_workflows
        import data_continuity
        import access_services
        import personnel_assets
        import operations
        linked_leave.initialize(self.connection)
        document_workflows.initialize(self.connection)
        data_continuity.initialize(self.connection)
        access_services.initialize(self.connection)
        personnel_assets.initialize(self.connection)
        operations.initialize(self.connection)
        import schedule_protection
        schedule_protection.initialize(self.connection)
        import attendance_corrections
        attendance_corrections.initialize(self.connection)
        if version < 8:
            self.connection.execute(
                "INSERT OR IGNORE INTO app_settings(name,payload) VALUES ('open_shift_offers','[]')"
            )
        if version < 9:
            self.connection.execute(
                "INSERT OR IGNORE INTO app_settings(name,payload) "
                "VALUES ('task_point_assignments','{\"points\":[],\"assignments\":[]}')"
            )
        import open_shifts
        import task_points
        open_shifts._offers(self)
        task_points.validate_connection(self.connection)
        self.connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.connection.commit()

    def people(self, active_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT id, name, active FROM employees"
        if active_only:
            query += " WHERE active=1"
        query += " ORDER BY active DESC, name COLLATE NOCASE, id"
        return [
            {"id": int(row["id"]), "name": row["name"], "active": bool(row["active"])}
            for row in self.connection.execute(query)
        ]

    def add_person(self, name: str, authorize=None, *, profile=None) -> dict[str, Any]:
        return self.add_people([name], authorize=authorize, profile=profile)[0]

    def add_people(self, names: list[str], authorize=None, *, profile=None) -> list[dict[str, Any]]:
        if not isinstance(names, list) or not names or len(names) > 100:
            raise ValueError("Bir seferde 1-100 personel adı eklenebilir.")
        if profile is not None and (len(names) != 1 or not isinstance(profile, dict)):
            raise ValueError("Ayrıntılı personel eklemek için tek ad ve geçerli kart bilgileri gerekir.")
        clean_names = []
        seen_names: set[str] = set()
        for name in names:
            if not isinstance(name, str):
                raise ValueError("Her personel adı metin olmalıdır.")
            clean_name = " ".join(name.strip().split())
            if not clean_name or len(clean_name) > 80:
                raise ValueError("Personel adı 1-80 karakter olmalıdır.")
            normalized_name = clean_name.casefold()
            if normalized_name in seen_names:
                raise ValueError(f"Listede yinelenen personel adı: {clean_name}.")
            seen_names.add(normalized_name)
            clean_names.append(clean_name)

        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            existing_names = {
                row["name"].casefold()
                for row in self.connection.execute("SELECT name FROM employees")
            }
            duplicates = [name for name in clean_names if name.casefold() in existing_names]
            if duplicates:
                raise ValueError(
                    "Zaten kayıtlı personel: " + ", ".join(duplicates[:5]) + "."
                )
            person_ids = []
            for name in clean_names:
                cursor = self.connection.execute(
                    "INSERT INTO employees(name, active) VALUES (?, 1)", (name,)
                )
                person_id = int(cursor.lastrowid)
                if not 1 <= person_id < 2**53:
                    raise ValueError("Yeni personel kimliği güvenle okunamıyor; kayıt yapılmadı.")
                person_ids.append(person_id)
            self.record_change(
                "employee.create",
                f"{len(clean_names)} personel eklendi",
                {"names": clean_names},
            )
            if profile is not None:
                self._save_employee_profile_locked(person_ids[0], profile)
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

        placeholders = ",".join("?" for _ in person_ids)
        rows = self.connection.execute(
            f"SELECT id, name, active FROM employees WHERE id IN ({placeholders}) "
            "ORDER BY id",
            person_ids,
        )
        return [
            {"id": int(row["id"]), "name": row["name"], "active": bool(row["active"])}
            for row in rows
        ]

    def close_exited_people(self, today: date | None = None) -> list[int]:
        """Çıkış tarihi geçmiş aktif personeli pasife alır (kayıtları silinmez)."""
        limit = (today or date.today()).isoformat()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            profiles = self.employee_profiles()
            closed = [
                {"employee_id": person["id"], "name": person["name"],
                 "exit_date": profiles[str(person["id"])]["exit_date"]}
                for person in self.people(active_only=True)
                if (profiles.get(str(person["id"]), {}).get("exit_date") or "9999") < limit
            ]
            if closed:
                self.connection.executemany(
                    "UPDATE employees SET active=0 WHERE id=?",
                    [(person["employee_id"],) for person in closed],
                )
                self.record_change("people.exit_close", f"Çıkış tarihi geçen {len(closed)} personel pasife alındı",
                                   {"people": [person["employee_id"] for person in closed], "employees": closed})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return [person["employee_id"] for person in closed]

    def set_person_active(self, person_id: int, active: bool, authorize=None) -> None:
        if authorize:
            authorize()
        current = self.connection.execute(
            "SELECT name, active FROM employees WHERE id=?", (person_id,)
        ).fetchone()
        if current is None:
            raise ValueError("Personel bulunamadı.")
        if bool(current["active"]) == active:
            return
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            current = self.connection.execute(
                "SELECT name, active FROM employees WHERE id=?", (person_id,)
            ).fetchone()
            if current is None:
                raise ValueError("Personel bulunamadı.")
            previous = bool(current["active"])
            if previous == active:
                self.connection.rollback()
                return
            self.connection.execute(
                "UPDATE employees SET active=? WHERE id=?", (int(active), person_id)
            )
            self.record_change(
                "employee.status",
                f"{current['name']} {'etkinleştirildi' if active else 'arşivlendi'}",
                {"employee_id": person_id, "previous_active": previous, "active": active},
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def person_record_summary(self, person_id: int) -> dict[str, int]:
        key = str(person_id)
        schedule_months = attendance_months = 0
        for row in self.connection.execute("SELECT payload FROM schedule_months"):
            if any(isinstance(entry, dict) and entry.get("employee_id") == person_id
                   for entry in json.loads(row["payload"])):
                schedule_months += 1
        for row in self.connection.execute("SELECT payload FROM attendance_months"):
            payload = json.loads(row["payload"])
            if self._attendance_payload_mentions(payload, person_id, key):
                attendance_months += 1
        events = self.connection.execute(
            "SELECT COUNT(*) FROM attendance_events WHERE employee_id=?", (person_id,)
        ).fetchone()[0]
        openings = self.connection.execute(
            "SELECT COUNT(*) FROM employee_balance_openings WHERE employee_id=?", (person_id,)
        ).fetchone()[0]
        return {"schedule_months": schedule_months, "attendance_months": attendance_months,
                "events": int(events), "openings": int(openings)}

    @staticmethod
    def _attendance_payload_mentions(payload: Any, person_id: int, key: str) -> bool:
        if not isinstance(payload, dict):
            return False
        overrides = payload.get("overrides", payload) if "deductions" in payload else payload
        if any(isinstance(values, dict) and key in values for values in overrides.values()):
            return True
        if "deductions" not in payload:
            return False
        roster = payload.get("roster") or {}
        return (key in (payload.get("deductions") or {}) or key in (payload.get("overtime") or {})
                or any(person_id in (roster.get(name) or []) for name in ("added", "removed", "order")))

    def _check_person_deletion(self, person_id: int, force: bool) -> tuple[Any, dict[str, int]]:
        current = self.connection.execute(
            "SELECT name FROM employees WHERE id=?", (person_id,)
        ).fetchone()
        if current is None:
            raise ValueError("Personel bulunamadı.")
        try:
            templates = self.schedule_templates()
        except (TypeError, ValueError) as exc:
            raise ValueError("Vardiya şablonları okunamıyor; personel silinmedi.") from exc
        if (not isinstance(templates, list) or any(
                not isinstance(template, dict) or not isinstance(template.get("entries"), list)
                or any(not isinstance(entry, dict) or type(entry.get("employee_id")) is not int
                       or entry["employee_id"] < 1
                       for entry in template["entries"])
                for template in templates)):
            raise ValueError("Vardiya şablonları okunamıyor; personel silinmedi.")
        if any(entry["employee_id"] == person_id for template in templates for entry in template["entries"]):
            raise ValueError("Bu personel vardiya şablonunda kullanılıyor; önce şablonu düzenleyin veya personeli pasife alın.")
        import open_shifts
        if open_shifts.mentions_employee(self, person_id):
            raise ValueError("Bu personele bağlı açık vardiya başvurusu var; kaydı korumak için personeli pasife alın.")
        import task_points
        if task_points.mentions_employee(self, person_id):
            raise ValueError("Bu personele bağlı görev noktası ataması var; kaydı korumak için personeli pasife alın.")
        if self.connection.execute(
            "SELECT 1 FROM pdks_event_reviews WHERE employee_id=? LIMIT 1", (person_id,)
        ).fetchone():
            raise ValueError("Bu personele bağlı PDKS olay incelemesi var; kaydı korumak için personeli pasife alın.")
        if self.connection.execute(
            "SELECT 1 FROM operations_training_plans WHERE employee_id=? LIMIT 1", (person_id,)
        ).fetchone():
            raise ValueError("Bu personele bağlı eğitim planı geçmişi var; kaydı korumak için personeli pasife alın.")
        if self.connection.execute(
            "SELECT 1 FROM linked_leave_requests WHERE employee_id=? LIMIT 1", (person_id,)
        ).fetchone() or self.connection.execute(
            "SELECT 1 FROM workflow_documents WHERE employee_id=? LIMIT 1", (person_id,)
        ).fetchone() or self.connection.execute(
            "SELECT 1 FROM employee_assets WHERE employee_id=? LIMIT 1", (person_id,)
        ).fetchone():
            raise ValueError(
                "Bu personele bağlı izin, belge veya zimmet kayıtları var. Kayıtları korumak için personeli silmek yerine pasife alın."
            )
        summary = self.person_record_summary(person_id)
        if any(summary.values()) and not force:
            raise PermissionError(
                f"{current['name']} için kayıtlı vardiya/puantaj verisi var "
                f"({summary['schedule_months']} vardiya ayı, {summary['attendance_months']} puantaj ayı, "
                f"{summary['events']} izin kaydı). Pasife alabilir ya da tüm kayıtlarıyla birlikte silebilirsiniz."
            )
        key = str(person_id)
        if force:
            touched = {row["period"] for row in self.connection.execute("SELECT period, payload FROM schedule_months")
                       if any(isinstance(entry, dict) and entry.get("employee_id") == person_id
                              for entry in json.loads(row["payload"]))}
            touched |= {row["period"] for row in self.connection.execute("SELECT period, payload FROM attendance_months")
                        if self._attendance_payload_mentions(json.loads(row["payload"]), person_id, key)}
            self.assert_periods_unlocked(touched)
        return current, summary

    def _person_deletion_token(self, person_id: int) -> str:
        person = self.connection.execute("SELECT * FROM employees WHERE id=?", (person_id,)).fetchone()
        if person is None:
            raise ValueError("Personel bulunamadı.")
        key = str(person_id)
        schedules = [dict(row) for row in self.connection.execute(
            "SELECT period, payload, revision FROM schedule_months ORDER BY period")
            if any(isinstance(entry, dict) and entry.get("employee_id") == person_id
                   for entry in json.loads(row["payload"]))]
        attendance = [dict(row) for row in self.connection.execute(
            "SELECT period, payload, revision FROM attendance_months ORDER BY period")
            if self._attendance_payload_mentions(json.loads(row["payload"]), person_id, key)]
        events = [dict(row) for row in self.connection.execute(
            "SELECT * FROM attendance_events WHERE employee_id=? ORDER BY id", (person_id,))]
        openings = [dict(row) for row in self.connection.execute(
            "SELECT * FROM employee_balance_openings WHERE employee_id=? ORDER BY year", (person_id,))]
        data = {"person": dict(person), "profile": self.employee_profiles().get(key),
                "schedule": schedules, "attendance": attendance, "events": events, "openings": openings}
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def person_deletion_preview(self, person_id: int) -> dict[str, Any]:
        self.connection.execute("BEGIN")
        try:
            records = self.person_record_summary(person_id)
            token = self._person_deletion_token(person_id)
            name = self.connection.execute("SELECT name FROM employees WHERE id=?", (person_id,)).fetchone()["name"]
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return {"name": name, "records": records, "confirmation": token}

    def _validate_person_deletion_confirmation(self, person_id: int, confirmation: Any) -> None:
        if (not isinstance(confirmation, str) or not re.fullmatch(r"[0-9a-f]{64}", confirmation)
                or not secrets.compare_digest(confirmation, self._person_deletion_token(person_id))):
            raise PersonDeletionChanged("Personel veya kayıtları değişti; silme bilgilerini yenileyip tekrar onaylayın.")

    def delete_person(self, person_id: int, force: bool = False,
                      confirmation: str | None = None, authorize=None) -> dict[str, Any]:
        if authorize:
            authorize()
        data_version = self.connection.execute("PRAGMA data_version").fetchone()[0]
        self._check_person_deletion(person_id, force)
        if force:
            self._validate_person_deletion_confirmation(person_id, confirmation)
        key = str(person_id)
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            current, summary = self._check_person_deletion(person_id, force)
            if force and self.connection.execute("PRAGMA data_version").fetchone()[0] != data_version:
                raise ValueError("Kayıtlar silme sırasında değişti; personel bilgilerini yenileyip tekrar deneyin.")
            import attendance_period_reviews
            if any(person["id"] == person_id for item in attendance_period_reviews.publications(self)
                   for person in item["people"]):
                raise ValueError("Bu personele bağlı dönemlik puantaj teyidi var; kaydı korumak için personeli pasife alın.")
            if force:
                self._validate_person_deletion_confirmation(person_id, confirmation)
            for row in list(self.connection.execute("SELECT period, payload FROM schedule_months")):
                entries = json.loads(row["payload"])
                kept = [entry for entry in entries
                        if not (isinstance(entry, dict) and entry.get("employee_id") == person_id)]
                if len(kept) != len(entries):
                    self.connection.execute(
                        "UPDATE schedule_months SET payload=?, revision=? WHERE period=?",
                        (json.dumps(kept, ensure_ascii=False), secrets.token_hex(16), row["period"]),
                    )
            for row in list(self.connection.execute("SELECT period, payload FROM attendance_months")):
                payload = json.loads(row["payload"])
                if not self._attendance_payload_mentions(payload, person_id, key):
                    continue
                if "deductions" not in payload:
                    payload = {"overrides": payload, "deductions": {}}
                for values in payload["overrides"].values():
                    if isinstance(values, dict):
                        values.pop(key, None)
                payload["deductions"].pop(key, None)
                if isinstance(payload.get("overtime"), dict):
                    payload["overtime"].pop(key, None)
                roster = payload.get("roster")
                if isinstance(roster, dict):
                    for name in ("added", "removed", "order"):
                        roster[name] = [item for item in roster.get(name) or [] if item != person_id]
                self.connection.execute(
                    "UPDATE attendance_months SET payload=?, revision=? WHERE period=?",
                    (json.dumps(payload, ensure_ascii=False), secrets.token_hex(16), row["period"]),
                )
            self.connection.execute("DELETE FROM attendance_events WHERE employee_id=?", (person_id,))
            self.connection.execute("DELETE FROM employee_balance_openings WHERE employee_id=?", (person_id,))
            profiles = self.employee_profiles()
            if profiles.pop(key, None) is not None:
                self._write_setting("employee_profiles", profiles)
            self.connection.execute("DELETE FROM employees WHERE id=?", (person_id,))
            self.record_change(
                "employee.delete", f"{current['name']} silindi",
                {"employee_id": person_id, "records": summary},
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return {"deleted": person_id, "name": current["name"], "records": summary}

    def _read_month(self, table: str, month: str) -> dict[str, Any]:
        row = self.connection.execute(
            f"SELECT payload, revision FROM {table} WHERE period=?", (month,)
        ).fetchone()
        if row is None:
            return {"payload": [] if table == "schedule_months" else {}, "revision": ""}
        return {"payload": json.loads(row["payload"]), "revision": row["revision"]}

    def schedule_month(self, month: str) -> dict[str, Any]:
        result = self._read_month("schedule_months", month)
        return {"entries": result["payload"], "revision": result["revision"]}

    def attendance_month(self, month: str) -> dict[str, Any]:
        result = self._read_month("attendance_months", month)
        payload = result["payload"]
        if isinstance(payload, dict) and {"overrides", "deductions"}.issubset(payload):
            overrides = payload["overrides"]
            deductions = payload["deductions"]
        else:
            overrides = payload
            deductions = {}
        roster = payload.get("roster") if isinstance(payload, dict) and "deductions" in payload else None
        roster = roster if isinstance(roster, dict) else {}
        overtime = payload.get("overtime") if isinstance(payload, dict) and "deductions" in payload else None
        return {
            "overrides": overrides,
            "deductions": deductions,
            "roster": {key: [int(item) for item in roster.get(key, []) if isinstance(item, int)]
                       for key in ("added", "removed", "order")},
            "overtime": overtime if isinstance(overtime, dict) else {},
            "overtime_sources": payload.get("overtime_sources", {}) if isinstance(payload, dict) else {},
            "revision": result["revision"],
        }

    def attendance_overtime_source(self, month: str, employee_id: int) -> str:
        profile = self.employee_profile(employee_id)
        values = {
            "entries": [
                row for period in scheduling.adjacent_months(month)
                for row in self.schedule_month(period)["entries"] if row["employee_id"] == employee_id
            ],
            "rules": self.overtime_settings(month),
            "profile": {key: profile.get(key) for key in (
                "daily_limit_hours", "break_exempt", "fixed_pattern", "fixed_start", "fixed_end",
                "fixed_pattern_changes", "fixed_pattern_exceptions", "hire_date", "exit_date",
            )},
        }
        return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    def _record_schedule_overtime(self, month, before, after):
        def manual(entries):
            return {(row["employee_id"], day): (item["overtime_hours"], item.get("overtime_basis"))
                    for row in entries for day, item in row.get("days", {}).items()
                    if "overtime_hours" in item}
        previous = manual(before)
        confirmed = set()
        sources = [row for period in scheduling.adjacent_months(month)
                   for row in (after if period == month else self.schedule_month(period)["entries"])]
        profiles = self.employee_profiles()
        rules = self.overtime_settings(month)
        for row in after:
            employee_id = row["employee_id"]
            for day, item in list(row.get("days", {}).items()):
                key = (employee_id, day)
                acknowledged = item.pop("overtime_confirmed", False)
                if acknowledged:
                    confirmed.add(key)
                if "overtime_hours" not in item:
                    if not item.get("kind"):
                        del row["days"][day]
                    continue
                if (acknowledged or not item.get("overtime_basis")
                        or previous.get(key) != (item["overtime_hours"], item.get("overtime_basis"))):
                    item["overtime_basis"] = scheduling.overtime_source(
                        sources, employee_id, day, rules, profiles.get(str(employee_id), {}))
        current = manual(after)
        changes = [
            {"employee_id": key[0], "date": key[1],
             "before": previous.get(key, (None, None))[0], "after": current.get(key, (None, None))[0],
             "before_source": previous.get(key, (None, None))[1], "after_source": current.get(key, (None, None))[1],
             "confirmed": key in confirmed}
            for key in sorted(previous.keys() | current.keys() | confirmed)
            if previous.get(key) != current.get(key) or key in confirmed
        ]
        if not changes:
            return
        affected_periods = {}
        profiles = self.employee_profiles()
        for period in scheduling.adjacent_months(month):
            rules = self.overtime_settings(period)
            affected = {str(item["employee_id"]) for item in changes
                        if scheduling.overtime_period(item["date"], rules, profiles.get(str(item["employee_id"]), {})) == period}
            if affected:
                affected_periods[period] = affected
        self.assert_periods_unlocked(affected_periods)
        replacements = {}
        for period, affected in affected_periods.items():
            attendance = self.attendance_month(period)
            replaced = {key: hours for key, hours in attendance["overtime"].items() if key in affected}
            if not replaced:
                continue
            replacements[period] = replaced
            stored = self.connection.execute(
                "SELECT payload,revision FROM attendance_months WHERE period=?", (period,),
            ).fetchone()
            self.connection.execute(
                "INSERT INTO archive_revisions(kind,period,payload,revision,recorded_at) VALUES ('attendance',?,?,?,?)",
                (period, stored["payload"], stored["revision"], datetime.now(timezone.utc).isoformat()),
            )
            payload = json.loads(stored["payload"])
            payload["overtime"] = {key: hours for key, hours in attendance["overtime"].items() if key not in affected}
            payload["overtime_sources"] = {
                key: value for key, value in attendance["overtime_sources"].items() if key not in affected
            }
            self.connection.execute("UPDATE attendance_months SET payload=?,revision=? WHERE period=?",
                                    (json.dumps(payload, ensure_ascii=False), secrets.token_hex(16), period))
        self.record_change("schedule.overtime", f"{month} manuel mesai kararı kaydedildi", {
            "month": month, "changes": changes, "replaced_monthly": replacements.get(month, {}),
            "replaced_monthly_periods": replacements,
        })

    def archive_months(self) -> list[dict[str, Any]]:
        schedules = list(self.connection.execute("SELECT period, payload, revision FROM schedule_months"))
        attendance = {row["period"]: row["revision"] for row in self.connection.execute(
            "SELECT period, revision FROM attendance_months"
        )}
        locked = set(self.locked_periods())
        schedule_revisions = {row["period"]: row["revision"] for row in schedules}
        derived = set(schedule_revisions)
        for row in schedules:
            for entry in json.loads(row["payload"]):
                for day, shift in entry.get("days", {}).items():
                    if shift.get("kind") == "work" and shift.get("end", "") < shift.get("start", ""):
                        following = date.fromisoformat(day) + timedelta(days=1)
                        if following.strftime("%Y-%m") != row["period"]:
                            derived.add(following.strftime("%Y-%m"))
        months = sorted(derived | set(attendance), reverse=True)
        return [
            {"month": month, "schedule_revision": schedule_revisions.get(month, ""),
             "attendance_revision": attendance.get(month, ""), "attendance_derived": month in derived,
             "locked": month in locked}
            for month in months
        ]

    def archive_revisions(self, kind: str, month: str) -> dict[str, Any]:
        if kind not in ("schedule", "attendance"):
            raise ValueError("Arşiv türü geçersiz.")
        table = "schedule_months" if kind == "schedule" else "attendance_months"
        current = self.connection.execute(
            f"SELECT payload, revision FROM {table} WHERE period=?", (month,)
        ).fetchone()
        history = [
            {"revision": row["revision"], "recorded_at": row["recorded_at"]}
            for row in self.connection.execute(
                "SELECT revision, recorded_at FROM archive_revisions "
                "WHERE kind=? AND period=? ORDER BY id DESC",
                (kind, month),
            )
        ]
        return {
            "current_revision": current["revision"] if current else "",
            "revisions": history,
        }

    def compare_archive_revision(self, kind: str, month: str, revision: str) -> dict[str, Any]:
        if kind not in ("schedule", "attendance"):
            raise ValueError("Arşiv türü geçersiz.")
        table = "schedule_months" if kind == "schedule" else "attendance_months"
        previous = self.connection.execute(
            "SELECT payload, recorded_at FROM archive_revisions "
            "WHERE kind=? AND period=? AND revision=?",
            (kind, month, revision),
        ).fetchone()
        if previous is None:
            raise ValueError("Karşılaştırılacak eski arşiv sürümü bulunamadı.")
        current = self.connection.execute(
            f"SELECT payload, revision FROM {table} WHERE period=?", (month,)
        ).fetchone()
        return {
            "previous_revision": revision,
            "previous_recorded_at": previous["recorded_at"],
            "previous": json.loads(previous["payload"]),
            "current_revision": current["revision"] if current else "",
            "current": json.loads(current["payload"]) if current else None,
        }

    def restore_archive_revision(
        self, kind: str, month: str, revision: str, expected_revision: str
    ) -> str | None:
        if kind not in ("schedule", "attendance"):
            raise ValueError("Arşiv türü geçersiz.")
        previous = self.connection.execute(
            "SELECT payload FROM archive_revisions "
            "WHERE kind=? AND period=? AND revision=?",
            (kind, month, revision),
        ).fetchone()
        if previous is None:
            raise ValueError("Geri yüklenecek eski arşiv sürümü bulunamadı.")
        table = "schedule_months" if kind == "schedule" else "attendance_months"
        payload = json.loads(previous["payload"])
        return self._save_month(
            table, month, payload, expected_revision,
            change_action=f"{kind}.archive.restore",
            change_summary=f"{month} arşivi önceki sürüme döndürüldü",
            change_details={"month": month, "restored_revision": revision},
        )

    def locked_periods(self) -> list[str]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='locked_periods'"
        ).fetchone()
        if not row:
            return []
        try:
            periods = json.loads(row["payload"])
            if not isinstance(periods, list) or not all(isinstance(item, str) for item in periods):
                raise ValueError
            for item in periods:
                scheduling.validate_month(item)
            if len(periods) != len(set(periods)):
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ValueError("Kilitli dönem listesi okunamıyor; kayıtlar değiştirilmedi.") from exc
        return sorted(periods)

    def assert_periods_unlocked(self, periods) -> None:
        locked = set(self.locked_periods())
        blocked = sorted(set(periods) & locked)
        if blocked:
            raise ValueError(
                f"Dönem kilitli: {', '.join(blocked)}. Değişiklik için arşivden kilidi kontrollü açın."
            )

    def assert_date_range_unlocked(self, start: str, end: str) -> None:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        periods = set()
        cursor = first.replace(day=1)
        while cursor <= last:
            periods.add(cursor.strftime("%Y-%m"))
            cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
        self.assert_periods_unlocked(periods)

    def set_period_locked(self, month: str, locked: bool, reason: str = "", *,
                          authorize=None, require_archive: bool = False) -> bool:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise ValueError("Arşiv ayı geçersiz.")
        if not isinstance(locked, bool):
            raise ValueError("Dönem kilit durumu geçersiz.")
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            if require_archive and not any(item["month"] == month for item in self.archive_months()):
                raise ValueError("Bu ay için arşiv kaydı bulunamadı.")
            periods = set(self.locked_periods())
            previous_locked = month in periods
            if previous_locked == locked:
                self.connection.commit()
                return False
            if locked:
                periods.add(month)
            else:
                periods.discard(month)
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('locked_periods', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps(sorted(periods), separators=(",", ":")),),
            )
            self.record_change(
                "archive.period_lock",
                f"{month} dönemi {'kilitlendi' if locked else 'kilidi açıldı'}"
                + (f" — gerekçe: {reason}" if reason else ""),
                {"month": month, "previous_locked": previous_locked, "locked": locked, "reason": reason},
            )
            self.connection.commit()
            return True
        except Exception:
            self.connection.rollback()
            raise

    def matching_archive_months(
        self, kind: str, month: str = "", employee: str = "",
        section: str = "", record_type: str = "", *, employee_id_filter: int | None = None,
    ) -> list[str]:
        if kind not in ("schedule", "attendance"):
            raise ValueError("Arşiv türü geçersiz.")
        if employee_id_filter is not None and (type(employee_id_filter) is not int or employee_id_filter < 1):
            raise ValueError("Personel seçimi geçersiz.")
        filters = [value.strip().casefold() for value in (employee, section, record_type)]
        employee_filter, section_filter, type_filter = filters
        if any(len(value) > 80 for value in (*filters, month)):
            raise ValueError("Arşiv filtresi çok uzun.")
        if (
            len(month) > 7
            or (month and not re.fullmatch(r"\d{4}(?:-\d{2})?", month))
            or (len(month) == 7 and not 1 <= int(month[5:7]) <= 12)
        ):
            raise ValueError("Arşiv ayı geçersiz.")
        people = {
            int(row["id"]): row["name"]
            for row in self.connection.execute("SELECT id, name FROM employees")
        }
        matches: set[str] = set()
        schedules = list(self.connection.execute(
            "SELECT period, payload FROM schedule_months ORDER BY period"
        ))
        attendance_payloads = {
            row["period"]: json.loads(row["payload"])
            for row in self.connection.execute(
                "SELECT period, payload FROM attendance_months"
            )
        }
        scheduled_keys: set[tuple[str, int, str]] = set()
        sections_by_person_month: dict[tuple[str, int], set[str]] = {}

        def matches_record(
            period: str, employee_id: int, section_name: str,
            record_day: str, code: str, record_kind: str,
        ) -> bool:
            if month and not period.startswith(month):
                return False
            if employee_id_filter is not None and employee_id != employee_id_filter:
                return False
            name = people.get(employee_id, "")
            if employee_filter and employee_filter not in name.casefold():
                return False
            if section_filter and section_filter not in section_name.casefold():
                return False
            description = f"{code} {record_kind} {kind_labels.get(record_kind, '')}"
            if type_filter and type_filter not in description.casefold():
                return False
            return True

        kind_codes = {
            "weekly_off": "H", "overnight_exit": "G.Ç", "annual_leave": "S",
            "sick_leave": "R", "unpaid_leave": "Ü", "marriage_leave": "E",
            "quarantine": "K", "half_day": "Y", "absent": "G",
            "resignation": "İST.",
        }
        kind_labels = {
            "work": "Çalışma", "weekly_off": "Hafta tatili",
            "overnight_exit": "Geceden çıkış", "annual_leave": "Senelik izin",
            "sick_leave": "Rapor", "unpaid_leave": "Ücretsiz izin",
            "marriage_leave": "Evlilik izni", "quarantine": "Karantina",
            "half_day": "Yarım gün", "absent": "İşe gelmedi",
            "resignation": "İstifa", "custom": "Özel kod",
            "manual": "Elle düzeltme", "deduction": "Kesinti",
        }
        for row in schedules:
            period = row["period"]
            for entry in json.loads(row["payload"]):
                try:
                    employee_id = int(entry["employee_id"])
                except (KeyError, TypeError, ValueError):
                    continue
                section_name = str(entry.get("section", ""))
                sections_by_person_month.setdefault((period, employee_id), set()).add(section_name)
                for record_day, shift in entry.get("days", {}).items():
                    shift_kind = str(shift.get("kind", ""))
                    code = (
                        str(shift.get("attendance_code", "X")) if shift_kind == "work"
                        else str(shift.get("custom_code", "")) if shift_kind == "custom"
                        else kind_codes.get(shift_kind, "")
                    )
                    scheduled_keys.add((period, employee_id, record_day))
                    if kind == "schedule" and matches_record(
                        period, employee_id, section_name, record_day, code, shift_kind
                    ):
                        matches.add(period)
                    elif kind == "attendance":
                        stored = attendance_payloads.get(period, {})
                        overrides = stored.get("overrides", stored) if isinstance(stored, dict) else {}
                        override_code = overrides.get(record_day, {}).get(str(employee_id))
                        if override_code is not None:
                            code = str(override_code)
                        if code and matches_record(
                            period, employee_id, section_name, record_day, code, shift_kind
                        ):
                            matches.add(period)

        if kind == "attendance":
            for period, payload in attendance_payloads.items():
                overrides = payload.get("overrides", payload) if isinstance(payload, dict) else {}
                for record_day, day_values in overrides.items():
                    if not isinstance(day_values, dict):
                        continue
                    for person_id, code in day_values.items():
                        try:
                            employee_id = int(person_id)
                        except (TypeError, ValueError):
                            continue
                        if (period, employee_id, record_day) in scheduled_keys:
                            continue
                        sections = sections_by_person_month.get((period, employee_id), {""})
                        if code and any(matches_record(
                            period, employee_id, section_name, record_day, str(code), "manual"
                        ) for section_name in sections):
                            matches.add(period)
                deductions = payload.get("deductions", {}) if isinstance(payload, dict) else {}
                for person_id, amount in deductions.items():
                    try:
                        employee_id = int(person_id)
                    except (TypeError, ValueError):
                        continue
                    sections = sections_by_person_month.get((period, employee_id), {""})
                    if amount and any(matches_record(
                        period, employee_id, section_name, "", "KESİNTİ", "deduction"
                    ) for section_name in sections):
                        matches.add(period)
        return sorted(matches, reverse=True)

    def delete_archive_month(self, kind: str, month: str, expected_revision: str) -> bool:
        table = {"schedule": "schedule_months", "attendance": "attendance_months"}[kind]
        self.assert_periods_unlocked([month])
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.assert_periods_unlocked([month])
            row = self.connection.execute(
                f"SELECT payload, revision FROM {table} WHERE period=?", (month,)
            ).fetchone()
            if not row or row["revision"] != expected_revision:
                self.connection.rollback()
                return False
            self.connection.execute(
                "INSERT INTO archive_revisions(kind, period, payload, revision, recorded_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (kind, month, row["payload"], row["revision"], datetime.now(timezone.utc).isoformat()),
            )
            self.connection.execute(f"DELETE FROM {table} WHERE period=?", (month,))
            self.record_change(
                f"{kind}.archive.delete",
                f"{month} {kind} kaydı silindi",
                {"month": month},
            )
            self.connection.commit()
            return True
        except Exception:
            self.connection.rollback()
            raise

    def _save_month(
        self,
        table: str,
        month: str,
        payload: Any,
        expected_revision: str,
        change_action: str | None = None,
        change_summary: str | None = None,
        change_details: dict[str, Any] | None = None,
        *,
        merge_attendance_codes: bool = False,
        attendance_restore: tuple[str, int, str] | None = None,
        prepare_payload=None,
        authorize=None,
    ) -> str | None:
        revision = secrets.token_hex(16)
        self.assert_periods_unlocked([month])
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            self.assert_periods_unlocked([month])
            row = self.connection.execute(
                f"SELECT payload, revision FROM {table} WHERE period=?", (month,)
            ).fetchone()
            current = row["revision"] if row else ""
            if current != expected_revision:
                if merge_attendance_codes:
                    import schedule_collaboration
                    payload, self.attendance_merge_conflicts = schedule_collaboration.merge_attendance(
                        self.connection, month, expected_revision, self.attendance_month(month), payload,
                    )
                if not merge_attendance_codes or self.attendance_merge_conflicts:
                    self.connection.rollback()
                    return None
                payload["overrides"] = scheduling.normalize_attendance_overrides(month, payload["overrides"], self.people())
                self.attendance_merged = True
            if attendance_restore is not None:
                import schedule_collaboration
                origin, employee_id, day = attendance_restore
                people = self.people()
                if not any(person["id"] == employee_id for person in people):
                    raise ValueError("Personel bulunamadı.")
                payload = self.attendance_month(month)
                previous = schedule_collaboration.restore_attendance_code(
                    self.connection, month, origin, payload, employee_id, day,
                )
                payload.pop("revision")
                codes = payload["overrides"].setdefault(day, {})
                if previous is None:
                    codes.pop(str(employee_id), None)
                    if not codes:
                        payload["overrides"].pop(day)
                else:
                    checked = scheduling.normalize_attendance_overrides(
                        month, {day: {str(employee_id): previous}}, people,
                    )
                    codes[str(employee_id)] = checked[day][str(employee_id)]
            if prepare_payload is not None:
                payload = prepare_payload()
            self.linked_leave_conflicts = []
            prepared = None
            if table == "schedule_months":
                import linked_leave
                import operations
                prepared = linked_leave.prepare_schedule_save(self, month, payload)
                payload = prepared["entries"]
                self.linked_leave_conflicts = prepared["conflicts"]
                before_entries = json.loads(row["payload"]) if row else []
                operations.validate_schedule_in_transaction(self, month, payload, before_entries)
                self._record_schedule_overtime(month, before_entries, payload)
            elif table == "attendance_months":
                previous = self.attendance_month(month)
                confirmed = set(payload.pop("overtime_confirmed", []))
                payload["overtime_sources"] = {
                    key: (previous["overtime_sources"].get(key) if key in previous["overtime"]
                          and hours == previous["overtime"][key] and key not in confirmed
                          else self.attendance_overtime_source(month, int(key)))
                    for key, hours in payload.get("overtime", {}).items()
                }
                changes = [
                    {"employee_id": int(key), "before": previous["overtime"].get(key),
                     "after": payload.get("overtime", {}).get(key), "confirmed": key in confirmed}
                    for key in sorted(previous["overtime"].keys() | payload.get("overtime", {}).keys())
                    if previous["overtime"].get(key) != payload.get("overtime", {}).get(key) or key in confirmed
                ]
                if changes:
                    self.record_change("attendance.overtime", f"{month} aylık manuel mesai kararı kaydedildi",
                                       {"month": month, "changes": changes})
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            kind = "schedule" if table == "schedule_months" else "attendance"
            if row:
                self.connection.execute(
                    "INSERT INTO archive_revisions(kind, period, payload, revision, recorded_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (kind, month, row["payload"], current, datetime.now(timezone.utc).isoformat()),
                )
            self.connection.execute(
                f"INSERT INTO {table}(period, payload, revision) VALUES (?, ?, ?) "
                "ON CONFLICT(period) DO UPDATE SET payload=excluded.payload, revision=excluded.revision",
                (month, encoded, revision),
            )
            if prepared is not None:
                linked_leave.record_applications_in_transaction(self, month, prepared["applications"])
            count = len(payload) if isinstance(payload, list) else len(payload.get("overrides", {}))
            self.record_change(
                change_action or f"{kind}.save",
                change_summary or f"{month} kaydı kaydedildi",
                change_details or {"month": month, "record_count": count},
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return revision

    def save_schedule_month(
        self, month: str, entries: list[dict[str, Any]], expected_revision: str, *,
        prepare_payload=None, authorize=None,
    ) -> str | None:
        return self._save_month("schedule_months", month, entries, expected_revision,
                                prepare_payload=prepare_payload, authorize=authorize)

    def save_schedule_months(self, months: dict[str, dict[str, Any]], *,
                             merge_independent: bool = False, exact: bool = False) -> dict[str, str] | None:
        import controls
        import linked_leave
        import operations
        import schedule_collaboration
        self.linked_leave_conflicts = []
        self.schedule_merge_conflicts = []
        self.schedule_saved_entries = {}
        self.schedule_merged_months = []
        self.assert_periods_unlocked(months)
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.assert_periods_unlocked(months)
            resolved = {}
            merged = []
            for month, data in months.items():
                current = self.schedule_month(month)
                if current["revision"] == data["revision"]:
                    resolved[month] = data
                    continue
                if not merge_independent:
                    self.connection.rollback()
                    return None
                baseline = schedule_collaboration.archived_entries(self.connection, month, data["revision"])
                if baseline is None:
                    self.schedule_merge_conflicts.append({"month": month, "reason": "Başlangıç sürümü bulunamadı."})
                    continue
                entries, conflicts = schedule_collaboration.merge_entries(baseline, current["entries"], data["entries"])
                if conflicts:
                    self.schedule_merge_conflicts.extend({"month": month, **item} for item in conflicts)
                    continue
                try:
                    entries = scheduling.normalize_schedule_entries(month, entries, self.people())
                except ValueError as exc:
                    self.schedule_merge_conflicts.append({"month": month, "reason": str(exc)})
                    continue
                resolved[month] = {"revision": current["revision"], "entries": entries}
                merged.append(month)
            if self.schedule_merge_conflicts:
                self.connection.rollback()
                return None
            months = resolved
            before_months = {month: self.schedule_month(month)["entries"] for month in months}
            if merged or exact:
                periods = {period for month in months for period in scheduling.adjacent_months(month)}
                previous = [entry for period in sorted(periods) for entry in self.schedule_month(period)["entries"]]
            revisions = {}
            for month, data in months.items():
                current = self.connection.execute(
                    "SELECT payload, revision FROM schedule_months WHERE period=?", (month,)
                ).fetchone()
                if current:
                    self.connection.execute(
                        "INSERT INTO archive_revisions(kind, period, payload, revision, recorded_at) "
                        "VALUES ('schedule', ?, ?, ?, ?)",
                        (month, current["payload"], current["revision"], datetime.now(timezone.utc).isoformat()),
                    )
                revision = secrets.token_hex(16)
                self.connection.execute(
                    "INSERT INTO schedule_months(period,payload,revision) VALUES (?,?,?) "
                    "ON CONFLICT(period) DO UPDATE SET payload=excluded.payload,revision=excluded.revision",
                    (month, json.dumps(data["entries"], ensure_ascii=False, separators=(",", ":")), revision),
                )
                revisions[month] = revision
            for month, data in months.items():
                prepared = linked_leave.prepare_schedule_save(self, month, data["entries"])
                if exact and (prepared["entries"] != data["entries"] or prepared["conflicts"]):
                    raise ValueError("Bağlı izin kuralları nedeniyle tek hücre geri alınamadı; kayıt değişmedi.")
                self.connection.execute(
                    "UPDATE schedule_months SET payload=? WHERE period=?",
                    (json.dumps(prepared["entries"], ensure_ascii=False, separators=(",", ":")), month),
                )
                linked_leave.record_applications_in_transaction(self, month, prepared["applications"])
                self.linked_leave_conflicts.extend(
                    {"month": month, **item} for item in prepared["conflicts"]
                )
            for month in months:
                saved = self.schedule_month(month)["entries"]
                operations.validate_schedule_in_transaction(self, month, saved, before_months[month])
                self._record_schedule_overtime(month, before_months[month], saved)
                self.connection.execute(
                    "UPDATE schedule_months SET payload=? WHERE period=?",
                    (json.dumps(saved, ensure_ascii=False, separators=(",", ":")), month),
                )
            if merged or exact:
                combined = [entry for period in sorted(periods) for entry in self.schedule_month(period)["entries"]]
                controls.assert_no_new_overlaps(previous, combined, {p["id"]: p["name"] for p in self.people()})
            saved_entries = {month: self.schedule_month(month)["entries"] for month in months}
            self.record_change(
                "schedule.save",
                f"{len(months)} vardiya dönemi kaydedildi",
                {"months": sorted(months), "record_count": sum(
                    len(data["entries"]) for data in months.values()
                )},
            )
            self.connection.commit()
            self.schedule_saved_entries = saved_entries
            self.schedule_merged_months = merged
            return revisions
        except Exception:
            self.connection.rollback()
            raise

    def restore_schedule_cell(self, month: str, revision: str, expected_revision: str,
                              row_id: str, day: str) -> str | None:
        import schedule_collaboration
        self.assert_periods_unlocked([month])
        current = self.schedule_month(month)
        if current["revision"] != expected_revision:
            return None
        entries = schedule_collaboration.restore_cell_entries(
            self.connection, month, revision, current["entries"], row_id, day,
        )
        entries = scheduling.normalize_schedule_entries(month, entries, self.people())
        result = self.save_schedule_months({month: {"revision": expected_revision, "entries": entries}}, exact=True)
        return result[month] if result is not None else None

    def restore_attendance_cell(self, month: str, revision: str, expected_revision: str,
                                employee_id: int, day: str) -> str | None:
        return self._save_month(
            "attendance_months", month, None, expected_revision,
            change_action="attendance.restore_cell",
            change_summary="Seçili puantaj kodu geri alındı.",
            change_details={"date": day, "employee_id": employee_id, "source_revision": revision},
            attendance_restore=(revision, employee_id, day),
        )

    def save_attendance_month(
        self,
        month: str,
        overrides: dict[str, dict[str, str]],
        deductions: dict[str, float],
        expected_revision: str,
        roster: dict[str, list[int]] | None = None,
        overtime: dict[str, float] | None = None,
        *,
        merge_independent: bool = False,
        overtime_confirmed: list[str] | None = None,
    ) -> str | None:
        if roster is None or overtime is None:
            current = self.attendance_month(month)
            roster = current["roster"] if roster is None else roster
            overtime = current["overtime"] if overtime is None else overtime
        if overtime_confirmed is not None and (not isinstance(overtime_confirmed, list)
                or len(overtime_confirmed) > 300 or any(
                    not isinstance(key, str) or key not in overtime for key in overtime_confirmed)):
            raise ValueError("Yeniden onaylanan mesai kaydı geçersiz.")
        payload = {"overrides": overrides, "deductions": deductions,
                   "roster": roster, "overtime": overtime, "overtime_confirmed": overtime_confirmed or []}
        self.attendance_merge_conflicts = []
        self.attendance_merged = False
        return self._save_month("attendance_months", month, payload, expected_revision,
                                merge_attendance_codes=merge_independent and not overtime_confirmed)

    def attendance_events(self, month_start: str, month_end: str) -> list[dict[str, Any]]:
        return [
            {
                "id": row["id"],
                "employee_id": int(row["employee_id"]),
                "kind": row["kind"],
                "start": row["start_date"],
                "end": row["end_date"],
                "document": row["document"],
                "notes": row["notes"],
                "created_at": row["created_at"],
            }
            for row in self.connection.execute(
                "SELECT id, employee_id, kind, start_date, end_date, document, notes, created_at "
                "FROM attendance_events WHERE start_date<=? AND end_date>=? "
                "ORDER BY start_date, employee_id, id",
                (month_end, month_start),
            )
        ]

    def add_attendance_event(
        self, employee_id: int, kind: str, start: str, end: str,
        document: str, notes: str,
    ) -> dict[str, Any]:
        if not self.connection.execute(
            "SELECT 1 FROM employees WHERE id=?", (employee_id,)
        ).fetchone():
            raise ValueError("Personel bulunamadı.")
        self.assert_date_range_unlocked(start, end)
        event_id = secrets.token_hex(16)
        created_at = date.today().isoformat()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.assert_date_range_unlocked(start, end)
            self.connection.execute(
                "INSERT INTO attendance_events "
                "(id, employee_id, kind, start_date, end_date, document, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, employee_id, kind, start, end, document, notes, created_at),
            )
            employee = self.connection.execute(
                "SELECT name FROM employees WHERE id=?", (employee_id,)
            ).fetchone()
            self.record_change(
                "attendance_event.create",
                f"{employee['name']} için {kind} kaydı eklendi",
                {"employee_id": employee_id, "kind": kind, "start": start, "end": end},
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return {
            "id": event_id, "employee_id": employee_id, "kind": kind,
            "start": start, "end": end, "document": document, "notes": notes,
            "created_at": created_at,
        }

    def delete_attendance_event(self, event_id: str) -> bool:
        event = self.connection.execute(
            "SELECT employee_id, kind, start_date, end_date "
            "FROM attendance_events WHERE id=?", (event_id,)
        ).fetchone()
        if event is None:
            return False
        self.assert_date_range_unlocked(event["start_date"], event["end_date"])
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            event = self.connection.execute(
                "SELECT employee_id, kind, start_date, end_date "
                "FROM attendance_events WHERE id=?", (event_id,)
            ).fetchone()
            if event is None:
                self.connection.commit()
                return False
            self.assert_date_range_unlocked(event["start_date"], event["end_date"])
            cursor = self.connection.execute(
                "DELETE FROM attendance_events WHERE id=?", (event_id,)
            )
            self.record_change(
                "attendance_event.delete",
                f"{event['kind']} kaydı silindi",
                {"event_id": event_id, "employee_id": int(event["employee_id"]),
                 "start": event["start_date"], "end": event["end_date"]},
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return cursor.rowcount > 0

    def quick_entries(self) -> list[dict[str, str]]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='quick_entries'"
        ).fetchone()
        return json.loads(row["payload"]) if row else []

    def schedule_templates(self) -> list[dict[str, Any]]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='schedule_templates'"
        ).fetchone()
        return json.loads(row["payload"]) if row else []

    def save_schedule_templates(self, templates: list[dict[str, Any]], authorize=None) -> None:
        def summarize(items: Any) -> list[dict[str, Any]]:
            if not isinstance(items, list) or len(items) > 30:
                raise ValueError("Vardiya şablonları okunamıyor.")
            if any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                   or not item["id"] or not isinstance(item.get("name"), str)
                   or not isinstance(item.get("entries"), list) or len(item["entries"]) > 27
                   or any(not isinstance(entry, dict) for entry in item["entries"]) for item in items):
                raise ValueError("Vardiya şablonları okunamıyor.")
            if len({item["id"] for item in items}) != len(items):
                raise ValueError("Vardiya şablonları okunamıyor.")
            return [{"id": item["id"], "name": item["name"], "rows": len(item["entries"])}
                    for item in items]

        after = summarize(templates)
        encoded = json.dumps(templates, ensure_ascii=False, separators=(",", ":"))
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            person_ids = {person["id"] for person in self.people()}
            if any(type(entry.get("employee_id")) is not int or entry["employee_id"] not in person_ids
                   for template in templates for entry in template["entries"]):
                raise ValueError("Vardiya şablonundaki personel değişti; kaydetmeden önce yeniden inceleyin.")
            section_settings = self._setting("schedule_sections", None)
            try:
                sections = scheduling.normalize_schedule_sections(
                    section_settings if section_settings is not None else list(scheduling.DEFAULT_SCHEDULE_SECTIONS))
            except (TypeError, ValueError) as exc:
                raise ValueError("Bölüm ayarları okunamıyor; vardiya şablonu kaydedilmedi.") from exc
            capacities = {item["name"]: min(scheduling.MAX_SECTION_ROWS,
                                           item["rows"] + scheduling.EXTRA_SECTION_ROWS) for item in sections}
            if any(not isinstance(entry.get("section"), str)
                   or type(entry.get("slot")) is not int or entry["slot"] < 1
                   or entry["slot"] > capacities.get(entry.get("section"), 0)
                   for template in templates for entry in template["entries"]):
                raise ValueError("Vardiya şablonundaki bölüm veya satır değişti; yeniden inceleyin.")
            try:
                previous = self.schedule_templates()
                before = summarize(previous)
            except (TypeError, ValueError) as exc:
                raise ValueError("Önceki vardiya şablonları okunamıyor; değişiklik kaydedilmedi.") from exc
            old_entries = {item["id"]: item["entries"] for item in previous}
            modified = [item["id"] for item in templates
                        if item["id"] in old_entries and item["entries"] != old_entries[item["id"]]]
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('schedule_templates', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (encoded,),
            )
            self.record_change("settings.schedule_templates", "Haftalık vardiya şablonları güncellendi",
                               {"before": before, "after": after, "modified_entries": modified})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def schedule_validation_settings(self) -> dict[str, float]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='schedule_validation_settings'"
        ).fetchone()
        return json.loads(row["payload"]) if row else {"minimum_rest_hours": 0.0}

    def save_schedule_validation_settings(self, settings: dict[str, float], authorize=None) -> None:
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            previous = scheduling.normalize_schedule_validation_settings(self.schedule_validation_settings())
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('schedule_validation_settings', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps(settings, ensure_ascii=False),),
            )
            self.record_change("settings.schedule_validation", "Vardiya kontrol ayarları güncellendi",
                               {"previous_rest_hours": previous["minimum_rest_hours"],
                                "rest_hours": settings["minimum_rest_hours"]})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def overtime_settings(self, month: str | None = None) -> dict[str, Any]:
        if month is not None:
            versions = self._setting("overtime_rule_versions", {})
            effective = max((period for period in versions if period <= month), default=None)
            if effective is not None:
                return versions[effective]
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='overtime_settings'"
        ).fetchone()
        settings = json.loads(row["payload"]) if row else {"weekly_limit_hours": 0.0, "week_start": 0}
        if not isinstance(settings, dict):
            settings = {"weekly_limit_hours": 0.0, "week_start": 0}
        settings.setdefault("daily_limit_hours", scheduling.DEFAULT_DAILY_LIMIT_HOURS)
        settings.setdefault("break_rules", [])
        return settings

    def save_overtime_settings(self, settings: dict[str, Any], authorize=None) -> None:
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            if self._setting("overtime_rule_versions", {}):
                raise ValueError("Sürümlü mesai kuralı etkin; yeni bir yürürlük ayı seçin.")
            row = self.connection.execute(
                "SELECT payload FROM app_settings WHERE name='overtime_settings'"
            ).fetchone()
            try:
                previous = scheduling.normalize_overtime_settings(
                    json.loads(row["payload"]) if row else {"weekly_limit_hours": 0.0, "week_start": 0}
                )
            except (ValueError, TypeError) as exc:
                raise ValueError("Önceki fazla mesai ayarları okunamıyor; kayıt değiştirilmedi.") from exc
            current = scheduling.normalize_overtime_settings(settings)
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('overtime_settings', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps(settings, ensure_ascii=False),),
            )
            self.record_change("settings.overtime", "Fazla mesai kuralları güncellendi",
                               {"before": previous, "after": current})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def balance_openings(self, year: int) -> dict[int, dict[str, float]]:
        return {
            int(row["employee_id"]): {
                "annual_leave_days": float(row["annual_leave_days"]),
                "overtime_hours": float(row["overtime_hours"]),
            }
            for row in self.connection.execute(
                "SELECT employee_id, annual_leave_days, overtime_hours "
                "FROM employee_balance_openings WHERE year=?",
                (year,),
            )
        }

    def balance_opening_history(self, employee_id: int, year: int) -> list[dict[str, Any]]:
        return [
            dict(row) for row in self.connection.execute(
                "SELECT previous_annual_leave_days,new_annual_leave_days,actor,occurred_at "
                "FROM balance_opening_history WHERE employee_id=? AND year=? ORDER BY id",
                (employee_id, year),
            )
        ]

    def save_balance_opening(
        self, employee_id: int, year: int, annual_leave_days: float, overtime_hours: float,
    ) -> dict[str, float]:
        if (not isinstance(employee_id, int) or isinstance(employee_id, bool) or employee_id <= 0
                or not isinstance(year, int) or isinstance(year, bool) or not 2000 <= year <= 2100):
            raise ValueError("Personel veya bakiye yılı geçersiz.")
        values = (annual_leave_days, overtime_hours)
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or abs(value) > 9999 for value in values):
            raise ValueError("Açılış bakiyeleri -9999 ile 9999 arasında sayısal değer olmalıdır.")
        if not self.connection.execute(
            "SELECT 1 FROM employees WHERE id=?", (employee_id,)
        ).fetchone():
            raise ValueError("Personel bulunamadı.")
        leave = round(float(annual_leave_days), 2)
        overtime = round(float(overtime_hours), 2)
        self._backup_before_change()
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            previous = self.connection.execute(
                "SELECT annual_leave_days, overtime_hours FROM employee_balance_openings WHERE employee_id=? AND year=?",
                (employee_id, year),
            ).fetchone()
            previous_leave = float(previous["annual_leave_days"]) if previous else None
            previous_overtime = float(previous["overtime_hours"]) if previous else None
            actor = self.actor or self.user_name()
            occurred_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.connection.execute(
                "INSERT INTO employee_balance_openings "
                "(employee_id, year, annual_leave_days, overtime_hours) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(employee_id, year) DO UPDATE SET "
                "annual_leave_days=excluded.annual_leave_days, overtime_hours=excluded.overtime_hours",
                (employee_id, year, leave, overtime),
            )
            if previous_leave is not None and previous_leave != leave:
                self.connection.execute(
                    "INSERT INTO balance_opening_history "
                    "(employee_id,year,previous_annual_leave_days,new_annual_leave_days,actor,occurred_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (employee_id, year, previous_leave, leave, actor, occurred_at),
                )
            person = self.connection.execute(
                "SELECT name FROM employees WHERE id=?", (employee_id,)
            ).fetchone()
            self.record_change(
                "balance.opening",
                f"{person['name']} için {year} açılış bakiyeleri güncellendi",
                {
                    "employee_id": employee_id, "year": year,
                    "previous_annual_leave_days": previous_leave,
                    "annual_leave_days": leave,
                    "previous_overtime_hours": previous_overtime,
                    "overtime_hours": overtime,
                },
            )
        return {"annual_leave_days": leave, "overtime_hours": overtime}

    def import_profiles(self) -> list[dict[str, Any]]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='import_profiles'"
        ).fetchone()
        return json.loads(row["payload"]) if row else []

    def save_import_profiles(self, profiles: list[dict[str, Any]]) -> None:
        encoded = json.dumps(profiles, ensure_ascii=False, separators=(",", ":"))
        self._backup_before_change()
        with self.connection:
            if not self.connection.in_transaction:
                self.connection.execute("BEGIN IMMEDIATE")
            try:
                previous = self.import_profiles()
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("Önceki içe aktarma profilleri okunamıyor; ayar değiştirilmedi.") from exc
            if (not isinstance(previous, list) or len(previous) > 50 or any(
                    not isinstance(profile, dict) or not isinstance(profile.get("id"), str)
                    or not profile["id"] or not isinstance(profile.get("name"), str)
                    or not isinstance(profile.get("mapping"), dict) for profile in previous)
                    or len({profile["id"] for profile in previous}) != len(previous)):
                raise ValueError("Önceki içe aktarma profilleri okunamıyor; ayar değiştirilmedi.")
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('import_profiles', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (encoded,),
            )
            self.record_change("settings.import_profiles", "İçe aktarma profilleri güncellendi",
                               {"before": previous, "after": profiles})

    def form_draft(self) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='form_draft'"
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def save_form_draft(self, draft: dict[str, Any]) -> None:
        encoded = json.dumps(draft, ensure_ascii=False, separators=(",", ":"))
        self._backup_before_change()
        with self.connection:
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('form_draft', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (encoded,),
            )
            self.record_change(
                "form.draft",
                "Form taslağı kaydedildi",
                {"template_id": draft["id"], "employee_id": draft["person_id"] or None},
            )

    def workbook_settings(self) -> dict[str, Any]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='workbook_settings'"
        ).fetchone()
        return json.loads(row["payload"]) if row else {"sheets": {}, "quick_colors": {}}

    def save_workbook_settings(self, settings: dict[str, Any], authorize=None) -> None:
        if authorize:
            authorize()
        self._backup_before_change()
        with self.connection:
            if not self.connection.in_transaction:
                self.connection.execute("BEGIN IMMEDIATE")
            if authorize:
                authorize()
            previous_settings = self.workbook_settings()
            if not isinstance(previous_settings, dict) or any(
                not isinstance(previous_settings.get(key, {}), dict) for key in ("sheets", "quick_colors")
            ):
                raise ValueError("Önceki çalışma kitabı ayarları okunamıyor; ayar değiştirilmedi.")
            previous = previous_settings.get("sheets", {})
            previous_colors = previous_settings.get("quick_colors", {})
            current_sheets = settings.get("sheets", {})
            current_colors = settings.get("quick_colors", {})
            missing = object()
            versions = self.template_versions()
            stamp = datetime.now().isoformat(timespec="seconds")
            for key in set(previous) | set(current_sheets):
                if ":template:" not in key or previous.get(key) == current_sheets.get(key):
                    continue
                if key in previous:
                    history = versions.setdefault(key, [])
                    history.insert(0, {"saved_at": stamp, "sheet": previous[key]})
                    del history[20:]
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('workbook_settings', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps(settings, ensure_ascii=False),),
            )
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('template_versions', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps(versions, ensure_ascii=False),),
            )
            self.record_change("settings.workbook", "Çalışma kitabı ayarları güncellendi", {
                "previous_sheets": len(previous), "sheets": len(current_sheets),
                "changed_sheets": sum(previous.get(key, missing) != current_sheets.get(key, missing)
                                      for key in set(previous) | set(current_sheets)),
                "previous_colors": len(previous_colors), "colors": len(current_colors),
                "changed_colors": sum(previous_colors.get(key, missing) != current_colors.get(key, missing)
                                      for key in set(previous_colors) | set(current_colors)),
            })

    def template_versions(self) -> dict[str, list[dict[str, Any]]]:
        row = self.connection.execute(
            "SELECT payload FROM app_settings WHERE name='template_versions'"
        ).fetchone()
        return json.loads(row["payload"]) if row else {}

    def save_quick_entries(self, entries: list[dict[str, str]], authorize=None) -> None:
        entries = scheduling.normalize_quick_entries(entries)
        if authorize:
            authorize()
        self._backup_before_change()
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if authorize:
                authorize()
            try:
                previous = self.quick_entries()
                scheduling.normalize_quick_entries(previous)
            except (TypeError, ValueError) as exc:
                raise ValueError("Önceki hızlı girişler okunamıyor; değişiklik kaydedilmedi.") from exc
            self.connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('quick_entries', ?) "
                "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload",
                (json.dumps(entries, ensure_ascii=False, separators=(",", ":")),),
            )
            self.record_change("settings.quick_entries", "Hızlı giriş seçenekleri güncellendi",
                               {"before": previous, "after": entries})
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise


class ReadOnlySettingsStore:
    _setting = Store._setting
    _user_records = Store._user_records
    users = Store.users

    def __init__(self, path: str | Path):
        self.connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
        self.connection.row_factory = sqlite3.Row

    def __enter__(self):
        return self

    def __exit__(self, exception_type, exception, traceback):
        self.connection.close()
