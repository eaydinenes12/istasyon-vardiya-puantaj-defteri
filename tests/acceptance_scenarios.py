"""Verify durable scenario workflows in separate temporary WebView2 launches."""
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
    profile = folder / f"browser-{phase}"
    os.environ.update({
        "TEMP": str(folder), "TMP": str(folder),
        "NO_PROXY": "127.0.0.1,localhost",
        "WEBVIEW2_USER_DATA_FOLDER": str(profile),
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": (
            "--disable-background-networking --disable-component-update --disable-sync "
            "--disable-quic --proxy-server=http://127.0.0.1:0 "
            "--proxy-bypass-list=127.0.0.1;localhost"
        ),
    })
    tempfile.tempdir = str(folder)
    import webview
    import operations
    from storage import Store
    from server import create_server

    month = time.strftime("%Y-%m")
    day = f"{month}-02"
    db = folder / "scenario.sqlite3"
    if phase == "create":
        with Store(db) as store:
            operations.initialize(store.connection)
            person = store.add_person("Sentetik Senaryo")
            entry = {"row_id": "scenario-test", "employee_id": person["id"], "section": "MARKET",
                     "slot": 1, "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}}
            store.save_schedule_month(month, [entry], "")
            store.save_compliance_settings({"min_staffing": {"MARKET": 1}})
            with store.connection:
                store.connection.execute(
                    "INSERT INTO operations_cost_scenarios(id,month,name,payload,created_at) VALUES (?,?,?,?,?)",
                    ("a" * 24, month, "Sentetik ücret varsayımı",
                     json.dumps({"rates": {str(person["id"]): {"basis": "hourly", "amount": 100}},
                                 "hours_per_month": 225, "overtime_multiplier": 1.5,
                                 "holiday_multiplier": 2}),
                     "2026-01-01T00:00:00+00:00"),
                )
    with Store(db) as store:
        original = store.schedule_month(month)
        entry = original["entries"][0]

    server = create_server(db, ROOT / "web")
    worker = threading.Thread(target=server.serve_forever)
    failures = []
    passed = threading.Event()
    window = webview.create_window("Scenario acceptance", f"http://127.0.0.1:{server.server_port}",
                                   width=1200, height=800, focus=False)

    def drive():
        page = Browser(window)
        try:
            if not window.events.loaded.wait(40):
                raise TimeoutError("Application did not load")
            until("schedule ready", lambda: page.js(
                "!document.querySelector('#app-loader') && !!state.schedule && state.schedule.entries.length > 0"))
            page.js("window.confirm = () => true; true")
            if phase == "create":
                legacy = {month: [{"id": "legacy-1", "name": "Eski seçenek",
                                   "created_at": "2026-01-01T00:00:00Z", "entries": [entry]}]}
                page.js("localStorage.setItem('vardiyaPuantaj.scheduleScenarios', "
                        + json.dumps(json.dumps(legacy)) + "); true")
            page.js("openScheduleScenarios(); true")
            until("scenario dialog", lambda: page.js(
                "!!document.querySelector('#schedule-scenarios-dialog[open]')"))
            def evaluate_objectives():
                page.js("document.querySelector('#scenario-objectives').open = true; true")
                until("saved cost model", lambda: page.js(
                    "document.querySelector('#scenario-cost-model')?.value === " + json.dumps("a" * 24)))
                page.click("#scenario-evaluate")
                until("objective evaluation", lambda: page.js(
                    "document.querySelector('#scenario-objective-result table tbody tr') !== null"))
                objective_text = page.js("document.querySelector('#scenario-objective-result').innerText")
                assert "Pareto" in objective_text
                assert "bordro" in objective_text
            if phase == "create":
                until("legacy scenario", lambda: page.js(
                    "document.querySelector('#scenario-list')?.innerText.includes('Eski seçenek')"))
                page.click("[data-scenario-copy]")
                until("legacy copied", lambda: page.js(
                    "document.querySelectorAll('#scenario-list .scenario-item').length === 2"))
                for label in ("Birinci seçenek", "İkinci seçenek"):
                    page.js("document.querySelector('#scenario-name').value = " + json.dumps(label) + "; true")
                    page.click("#scenario-save")
                    until(label, lambda: page.js(
                        "document.querySelector('#scenario-list').innerText.includes(" + json.dumps(label) + ")"))
                    if label == "Birinci seçenek":
                        page.js("state.schedule.entries[0].days[" + json.dumps(day)
                                + "].start = '09:00'; setScheduleDirty(); renderSchedule(); true")
                evaluate_objectives()
                assert page.js("JSON.parse(localStorage.getItem('vardiyaPuantaj.scheduleScenarios'))"
                               "[" + json.dumps(month) + "].length") == 1
            else:
                until("three durable scenarios", lambda: page.js(
                    "document.querySelectorAll('#scenario-list .scenario-item').length === 3"))
                text = page.js("document.querySelector('#scenario-list').innerText")
                assert all(name in text for name in ("Eski seçenek", "Birinci seçenek", "İkinci seçenek"))
                assert "Eski tarayıcı kaydı" not in text
                evaluate_objectives()
                page.js("""[...document.querySelectorAll('#scenario-list .scenario-item')]
                  .find(item => item.innerText.includes('İkinci seçenek'))
                  .querySelector('[data-scenario-compare]').click(); true""")
                until("comparison", lambda: page.js("""(() => {
                    const text = document.querySelector('#scenario-diff').innerText;
                    return text.includes('08:00') && text.includes('09:00');
                })()"""))
                page.js("""state.scheduleMonth = '2099-01';
                  [...document.querySelectorAll('#scenario-list .scenario-item')]
                    .find(item => item.innerText.includes('İkinci seçenek'))
                    .querySelector('[data-scenario-apply]').click(); true""")
                assert page.js("state.schedule.entries[0].days[" + json.dumps(day) + "].start") == "08:00"
                page.js("state.scheduleMonth = " + json.dumps(month) + "; true")
                page.js("""[...document.querySelectorAll('#scenario-list .scenario-item')]
                  .find(item => item.innerText.includes('İkinci seçenek'))
                  .querySelector('[data-scenario-apply]').click(); true""")
                assert page.js("state.schedule.entries[0].days[" + json.dumps(day) + "].start") == "09:00"
                page.js("""document.querySelector('#schedule-scenarios-dialog').close();
                  document.body.dispatchEvent(new KeyboardEvent('keydown', {
                    key: 'z', ctrlKey: true, bubbles: true
                  })); true""")
                assert page.js("state.schedule.entries[0].days[" + json.dumps(day) + "].start") == "08:00"
                assert not page.js("state.scheduleDirty")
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
        raise AssertionError("Scenario acceptance did not complete")
    with Store(db) as store:
        assert store.schedule_month(month) == original
    print(f"Scenario {phase}: OK", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 3:
        run(Path(sys.argv[1]), sys.argv[2])
    else:
        with tempfile.TemporaryDirectory() as temporary:
            for phase in ("create", "reopen"):
                subprocess.run([sys.executable, "-B", __file__, temporary, phase], check=True, timeout=120)
