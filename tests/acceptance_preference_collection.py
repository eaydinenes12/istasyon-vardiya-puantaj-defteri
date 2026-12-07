"""Verify manager preference collection in source WebView2 with synthetic data."""
from datetime import datetime, timedelta
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch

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
    import access_services
    from storage import Store
    from server import create_server

    now = datetime.now().astimezone()
    week = now.date() + timedelta(days=(7 - now.weekday()) % 7 + 7)
    deadline = now + timedelta(days=2)
    day = week.isoformat()
    db = folder / "preference.sqlite3"
    with Store(db) as store, store.connection:
        person = store.add_person("Sentetik Tercih")["id"]
        fields = {"kind": "preference", "start_date": day, "end_date": day, "details": "Önceki talep"}
        access_services.submit_portal_request(store, person, fields)
        schedule_before = store.schedule_month(day[:7])

    server = create_server(db, ROOT / "web")
    server.easy_mode = True
    worker = threading.Thread(target=server.serve_forever)
    window = webview.create_window("Sentetik tercih toplama", f"http://127.0.0.1:{server.server_port}",
                                   width=1200, height=800, focus=False)
    failures = []
    passed = threading.Event()

    def drive():
        page = Browser(window)
        try:
            if not window.events.loaded.wait(40):
                raise TimeoutError("WebView2 yüklenmedi")
            until("administrator ready", lambda: page.js(
                "!document.querySelector('#app-loader') && accessCanAdmin() && typeof EXTRAS_MENU !== 'undefined'"))
            page.js("EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1](); true")
            until("collection form", lambda: page.js("!!document.querySelector('[data-preference-window]')"))
            page.js(f"""(() => {{
              const form = document.querySelector('[data-preference-window]');
              form.elements.week.value = '{day}';
              form.elements.deadline.value = '{deadline.strftime("%Y-%m-%dT%H:%M")}';
              form.requestSubmit();
              return true;
            }})()""")
            until("collection opened", lambda: page.js(
                "document.querySelector('[data-preference-list]')?.textContent.includes('Toplama açık')"))
            with Store(db) as store, store.connection:
                collection = access_services.preference_windows(store)[0]
                access_services.submit_portal_request(store, person, {**fields, "details": "Toplanan talep"})
                with patch.object(access_services, "_now", return_value=collection["deadline"]):
                    access_services.submit_portal_request(store, person, {**fields, "details": "Geç talep"})
            page.js("document.querySelector('[data-preference-refresh]').click(); true")
            until("collection refreshed", lambda: page.js(
                "document.querySelector('[data-preference-list]')?.textContent.includes('Toplanan talep')"))
            text = page.js("document.querySelector('[data-preference-list]').textContent")
            if "Önceki talep" in text or "Geç talep" in text:
                raise AssertionError(f"Toplama listesine yanlış istek dahil edildi: {text}")
            page.js("document.querySelector('#access-requests').close();"
                    "EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1](); true")
            until("late request displayed", lambda: page.js(
                "document.querySelector('[data-review-list]')?.textContent.includes('Son tarih sonrası değişiklik talebi')"))
            page.js("""(() => {
              const row = [...document.querySelectorAll('[data-review-list] tr')]
                .find(item => item.textContent.includes('Geç talep'));
              window.confirm = () => true;
              row.querySelector('[data-decision="accepted"]').click();
              return true;
            })()""")
            until("manager accepted", lambda: page.js("""(() => {
              const button = [...document.querySelectorAll('[data-review-list] tr')]
                .find(item => item.textContent.includes('Geç talep'))?.querySelector('[data-review]');
              return button === null;
            })()"""))
            with Store(db) as store:
                if store.schedule_month(day[:7]) != schedule_before:
                    raise AssertionError("Talep onayı vardiyayı değiştirdi")
                late = store.connection.execute(
                    "SELECT status FROM portal_requests WHERE details=?", ("Geç talep",)
                ).fetchone()
                if late["status"] != "accepted":
                    raise AssertionError("Geç talep yönetici tarafından kabul edilmedi")
                rows = access_services.preference_window_data(store)[0]["submissions"]
                if [row["details"] for row in rows] != ["Toplanan talep"]:
                    raise AssertionError("Geç talebin onayı toplama listesini değiştirdi")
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
        raise AssertionError("Tercih toplama kabulü tamamlanmadı")
    print("Kaynak WebView2 tercih toplama: OK", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        run(Path(temporary))
