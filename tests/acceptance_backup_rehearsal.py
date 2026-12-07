"""Verify backup rehearsal in source-mode WebView2 using synthetic data only."""
from hashlib import sha256
import os
from pathlib import Path
import sys
import tempfile
import threading

from acceptance_43_73_74_75 import Browser, until

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(folder):
    profile = folder / "browser"
    os.environ.update(
        TEMP=str(folder), TMP=str(folder), NO_PROXY="127.0.0.1,localhost",
        WEBVIEW2_USER_DATA_FOLDER=str(profile),
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=(
            "--disable-background-networking --disable-component-update --disable-sync "
            "--disable-quic --proxy-server=http://127.0.0.1:0 "
            "--proxy-bypass-list=127.0.0.1;localhost"
        ),
    )
    tempfile.tempdir = str(folder)

    import webview
    import document_workflows
    from storage import Store
    from server import create_server

    month = "2026-03"
    db = folder / "rehearsal.sqlite3"
    with Store(db) as store:
        person = store.add_person("Sentetik Prova")["id"]
        store.save_schedule_month(month, [{
            "row_id": "rehearsal", "employee_id": person, "section": "MARKET", "slot": 1,
            "days": {"2026-03-02": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }], "")
        store.save_attendance_month(month, {"2026-03-04": {str(person): "S"}}, {}, "")
        backup = store.create_backup("manual")
        backup_path = store._backup_path(backup["id"])
        store.add_person("Yedek Sonrası Sentetik")
        schedule = store.schedule_month(month)
        attendance = store.attendance_month(month)
        people = store.people()
    backup_hash = sha256(backup_path.read_bytes()).hexdigest()

    server = create_server(db, ROOT / "web")
    server.easy_mode = True
    worker = threading.Thread(target=server.serve_forever)
    window = webview.create_window("Sentetik yedek provası", f"http://127.0.0.1:{server.server_port}",
                                   width=1200, height=800, focus=False)
    failures = []
    passed = threading.Event()

    def drive():
        page = Browser(window)
        try:
            if not window.events.loaded.wait(40):
                raise TimeoutError("WebView2 yüklenmedi")
            until("administrator ready", lambda: page.js(
                "!document.querySelector('#app-loader') && !!window.documentWorkflows && accessCanAdmin()"))
            page.js("documentWorkflows.openBackups(); true")
            until("backup list", lambda: page.js("!!document.querySelector('[data-inspect-backup]')"))
            page.js("document.querySelector('[data-inspect-backup]').click(); true")
            until("backup inspection", lambda: page.js("!!document.querySelector('[data-rehearse-backup]')"))
            page.js("document.querySelector('[data-rehearsal-target=duration]').value = '0';"
                    "document.querySelector('[data-rehearse-backup]').click(); true")
            until("rehearsal without history", lambda: page.js(
                "document.querySelector('#easy-backup-rehearsal')?.textContent.includes('geçmişe kaydedilmedi')"),
                timeout=60)
            text = page.js("document.querySelector('#easy-backup-rehearsal').textContent")
            for expected in ("Canlı vardiya ve puantaj kayıtları değiştirilmedi",
                             "Vardiya 2026-03", "Puantaj 2026-03", "Excel sayfası açıldı",
                             "gerçek veri kaybı ve çalışır ortama dönüş bu provayla doğrulanmaz",
                             "Prova süresi karşılaştırması"):
                if expected not in text:
                    raise AssertionError(f"Prova sonucu eksik: {expected}: {text}")
            with Store(db) as store:
                if document_workflows.backup_rehearsal_history(store):
                    raise AssertionError("Onaysız prova geçmişe kaydedildi")
            page.js("document.querySelector('[data-rehearsal-record]').checked = true;"
                    "document.querySelector('[data-rehearse-backup]').click(); true")
            until("recorded rehearsal", lambda: page.js(
                "document.querySelector('#easy-backup-rehearsal')?.textContent.includes('geçmişe kaydedildi')"),
                timeout=60)
            until("history refreshed", lambda: page.js(
                "document.querySelector('#easy-backup-history li')?.textContent.includes('2026-03')"))
            passed.set()
        except Exception as exc:
            failures.append(exc)
        finally:
            window.destroy()

    worker.start()
    try:
        webview.start(drive, gui="edgechromium", private_mode=True, storage_path=str(profile))
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()
        server.lock.release()
    if failures:
        raise failures[0]
    if not passed.is_set():
        raise AssertionError("Yedek prova kabulü tamamlanmadı")
    with Store(db) as store:
        if (store.schedule_month(month) != schedule or store.attendance_month(month) != attendance
                or store.people() != people):
            raise AssertionError("Sentetik canlı kayıtlar değişti")
        history = document_workflows.backup_rehearsal_history(store)
        if len(history) != 1 or history[0]["backup_id"] != backup["id"]:
            raise AssertionError("Prova geçmişi hatalı")
    if sha256(backup_path.read_bytes()).hexdigest() != backup_hash:
        raise AssertionError("Sentetik yedek değişti")
    print("Kaynak WebView2 yedek provası: OK", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        run(Path(temporary))
