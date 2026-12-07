"""Verify special-day staffing rules in separate temporary WebView2 launches."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.acceptance_45 import Browser, until


def run(folder, phase):
    profile = folder / f"special-day-{phase}"
    os.environ.update({
        "TEMP": str(folder), "TMP": str(folder), "NO_PROXY": "127.0.0.1,localhost",
        "WEBVIEW2_USER_DATA_FOLDER": str(profile),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": (
            "--disable-background-networking --disable-component-update --disable-sync "
            "--disable-quic --proxy-server=http://127.0.0.1:0 "
            "--proxy-bypass-list=127.0.0.1;localhost"
        ),
    })
    tempfile.tempdir = str(folder)
    import webview
    from storage import Store
    from server import create_server

    month = time.strftime("%Y-%m")
    day = f"{month}-02"
    db = folder / "special-day.sqlite3"
    with Store(db) as store:
        if phase == "create":
            person = store.add_person("Sentetik Sayım")
            other = store.add_person("Sentetik İkinci")
            store.save_schedule_month(month, [{
                "row_id": "special-day", "employee_id": person["id"], "section": "MARKET",
                "days": {day: {"kind": "work", "start": "08:00", "end": "09:00"}},
            }, {
                "row_id": "special-day-2", "employee_id": other["id"], "section": "MARKET",
                "days": {day: {"kind": "work", "start": "08:30", "end": "09:00"}},
            }], "")
        original = store.schedule_month(month)
        person_id = original["entries"][0]["employee_id"]
        second_id = original["entries"][1]["employee_id"]
    server = create_server(db, ROOT / "web")
    server.easy_mode = True
    worker = threading.Thread(target=server.serve_forever)
    errors = []
    passed = threading.Event()
    window = webview.create_window("Special day acceptance", f"http://127.0.0.1:{server.server_port}",
                                   width=1200, height=800, focus=False)

    def drive():
        page = Browser(window)
        try:
            if not window.events.loaded.wait(40):
                raise TimeoutError("Application did not load")
            until("schedule ready", lambda: page.js(
                "!document.querySelector('#app-loader') && !!state.schedule && !!window.operationsTools"))
            page.js("window.operationsTools.open('rules'); true")
            until("rules form", lambda: page.js(
                "!!document.querySelector('.operations-dialog[open] [data-ops-rule-form]')"))
            if phase == "create":
                page.js("""(() => {
                  const form = document.querySelector('[data-ops-rule-form]');
                  form.elements.special_day.value = 'Sentetik sayım';
                  form.elements.section.value = 'MARKET';
                  form.elements.start_date.value = %s;
                  form.elements.end_date.value = %s;
                  form.elements.start.value = '08:00';
                  form.elements.end.value = '09:00';
                  form.elements.number.value = '2';
                  form.requestSubmit();
                  return true;
                })()""" % (json.dumps(day), json.dumps(day)))
            until("saved special-day rule", lambda: page.js(
                "document.querySelector('.operations-dialog[open] [data-ops-content]')"
                "?.innerText.includes('Özel gün: Sentetik sayım')"))
            page.js("""document.querySelector('.operations-dialog[open]').close();
              window.operationsTools.open('quality'); true""")
            until("special-day warning", lambda: page.js(
                "document.querySelector('.operations-dialog[open] [data-ops-content]')"
                "?.innerText.includes('Sentetik sayım')"))
            text = page.js("document.querySelector('.operations-dialog[open] [data-ops-content]').innerText")
            assert "MARKET" in text and "1 eksik" in text
            page.js("""document.querySelector('.operations-dialog[open]').close();
              window.operationsTools.open('emergency'); true""")
            until("emergency form", lambda: page.js(
                "!!document.querySelector('.operations-dialog[open] [data-ops-emergency]')"))
            page.js("""(() => {
              const form = document.querySelector('[data-ops-emergency]');
              form.elements.employee_id.value = %s;
              form.elements.date.value = %s;
              form.elements.reason.value = 'Sentetik devamsızlık';
              form.requestSubmit();
              return true;
            })()""" % (json.dumps(str(person_id)), json.dumps(day)))
            until("uncovered interval", lambda: page.js(
                "document.querySelector('[data-ops-emergency-result]')?.innerText"
                ".includes('Kayıtlı planda bölümde vardiyalı personel bulunmayan süre: 08:00–08:30')"))
            page.js("""(() => {
              const form = document.querySelector('[data-absence-simulation]');
              form.elements.date.value = %s;
              for (const option of form.elements.employee_ids.options)
                option.selected = [%s, %s].includes(option.value);
              form.requestSubmit();
              return true;
            })()""" % (json.dumps(day), json.dumps(str(person_id)), json.dumps(str(second_id))))
            until("two-person simulation", lambda: page.js(
                "document.querySelector('[data-absence-simulation-result]')?.innerText.includes('2 eksik')"))
            assert page.js("document.querySelector('[data-absence-simulation-result]').innerText"
                           ".includes('kural bulunmaması yeterli kapsama kanıtı değildir')")
            passed.set()
        except Exception as exc:
            errors.append(exc)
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
    if errors:
        raise errors[0]
    if not passed.is_set():
        raise AssertionError("Special-day acceptance did not complete")
    with Store(db) as store:
        assert store.schedule_month(month) == original
    print(f"Special day {phase}: OK", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run(Path(sys.argv[1]), sys.argv[2])
    else:
        with tempfile.TemporaryDirectory() as temporary:
            for phase in ("create", "reopen"):
                subprocess.run([sys.executable, "-B", __file__, temporary, phase], check=True, timeout=120)
