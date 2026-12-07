"""#8/#18/#20/#46: WebView2 acceptance for PDKS and attendance-cell evidence.

Run on Windows from the project root:
    python -B tests\\acceptance_46.py

The database and WebView2 profile are created under an OS temporary directory.
"""
import json
import os
import sys
import tempfile
import threading
import time
import base64
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def until(label, probe, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"Timed out: {label}")


class Browser:
    def __init__(self, window):
        self.window = window

    def cdp(self, method, **params):
        from System import Action

        control = self.window.native.webview
        tasks = []
        control.Invoke(Action(lambda: tasks.append(
            control.CoreWebView2.CallDevToolsProtocolMethodAsync(method, json.dumps(params)))))
        if not tasks[0].Wait(10000):
            raise TimeoutError(method)
        return json.loads(tasks[0].Result)

    def js(self, expression):
        result = self.cdp(
            "Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True,
        )
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result["result"].get("value")

    def click(self, selector):
        expression = f"""(() => {{
          const element = document.querySelector({json.dumps(selector)});
          if (!element || element.disabled || !element.getClientRects().length) return null;
          element.scrollIntoView({{block: 'nearest', inline: 'nearest', behavior: 'instant'}});
          const rect = element.getBoundingClientRect();
          return {{x: rect.x + rect.width / 2, y: rect.y + rect.height / 2}};
        }})()"""
        point = until(f"clickable {selector}", lambda: self.js(expression))
        for event in ("mousePressed", "mouseReleased"):
            self.cdp("Input.dispatchMouseEvent", type=event, button="left", clickCount=1, **point)


def run(folder):
    profile = folder / "browser"
    os.environ.update(
        TEMP=str(folder),
        TMP=str(folder),
        NO_PROXY="127.0.0.1,localhost",
        WEBVIEW2_USER_DATA_FOLDER=str(profile),
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=(
            "--disable-background-networking --disable-component-update --disable-sync "
            "--disable-quic --proxy-server=http://127.0.0.1:0 "
            "--proxy-bypass-list=127.0.0.1;localhost"
        ),
    )
    tempfile.tempdir = str(folder)

    import webview
    import data_continuity
    import scheduling
    import attendance_corrections
    from storage import Store
    from server import create_server

    db = folder / "acceptance.sqlite3"
    month = time.strftime("%Y-%m")
    dates = scheduling.month_dates(month)
    day, overnight_day, exit_day, missing_entry_day, missing_exit_day = (
        item.isoformat() for item in dates[1:6]
    )
    person_name = "Kabul 46 Kaynak Personeli"
    with Store(db) as store:
        person_id = store.add_person(person_name)["id"]
        store.save_employee_profile(person_id, {
            "title": "Kabul Eski Unvan",
            "title_history": [{"effective_date": "2026-01-01", "title": "Kabul Eski Unvan"}],
            "fixed_pattern_changes": [{
                "effective_date": "2027-01-01", "pattern": ["X", "H", "X", "H", "X", "H", "H"],
            }],
            "weekly_hours_history": [{"effective_date": "2026-01-01", "hours": 40}],
        })
        entries = scheduling.normalize_schedule_entries(month, [{
            "row_id": "acceptance-46-row",
            "employee_id": person_id,
            "section": "MARKET",
            "days": {
                day: {"kind": "work", "start": "08:00", "end": "16:00"},
                overnight_day: {"kind": "work", "start": "22:00", "end": "06:00"},
                exit_day: {"kind": "overnight_exit"},
                missing_entry_day: {"kind": "work", "start": "08:00", "end": "16:00"},
                missing_exit_day: {"kind": "work", "start": "08:00", "end": "16:00"},
            },
        }], store.people())
        schedule_revision = store.save_schedule_month(month, entries, "")
        attendance_revision = store.save_attendance_month(
            month, {day: {str(person_id): "X"}}, {}, "",
        )
        attendance_revision = store.save_attendance_month(
            month, {day: {str(person_id): "R"}}, {}, attendance_revision,
        )
        store.actor = "Kabul Excel aktarım sorumlusu"
        with store.connection:
            store._write_setting("pdks_records", {month: {
                "file": "kabul-46-pdks.csv",
                "imported_at": "2026-11-02T07:30:00+00:00",
                "actor": "Kabul PDKS aktarım sorumlusu",
                "records": [{
                    "name": person_name, "date": day, "in": "08:05", "out": "16:10",
                }, {
                    "name": person_name, "date": missing_entry_day, "in": "", "out": "16:00",
                }, {
                    "name": person_name, "date": missing_exit_day, "in": "08:00", "out": "",
                }, {
                    "name": "Kabul Listesinde Olmayan Kişi", "date": day,
                    "in": "08:00", "out": "16:00",
                }],
            }})
            store.record_change("attendance.import_excel", "Kabul için dönem Excel aktarımı", {
                "month": month, "file": "kabul-46-puantaj.xlsx", "codes": 7,
            })
        attendance_corrections.initialize(store.connection)
        with store.connection:
            store.connection.execute(
                "INSERT INTO attendance_corrections "
                "(id,month,day,employee_id,code,reason,evidence,requested_by,created_at,status,decided_by,decided_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,'approved',?,?)",
                ("acceptance-46-correction", month, day, person_id, "S",
                 "Kabul için kaynaklı düzeltme", "source-fingerprint", "Kabul personeli",
                 "2026-11-02T09:00:00+00:00", "Kabul yöneticisi", "2026-11-02T10:00:00+00:00"),
            )

    server = create_server(db, ROOT / "web")
    activity = {"active": 0, "last": time.monotonic()}
    activity_changed = threading.Condition()
    handler = server.RequestHandlerClass

    class TrackedHandler(handler):
        def _dispatch(self, method, route):
            with activity_changed:
                activity["active"] += 1
                activity["last"] = time.monotonic()
                activity_changed.notify_all()
            try:
                return super()._dispatch(method, route)
            finally:
                with activity_changed:
                    activity["active"] -= 1
                    activity["last"] = time.monotonic()
                    activity_changed.notify_all()

    def wait_for_idle():
        deadline = time.monotonic() + 10
        with activity_changed:
            while True:
                now = time.monotonic()
                quiet = now - activity["last"]
                if activity["active"] == 0 and quiet >= 0.5:
                    return
                if now >= deadline:
                    raise TimeoutError("WebView requests did not settle before window close")
                delay = deadline - now if activity["active"] else min(deadline - now, 0.5 - quiet)
                activity_changed.wait(delay)

    server.RequestHandlerClass = TrackedHandler
    server.easy_mode = True
    origin = f"http://localhost:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever)
    failures = []
    passed = threading.Event()
    window = webview.create_window("Acceptance 46", origin, width=1440, height=900, focus=False)

    def drive():
        page = Browser(window)
        try:
            if not window.events.loaded.wait(40):
                raise TimeoutError("WebView2 did not load the local application")
            until("application ready", lambda: page.js(
                "!document.querySelector('#app-loader') && !!window.operationsTools"))
            overnight = until("overnight shift and next-day exit rendered", lambda: page.js(f"""(() => {{
              const shifts = [...document.querySelectorAll('#schedule-table td[data-shift-day="{overnight_day}"]'
                + '[data-shift-section="MARKET"][data-shift-slot="1"]')];
              const exits = [...document.querySelectorAll('#schedule-table td[data-shift-day="{exit_day}"]'
                + '[data-shift-section="MARKET"][data-shift-slot="1"]')];
              const shiftValues = shifts.flatMap(cell => [
                ...[...cell.querySelectorAll('input')].map(input => input.value), cell.innerText.trim()
              ]);
              const exitText = exits.map(cell => cell.innerText.trim()).join(' ');
              return shifts.length && exits.length ? {{shiftValues, exitText,
                shiftHtml: shifts.map(cell => cell.innerHTML), exitHtml: exits.map(cell => cell.innerHTML)}} : null;
            }})()"""))
            if not (any("22:00" in value for value in overnight["shiftValues"])
                    and any("06:00" in value for value in overnight["shiftValues"])
                    and "GECE ÇIKIŞI" in overnight["exitText"]):
                raise AssertionError(f"Overnight split rendering is incomplete: {overnight!r}")
            page.js("window.operationsTools.open('corrections'); true")
            until("correction source form", lambda: page.js(
                "!!document.querySelector('.operations-dialog[open] [data-correction]')"))
            page.js(f"""(() => {{
              const form = document.querySelector('.operations-dialog[open] [data-correction]');
              form.elements.day.value = {json.dumps(day)};
              form.elements.day.dispatchEvent(new Event('change', {{bubbles: true}}));
              return true;
            }})()""")
            page.click(".operations-dialog[open] [data-correction-check]")
            until("all source classes rendered", lambda: page.js(
                "document.querySelector('.operations-dialog[open] [data-correction-evidence]')"
                "?.innerText.includes('Bu hücre için düzeltme geçmişi')"))
            page.js("""(() => {
              const code = document.querySelector('.operations-dialog[open] [data-correction]').elements.code;
              code.value = "S";
              code.dispatchEvent(new Event("input", {bubbles:true}));
              code.dispatchEvent(new Event("change", {bubbles:true}));
              return true;
            })()""")
            monthly_rows = until("before/after monthly code totals", lambda: page.js("""(() => {
              const container = document.querySelector('.operations-dialog[open] [data-monthly-totals]');
              if (!container) return null;
              const rows = [...container.querySelectorAll("tr")].map(row =>
                [...row.cells].map(cell => cell.innerText.trim()));
              const totals = Object.fromEntries(rows.slice(1).map(row => [row[0], row.slice(1)]));
              return totals.R?.[1] === "0" && totals.S?.[1] === "1" ? rows : null;
            })()"""))
            totals = {row[0]: row[1:] for row in monthly_rows[1:]}
            if totals.get("R") != ["1", "0", "-1"] or totals.get("S") != ["0", "1", "1"]:
                raise AssertionError(f"Proposed monthly code totals are wrong: {monthly_rows!r}")
            evidence = page.js(
                "document.querySelector('.operations-dialog[open] [data-correction-evidence]').innerText")
            checks = {
                "plan revision": "Plan revision:" in evidence and schedule_revision in evidence,
                "manual attendance revision": "Puantaj revision:" in evidence and attendance_revision in evidence,
                "scheduled shift": "MARKET" in evidence and "08:00" in evidence and "16:00" in evidence,
                "matched PDKS record and source": "08:05" in evidence and "16:10" in evidence
                    and "kabul-46-pdks.csv" in evidence and "Kabul PDKS aktarım sorumlusu" in evidence,
                "period-level Excel import": "kabul-46-puantaj.xlsx" in evidence
                    and "Kabul Excel aktarım sorumlusu" in evidence,
                "manual cell value": "R · Manuel" in evidence,
                "correction history": "Kabul için kaynaklı düzeltme" in evidence
                    and "Kabul yöneticisi" in evidence and "Onaylandı" in evidence,
                "historical ambiguity note": "hücre eşleşmesi ayrıca kaydedilmemiş olabilir" in evidence
                    and "ilişki varsayılmaz" in evidence,
                "non-payroll monthly code comparison": "Yalnız kod adetlerini karşılaştırır; ücret veya mesai hesabı değildir." in evidence,
            }
            missing = [label for label, present in checks.items() if not present]
            if missing:
                raise AssertionError(f"Cell evidence omitted {missing}: {evidence!r}")
            page.js("""(() => {
              document.querySelector('.operations-dialog[open]')?.close();
              return true;
            })()""")
            page.js("window.openPdks()")
            pdks_summary = until("separate PDKS missing-entry/exit and unmatched-person summary", lambda: page.js("""(() => {
              const result = document.querySelector("#pdks-dialog[open] #pdks-result");
              const text = result?.innerText || "";
              return text.includes("Eksik giriş: 1") && text.includes("Eksik çıkış: 1")
                && text.includes("Eksik okutma (kayıt): 2")
                && text.includes("Kabul Listesinde Olmayan Kişi (1)") ? text : null;
            })()"""))
            if "Eksik giriş" not in pdks_summary or "Eksik çıkış" not in pdks_summary:
                raise AssertionError(f"PDKS categories are not distinct in the UI: {pdks_summary!r}")
            selection_month = "2025-01"
            with Store(db) as store:
                selection_before = (store.schedule_month(selection_month), store.attendance_month(selection_month))
                active_before = store._setting("pdks_records", {}).get(selection_month)
            page.js("""document.querySelector('#pdks-dialog').close(); window.dataContinuity.openPdks(); true""")
            until("PDKS source ambiguity warning", lambda: page.js(
                "document.querySelector('#data-continuity-dialog')?.innerText.includes('yalnız büyük/küçük harfi farklı')"))
            page.js("""(() => {
              const content = "Personel;Tarih;Giris;Cikis\\n" + "Cihaz;02.01.2025;08:00;16:00\\n".repeat(6020);
              const files = new DataTransfer();
              files.items.add(new File([content], "uzun.csv", {type:"text/csv"}));
              document.querySelector('#continuity-pdks-file').files = files.files;
              document.querySelector('#continuity-pdks-read').click();
              return true;
            })()""")
            until("PDKS row limit error", lambda: page.js("""(() => {
              const status = document.querySelector('#data-continuity-dialog .continuity-status');
              return status?.getAttribute('role') === 'alert' && status.textContent.includes('6020')
                && status.textContent.includes('aktarım yapılmadı')
                && !document.querySelector('#continuity-pdks-read').disabled;
            })()"""))
            page.js("""(() => {
              const files = new DataTransfer();
              files.items.add(new File([new Uint8Array([0x81])], "gecersiz.csv", {type:"text/csv"}));
              document.querySelector('#continuity-pdks-file').files = files.files;
              document.querySelector('#continuity-pdks-read').click();
              return true;
            })()""")
            until("PDKS encoding error", lambda: page.js("""(() => {
              const status = document.querySelector('#data-continuity-dialog .continuity-status');
              return status?.getAttribute('role') === 'alert' && status.textContent.includes('UTF-8')
                && status.textContent.includes('Windows-1254')
                && !document.querySelector('#continuity-pdks-read').disabled;
            })()"""))
            page.js(f"""(() => {{
              const content = "Personel;Tarih;Giriş;Çıkış\\nCihaz Test;02.01.2025;08:00;16:00\\n"
                + "Cihaz Test;02.01.2025;10:00;15:00\\n";
              const files = new DataTransfer();
              files.items.add(new File([content], "secim.csv", {{type:"text/csv"}}));
              document.querySelector('#continuity-pdks-month').value = {json.dumps(selection_month)};
              document.querySelector('#continuity-pdks-file').files = files.files;
              document.querySelector('#continuity-pdks-read').click();
              return true;
            }})()""")
            until("PDKS source mapping", lambda: page.js(
                "!!document.querySelector('#data-continuity-dialog [data-mapping]')"))
            page.js(f"""(() => {{
              document.querySelector('#data-continuity-dialog [data-mapping]').value = {json.dumps(str(person_id))};
              document.querySelector('#continuity-pdks-compare').click();
              return true;
            }})()""")
            until("PDKS pair selection", lambda: page.js(
                "document.querySelector('#data-continuity-dialog [data-pdks-pair]')?.options.length === 3"))
            if not page.js("""(() => {
              const text = document.querySelector('#continuity-pdks-result')?.innerText || '';
              return text.includes('Kaynak adı') && text.includes('Cihaz Test');
            })()"""):
                raise AssertionError("PDKS preview omitted the original source name")
            page.js("""(() => {
              const select = document.querySelector('#data-continuity-dialog [data-pdks-pair]');
              select.value = '1';
              select.dispatchEvent(new Event('change', {bubbles:true}));
              return true;
            })()""")
            if page.js("!!document.querySelector('#continuity-pdks-save')"):
                raise AssertionError("Changed PDKS selection could be saved before comparison")
            page.js("document.querySelector('#continuity-pdks-recalculate').click(); true")
            until("selected PDKS pair recalculated", lambda: page.js("""(() => {
              const result = document.querySelector('#continuity-pdks-result');
              return result?.innerText.includes('10:00') && result.innerText.includes('15:00')
                && !!document.querySelector('#continuity-pdks-save');
            })()"""))
            with Store(db) as store:
                if (store.schedule_month(selection_month), store.attendance_month(selection_month)) != selection_before \
                        or store._setting("pdks_records", {}).get(selection_month) != active_before:
                    raise AssertionError("PDKS selection preview changed saved business records")
            page.js("""window.originalConfirm = window.confirm; window.confirm = () => false;
              document.querySelector('#continuity-pdks-save').click(); true""")
            until("cancelled PDKS save", lambda: page.js(
                "!document.querySelector('#data-continuity-dialog').hasAttribute('aria-busy')"))
            with Store(db) as store:
                if store._setting("pdks_records", {}).get(selection_month) != active_before:
                    raise AssertionError("Cancelling PDKS save changed the saved source")
            page.js("""window.confirm = () => true;
              document.querySelector('#continuity-pdks-save').click(); true""")
            until("selected PDKS source saved", lambda: page.js(
                "document.querySelector('#data-continuity-dialog h2')?.innerText === 'İşlem tamamlandı'"))
            page.js("window.confirm = window.originalConfirm; document.querySelector('#data-continuity-dialog').close(); true")
            with Store(db) as store:
                saved = store._setting("pdks_records", {})[selection_month]["records"][0]
                if (saved["in"], saved["out"], saved["selected_pairing"]) != ("10:00", "15:00", 1) \
                        or len(saved["pairings"]) != 2 \
                        or (store.schedule_month(selection_month), store.attendance_month(selection_month)) != selection_before:
                    raise AssertionError(f"PDKS selection did not preserve source pairings: {saved!r}")
            page.js(f"""(() => {{
              const key = state.view === 'attendance' ? 'attendanceMonth' : 'scheduleMonth';
              const old = state[key];
              state[key] = {json.dumps(selection_month)};
              window.openPdks();
              state[key] = old;
              return true;
            }})()""")
            until("saved PDKS pair marked in timeline", lambda: page.js(
                "document.querySelector('#pdks-dialog .pdks-timeline')?.textContent.includes('Mutabakatta seçildi')"))
            page.js("document.querySelector('#pdks-dialog').close(); true")
            print("PASS 150/15: WebView2 compares and saves an explicit PDKS source pair without modifying schedule or attendance.", flush=True)
            identity_month = "2025-02"
            with Store(db) as store:
                plain_id = store.add_person("Ipek Kabul")["id"]
                dotted_id = store.add_person("İpek Kabul")["id"]
                identity_before = (store.schedule_month(identity_month), store.attendance_month(identity_month))
            page.js("window.dataContinuity.openPdks(); true")
            page.js(f"""(() => {{
              const content = "Personel;Tarih;Giriş;Çıkış\\nIpek Kabul;02.02.2025;08:00;16:00\\n"
                + "İpek Kabul;02.02.2025;09:00;17:00\\n";
              const files = new DataTransfer();
              files.items.add(new File([content], "kimlik.csv", {{type:"text/csv"}}));
              document.querySelector('#continuity-pdks-month').value = {json.dumps(identity_month)};
              document.querySelector('#continuity-pdks-file').files = files.files;
              document.querySelector('#continuity-pdks-read').click();
              return true;
            }})()""")
            until("two distinct PDKS source names", lambda: page.js(
                "document.querySelectorAll('#data-continuity-dialog [data-mapping]').length === 2"))
            page.js(f"""(() => {{
              const selects = [...document.querySelectorAll('#data-continuity-dialog [data-mapping]')];
              for (const select of selects) {{
                const source = select.closest('tr').querySelector('td').firstChild.textContent.trim();
                select.value = source === 'Ipek Kabul' ? {json.dumps(str(plain_id))} : {json.dumps(str(dotted_id))};
              }}
              document.querySelector('#continuity-pdks-compare').click();
              return true;
            }})()""")
            until("identity mapping preview", lambda: page.js(
                "!!document.querySelector('#continuity-pdks-save')"))
            preview_text = page.js("document.querySelector('#continuity-pdks-result').innerText")
            if f"(#{plain_id})" not in preview_text or f"(#{dotted_id})" not in preview_text:
                raise AssertionError("PDKS preview omitted the distinct employee identities")
            page.js("""window.originalConfirm = window.confirm; window.confirm = () => true;
              document.querySelector('#continuity-pdks-save').click(); true""")
            until("identity mapping saved", lambda: page.js(
                "document.querySelector('#data-continuity-dialog h2')?.innerText === 'İşlem tamamlandı'"))
            page.js("window.confirm = window.originalConfirm; document.querySelector('#data-continuity-dialog').close(); true")
            with Store(db) as store:
                records = store._setting("pdks_records", {})[identity_month]["records"]
                if {row["employee_id"]: row["in"] for row in records} != {plain_id: "08:00", dotted_id: "09:00"} \
                        or (store.schedule_month(identity_month), store.attendance_month(identity_month)) != identity_before:
                    raise AssertionError("PDKS identity mapping did not preserve the separate sources")
            print("PASS 150/15: WebView2 explicitly maps distinct similar names to employee identities.", flush=True)
            page.js("window.openEmployeeCard(" + str(person_id) + ")")
            until("dated profile history form", lambda: page.js(
                "!!document.querySelector('#employee-card-dialog[open] [name=title_effective_date]')"))
            page.js("""(() => {
              const form = document.querySelector("#employee-card-dialog[open] #card-form");
              form.elements.title.value = "Kabul Yeni Unvan";
              form.elements.title_effective_date.value = "2026-02-01";
              form.requestSubmit();
              return true;
            })()""")
            profile_history = until("dated title and fixed-pattern history", lambda: page.js("""(() => {
              const history = document.querySelector("#employee-card-dialog [data-profile-history]");
              if (!history) return null;
              history.open = true;
              const text = history?.innerText || "";
              return text.includes("Kabul Eski Unvan") && text.includes("Kabul Yeni Unvan")
                && text.includes("2026-02-01") && text.includes("Çalışma düzeni")
                && text.includes("2027-01-01") ? text : null;
            })()"""))
            if "Kabul Yeni Unvan" not in profile_history:
                raise AssertionError(f"Effective-dated profile history is incomplete: {profile_history!r}")
            page.js("""(() => {
              const form = document.querySelector("#employee-card-dialog[open] #card-form");
              form.querySelector("#weekly-hours-add").click();
              const index = form.querySelectorAll("[data-weekly-hours][data-field=hours]").length - 1;
              const date = form.querySelector(`[data-weekly-hours="${index}"][data-field=effective_date]`);
              const hours = form.querySelector(`[data-weekly-hours="${index}"][data-field=hours]`);
              date.value = "2026-03-01";
              hours.value = "32";
              date.dispatchEvent(new Event("input", {bubbles:true}));
              hours.dispatchEvent(new Event("input", {bubbles:true}));
              form.requestSubmit();
              return true;
            })()""")
            weekly_hours_history = until("effective-dated weekly hours history", lambda: page.js("""(() => {
              const history = document.querySelector("#employee-card-dialog [data-profile-history]");
              if (!history) return null;
              history.open = true;
              const text = history.innerText || "";
              return text.includes("Haftalık çalışma süresi") && text.includes("40 saat/hafta")
                && text.includes("32 saat/hafta") && text.includes("2026-03-01") ? text : null;
            })()"""))
            if "32 saat/hafta" not in weekly_hours_history:
                raise AssertionError(f"Effective-dated weekly hours are missing: {weekly_hours_history!r}")
            with Store(db) as store:
                store.set_period_locked(month, True, "Kabul geç PDKS kuyruğu")
                locked_attendance = store.attendance_month(month)
                active_pdks_before = store._setting("pdks_records", {})[month]
            late_csv = f"Personel,Tarih,Giriş,Çıkış\n{person_name},{day},08:02,16:03\n"
            late_content = base64.b64encode(late_csv.encode("utf-8")).decode("ascii")
            late_import = page.js(f"""(async () => {{
              const response = await fetch("/api/pdks/import", {{
                method: "POST", headers: {{"Content-Type":"application/json"}},
                body: JSON.stringify({{
                  month: {json.dumps(month)}, filename: "gec-pdks.csv",
                  content: {json.dumps(late_content)}, tolerance: 5
                }})
              }});
              return {{status: response.status, body: await response.json()}};
            }})()""")
            if late_import["status"] != 200 or not late_import["body"].get("queued") \
                    or late_import["body"].get("attendance_changed") is not False:
                raise AssertionError(f"Locked-month PDKS import was not queued safely: {late_import!r}")
            page.js("window.openPdks()")
            queue_text = until("manager-visible late PDKS queue", lambda: page.js("""(() => {
              const queue = document.querySelector("#pdks-dialog[open] #pdks-late-queue");
              return queue?.innerText.includes("gec-pdks.csv") ? queue.innerText : null;
            })()"""))
            page.js("""(() => {
              const details = document.querySelector("#pdks-dialog #pdks-late-queue details");
              details.open = true;
              details.querySelector("[data-late-pdks-details]").click();
              return true;
            })()""")
            late_record = until("late PDKS source records", lambda: page.js("""(() => {
              const content = document.querySelector('#pdks-dialog [data-late-pdks-content]');
              return content?.innerText.includes("Kabul 46 Kaynak Personeli") ? content.innerText : null;
            })()"""))
            page.js("""(() => {
              const form = document.querySelector('#pdks-dialog [data-late-pdks-review]');
              form.elements.note.value = "Düzeltme iş akışına yönlendirildi";
              form.requestSubmit();
              return true;
            })()""")
            reviewed_queue = until("reviewed late PDKS item", lambda: page.js("""(() => {
              const queue = document.querySelector("#pdks-dialog[open] #pdks-late-queue");
              const summary = queue?.querySelector("details summary")?.innerText;
              return summary?.endsWith("· İncelendi") ? summary : null;
            })()"""))
            with Store(db) as store:
                active_pdks_after = store._setting("pdks_records", {})[month]
                queue_items = attendance_corrections.list_late_pdks_imports(store, month)
                if active_pdks_after != active_pdks_before or store.attendance_month(month) != locked_attendance:
                    raise AssertionError("Late PDKS review changed the active source or locked attendance.")
                if queue_items[0]["status"] != "reviewed" or queue_items[0]["review_note"] != \
                        "Düzeltme iş akışına yönlendirildi":
                    raise AssertionError(f"Manager review was not persisted: {queue_items!r}")
                matched_preview = data_continuity.pdks_preview(
                    store, month, "eslestirilmis-gec-pdks.csv", late_content,
                    {person_name: person_id},
                )
                matched_result = data_continuity.pdks_apply(
                    store, matched_preview["preview_id"], True,
                )
                if not matched_result.get("queued") or matched_result.get("attendance_changed") is not False:
                    raise AssertionError(f"Mapped locked-month PDKS was not queued: {matched_result!r}")
                if store._setting("pdks_records", {})[month] != active_pdks_before:
                    raise AssertionError("Mapped late PDKS import overwrote the active source.")
            if "İnceleme bekliyor" not in queue_text or "Kabul 46 Kaynak Personeli" not in late_record \
                    or "İncelendi" not in reviewed_queue:
                raise AssertionError("The late PDKS queue UI omitted its item, evidence, or review state.")
            print("PASS #8/#18/#20/#21/#22/#46: WebView2 shows the overnight shift and next-day G.Ç marker, separate PDKS missing-entry/exit totals and unmatched names, dated title, weekly-hours, and fixed-pattern history, and exact correction totals without presenting them as payroll.",
                  flush=True)
            wait_for_idle()
            passed.set()
        except Exception as exc:
            failures.append(exc)
            print("Browser at failure:", page.js("""({
              body: document.body.innerText.slice(0, 1800),
              evidence: document.querySelector('.operations-dialog[open] [data-correction-evidence]')?.innerText,
              pdks: document.querySelector('#pdks-dialog[open] #pdks-result')?.innerText,
              lateQueue: document.querySelector('#pdks-dialog[open] #pdks-late-queue')?.innerText,
              profileHistory: document.querySelector('#employee-card-dialog [data-profile-history]')?.innerText,
              employeeCard: document.querySelector('#employee-card-dialog')?.outerHTML.slice(0, 2400),
            })"""), flush=True)
        finally:
            window.destroy()

    webview.settings.update(ALLOW_FILE_URLS=False, OPEN_EXTERNAL_LINKS_IN_BROWSER=False)
    thread.start()
    try:
        webview.start(drive, gui="edgechromium", private_mode=True, storage_path=str(profile))
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        server.lock.release()
    if failures:
        raise failures[0]
    if not passed.is_set():
        raise AssertionError("WebView2 closed before the scenario finished")


if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("Run this standalone acceptance test on Windows with Edge WebView2.")
    with tempfile.TemporaryDirectory(prefix="ui46-") as directory:
        run(Path(directory))
