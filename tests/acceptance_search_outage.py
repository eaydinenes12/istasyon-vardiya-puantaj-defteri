"""Source-mode WebView2 acceptance with an isolated synthetic database."""
import json
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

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
    import custom_reports
    import operations
    import scheduling
    import task_points
    from storage import Store
    from server import create_server
    from datetime import date

    month = date.today().strftime("%Y-%m")
    day = month + "-01"
    db = folder / "acceptance.sqlite3"
    with Store(db) as store:
        person = store.add_person("Sentetik Personel")["id"]
        replacement = store.add_person("Sentetik Yedek")["id"]
        rows = scheduling.normalize_schedule_entries(month, [{
            "row_id": "test-row", "employee_id": person, "section": "MARKET",
            "days": {day: {"kind": "work", "start": "08:00", "end": "17:00"}},
        }], store.people())
        store.save_schedule_month(month, rows, "")
        operations.save_rules(store.connection, [{
            "id": "acceptance-minimum", "type": "staffing", "section": "MARKET",
            "start_date": day, "end_date": day, "start": "08:00", "end": "17:00",
            "minimum": 1, "severity": "warning",
        }])
        point = task_points.create_point(store, "Sentetik Kasa", "MARKET")
        task_points.assign(store, {"point_id": point["id"], "employee_id": person,
                                   "date": day, "start": "09:00", "end": "11:00",
                                   "revisions": task_points.list_day(store, day)["revisions"]})
        report = custom_reports.create(store, {"name": "Sentetik Yakıt",
                                               "fields": ["name"], "active_only": True})
        original_schedule = store.schedule_month(month)

    server = create_server(db, ROOT / "web")
    server.easy_mode = True
    lock = threading.Lock()
    tracking = {"active": 0, "last_finished": time.monotonic(), "errors": []}
    closing = threading.Event()
    handler = server.RequestHandlerClass

    class TrackedHandler(handler):
        def _dispatch(self, method, route):
            with lock:
                tracking["active"] += 1
            try:
                return super()._dispatch(method, route)
            finally:
                with lock:
                    tracking["active"] -= 1
                    tracking["last_finished"] = time.monotonic()

        def _internal_error(self, method, path, error, *args, **kwargs):
            with lock:
                tracking["errors"].append((method, path, type(error).__name__, closing.is_set()))
            return super()._internal_error(method, path, error, *args, **kwargs)

    server.RequestHandlerClass = TrackedHandler

    def quiet():
        with lock:
            return tracking["active"] == 0 and time.monotonic() - tracking["last_finished"] >= 1

    origin = f"http://localhost:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever)
    window = webview.create_window("Sentetik kabul", origin, width=1440, height=900, focus=False)
    failures = []
    passed = threading.Event()

    def drive():
        page = Browser(window)
        try:
            if not window.events.loaded.wait(40):
                raise TimeoutError("WebView2 did not load the local application")
            until("app", lambda: page.js("!document.querySelector('#app-loader') && !!window.operationsTools"))
            until("initial requests settled", quiet, timeout=30)
            page.js("localStorage.setItem('vp-resume','off'); true")
            page.navigate(origin)
            until("schedule", lambda: page.js("state.view === 'schedule' && state.schedule?.month === state.scheduleMonth"))
            until("administrator access", lambda: page.js("typeof accessCanAdmin === 'function' && accessCanAdmin()"))
            for query, tool in (("plan kalite rapor", "quality"), ("dinlenme rapor", "fatigue"),
                                ("mesai eğilim rapor", "trends"), ("şube karşılaştırma rapor", "branch"),
                                ("bütçe simülasyon rapor", "cost"), ("izin çakışma rapor", "leave")):
                page.js("openSearch(); true")
                page.js(f"""(() => {{
                  const input = document.querySelector('#extras-search-input');
                  input.value = {json.dumps(query, ensure_ascii=False)};
                  input.dispatchEvent(new Event('input', {{bubbles:true}})); return true;
                }})()""")
                until("operation report search", lambda: page.js(
                    "!!document.querySelector('#ws-search-other [data-operations-report]')"))
                page.js("document.querySelector('#ws-search-other [data-operations-report]').click(); true")
                until("operation report opened", lambda: page.js(
                    f"!!document.querySelector('#operations-center[open] [data-ops-tool=\"{tool}\"][aria-pressed=\"true\"]') && "
                    "!document.querySelector('#operations-center [aria-label=\"Yükleniyor\"]') && "
                    "!document.querySelector('#operations-center [data-ops-content] [role=\"alert\"]')"))
                page.js("document.querySelector('#operations-center').close(); true")
            page.js("openSearch(); true")
            page.js("""(() => {
              const input = document.querySelector('#extras-search-input');
              input.value = 'sentetik yakit'; input.dispatchEvent(new Event('input', {bubbles:true}));
              return true;
            })()""")
            until("custom search result", lambda: page.js("!!document.querySelector('[data-custom-search]')"))
            page.js("""(() => {
              const input = document.querySelector('#extras-search-input');
              input.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
              return true;
            })()""")
            until("selected custom report", lambda: page.js(
                f"document.querySelector('#custom-reports-dialog')?.open && "
                f"document.querySelector('#custom-report-choice')?.value === '{report['id']}'"))
            page.js("document.querySelector('#custom-reports-dialog [data-extras-help] summary').click(); true")
            if not page.js("document.querySelector('#custom-reports-dialog [data-extras-help]').open"):
                raise AssertionError("Özel rapor yardımı açılmadı")
            page.js("document.querySelector('[data-custom-edit]').click(); true")
            until("custom report edit form", lambda: page.js(
                "!document.querySelector('#custom-report-edit-form')?.hidden"))
            page.js("""(() => {
              const form = document.querySelector('#custom-report-edit-form');
              form.elements.name.value = 'Sentetik Yönetici Raporu';
              for (const field of ['annual_leave_codes', 'overtime_hours', 'open_tasks'])
                form.querySelector(`[name="fields"][value="${field}"]`).checked = true;
              form.requestSubmit(); return true;
            })()""")
            until("custom report saved", lambda: page.js(
                "document.querySelector('#custom-report-edit-target')?.textContent.includes('Sentetik Yönetici Raporu')"))
            page.js("document.querySelector('#custom-reports-dialog').close(); true")
            page.js(f"(async () => {{ await openCustomReports('{report['id']}'); return true; }})()")
            until("custom report reopened", lambda: page.js(
                "document.querySelector('#custom-report-choice')?.selectedOptions[0]?.textContent === 'Sentetik Yönetici Raporu'"))
            page.js("document.querySelector('[data-custom-run]').click(); true")
            until("custom report runs", lambda: page.js(
                "document.querySelector('#custom-report-result')?.textContent.includes('Sentetik Personel')"))
            report_text = page.js("document.querySelector('#custom-report-result').textContent")
            for label in ("Personel", "Puantajdaki S kodu", "Puantaj mesai saati", "açık görevler"):
                if label not in report_text:
                    raise AssertionError(f"Özel rapor alanı eksik: {label}: {report_text}")
            page.js("document.querySelector('#custom-reports-dialog').close(); true")
            page.js("window.operationsTools.open('taskPoints'); true")
            until("task point form", lambda: page.js("!!document.querySelector('[data-task-preview]')"))
            page.js(f"""(() => {{
              const form = document.querySelector('[data-task-preview]');
              form.elements.point_id.value = '{point["id"]}';
              form.elements.start.value = '09:30'; form.elements.end.value = '10:30';
              form.querySelector('[value="equipment-outage"]').click(); return true;
            }})()""")
            until("outage preview", lambda: page.js(
                "document.querySelector('[data-task-coverage-result]')?.textContent.includes('Sentetik Personel')"))
            text = page.js("document.querySelector('[data-task-coverage-result]').textContent")
            if "09:30–10:30" not in text or "varsayımdır" not in text:
                raise AssertionError(text)
            page.js("document.querySelector('#operations-center').close(); true")
            page.js("window.operationsTools.open('emergency'); true")
            until("emergency form", lambda: page.js("!!document.querySelector('[data-ops-emergency]')"))
            page.js(f"""(() => {{
              const form = document.querySelector('[data-ops-emergency]');
              form.elements.employee_id.value = '{person}';
              form.elements.date.value = '{day}';
              form.elements.reason.value = 'Sentetik kontrol';
              form.requestSubmit(form.querySelector('button[type="submit"]')); return true;
            }})()""")
            until("replacement preview", lambda: page.js(
                "document.querySelector('[data-ops-emergency-result]')?.textContent.includes('Sentetik Yedek')"))
            if not page.js(
                f"document.querySelector('[data-emergency-replacement] option[value=\"{replacement}\"]') !== null && "
                "document.querySelector('[data-emergency-replacement]').value === '' && "
                "document.querySelector('[data-ops-emergency-result]').textContent.includes('yasal çalışma sınırı değildir')"):
                raise AssertionError("Yedek seçimi veya önizleme sınırı hatalı")
            page.js("""(() => {
              const form = document.querySelector('[data-ops-emergency]');
              form.elements.reason.value = 'Değişen gerekçe';
              form.elements.reason.dispatchEvent(new Event('input', {bubbles:true}));
              return true;
            })()""")
            if page.js("!!document.querySelector('[data-emergency-apply]') || !!document.querySelector('[data-ops-emergency-result]').textContent"):
                raise AssertionError("Değişen form eski yedek önizlemesini korudu")
            page.js("""(() => {
              const form = document.querySelector('[data-ops-emergency]');
              form.requestSubmit(form.querySelector('button[type="submit"]')); return true;
            })()""")
            until("updated replacement preview", lambda: page.js(
                "document.querySelector('[data-ops-emergency-result]')?.textContent.includes('Sentetik Yedek')"))
            page.js(f"""(() => {{
              const form = document.querySelector('[data-absence-simulation]');
              form.elements.employee_ids.value = '{person}';
              form.elements.date.value = '{day}';
              form.requestSubmit(); return true;
            }})()""")
            until("absence simulation", lambda: page.js(
                "document.querySelector('[data-absence-simulation-result]')?.textContent.includes('Seçilenler yokken')"))
            simulation = page.js("document.querySelector('[data-absence-simulation-result]').textContent")
            for expected in ("Mevcut plan · 0 bulgu", "Seçilenler yokken · 1 bulgu",
                             day, "MARKET", "08:00–17:00", "Yedek ataması yapılmaz"):
                if expected not in simulation:
                    raise AssertionError(f"Devamsızlık senaryosu eksik: {expected}: {simulation}")
            with Store(db) as store:
                if store.schedule_month(month) != original_schedule:
                    raise AssertionError("Devamsızlık önizlemesi kayıtlı planı değiştirdi")
            page.js("document.querySelector('#operations-center').close(); true")
            page.js("(async () => { await ttOpenPersonnel(); return true; })()")
            page.js("""(() => {
              const dialog = document.querySelector('#personnel-dialog');
              const input = dialog.querySelector('[data-p="search"]');
              input.value = 'Sentetik'; input.dispatchEvent(new Event('input',{bubbles:true}));
              window.prompt = () => 'Sentetik liste';
              dialog.querySelector('[data-p-act="save-view"]').click();
              return true;
            })()""")
            until("saved personnel view", lambda: page.js(
                "document.querySelector('[data-p=\"saved\"] option[value=\"0\"]')?.textContent === 'Sentetik liste'"))
            page.js("document.querySelector('#personnel-dialog').close(); true")
            page.js("(async () => { await ttOpenPersonnel(); return true; })()")
            page.js("""(() => {
              const select = document.querySelector('#personnel-dialog [data-p="saved"]');
              select.value = '0'; select.dispatchEvent(new Event('change',{bubbles:true})); return true;
            })()""")
            until("restored personnel view", lambda: page.js(
                "document.querySelector('#personnel-dialog [data-p=\"search\"]')?.value === 'Sentetik'"))
            page.js("document.querySelector('#personnel-dialog').close(); true")
            page.js(f"(async () => {{ await openDutyBoard('{day}'); return true; }})()")
            page.js("document.querySelector('#duty-board-dialog [data-extras-help] summary').click(); true")
            if not page.js("document.querySelector('#duty-board-dialog [data-extras-help]').open"):
                raise AssertionError("Görev panosu yardımı açılmadı")
            page.js("""(() => {
              const form = document.querySelector('#duty-template-form');
              form.elements.name.value = 'Sentetik kontrol';
              form.elements.steps.value = 'Kasa kontrolü\\nAnahtar kontrolü';
              form.requestSubmit(); return true;
            })()""")
            until("saved checklist template", lambda: page.js(
                "[...document.querySelectorAll('#duty-note-form [name=\"template_id\"] option')]"
                ".some(option => option.textContent === 'Sentetik kontrol')"))
            page.js(f"""(() => {{
              const form = document.querySelector('#duty-note-form');
              form.elements.kind.value = 'task';
              form.elements.kind.dispatchEvent(new Event('change', {{bubbles:true}}));
              const shift = [...form.elements.shift_choice.options].find(option => option.value && option.textContent.includes('Sentetik Personel'));
              if (!shift) throw new Error('Kayıtlı vardiya seçeneği bulunamadı');
              form.elements.shift_choice.value = shift.value;
              form.elements.shift_choice.dispatchEvent(new Event('change', {{bubbles:true}}));
              form.elements.assignee_id.value = '{person}';
              form.elements.due_date.value = '{day}';
              form.elements.text.value = 'Sentetik devir görevi';
              const template = [...form.elements.template_id.options].find(option => option.textContent === 'Sentetik kontrol');
              form.elements.template_id.value = template.value;
              form.elements.template_id.dispatchEvent(new Event('change', {{bubbles:true}}));
              form.requestSubmit(); return true;
            }})()""")
            until("handover task created", lambda: page.js(
                "document.querySelector('.duty-note')?.textContent.includes('Sentetik devir görevi') && "
                "document.querySelector('.duty-note')?.textContent.includes('Kayıtlı vardiyaya bağlı') && "
                "document.querySelector('.duty-note')?.textContent.includes('08:00–17:00')"))
            page.js("document.querySelector('[data-note-transition=\"claimed\"]').click(); true")
            until("handover task claimed", lambda: page.js(
                "!!document.querySelector('[data-note-receive]')"))
            for index in range(2):
                page.js(f"document.querySelector('[data-check-index=\"{index}\"]').click(); true")
                until(f"checklist step {index}", lambda: page.js(
                    f"document.querySelector('[data-check-index=\"{index}\"]')?.dataset.checkPrevious === 'true'"))
            page.js("window.confirm = () => true; document.querySelector('[data-note-receive]').click(); true")
            until("handover confirmation", lambda: page.js(
                "document.querySelector('.duty-note')?.textContent.includes('Teslim teyidi veren oturum:')"))
            page.js("document.querySelector('[data-note-transition=\"completed\"]').click(); true")
            until("handover completed", lambda: page.js(
                "document.querySelector('.duty-note')?.classList.contains('is-done')"))
            page.js("document.querySelector('#duty-board-dialog').close(); true")
            page.js(f"(async () => {{ await openMonthEndCheck('{month}'); return true; }})()")
            page.js("document.querySelector('#month-end-dialog [data-extras-help] summary').click(); true")
            if not page.js("document.querySelector('#month-end-dialog [data-extras-help]').open"):
                raise AssertionError("Ay sonu yardımı açılmadı")
            page.js("document.querySelector('#month-end-dialog').close(); true")
            failure_message = page.js("""(async () => {
              try { await request('http://127.0.0.1:1/synthetic', {method:'POST'}); return 'unexpected success'; }
              catch (error) { return error.message; }
            })()""")
            if "gerçekleşmiş olabilir" not in failure_message or "ilgili kaydı kontrol edin" not in failure_message:
                raise AssertionError(f"Yanıt kaybı uyarısı hatalı: {failure_message}")
            until("final requests settled", quiet, timeout=30)
            with lock:
                if tracking["errors"]:
                    raise AssertionError(f"Kabul sırasında sunucu hataları: {tracking['errors']}")
            passed.set()
        except Exception:
            failures.append(traceback.format_exc())
        finally:
            closing.set()
            window.destroy()

    webview.settings.update(ALLOW_FILE_URLS=False, OPEN_EXTERNAL_LINKS_IN_BROWSER=False)
    thread.start()
    try:
        webview.start(drive, gui="edgechromium", private_mode=True, storage_path=str(profile))
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    if failures:
        raise AssertionError(failures[0])
    if not passed.is_set():
        raise AssertionError("WebView kabulü tamamlanmadı.")
    if tracking["errors"]:
        raise AssertionError(f"Pencere kapanırken sunucu hataları: {tracking['errors']}")
    with Store(db) as store:
        if store.schedule_month(month) != original_schedule:
            raise AssertionError("Önizleme sırasında kayıtlı çizelge değişti.")
    print("Kaynak WebView2: rapor, arıza, yedek ve devamsızlık önizlemeleri, personel listesi ve devir görevi DOM olaylarıyla başarılı.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="vp-acceptance-") as directory:
        run(Path(directory))
