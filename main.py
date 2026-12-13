from __future__ import annotations

import time

_MODULE_IMPORT_STARTED = time.perf_counter()

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import scheduling
import device_appearance
from server import create_server

_MODULE_IMPORT_SECONDS = time.perf_counter() - _MODULE_IMPORT_STARTED


class StartupProfiler:
    def __init__(self, clock=time.perf_counter, module_import_seconds: float | None = None):
        self.clock = clock
        self.started = self.last = self.clock()
        self.stages = {}
        self.module_import_seconds = module_import_seconds
        if module_import_seconds is not None:
            self.stages["modules"] = round(module_import_seconds * 1000)
        self.recorded = False
        self.record_succeeded = False
        self.sample_id = secrets.token_hex(16)
        self.initialization = None
        self.lock = threading.Lock()

    def mark(self, stage):
        now = self.clock()
        self.stages[stage] = round((now - self.last) * 1000)
        self.last = now

    def record(self, data_path, *_args):
        with self.lock:
            if self.recorded:
                return
            self.recorded = True
            self.mark("page_loaded")
            from storage import Store
            from version import APP_VERSION

            sample = {
                "id": self.sample_id,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "version": APP_VERSION,
                "stages_ms": dict(self.stages),
                "total_ms": round((self.last - self.started + (self.module_import_seconds or 0)) * 1000),
            }
            if self.initialization is not None:
                sample["initialization"] = self.initialization
            try:
                with Store(data_path) as store, store.connection:
                    store.connection.execute("BEGIN IMMEDIATE")
                    history = store._setting("startup_performance", [])
                    if not isinstance(history, list):
                        raise ValueError("Açılış ölçüm geçmişi geçersiz.")
                    store._write_setting("startup_performance", (history + [sample])[-20:])
            except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
                print(f"Açılış ölçümü kaydedilemedi: {type(exc).__name__}", file=sys.stderr)
                return False
            self.record_succeeded = True
            return True

    def record_initialization(self, data_path, outcome):
        if outcome not in ("complete", "partial"):
            raise ValueError("Başlangıç durumu geçersiz.")
        with self.lock:
            if self.initialization is not None:
                return None
            self.initialization = {
                "outcome": outcome,
                "total_ms": round((self.clock() - self.started + (self.module_import_seconds or 0)) * 1000),
            }
            if not self.recorded:
                return True
            if not self.record_succeeded:
                return False
            from storage import Store
            try:
                with Store(data_path) as store, store.connection:
                    store.connection.execute("BEGIN IMMEDIATE")
                    history = store._setting("startup_performance", [])
                    if not isinstance(history, list):
                        raise ValueError("Açılış ölçüm geçmişi geçersiz.")
                    sample = next((item for item in history if isinstance(item, dict)
                                   and item.get("id") == self.sample_id), None)
                    if sample is None:
                        raise ValueError("Açılış ölçümü bulunamadı.")
                    sample["initialization"] = self.initialization
                    store._write_setting("startup_performance", history)
            except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
                print(f"Arayüz başlangıç ölçümü kaydedilemedi: {type(exc).__name__}", file=sys.stderr)
                return False
            return True


def _update_startup_profile_status(server, recorded):
    if recorded is None:
        return
    with server.startup_profile_status_lock:
        if recorded is False or server.startup_profile_status != "failed":
            server.startup_profile_status = "recorded" if recorded else "failed"


class DesktopAPI:
    _export_guard = threading.Lock()
    _active_exports = set()

    def __init__(self, base_url: str, internal_token: str = "", startup_report=None, *, appearance_dir=None):
        self.base_url = base_url
        self.internal_token = internal_token
        self._startup_report = startup_report
        self._window = None
        self._appearance_dir = appearance_dir
        self._widget = None
        self._widget_lock = threading.Lock()
        self._closing = False

    def load_presentation_preferences(self):
        if self._appearance_dir is None:
            raise RuntimeError("Cihazın görünüm klasörü hazır değil.")
        return device_appearance.load(self._appearance_dir)

    def save_presentation_preference(self, key, value):
        if self._appearance_dir is None:
            raise RuntimeError("Cihazın görünüm klasörü hazır değil.")
        device_appearance.save(self._appearance_dir, key, value)

    def open_day_widget(self):
        import webview
        with self._widget_lock:
            if self._window is None or self._closing:
                raise RuntimeError("Ana pencere açık değil.")
            if self._widget is not None and not self._widget.events.closed.is_set():
                self._widget.restore()
                self._widget.show()
                return
            self._widget = webview.create_window(
                "Gün özeti — Vardiya Puantaj", self.base_url + "/day-widget.html",
                width=368, height=310, min_size=(306, 270), resizable=True, on_top=True,
                **self._day_widget_position(webview),
            )

    def _day_widget_position(self, webview):
        # pywebview reports window.x/y in physical pixels but multiplies create_window x/y by the DPI scale.
        try:
            scale = float(getattr(self._window.native, "scale_factor", 1) or 1)
            left = int(self._window.x) + round(24 * scale)
            top = int(self._window.y) + round(48 * scale)
            right, bottom = left + round(368 * scale), top + round(310 * scale)
            if any(screen.x <= left and screen.y <= top
                   and right <= screen.x + screen.width and bottom <= screen.y + screen.height
                   for screen in webview.screens):
                return {"x": left / scale, "y": top / scale}
        except Exception:
            pass
        return {}

    def _close_with_main(self):
        with self._widget_lock:
            self._closing = True
            widget = self._widget
            self._widget = None
        if widget is not None and not widget.events.closed.is_set():
            widget.destroy()

    def report_startup_initialization(self, outcome):
        return self._startup_report(outcome) if self._startup_report is not None else None

    def _resolve_export_path(self, path: Path) -> tuple[Path | None, bool]:
        if not path.exists():
            return path, False
        if self._window.create_confirmation_dialog(
            "Dosya zaten var",
            f"{path.name} zaten var. Tamam: üzerine yaz. İptal: yeni sürüm oluştur.",
        ):
            return path, True
        version = 2
        while True:
            candidate = path.with_name(f"{path.stem}_v{version}{path.suffix}")
            if not candidate.exists():
                break
            version += 1
        if self._window.create_confirmation_dialog(
            "Yeni sürüm oluştur",
            f"{candidate.name} dosyası oluşturulsun mu? Tamam: kaydet. İptal: vazgeç.",
        ):
            return candidate, False
        return None, False

    @staticmethod
    def _write_export_file(path: Path, contents: bytes, overwrite: bool) -> None:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".vardiya-", suffix=".tmp", delete=False) as file:
                temporary = Path(file.name)
                file.write(contents)
            if overwrite:
                os.replace(temporary, path)
            elif os.name == "nt":
                os.rename(temporary, path)
            else:
                os.link(temporary, path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    @classmethod
    @contextmanager
    def _exclusive_export(cls, key):
        with cls._export_guard:
            if key in cls._active_exports:
                raise ValueError("Aynı çıktı zaten kaydediliyor; işlem bitince tekrar deneyin.")
            cls._active_exports.add(key)
        try:
            with cls._cross_process_export(key):
                yield
        finally:
            with cls._export_guard:
                cls._active_exports.remove(key)

    @staticmethod
    @contextmanager
    def _cross_process_export(key):
        if os.name != "nt":
            yield
            return
        import ctypes
        from ctypes import wintypes

        identity = json.dumps(key, ensure_ascii=False, separators=(",", ":"))
        name = "Local\\VardiyaPuantajExport-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create_mutex = kernel.CreateMutexW
        create_mutex.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        create_mutex.restype = wintypes.HANDLE
        wait = kernel.WaitForSingleObject
        wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait.restype = wintypes.DWORD
        release = kernel.ReleaseMutex
        release.argtypes = (wintypes.HANDLE,)
        release.restype = wintypes.BOOL
        close = kernel.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL
        handle = create_mutex(None, False, name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = False
        try:
            result = wait(handle, 0)
            if result == 258:
                raise ValueError("Aynı çıktı başka bir uygulama penceresinde kaydediliyor; işlem bitince tekrar deneyin.")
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

    def save_excel(self, kind: str, month: str, week: int = 0, employee: str = ""):
        if kind not in ("schedule", "attendance"):
            raise ValueError("Excel çıktı türü geçersiz.")
        scheduling.validate_month(month)
        if not isinstance(week, int) or isinstance(week, bool) or not 0 <= week < len(scheduling.week_starts(month)):
            raise ValueError("Hafta numarası geçersiz.")
        if not isinstance(employee, str) or len(employee) > 80:
            raise ValueError("Personel seçimi geçersiz.")
        with self._exclusive_export(("excel", kind, month, week, employee)):
            return self._save_excel(kind, month, week, employee)

    def _save_excel(self, kind: str, month: str, week: int, employee: str):
        import webview
        if self._window is None:
            raise RuntimeError("Uygulama penceresi hazır değil.")
        params = urlencode({"kind": kind, "month": month, "week": week, "employee": employee})
        try:
            naming = self._internal_json(f"/api/export-name?{params}")
        except Exception:
            naming = {}
        suffix = "_PERSONEL" if employee else ""
        filename = naming.get("filename") or f"{'VARDIYA_LISTESI' if kind == 'schedule' else 'PUANTAJ'}_{month}{suffix}.xlsx"
        folder = naming.get("folder") or ""
        options = {"save_filename": filename, "file_types": ("Excel dosyası (*.xlsx)",)}
        if folder and Path(folder).is_dir():
            options["directory"] = folder
        selected = self._window.create_file_dialog(webview.SAVE_DIALOG, **options)
        if not selected:
            return {"cancelled": True}
        path = Path(selected if isinstance(selected, str) else selected[0])
        if path.suffix.lower() != ".xlsx":
            raise ValueError("Dosya uzantısı .xlsx olmalıdır.")
        path, overwrite = self._resolve_export_path(path)
        if path is None:
            return {"cancelled": True}
        self._remember_folder(path.parent)
        request = Request(f"{self.base_url}/api/export?{params}", headers={"X-VP-Internal": self.internal_token})
        with urlopen(request, timeout=60) as response:
            contents = response.read()
        self._write_export_file(path, contents, overwrite)
        return {"cancelled": False, "path": str(path)}

    def _internal_json(self, path: str, method: str = "GET", payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"X-VP-Internal": self.internal_token, "Content-Type": "application/json"}
        with urlopen(Request(f"{self.base_url}{path}", data=data, method=method, headers=headers), timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))

    def _remember_folder(self, folder: Path) -> None:
        try:
            current = self._internal_json("/api/ui-settings")["settings"].get("export") or {}
            if current.get("last_folder") != str(folder):
                self._internal_json("/api/ui-settings", "PUT", {"export": {
                    "filename_template": current.get("filename_template", ""), "last_folder": str(folder),
                }})
        except Exception:
            pass

    def save_form(self, extension: str, contents: bytes, filename: str | None = None):
        if extension not in ("docx", "xlsx", "jpg", "pdf", "csv", "zip", "ics"):
            raise ValueError("Form dosyası türü geçersiz.")
        if filename is not None and not isinstance(filename, str):
            raise ValueError("Dosya adı geçersiz.")
        suggested_name = filename or f"{'TABLO' if extension == 'jpg' else 'FORM'}.{extension}"
        with self._exclusive_export(("form", extension, os.path.normcase(suggested_name))):
            return self._save_form(extension, contents, filename)

    def _save_form(self, extension: str, contents: bytes, filename: str | None):
        import webview
        if self._window is None:
            raise RuntimeError("Uygulama penceresi hazır değil.")
        label = {"docx": "Word", "xlsx": "Excel", "jpg": "JPEG", "pdf": "PDF", "csv": "CSV", "zip": "ZIP",
                 "ics": "Takvim"}[extension]
        options = {
            "save_filename": filename or f"{'TABLO' if extension == 'jpg' else 'FORM'}.{extension}",
            "file_types": (f"{label} dosyası (*.{extension})",),
        }
        try:
            folder = (self._internal_json("/api/ui-settings")["settings"].get("export") or {}).get("last_folder", "")
        except Exception:
            folder = ""
        if folder and Path(folder).is_dir():
            options["directory"] = folder
        selected = self._window.create_file_dialog(webview.SAVE_DIALOG, **options)
        if not selected:
            return {"cancelled": True}
        path = Path(selected if isinstance(selected, str) else selected[0])
        if path.suffix.lower() != "." + extension:
            raise ValueError(f"Dosya uzantısı .{extension} olmalıdır.")
        path, overwrite = self._resolve_export_path(path)
        if path is None:
            return {"cancelled": True}
        self._remember_folder(path.parent)
        self._write_export_file(path, contents, overwrite)
        return {"cancelled": False, "path": str(path)}


def app_root() -> Path:
    return Path(__file__).resolve().parent


def _migrate_legacy_data(source: Path, target: Path) -> None:
    if target.exists() or not source.is_dir():
        return
    created = False
    installed = False
    try:
        target.mkdir()
        created = True
        shutil.copytree(source, target, dirs_exist_ok=True)
        import workspace_tools
        database = workspace_tools.resolve_data_file(target / "vardiya_puantaj.sqlite3")
        if database.is_file():
            uri = database.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                integrity = connection.execute("PRAGMA integrity_check").fetchone()
            finally:
                connection.close()
            if integrity is None or integrity[0] != "ok":
                raise ValueError("Eski uygulama veritabanı bütünlük denetiminden geçmedi.")
        installed = True
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise RuntimeError(
            f"Eski uygulama verileri {target} konumuna güvenli biçimde taşınamadı; kaynak veriler korundu: {exc}"
        ) from exc
    finally:
        if created and not installed and target.exists():
            shutil.rmtree(target, ignore_errors=True)


def _legacy_data_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data is None:
        local_app_data = str(Path.home() / "AppData" / "Local")
    return Path(local_app_data) / "VardiyaPuantaj"


def data_file() -> Path:
    configured = os.environ.get("VARDIYA_PUANTAJ_DATA_DIR")
    if getattr(sys, "frozen", False):
        root = Path(sys.executable).resolve().parent / "data"
        _migrate_legacy_data(_legacy_data_directory(), root)
    elif configured:
        root = Path(configured)
    elif os.name == "nt":
        root = app_root() / "data"
        _migrate_legacy_data(_legacy_data_directory(), root)
    else:
        root = Path.home() / ".local" / "share" / "VardiyaPuantaj"
    import workspace_tools
    return workspace_tools.resolve_data_file(root / "vardiya_puantaj.sqlite3")


def _write_update_startup_status(status: str, message: str = "") -> None:
    status_path = os.environ.get("VARDIYA_PUANTAJ_UPDATE_STATUS_PATH", "")
    if not status_path or status not in {"ready", "failed"}:
        return
    path = Path(status_path)
    if not path.name.startswith("vardiya-update-") or path.suffix.lower() != ".json":
        return
    try:
        if path.parent.resolve() != Path(tempfile.gettempdir()).resolve():
            return
    except OSError:
        return
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps({
            "status": status, "message": message[:160],
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        print(f"Güncelleme başlangıç durumu kaydedilemedi: {type(exc).__name__}", file=sys.stderr)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def main(*, data_path: Path | None = None, easy_mode: bool = False,
         module_import_seconds: float | None = None) -> int:
    profiler = StartupProfiler(module_import_seconds=module_import_seconds)
    root = app_root()
    server = create_server(data_path if data_path is not None else data_file(), root / "web")
    server.startup_profile_status = "pending"
    server.startup_profile_status_lock = threading.Lock()
    profiler.mark("server")
    server.easy_mode = easy_mode
    thread = threading.Thread(target=server.serve_forever, name="vardiya-puantaj-http", daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        import webview
    except ImportError:
        _write_update_startup_status("failed", "Arayüz bağımlılığı bulunamadı.")
        server.shutdown()
        print("Uygulama penceresi için pywebview paketini kurun: python -m pip install -r requirements.txt")
        return 1
    profiler.mark("interface_import")
    mobile = None
    try:
        config_path = server.data_path.parent / "mobile-https.json"
        mobile_notice = ""
        import mobile_service
        server.mobile_diagnostics = mobile_service.diagnostics(config_path)
        if config_path.is_file():
            try:
                config = json.loads(config_path.read_text(encoding="utf-8-sig"))
                mobile_service.validate_config(config)
                mobile = mobile_service.start(server.data_path, config["bind"], config["port"], config["origin"],
                    config_path.parent / config["certificate"], config_path.parent / config["key"],
                    manager_only=config.get("manager_only", False))
                server.mobile_diagnostics = mobile_service.diagnostics(config_path, runtime=mobile)
            except (OSError, ValueError, TypeError) as exc:
                mobile_notice = " · Mobil HTTPS başlatılamadı"
                print(f"Mobil HTTPS başlatılamadı: {exc}", file=sys.stderr)
                server.mobile_diagnostics = mobile_service.diagnostics(config_path, startup_error=str(exc))
        profiler.mark("mobile")
        def record_initialization(outcome):
            recorded = profiler.record_initialization(server.data_path, outcome)
            if recorded is False:
                _update_startup_profile_status(server, recorded)
            return recorded
        api = DesktopAPI(url.rstrip("/"), server.internal_token, record_initialization,
                         appearance_dir=device_appearance.directory(server.data_path))
        api._window = webview.create_window(
            "Vardiya Planı ve Puantaj" + (" — Kolay Kullanım" if easy_mode else "") + mobile_notice,
            url,
            js_api=api,
            width=1200,
            height=800,
            min_size=(900, 600),
            resizable=True,
        )
        profiler.mark("window")
        server.save_excel = api.save_excel
        server.save_form = api.save_form
        if getattr(sys, "frozen", False):
            server.app_executable = Path(sys.executable).resolve()
        window = api._window
        window.events.closed += api._close_with_main
        def record_startup(*_args):
            recorded = profiler.record(server.data_path)
            _update_startup_profile_status(server, recorded)
        window.events.loaded += record_startup
        if os.environ.get("VARDIYA_PUANTAJ_UPDATE_STATUS_PATH"):
            window.events.loaded += lambda: _write_update_startup_status("ready")
        server.request_exit = lambda: threading.Timer(0.8, window.destroy).start()
        if easy_mode:
            webview.start(private_mode=False, storage_path=str(server.data_path.parent / "browser"))
        else:
            webview.start()
    except Exception as exc:
        _write_update_startup_status("failed", f"Arayüz başlatılamadı ({type(exc).__name__}).")
        print(f"Uygulama penceresi başlatılamadı: {exc}", file=sys.stderr)
        return 1
    finally:
        if mobile is not None:
            mobile.shutdown()
            mobile.server_close()
        server.shutdown()
        server.server_close()
        server.lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(module_import_seconds=_MODULE_IMPORT_SECONDS))
