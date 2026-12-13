import os
from datetime import date
import json
from pathlib import Path
import tempfile
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class RequestFailureBrowserTests(unittest.TestCase):
    def test_staffing_cost_comparison_uses_only_explicit_inputs_and_does_not_save(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("window.operationsTools.open('cost')")
                        form = page.locator("[data-staffing-cost]")
                        form.wait_for(state="attached")
                        page.get_by_text("Fazla mesai ve ek personel maliyetini karşılaştır", exact=True).click()
                        with Store(path) as store:
                            history = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
                            scenarios = store.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0]
                        writes = []
                        page.on("request", lambda request: writes.append(request.url)
                                if request.method != "GET" and "/api/operations/" in request.url else None)
                        for name, value in {
                            "overtime_hours": "1.01", "overtime_rate": "0.50",
                            "extra_hours": "1.01", "extra_rate": "0.20", "extra_fixed": "10",
                        }.items():
                            form.locator(f'[name="{name}"]').fill(value)
                        form.locator("button").click()
                        result = page.locator("[data-staffing-cost-result]")
                        self.assertIn("Fazla mesai tahmini: 0,51 ₺", result.inner_text())
                        self.assertIn("Ek personel tahmini: 10,2 ₺", result.inner_text())
                        self.assertIn("Ek personel eksi fazla mesai: +9,69 ₺", result.inner_text())
                        self.assertNotIn("süreler farklı", result.inner_text())
                        form.locator('[name="extra_hours"]').fill("2")
                        self.assertEqual(result.inner_text(), "")
                        form.locator("button").click()
                        self.assertIn("süreler farklı", result.inner_text())
                        form.locator('[name="extra_rate"]').fill("-1")
                        form.locator("button").click()
                        self.assertEqual(result.inner_text(), "")
                        form.locator('[name="extra_rate"]').fill("1e2")
                        form.locator("button").click()
                        self.assertIn("normal ondalık biçimde", result.inner_text())
                        form.locator('[name="extra_rate"]').fill("10000000")
                        form.locator('[name="extra_hours"]').fill("10000")
                        form.locator("button").click()
                        self.assertIn("100.000.000.010 ₺", result.inner_text())
                        self.assertEqual(writes, [])
                        with Store(path) as store:
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0], scenarios)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_mobile_leave_request_shows_review_without_claiming_automatic_processing(self):
        import access_services
        import secrets
        import time
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            tokens = [secrets.token_urlsafe(32), secrets.token_urlsafe(32)]
            with Store(path) as store, store.connection:
                store.add_people(["Sentetik Bir", "Sentetik İki"])
                store.save_user("Admin", "abcdef", "admin")
                now = int(time.time())
                for employee_id, token in enumerate(tokens, 1):
                    store.connection.execute(
                        "INSERT INTO portal_tokens VALUES (?,?,?,?,?)",
                        (access_services._token_hash(token), employee_id, now + 3600, None, now),
                    )
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        base = f"http://127.0.0.1:{server.server_address[1]}"
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.goto(base + "/employee-portal/" + tokens[0])
                        form = page.locator('form[action$="/requests"]')
                        form.locator('[name="start_date"]').fill("2026-10-10")
                        form.locator('[name="end_date"]').fill("2026-10-11")
                        form.locator('[name="details"]').fill("Sentetik izin")
                        form.locator("button").click()
                        page.get_by_text("İzin: 2026-10-10 – 2026-10-11 · Bekliyor", exact=True).wait_for()
                        with Store(path) as store:
                            request_id = store.connection.execute(
                                "SELECT id FROM portal_requests WHERE employee_id=1 AND kind='leave'"
                            ).fetchone()["id"]
                            before = store.attendance_month("2026-10")
                        manager = browser.new_context()
                        try:
                            login = manager.request.post(base + "/api/auth/login",
                                data={"username": "Admin", "password": "abcdef"})
                            self.assertEqual(login.status, 200)
                            review = manager.request.post(base + "/api/access/requests/review",
                                data={"id": request_id, "decision": "accepted"})
                            self.assertEqual(review.status, 200)
                            self.assertFalse(review.json()["processed"])
                            manager_page = manager.new_page()
                            manager_page.goto(base + "/")
                            manager_page.wait_for_function(
                                "!document.querySelector('#app-loader') && !!window.linkedLeave"
                            )
                            manager_page.evaluate(
                                "EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()"
                            )
                            manager_page.get_by_text(
                                "Talep ile izin kaydı eşleştirilmez", exact=False
                            ).wait_for()
                            manager_page.evaluate("""() => {
                              window.savedPortalRequest = window.request;
                              window.request = (...args) => args[0] === "/api/people"
                                ? new Promise((resolve, reject) => {
                                    window.releasePortalCheck = () => window.savedPortalRequest(...args).then(
                                      value => { resolve(value); window.portalCheckFinished = true; }, reject);
                                  })
                                : window.savedPortalRequest(...args);
                            }""")
                            manager_page.locator("#access-requests [data-leave]").click()
                            manager_page.wait_for_function("!!window.releasePortalCheck")
                            manager_page.locator("#access-requests").evaluate("(dialog) => dialog.close()")
                            manager_page.evaluate("() => { window.releasePortalCheck(); window.request = window.savedPortalRequest; }")
                            manager_page.wait_for_function("window.portalCheckFinished === true")
                            self.assertEqual(manager_page.locator("#linked-leave-dialog[open]").count(), 0)
                            manager_page.evaluate(
                                "EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()"
                            )
                            manager_page.locator("#access-requests [data-leave]").click()
                            linked = manager_page.locator("[data-linked-form]")
                            linked.wait_for()
                            kind = linked.locator('[name="kind"]')
                            self.assertEqual(kind.input_value(), "")
                            self.assertFalse(kind.evaluate("(element) => element.checkValidity()"))
                            self.assertEqual(linked.locator('[name="start"]').input_value(), "2026-10-10")
                            self.assertEqual(linked.locator('[name="end"]').input_value(), "2026-10-11")
                            self.assertEqual(linked.locator('[name="employee_ids"]').input_value(), "1")
                            writes = []
                            manager_page.on("request", lambda req: writes.append(req.url)
                                            if req.method != "GET" and "/api/linked-leave" in req.url else None)
                            linked.locator("[data-linked-submit]").click()
                            self.assertEqual(writes, [])
                            kind.select_option("weekly_off")
                            self.assertTrue(kind.evaluate("(element) => element.checkValidity()"))
                            with Store(path) as store, store.connection:
                                store.connection.execute("UPDATE employees SET active=0 WHERE id=1")
                            with manager_page.expect_response(
                                    lambda response: response.url.endswith("/api/linked-leave/requests")
                                    and response.request.method == "POST") as response_info:
                                linked.locator("[data-linked-submit]").click()
                            response = response_info.value
                            self.assertEqual(response.status, 400)
                            self.assertTrue(response.request.post_data_json["require_active"])
                            self.assertIn("artık etkin değil", response.json()["error"])
                            with Store(path) as store, store.connection:
                                self.assertEqual(store.connection.execute(
                                    "SELECT COUNT(*) FROM linked_leave_requests").fetchone()[0], 0)
                                store.connection.execute("UPDATE employees SET active=1 WHERE id=1")
                            manager_page.locator("#linked-leave-dialog").evaluate("(dialog) => dialog.close()")
                            manager_page.evaluate("window.linkedLeave.open()")
                            self.assertEqual(
                                manager_page.locator("[data-linked-form] [name='kind']").input_value(),
                                "weekly_off",
                            )
                            with Store(path) as store, store.connection:
                                store.connection.execute("UPDATE employees SET active=0 WHERE id=1")
                            manager_page.locator("#linked-leave-dialog").evaluate("(dialog) => dialog.close()")
                            manager_page.evaluate(
                                "EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()"
                            )
                            manager_page.locator("#access-requests [data-leave]").click()
                            manager_page.get_by_text("Talep sahibi artık etkin değil.", exact=False).wait_for()
                            self.assertEqual(manager_page.locator("#linked-leave-dialog[open]").count(), 0)
                            manager_page.reload()
                            manager_page.wait_for_function(
                                "!document.querySelector('#app-loader') && !!window.linkedLeave"
                            )
                            manager_page.evaluate(
                                "EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()"
                            )
                            manager_page.locator("#access-requests [data-leave]").click()
                            self.assertIn(
                                "Talep sahibi etkin personel listesinde bulunamadı",
                                manager_page.locator("#access-requests [data-error]").inner_text(),
                            )
                            self.assertEqual(manager_page.locator("#linked-leave-dialog[open]").count(), 0)
                            with Store(path) as store, store.connection:
                                store.connection.execute("UPDATE employees SET active=1 WHERE id=1")
                        finally:
                            manager.close()
                        page.reload()
                        result = page.get_by_text(
                            "İzin: 2026-10-10 – 2026-10-11 · Kabul edildi; otomatik işlenmez",
                            exact=True,
                        )
                        result.wait_for()
                        self.assertTrue(result.evaluate("(element) => element.scrollWidth <= element.clientWidth"))
                        page.evaluate("document.body.style.zoom = '2'")
                        self.assertTrue(result.evaluate("(element) => element.scrollWidth <= element.clientWidth"))
                        page.goto(base + "/employee-portal/" + tokens[1])
                        self.assertNotIn("2026-10-10 – 2026-10-11", page.locator("body").inner_text())
                        with Store(path) as store:
                            self.assertEqual(store.attendance_month("2026-10"), before)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_pdks_clear_rejects_changed_source_until_refreshed(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            original = {"file": "first.csv", "records": [], "imported_at": "2026-01-01T10:00", "actor": "Test"}
            with Store(path) as store, store.connection:
                store._write_setting("pdks_records", {"2026-01": original})
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.on("dialog", lambda dialog: dialog.accept())
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openPdks === 'function'")
                        page.evaluate("state.view='schedule'; state.scheduleMonth='2026-01'; openPdks()")
                        dialog = page.locator("#pdks-dialog[open]")
                        dialog.get_by_text("first.csv", exact=False).wait_for()
                        changed = {**original, "file": "changed.csv"}
                        with Store(path) as store, store.connection:
                            store._write_setting("pdks_records", {"2026-01": changed})
                        dialog.locator("#pdks-clear").click()
                        page.locator("#toast").get_by_text("PDKS kaynağı değişti", exact=False).wait_for()
                        with Store(path) as store:
                            self.assertEqual(store._setting("pdks_records", {}), {"2026-01": changed})
                        dialog.locator("#pdks-refresh").click()
                        dialog.get_by_text("changed.csv", exact=False).wait_for()
                        dialog.locator("#pdks-clear").click()
                        dialog.get_by_text("Bu ay için PDKS verisi yok.", exact=False).wait_for()
                        with Store(path) as store:
                            self.assertEqual(store._setting("pdks_records", {}), {})
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_manager_summary_identifies_warning_severity_without_color(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        def inject_warnings(route):
                            response = route.fetch()
                            data = response.json()
                            data["warnings"] = {"total": 2, "counts": {"error": 1, "warning": 1}, "items": [
                                {"severity": "error", "name": "Bir", "date": "", "message": "<hata>"},
                                {"severity": "warning", "name": "İki", "date": "", "message": "Kontrol edin"},
                            ]}
                            route.fulfill(response=response, json=data)
                        page.route("**/api/analytics?*", inject_warnings)
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openManagerSummary === 'function'")
                        page.evaluate("() => { openManagerSummary(); }")
                        dialog = page.locator("#manager-summary-dialog")
                        dialog.get_by_text("Hata:", exact=True).wait_for()
                        self.assertEqual(dialog.get_by_text("Uyarı:", exact=True).count(), 1)
                        self.assertIn("<hata>", dialog.inner_text())
                        self.assertEqual(dialog.locator("hata").count(), 0)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_excel_export_rejects_overlapping_requests_and_unlocks(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        export = source[source.index("let excelExportInProgress = false;"):source.index("\nfunction outputAddress(", source.index("async function downloadExcel("))]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="schedule-export-location"></div><div id="attendance-export-location"></div>')
                page.add_script_tag(content="""
                  const state = {scheduleMonth:"2026-10", attendanceMonth:"2026-10",
                    scheduleDirty:false, attendanceDirty:false, weekIndex:0};
                  const el = selector => document.querySelector(selector);
                  let environments=0, saves=0, deferred=[], wait=true, mode="success", notices=[];
                  let browserMode=false, pickers=0, releasePicker;
                  const toast = message => notices.push(message);
                  window.showSaveFilePicker = async () => {
                    pickers++;
                    await new Promise(resolve => { releasePicker=resolve; });
                    return {name:"synthetic.xlsx", createWritable:async () => ({write:async () => {}, close:async () => {}})};
                  };
                  window.fetch = async () => new Response(new Blob(["synthetic"]));
                  const request = async path => {
                    if (path === "/api/environment") {
                      environments++;
                      if (wait) return await new Promise(resolve => deferred.push(resolve));
                      return {desktop:!browserMode};
                    }
                    if (path.startsWith("/api/export-name")) return {filename:"synthetic.xlsx"};
                    saves++;
                    if (mode === "error") throw new Error("İşlem gerçekleşmiş olabilir; tekrar denemeden önce dosyayı kontrol edin.");
                    return mode === "cancel" ? {cancelled:true} : {cancelled:false, path:"synthetic.xlsx"};
                  };
                """ + export)
                result = page.evaluate("""async () => {
                  const first = downloadExcel("schedule");
                  const second = downloadExcel("attendance");
                  await Promise.resolve();
                  const pendingEnvironments = environments;
                  deferred.forEach(resolve => resolve({desktop:true}));
                  const initial = await Promise.all([first, second]);
                  wait=false;
                  mode="error"; const failed = await downloadExcel("schedule");
                  const failureText=document.querySelector("#schedule-export-location").textContent;
                  mode="cancel"; const cancelled = await downloadExcel("schedule");
                  mode="success"; const retried = await downloadExcel("schedule");
                  browserMode=true;
                  const browserFirst=downloadExcel("schedule");
                  const deadline=Date.now()+2000;
                  while (!releasePicker) {
                    if (Date.now() > deadline) throw new Error("Dosya seçimi açılmadı");
                    await new Promise(resolve => setTimeout(resolve, 0));
                  }
                  const browserSecond=await downloadExcel("attendance");
                  releasePicker();
                  const browserSaved=await browserFirst;
                  return {pendingEnvironments, saves, initial, failed, failureText, cancelled, retried, notices, pickers, browserSecond, browserSaved};
                }""")
                self.assertEqual(result["pendingEnvironments"], 1)
                self.assertEqual(result["initial"], [True, False])
                self.assertEqual(result["saves"], 4)
                self.assertFalse(result["failed"])
                self.assertIn("doğrulanamadı", result["failureText"])
                self.assertIn("gerçekleşmiş olabilir", result["failureText"])
                self.assertNotIn("kaydedilemedi", result["failureText"])
                self.assertFalse(result["cancelled"])
                self.assertTrue(result["retried"])
                self.assertEqual(result["pickers"], 1)
                self.assertFalse(result["browserSecond"])
                self.assertTrue(result["browserSaved"])
                self.assertTrue(any("devam ediyor" in notice for notice in result["notices"]))
            finally:
                browser.close()

    def test_report_exports_reject_same_request_and_release_on_all_outcomes(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        export = source[source.index("const reportExportsInProgress = new Set();"):source.index("\nfunction openReportsDialog()")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  let desktop = true, mode = "wait", pending = [], saves = 0, downloads = 0, picker = null;
                  const toast = () => {};
                  const request = async (path) => {
                    if (path === "/api/environment") return {desktop};
                    if (!desktop) { downloads++; return new Blob(["report"]); }
                    saves++;
                    if (mode === "wait") return await new Promise(resolve => pending.push(resolve));
                    if (mode === "error") throw new Error("sentetik hata");
                    return {cancelled:mode === "cancel", path:"sentetik.pdf"};
                  };
                  const saveFormBlob = async () => {
                    if (mode === "wait") return await new Promise(resolve => { picker = resolve; });
                    if (mode === "cancel") throw new DOMException("cancelled", "AbortError");
                    if (mode === "error") throw new Error("sentetik hata");
                    return "sentetik.pdf";
                  };
                """ + export)
                result = page.evaluate("""async () => {
                  const a = "/api/reports/a?month=2026-10", b = "/api/reports/b?month=2026-10";
                  const first = saveReportFile(a, "pdf", "a.pdf");
                  const duplicate = await saveReportFile(a, "pdf", "a.pdf").then(() => "", e => e.message);
                  const other = saveReportFile(b, "pdf", "b.pdf");
                  const deadline = Date.now() + 3000;
                  while (pending.length < 2) {
                    if (Date.now() > deadline) throw new Error("Farklı rapor kaydı başlamadı");
                    await new Promise(resolve => setTimeout(resolve, 0));
                  }
                  pending.forEach(resolve => resolve({cancelled:false, path:"sentetik.pdf"}));
                  const initial = await Promise.all([first, other]);
                  mode="error"; const failed = await saveReportFile(a, "pdf", "a.pdf").then(() => "", e => e.message);
                  mode="cancel"; const cancelled = await saveReportFile(a, "pdf", "a.pdf");
                  mode="success"; const retried = await saveReportFile(a, "pdf", "a.pdf");
                  desktop=false; mode="wait";
                  const browserFirst = saveReportFile(a, "pdf", "a.pdf");
                  const pickerDeadline = Date.now() + 3000;
                  while (!picker) {
                    if (Date.now() > pickerDeadline) throw new Error("Dosya seçimi açılmadı");
                    await new Promise(resolve => setTimeout(resolve, 0));
                  }
                  const browserDuplicate = await saveReportFile(a, "pdf", "a.pdf").then(() => "", e => e.message);
                  picker("sentetik.pdf");
                  const browserSaved = await browserFirst;
                  mode="cancel"; const browserCancelled = await saveReportFile(a, "pdf", "a.pdf");
                  mode="error"; const browserError = await saveReportFile(a, "pdf", "a.pdf").then(() => "", e => e.message);
                  mode="success"; const browserRetried = await saveReportFile(a, "pdf", "a.pdf");
                  return {duplicate, initial, failed, cancelled, retried, saves, downloads, browserDuplicate,
                    browserSaved, browserCancelled, browserError, browserRetried};
                }""")
                self.assertIn("devam ediyor", result["duplicate"])
                self.assertEqual(result["initial"], [True, True])
                self.assertEqual(result["failed"], "sentetik hata")
                self.assertFalse(result["cancelled"])
                self.assertTrue(result["retried"])
                self.assertEqual(result["saves"], 5)
                self.assertEqual(result["downloads"], 4)
                self.assertIn("devam ediyor", result["browserDuplicate"])
                self.assertTrue(result["browserSaved"])
                self.assertFalse(result["browserCancelled"])
                self.assertEqual(result["browserError"], "sentetik hata")
                self.assertTrue(result["browserRetried"])
            finally:
                browser.close()

    def test_report_and_month_close_share_export_protection(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof loadAttendance === 'function'")
                        page.evaluate("() => loadAttendance()")
                        result = page.evaluate("""async () => {
                          const oldFetch = window.fetch;
                          let saves = 0, release;
                          window.fetch = async (path, options) => {
                            if (path === "/api/environment")
                              return new Response(JSON.stringify({desktop:true}), {headers:{"Content-Type":"application/json"}});
                            if (String(path).startsWith("/api/reports/payroll?") && options?.method === "POST") {
                              saves++;
                              await new Promise(resolve => { release = resolve; });
                              return new Response(JSON.stringify({cancelled:false, path:"synthetic.xlsx"}),
                                {headers:{"Content-Type":"application/json"}});
                            }
                            return oldFetch(path, options);
                          };
                          try {
                            openReportsDialog();
                            document.querySelector('[data-report-payroll="xlsx"]').click();
                            const deadline = Date.now() + 3000;
                            while (!release) {
                              if (Date.now() > deadline) throw new Error("Bordro kaydı başlamadı");
                              await new Promise(resolve => setTimeout(resolve, 0));
                            }
                            const second = await runMonthCloseStep("payroll").then(() => "", error => error.message);
                            release();
                            await new Promise(resolve => setTimeout(resolve, 0));
                            return {saves, second};
                          } finally { window.fetch = oldFetch; }
                        }""")
                        self.assertEqual(result["saves"], 1)
                        self.assertIn("devam ediyor", result["second"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_quick_entry_failure_reports_rejection_and_uncertain_commit(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && accessCanAdmin()")
                        result = page.evaluate("""async () => {
                          const original = window.fetch;
                          let mode = 'rejected';
                          let notice = '';
                          window.easyAssistant.reportError = message => { notice = message; };
                          window.fetch = async (...args) => {
                            if (args[0] !== '/api/quick-entries' || args[1]?.method !== 'PUT')
                              return original(...args);
                            if (mode === 'rejected')
                              return new Response(JSON.stringify({error:'Sentetik ret'}),
                                {status:400, headers:{'content-type':'application/json'}});
                            await original(...args);
                            return new Response('{', {headers:{'content-type':'application/json'}});
                          };
                          await togglePresetHidden('work-0700');
                          const rejected = notice;
                          const afterRejected = state.quickEntries.length;
                          mode = 'lost';
                          notice = '';
                          await togglePresetHidden('work-0700');
                          const lost = notice;
                          const afterLost = state.quickEntries.length;
                          window.fetch = original;
                          await loadQuickEntries();
                          const recovered = presetOverride('work-0700').hidden;
                          await togglePresetHidden('work-0700');
                          return {rejected, afterRejected, lost, afterLost,
                            recovered, afterSuccess:presetOverride('work-0700').hidden};
                        }""")
                        self.assertIn("Sentetik ret", result["rejected"])
                        self.assertEqual(result["afterRejected"], 0)
                        self.assertIn("işlem gerçekleşmiş olabilir", result["lost"])
                        self.assertEqual(result["afterLost"], 0)
                        self.assertTrue(result["recovered"])
                        self.assertFalse(result["afterSuccess"])
                        with Store(path) as store:
                            entries = store._setting("quick_entries", [])
                            self.assertFalse(next(item for item in entries if item["preset"] == "work-0700").get("hidden", False))
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_operations_write_response_uncertainty_excludes_read_only_previews(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        helper = source[source.index("  const request = async (path, options) => {"):source.index("  const field =", source.index("  const request = async (path, options) => {"))]
        workspace = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  let mode = '';
                  const wsActivity = {pending:0, timer:null};
                  const wsProgress = () => ({hidden:true});
                  const wsSavedPill = () => {};
                  window.fetch = async () => {
                    if (mode === 'network') throw new TypeError('bağlantı kesildi');
                    const status = mode === 'server' || mode === 'bad-server' ? 500 : mode === 'rejected' ? 400 : 200;
                    const body = mode === 'bad-server' || mode === 'bad-success' ? '{' : JSON.stringify({error:'hata'});
                    return new Response(body, {status, headers:{'content-type':'application/json'}});
                  };
                """ + wrapper + helper)
                result = page.evaluate("""async () => {
                  const errors = {};
                  for (const kind of ['network','server','bad-server','bad-success','rejected']) {
                    mode = kind;
                    errors[kind] = await request('/test', {method:'POST'}).catch(error => error.message);
                  }
                  mode = 'server';
                  errors.preview = await request('/test', {method:'POST', vpSuppressSaved:true}).catch(error => error.message);
                  errors.read = await request('/test').catch(error => error.message);
                  mode = 'network';
                  errors.previewNetwork = await request('/api/test', {method:'POST', vpSuppressSaved:true}).catch(error => error.message);
                  return errors;
                }""")
                for kind in ("network", "server", "bad-server", "bad-success"):
                    self.assertIn("İşlem gerçekleşmiş olabilir", result[kind])
                for kind in ("rejected", "preview", "read", "previewNetwork"):
                    self.assertNotIn("İşlem gerçekleşmiş olabilir", result[kind])
                self.assertEqual(result["rejected"], "hata")
            finally:
                browser.close()

    def test_shared_request_read_only_preview_failure_is_not_a_write_warning(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        helper = source[source.index("async function request(path, options = {})"):source.index("function errorCorrection(message)")]
        workspace = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  let mode = '';
                  const wsActivity = {pending:0, timer:null};
                  const wsProgress = () => ({hidden:true});
                  const wsSavedPill = () => {};
                  const errorCorrection = () => '';
                  window.fetch = async () => {
                    if (mode === 'network') throw new TypeError('bağlantı kesildi');
                    const status = mode === 'server' || mode === 'bad-server' ? 500 : 200;
                    const body = mode.startsWith('bad-') ? '{' : JSON.stringify({error:'hata'});
                    return new Response(body, {status, headers:{'content-type':'application/json'}});
                  };
                """ + wrapper + helper)
                result = page.evaluate("""async () => {
                  const errors = {};
                  for (const kind of ['network','server','bad-server','bad-success']) {
                    mode = kind;
                    errors[kind] = await request('/api/test', {method:'POST'}).catch(error => error.message);
                    errors[kind + 'Preview'] = await request('/api/test', {method:'POST', vpPreview:true}).catch(error => error.message);
                  }
                  return errors;
                }""")
                for kind in ("network", "server", "bad-server", "bad-success"):
                    self.assertIn("gerçekleşmiş olabilir", result[kind].lower())
                    self.assertNotIn("gerçekleşmiş olabilir", result[kind + "Preview"].lower())
                    self.assertTrue(result[kind + "Preview"])
            finally:
                browser.close()

    def test_retention_preview_server_error_does_not_claim_a_write(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader')")
                        page.route("**/api/backup-retention-preview", lambda route: route.fulfill(
                            status=503, content_type="application/json", body='{"error":"Önizleme alınamadı"}'))
                        page.evaluate("""async () => {
                          await previewBackupTiers({preventDefault(){}, currentTarget:document.querySelector('#backup-tier-preview-form')});
                        }""")
                        message = page.locator("#backup-tier-preview-result").inner_text()
                        self.assertIn("Önizleme alınamadı", message)
                        self.assertNotIn("gerçekleşmiş olabilir", message.lower())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_shared_request_warns_after_report_was_saved_but_response_is_malformed(self):
        import custom_reports
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && accessCanAdmin()")
                        message = page.evaluate("""async () => {
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (args[0] === '/api/custom-reports' && args[1]?.method === 'POST')
                              return new Response('{', {headers:{'content-type':'application/json'}});
                            return response;
                          };
                          try {
                            await request('/api/custom-reports', {method:'POST',
                              body:JSON.stringify({name:'Sentetik rapor', fields:['name'], active_only:true})});
                            return 'unexpected success';
                          } catch (error) { return error.message; }
                        }""")
                        self.assertIn("işlem gerçekleşmiş olabilir", message)
                        self.assertIn("ilgili kaydı kontrol edin", message)
                        with Store(path) as store:
                            self.assertEqual([item["name"] for item in custom_reports.definitions(store)],
                                             ["Sentetik rapor"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_document_write_response_loss_after_real_commit_is_uncertain(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.documentWorkflows")
                        page.evaluate("""() => {
                          window.documentFailure = '';
                          window.easyAssistant.reportError = message => { window.documentFailure = message; };
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (String(args[0]).endsWith('/retention') && args[1]?.method === 'PUT')
                              return new Response('{', {headers:{'content-type':'application/json'}});
                            return response;
                          };
                          documentWorkflows.openCenter();
                        }""")
                        page.locator("#easy-retention-days").fill("365")
                        page.locator("[data-save-retention]").click()
                        page.wait_for_function("window.documentFailure !== ''")
                        self.assertIn("işlem gerçekleşmiş olabilir", page.evaluate("window.documentFailure"))
                        with Store(path) as store:
                            self.assertEqual(store.connection.execute(
                                "SELECT retention_days FROM workflow_retention_policy WHERE id=1"
                            ).fetchone()[0], 365)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_document_write_waits_for_body_and_reports_ambiguous_result(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        helper = source[source.index("  async function api("):source.index("  async function apiProgress(")]
        workspace = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  let saved = 0, streamController, mode = 'stream';
                  const wsActivity = {pending:0, timer:null};
                  const wsProgress = () => ({hidden:true});
                  const wsSavedPill = () => saved++;
                  window.fetch = async () => {
                    if (mode === 'network') throw new TypeError('bağlantı kesildi');
                    if (mode === 'stream') return new Response(new ReadableStream({
                      start(controller) { streamController = controller; }
                    }), {headers:{'content-type':'application/json'}});
                    const status = mode === 'rejected' ? 400 : mode === 'server' ? 500 : 200;
                    const body = mode === 'invalid' ? '[]' : JSON.stringify({error:'hata'});
                    return new Response(body, {status, headers:{'content-type':'application/json'}});
                  };
                """ + wrapper + helper)
                result = page.evaluate("""async () => {
                  const pending = api('/api/test', {method:'PUT'});
                  while (!streamController) await new Promise(resolve => setTimeout(resolve, 0));
                  const during = saved;
                  streamController.enqueue(new TextEncoder().encode('{"ok":true}'));
                  streamController.close();
                  const success = await pending;
                  const after = saved, errors = {};
                  for (const kind of ['network','invalid','server','rejected']) {
                    mode = kind;
                    errors[kind] = await api('/api/test', {method:'POST'}).catch(error => error.message);
                  }
                  return {during, after, final:saved, success, errors};
                }""")
                self.assertEqual((result["during"], result["after"], result["final"]), (0, 1, 1))
                self.assertTrue(result["success"]["ok"])
                for kind in ("network", "invalid", "server"):
                    self.assertIn("işlem gerçekleşmiş olabilir", result["errors"][kind])
                self.assertEqual(result["errors"]["rejected"], "hata")
            finally:
                browser.close()

    def test_person_deletion_uncertain_response_blocks_retry_with_real_server(self):
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            period = date.today().strftime("%Y-%m")
            with Store(path) as store:
                person = store.add_person("Silme Testi")
                entries = scheduling.normalize_schedule_entries(period, [{
                    "row_id": "test", "employee_id": person["id"], "section": "MARKET",
                    "days": {f"{period}-01": {"kind": "work", "start": "08:00", "end": "16:00"}},
                }], store.people())
                store.save_schedule_month(period, entries, "")
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && state.people.length > 0")
                        page.evaluate("""id => {
                          document.querySelector('#existing-person').value = String(id);
                          window.confirm = () => true;
                          window.deleteMessage = '';
                          toast = message => { window.deleteMessage = message; };
                          window.deleteRequests = [];
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (String(args[0]).endsWith('/delete')) {
                              const payload = JSON.parse(args[1].body);
                              deleteRequests.push({force:payload.force, awaitBody:args[1].vpAwaitResponseBody});
                              if (payload.force) return new Response('{', {status:200, headers:{'content-type':'application/json'}});
                            }
                            return response;
                          };
                        }""", person["id"])
                        page.evaluate("deleteSelectedPerson()")
                        self.assertEqual(page.evaluate("deleteRequests"), [
                            {"force": False, "awaitBody": True}, {"force": True, "awaitBody": True}])
                        self.assertIn("işlem gerçekleşmiş olabilir", page.evaluate("deleteMessage"))
                        self.assertTrue(page.locator("#delete-person").is_disabled())
                        self.assertTrue(page.evaluate("id => state.people.some(person => person.id === id)", person["id"]))
                        with Store(path) as store:
                            self.assertEqual(store.people(), [])
                            self.assertEqual(store.schedule_month(period)["entries"], [])
                        page.evaluate("deleteSelectedPerson()")
                        self.assertEqual(page.evaluate("deleteRequests.length"), 2)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_document_stream_waits_for_result_and_reports_uncertain_loss(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        helper = source[source.index("  async function apiProgress("):source.index("  function json(")]
        workspace = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  let saved = 0, streamController, progress = [];
                  const wsActivity = {pending:0, timer:null};
                  const wsProgress = () => ({hidden:true});
                  const wsSavedPill = () => saved++;
                  window.fetch = async () => new Response(new ReadableStream({
                    start(controller) { streamController = controller; }
                  }), {headers: {'content-type':'application/x-ndjson'}});
                """ + wrapper + helper)
                result = page.evaluate("""async () => {
                  const encoder = new TextEncoder();
                  const pending = apiProgress('/api/test', {}, (a,b) => progress.push([a,b]));
                  while (!streamController) await new Promise(resolve => setTimeout(resolve, 0));
                  streamController.enqueue(encoder.encode('{"type":"progress","completed":1,"total":1}\\n'));
                  await new Promise(resolve => setTimeout(resolve, 0));
                  const during = saved;
                  streamController.enqueue(encoder.encode('{"type":"result","result":{"documents":[{"id":"1","person_name":"Test","dates":["2026-10-01"],"filename":"a.docx","visibility_scope":"internal"}],"failures":[]}}\\n'));
                  streamController.close();
                  await pending;
                  const completed = saved;
                  streamController = null;
                  const broken = apiProgress('/api/test', {}, () => {}).catch(error => [error.resultUncertain,error.message]);
                  while (!streamController) await new Promise(resolve => setTimeout(resolve, 0));
                  streamController.enqueue(encoder.encode('{"type":"progress","completed":1,"total":1}\\n'));
                  streamController.error(new Error("kesildi"));
                  const failure = await broken;
                  window.fetch = async () => new Response('{"error":"sunucu hatası"}', {
                    status:500, headers:{'content-type':'application/json'}});
                  const serverFailure = await apiProgress('/api/test', {}, () => {}).catch(error => [error.resultUncertain,error.message]);
                  return [during, completed, saved, progress, failure, serverFailure];
                }""")
                self.assertEqual(result[:4], [0, 1, 1, [[1, 1]]])
                self.assertTrue(result[4][0])
                self.assertIn("taslaklar oluşmuş olabilir", result[4][1])
                self.assertTrue(result[5][0])
                self.assertIn("taslaklar oluşmuş olabilir", result[5][1])
            finally:
                browser.close()

    def test_document_download_reports_network_and_body_failures_without_retry(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        helper = source[source.index("  async function downloadResponse"):source.index("  async function download(path")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  let mode = "network", requests = 0;
                  window.fetch = async () => {
                    requests++;
                    if (mode === "network") throw new Error("wrapped transport failure", {
                      cause: new TypeError("connection lost")
                    });
                    if (mode === "body") return new Response(new ReadableStream({
                      start(controller) { controller.error(new TypeError("body stream lost")); }
                    }));
                    if (mode === "http") return new Response('{"error":"Sunucu dosyayı hazırlayamadı."}', {
                      status: 503, headers: {"content-type":"application/json"}
                    });
                    return new Response("synthetic document");
                  };
                """ + helper)
                result = page.evaluate("""async () => {
                  const network = await downloadResponse('/file').catch(error => error.message);
                  const afterNetwork = requests;
                  mode = "body";
                  const body = await downloadResponse('/file').catch(error => error.message);
                  mode = "http";
                  const http = await downloadResponse('/file').catch(error => error.message);
                  mode = "ok";
                  const success = await downloadResponse('/file');
                  return {network, afterNetwork, body, http, success: await success.blob.text(), requests};
                }""")
                self.assertIn("Bağlantıyı kontrol edip indirmeyi yeniden başlatın", result["network"])
                self.assertEqual(result["afterNetwork"], 1)
                self.assertIn("dosya kaydedilmedi", result["body"])
                self.assertIn("Sunucu dosyayı hazırlayamadı.", result["http"])
                self.assertEqual((result["success"], result["requests"]), ("synthetic document", 4))
            finally:
                browser.close()

    def test_excel_download_failure_does_not_open_destination_or_retry(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        start = source.index("let excelExportInProgress = false;")
        end = source.index("\nfunction outputAddress", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const state = {scheduleMonth: "2026-03", attendanceMonth: "2026-03",
                    scheduleDirty: false, attendanceDirty: false, weekIndex: 0};
                  const output = {textContent: "", title: ""};
                  const notices = [];
                  let mode = "network", requests = 0, opened = 0, writes = 0;
                  const el = () => output;
                  const toast = (message) => notices.push(message);
                  const request = async (path) => path === "/api/environment"
                    ? {desktop: false} : {filename: "synthetic.xlsx"};
                  window.confirm = () => true;
                  window.showSaveFilePicker = async () => ({
                    name: "synthetic.xlsx",
                    createWritable: async () => {
                      opened++;
                      return {write: async () => {writes++;}, close: async () => {}};
                    }
                  });
                  window.fetch = async () => {
                    requests++;
                    if (mode === "network") throw new Error("wrapped transport failure", {
                      cause: new TypeError("connection lost")
                    });
                    if (mode === "body") return new Response(new ReadableStream({
                      start(controller) { controller.error(new TypeError("body stream lost")); }
                    }));
                    return new Response("synthetic workbook");
                  };
                """ + source[start:end] + """
                  window.runExcelExport = () => downloadExcel("schedule");
                """)
                result = page.evaluate("""async () => {
                  mode = "network";
                  const networkSaved = await runExcelExport();
                  const network = {saved: networkSaved, message: output.textContent, requests, opened, writes};
                  mode = "body";
                  const bodySaved = await runExcelExport();
                  const body = {saved: bodySaved, message: output.textContent, requests, opened, writes};
                  mode = "success";
                  const successSaved = await runExcelExport();
                  return {network, body, success: {saved: successSaved, requests, opened, writes}};
                }""")
                self.assertFalse(result["network"]["saved"])
                self.assertIn("dosyası sunucudan indirilemedi", result["network"]["message"])
                self.assertEqual(result["network"]["opened"], 0)
                self.assertFalse(result["body"]["saved"])
                self.assertIn("Excel indirmesi yarıda kaldı", result["body"]["message"])
                self.assertEqual((result["body"]["requests"], result["body"]["opened"]), (2, 0))
                self.assertEqual(result["success"], {"saved": True, "requests": 3, "opened": 1, "writes": 1})
            finally:
                browser.close()

    def test_document_stream_loss_blocks_retry_after_form_rerender(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const state = {people:[{id:1,name:'Test'}], uiSettings:{}};
                  let requests = 0, errorMessage = '', releaseResponse;
                  window.easyAssistant = {reportError: message => {errorMessage = message;}};
                  window.fetch = async (path) => {
                    if (path.endsWith('/templates')) return new Response('{"forms":[]}', {headers:{'content-type':'application/json'}});
                    if (path.endsWith('/documents/preview')) return new Response('{"html":"<p>Önizleme</p>","text":""}', {headers:{'content-type':'application/json'}});
                    requests++;
                    await new Promise(resolve => { releaseResponse = resolve; });
                    return new Response('{"type":"progress","completed":1,"total":1}\\n',
                      {headers:{'content-type':'application/x-ndjson'}});
                  };
                """ + source)
                page.evaluate("documentWorkflows.openSelection([{employee_id:1,date:'2026-10-01',code:'G'}], {editable:true})")
                page.locator("#easy-document-generate").click()
                page.wait_for_function("!!releaseResponse")
                page.locator("#easy-document-date").fill("2026-10-02")
                self.assertTrue(page.locator("#easy-document-generate").is_disabled())
                page.evaluate("releaseResponse()")
                page.wait_for_function("document.querySelector('#easy-documents-uncertain-review')")
                self.assertTrue(page.locator("#easy-document-generate").is_disabled())
                self.assertIn("taslaklar oluşmuş olabilir", page.evaluate("errorMessage"))
                page.locator("#easy-document-date").fill("2026-10-03")
                self.assertTrue(page.locator("#easy-document-generate").is_disabled())
                self.assertTrue(page.locator("#easy-documents-uncertain-review").is_visible())
                self.assertEqual(page.evaluate("requests"), 1)
            finally:
                browser.close()

    def test_document_stream_with_local_server_creates_one_draft(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                person = store.add_people(["Belge Testi"])[0]
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.documentWorkflows")
                        page.evaluate("""id => documentWorkflows.openSelection(
                          [{employee_id:id,date:'2026-10-01',code:'R'}])""", person["id"])
                        page.locator("#easy-document-generate").click()
                        page.wait_for_function("document.querySelector('#easy-document-generation-result').textContent.includes('1 başarılı')")
                        self.assertIn("0 başarısız", page.locator("#easy-document-generation-result").inner_text())
                        with Store(path) as store:
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM workflow_documents").fetchone()[0], 1)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_operations_request_waits_for_valid_response_before_saved_status(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  const request = async (path, options) => {"):source.index("  const field =")]
        workspace = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  let mode = "broken", saved = 0, reportMeta, lastOptions;
                  const wsActivity = {pending:0, timer:null};
                  const wsProgress = () => ({hidden:true});
                  const wsSavedPill = () => saved++;
                  window.fetch = async (path, options) => {
                    lastOptions = options;
                    return {ok:mode !== "http", status:400,
                      json: async () => { if (mode === "broken" || mode === "http") throw new TypeError("disconnected"); return {ok:true}; }};
                  };
                """ + wrapper + function)
                message = page.evaluate("request('/api/test', {method:'POST'}).catch(error => error.message)")
                self.assertIn("gerçekleşmiş olabilir", message)
                self.assertEqual(page.evaluate("saved"), 0)
                self.assertFalse(page.evaluate("'vpAwaitResponseBody' in lastOptions"))
                message = page.evaluate("request('/api/test').catch(error => error.message)")
                self.assertIn("okunamadı", message)
                self.assertNotIn("gerçekleşmiş", message)
                page.evaluate("mode='http'")
                self.assertIn("400", page.evaluate("request('/api/test', {method:'POST'}).catch(error => error.message)"))
                page.evaluate("mode='success'")
                page.evaluate("request('/api/test', {method:'POST'})")
                self.assertEqual(page.evaluate("saved"), 1)
                page.evaluate("request('/api/test', {method:'POST', vpSuppressSaved:true})")
                self.assertEqual(page.evaluate("saved"), 1)
            finally:
                browser.close()

    def test_cost_pagination_with_local_server_keeps_form_data(self):
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            period = date.today().strftime("%Y-%m")
            scenario = json.dumps({"rates": {}, "hours_per_month": 225,
                                   "overtime_multiplier": 1.5, "holiday_multiplier": 2})
            with Store(path) as store:
                person = store.add_person("Ücret Testi")
                entries = scheduling.normalize_schedule_entries(period, [{
                    "row_id": "wage", "employee_id": person["id"], "section": "MARKET",
                    "days": {f"{period}-01": {"kind": "work", "start": "08:00", "end": "16:00"}},
                }], store.people())
                store.save_schedule_month(period, entries, "")
                with store.connection:
                    store.connection.executemany(
                        "INSERT INTO operations_cost_scenarios(id,month,name,payload,created_at) VALUES (?,?,?,?,?)",
                        [(f"scenario-{i:02}", period, f"Senaryo {i}", scenario,
                          "2026-11-01T10:00:00+00:00") for i in range(22)],
                    )
                history = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1200, "height": 800})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("window.operationsTools.open('cost')")
                        page.wait_for_selector("[data-ops-cost]")
                        page.locator('[data-ops-cost] [name="hours_per_month"]').fill("225")
                        page.locator('[data-ops-cost] [name="overtime_multiplier"]').fill("1.5")
                        page.locator('[data-ops-cost] [name="holiday_multiplier"]').fill("2")
                        page.locator(f'[data-cost-basis="{person["id"]}"]').select_option("hourly")
                        page.locator(f'[data-cost-rate="{person["id"]}"]').fill("100")
                        page.locator('[data-budget-preview] [name="comparison_budget"]').fill("700")
                        page.locator("[data-budget-compare]").click()
                        page.wait_for_function("document.querySelector('[data-cost-result]').textContent.includes('Tahmin bütçeyi aşıyor')")
                        self.assertIn("fiili maliyet, bordro veya yasal uygunluk değildir", page.locator("[data-cost-result]").inner_text())
                        page.locator(f'[data-cost-rate="{person["id"]}"]').fill("")
                        self.assertEqual(page.locator("[data-cost-result]").inner_text(), "")
                        page.locator("[data-budget-compare]").click()
                        page.wait_for_function("document.querySelector('[data-cost-result]').textContent.includes('bütçe farkı hesaplanmadı')")
                        self.assertNotIn("Tahmin bütçenin altında", page.locator("[data-cost-result]").inner_text())
                        page.locator(f'[data-cost-rate="{person["id"]}"]').fill("100")
                        page.evaluate("""() => {
                          const original = window.fetch;
                          window.originalBudgetFetch = original;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (args[1]?.vpSuppressSaved) await new Promise(resolve => { window.releaseBudget = resolve; });
                            return response;
                          };
                        }""")
                        page.locator("[data-budget-compare]").click()
                        page.wait_for_function("!!window.releaseBudget")
                        page.locator('[data-budget-preview] [name="comparison_budget"]').fill("-1")
                        page.evaluate("window.releaseBudget()")
                        page.wait_for_function("!document.querySelector('[data-budget-compare]').disabled")
                        self.assertEqual(page.locator("[data-cost-result]").inner_text(), "")
                        page.evaluate("() => { window.fetch = window.originalBudgetFetch; }")
                        page.locator('[data-ops-cost] [name="change_percent"]').fill("10")
                        page.locator("[data-wage-compare]").click()
                        page.wait_for_function("document.querySelector('[data-cost-result]').textContent.includes('Değişen tahmin:')")
                        self.assertIn("ücretler ve kayıtlar değiştirilmez", page.locator("[data-cost-result]").inner_text())
                        with Store(path) as store:
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM operations_cost_scenarios").fetchone()[0], 22)
                        page.locator('[data-ops-cost] [name="change_percent"]').fill("20")
                        self.assertEqual(page.locator("[data-cost-result]").inner_text(), "")
                        page.evaluate("""() => {
                          const original = window.fetch;
                          window.originalWageFetch = original;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (args[1]?.vpSuppressSaved) await new Promise(resolve => { window.releaseWage = resolve; });
                            return response;
                          };
                        }""")
                        page.locator("[data-wage-compare]").click()
                        page.wait_for_function("!!window.releaseWage")
                        page.locator('[data-ops-cost] [name="change_percent"]').fill("15")
                        page.evaluate("window.releaseWage()")
                        page.wait_for_function("!document.querySelector('[data-wage-compare]').disabled")
                        self.assertEqual(page.locator("[data-cost-result]").inner_text(), "")
                        self.assertEqual(page.locator("[data-ops-cost]").get_attribute("data-dirty"), "true")
                        page.evaluate("""() => { window.fetch = window.originalWageFetch; }""")
                        page.locator('[data-ops-cost] button[type="submit"]').click()
                        page.wait_for_function("document.querySelector('[data-cost-result]').textContent.includes('Toplam:')")
                        page.locator('[data-cost-page="next"]').click()
                        page.wait_for_function("document.querySelector('[data-cost-scenarios]').textContent.includes('Sayfa 2')")
                        self.assertEqual(page.locator('[data-ops-cost] [name="hours_per_month"]').input_value(), "225")
                        self.assertTrue(page.locator('[data-cost-page="next"]').is_disabled())
                        page.locator('[data-cost-compare="scenario-00"]').click()
                        page.wait_for_function("document.querySelector('[data-cost-result]').textContent.includes('Senaryo 0')")
                        self.assertIn("fark:", page.locator("[data-cost-result]").inner_text())
                        page.set_viewport_size({"width": 390, "height": 844})
                        page.locator('[data-cost-page="previous"]').click()
                        page.wait_for_function("document.querySelector('[data-cost-scenarios]').textContent.includes('Sayfa 1')")
                        self.assertEqual(page.locator('[data-ops-cost] [name="hours_per_month"]').input_value(), "225")
                        page.wait_for_load_state("networkidle")
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_cost_scenario_paging_preserves_inputs_and_recovers_from_failure(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  async function renderCost("):source.index("  async function renderLifecycle(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<main id="content"></main>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const fmt = value => String(value);
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const table = (headers, rows, empty) => rows.length
                    ? `<table><tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table>` : empty;
                  const opsDate = value => esc(value);
                  let month = "2026-11", requestSequence = 1, latestCost = null, fail = true, wait = false, release;
                  const dialog = {open:true}, messages = [];
                  const first = {scenarios:[{id:"first", name:"<ilk>", month, created_at:"2026-11-01"}], next_before:"first"};
                  const second = {scenarios:[{id:"second", name:"Son", month, created_at:"2026-10-01"}], next_before:null};
                  const loadData = async (content, sequence, path) => path === "/api/people" ? {people:[]} :
                    path.startsWith("/api/operations/cost") ? first : {rows:[]};
                  const toast = message => messages.push(message);
                  const operationsRun = (button, action) => action();
                  const request = async path => {
                    if (fail) throw new Error("Liste yenilenemedi");
                    if (wait) await new Promise(resolve => { release = resolve; });
                    return path.includes("before=first") ? second : first;
                  };
                """ + function)
                page.evaluate("renderCost(document.querySelector('#content'), 1)")
                page.locator('[data-ops-cost] [name="hours_per_month"]').fill("225")
                page.locator('[data-cost-page="next"]').click()
                page.wait_for_function("messages.length === 1")
                self.assertIn("Liste yenilenemedi", page.evaluate("messages[0]"))
                self.assertIn("<ilk>", page.locator("[data-cost-scenarios]").inner_text())
                self.assertEqual(page.locator("img").count(), 0)
                page.evaluate("fail=false; wait=true")
                page.locator('[data-cost-page="next"]').click()
                page.wait_for_function("typeof release === 'function'")
                self.assertTrue(page.locator('[data-cost-page="previous"]').is_disabled())
                self.assertTrue(page.locator('[data-cost-page="next"]').is_disabled())
                page.evaluate("wait=false; release()")
                page.wait_for_function("document.querySelector('[data-cost-scenarios]').textContent.includes('Sayfa 2')")
                self.assertEqual(page.locator('[data-ops-cost] [name="hours_per_month"]').input_value(), "225")
                self.assertTrue(page.locator('[data-cost-page="next"]').is_disabled())
                page.locator('[data-cost-page="previous"]').click()
                page.wait_for_function("document.querySelector('[data-cost-scenarios]').textContent.includes('Sayfa 1')")
                self.assertEqual(page.locator('[data-ops-cost] [name="hours_per_month"]').input_value(), "225")
            finally:
                browser.close()

    def test_cost_preview_and_named_scenario_have_distinct_saved_indicators(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  async function renderCost("):source.index("  async function renderLifecycle(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<main id="content"></main>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const fmt = value => String(value);
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const table = () => "";
                  const opsDate = value => value;
                  let month = "2026-11", requestSequence = 1, latestCost = null;
                  const dialog = {open:true}, requests = [];
                  const loadData = async (content, sequence, path) =>
                    path === "/api/people" ? {people:[]} :
                      path.startsWith("/api/operations/cost") ? {scenarios:[]} : {rows:[]};
                  const toast = () => {};
                  const renderTool = async () => {};
                  const operationsRun = (button, action) => action();
                  const request = async (path, options) => {
                    requests.push({suppress: options.vpSuppressSaved, payload: JSON.parse(options.body)});
                    const result = {notice:"Tahmin", totals:{total:0}, missing_rates:[], people:[]};
                    return options.vpSuppressSaved ? result : {scenario:"Deneme", result};
                  };
                """ + function)
                page.evaluate("renderCost(document.querySelector('#content'), 1)")
                for name, value in (("hours_per_month", "225"), ("overtime_multiplier", "1.5"), ("holiday_multiplier", "2")):
                    page.locator(f'[data-ops-cost] [name="{name}"]').fill(value)
                page.locator('[data-ops-cost] button[type="submit"]').click()
                page.wait_for_function("requests.length === 1")
                page.locator('[data-ops-cost] [name="scenario_name"]').fill("Deneme")
                page.locator('[data-ops-cost] button[type="submit"]').click()
                page.wait_for_function("requests.length === 2")
                self.assertEqual(page.evaluate("requests.map(item => item.suppress)"), [True, False])
                self.assertNotIn("scenario", page.evaluate("requests[0].payload"))
                self.assertEqual(page.evaluate("requests[1].payload.scenario.name"), "Deneme")
            finally:
                browser.close()

    def test_continuity_previews_do_not_claim_data_was_saved(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = source[source.index("(function wsWrapFetch()"):source.index("/* ---------- Kaldığı yerden")]
        source = (ROOT / "web" / "data-continuity.js").read_text(encoding="utf-8")
        helpers = source[source.index("  const uncertainty = "):source.index("  function show(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const API = "/api/continuity";
                  const wsActivity = {pending: 0, timer: null};
                  const wsProgress = () => ({hidden: false});
                  let saved = 0;
                  const wsSavedPill = () => saved++;
                  let broken = false, releaseBody, blocked = false;
                  window.fetch = async () => ({ok:true, json:async () => {
                    if (blocked) await new Promise(resolve => { releaseBody = resolve; });
                    if (broken) throw new TypeError("disconnected"); return {};
                  }});
                """ + wrapper + helpers)
                result = page.evaluate("""async () => {
                  await api('/pdks/preview', {}, true);
                  const preview = saved;
                  await api('/pdks/apply', {});
                  const applied = saved;
                  await databaseBackupRequest('/database-backup/preview', new Blob(['x']), 'test');
                  const backupPreview = saved;
                  await databaseBackupRequest('/database-backup/restore', new Blob(['x']), 'test', 'id', true);
                  const restored = saved;
                  broken = true;
                  const error = await databaseBackupRequest('/database-backup/restore', new Blob(['x']), 'test', 'id', true).catch(error => error.message);
                  const afterError = saved;
                  broken = false;
                  blocked = true;
                  const pending = databaseBackupRequest('/database-backup/restore', new Blob(['x']), 'test', 'id', true);
                  while (!releaseBody) await new Promise(resolve => setTimeout(resolve, 0));
                  const beforeBody = saved;
                  releaseBody();
                  await pending;
                  return [preview, applied, backupPreview, restored, afterError, error, beforeBody, saved];
                }""")
                self.assertEqual(result[:5], [0, 1, 1, 2, 2])
                self.assertIn("gerçekleşmiş olabilir", result[5])
                self.assertEqual(result[6:], [2, 3])
            finally:
                browser.close()

    def test_continuity_write_uncertainty_and_preview_rejection(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "data-continuity.js").read_text(encoding="utf-8")
        helpers = source[source.index("  const uncertainty = "):source.index("  function show(")]
        workspace = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const API = "/api/continuity";
                  const wsActivity = {pending:0, timer:null};
                  const wsProgress = () => ({hidden:true});
                  const wsSavedPill = () => {};
                  let mode = '';
                  window.fetch = async () => {
                    if (mode === 'network') throw new TypeError('bağlantı kesildi');
                    const status = mode === 'server' || mode === 'bad-server' ? 500 : mode === 'rejected' ? 400 : 200;
                    const body = mode === 'bad-server' || mode === 'bad-success' ? '{' : JSON.stringify({error:'hata'});
                    return new Response(body, {status, headers:{'content-type':'application/json'}});
                  };
                """ + wrapper + helpers)
                result = page.evaluate("""async () => {
                  const errors = {};
                  for (const kind of ['network','server','bad-server','bad-success','rejected']) {
                    mode = kind;
                    errors[kind] = await api('/migration/apply', {}).catch(error => error.message);
                  }
                  mode = 'server';
                  errors.preview = await api('/migration/preview', {}, true).catch(error => error.message);
                  errors.backup = await databaseBackupRequest('/database-backup/restore', new Blob(['x']), 'test').catch(error => error.message);
                  errors.backupPreview = await databaseBackupRequest('/database-backup/preview', new Blob(['x']), 'test').catch(error => error.message);
                  mode = 'network';
                  errors.previewNetwork = await api('/migration/preview', {}, true).catch(error => error.message);
                  errors.backupPreviewNetwork = await databaseBackupRequest('/database-backup/preview', new Blob(['x']), 'test').catch(error => error.message);
                  errors.selectionNetwork = await api('/pdks/selection-preview', {}, true).catch(error => error.message);
                  errors.matchingNetwork = await api('/package/matching', {}, true).catch(error => error.message);
                  mode = 'bad-success';
                  errors.previewBadBody = await api('/backup/preview', {}, true).catch(error => error.message);
                  mode = 'rejected';
                  errors.previewRejected = await api('/backup/preview', {}, true).catch(error => error.message);
                  return errors;
                }""")
                for kind in ("network", "server", "bad-server", "bad-success", "backup"):
                    self.assertIn("İşlem gerçekleşmiş olabilir", result[kind])
                for kind in ("rejected", "preview", "backupPreview", "previewNetwork", "backupPreviewNetwork"):
                    self.assertNotIn("İşlem gerçekleşmiş olabilir", result[kind])
                self.assertEqual(result["rejected"], "hata")
                for kind in ("preview", "backupPreview", "previewNetwork", "backupPreviewNetwork", "previewBadBody"):
                    self.assertIn("30 dakika", result[kind])
                self.assertIn("dosyayı yeniden okuyup", result["selectionNetwork"])
                self.assertNotIn("30 dakika", result["matchingNetwork"])
                self.assertEqual(result["previewRejected"], "hata")
            finally:
                browser.close()

    def test_pdks_selection_response_loss_discards_stale_preview(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                person = store.add_person("Deneme Personeli")
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.dataContinuity")
                        page.evaluate("window.dataContinuity.openPdks()")
                        page.locator("#continuity-pdks-month").fill("2025-01")
                        page.locator("#continuity-pdks-file").set_input_files({
                            "name": "test.csv", "mimeType": "text/csv",
                            "buffer": b"Personel;Tarih;Giris;Cikis\nCihaz;02.01.2025;08:00;16:00\nCihaz;02.01.2025;10:00;15:00\n",
                        })
                        page.locator("#continuity-pdks-read").click()
                        page.locator("[data-mapping]").select_option(str(person["id"]))
                        page.locator("#continuity-pdks-compare").click()
                        page.locator("[data-pdks-pair]").wait_for()
                        page.evaluate("""() => {
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (String(args[0]).endsWith('/pdks/selection-preview')) {
                              window.fetch = original;
                              throw new TypeError('simulated lost response');
                            }
                            return response;
                          };
                        }""")
                        page.locator("[data-pdks-pair]").select_option("1")
                        page.locator("#continuity-pdks-recalculate").click()
                        page.wait_for_function("""() => {
                          const status = document.querySelector('#data-continuity-dialog .continuity-status');
                          return status?.getAttribute('role') === 'alert' && status.textContent.includes('dosyayı yeniden okuyup');
                        }""")
                        self.assertEqual(page.locator("#continuity-pdks-save").count(), 0)
                        self.assertEqual(page.locator("#continuity-pdks-recalculate").count(), 0)
                        self.assertTrue(page.locator("#continuity-pdks-read").is_enabled())
                        with Store(path) as store:
                            self.assertEqual(store._setting("pdks_records", {}), {})
                            self.assertEqual(store.connection.execute(
                                "SELECT COUNT(*) FROM continuity_previews WHERE kind='pdks'"
                            ).fetchone()[0], 1)
                        page.locator("#continuity-pdks-read").click()
                        page.locator("[data-mapping]").select_option(str(person["id"]))
                        page.locator("#continuity-pdks-compare").click()
                        page.locator("[data-pdks-pair]").wait_for()
                        page.locator("[data-pdks-pair]").select_option("1")
                        page.locator("#continuity-pdks-recalculate").click()
                        page.locator("#continuity-pdks-save").wait_for()
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_saved_indicator_waits_for_shared_request_body(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        request = app[app.index("async function request("):app.index("function errorCorrection(")]
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = source[source.index("(function wsWrapFetch()"):source.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const wsActivity = {pending: 0, timer: null};
                  const wsProgress = () => ({hidden: false});
                  let saved = 0, failBody = true;
                  const wsSavedPill = () => saved++;
                  function errorCorrection() { return ''; }
                  window.fetch = async () => ({
                    ok: true, headers: {get: () => 'application/json'},
                    json: async () => { if (failBody) throw new TypeError('body interrupted'); return {}; }
                  });
                """ + wrapper + request)
                result = page.evaluate("""async () => {
                  let message = '';
                  try { await request('/api/test', {method:'POST'}); }
                  catch (error) { message = error.message; }
                  const afterFailure = saved;
                  failBody = false;
                  await request('/api/test', {method:'POST'});
                  const afterSuccess = saved;
                  await request('/api/backup-retention-preview', {method:'POST', vpSuppressSaved:true});
                  const afterPreview = saved;
                  await fetch('/api/direct', {method:'POST'});
                  return {message, afterFailure, afterSuccess, afterPreview, afterDirect:saved};
                }""")
                self.assertIn("işlem gerçekleşmiş olabilir", result["message"])
                self.assertEqual((result["afterFailure"], result["afterSuccess"], result["afterDirect"]), (0, 1, 2))
                self.assertEqual(result["afterPreview"], 1)
            finally:
                browser.close()

    def test_wrapped_fetch_warns_before_retrying_a_lost_write(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = source[source.index("(function wsWrapFetch()"):source.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const wsActivity = {pending: 0, timer: null};
                  const wsProgress = () => ({hidden: false});
                  const wsSavedPill = () => {};
                  window.fetch = async () => { throw new TypeError('network lost'); };
                """ + wrapper)
                messages = page.evaluate("""async () => {
                  async function run(method) {
                    try { await fetch('/api/example', {method}); return 'unexpected success'; }
                    catch (error) { return error.message; }
                  }
                  return [await run('POST'), await run('GET')];
                }""")
                self.assertIn("İşlem gerçekleşmiş olabilir", messages[0])
                self.assertIn("ilgili kaydı kontrol edin", messages[0])
                self.assertNotIn("İşlem gerçekleşmiş olabilir", messages[1])
            finally:
                browser.close()

    def test_write_response_loss_warns_without_hiding_http_or_read_errors(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        request = source[source.index("async function request("):source.index("function errorCorrection(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="function errorCorrection() { return ''; }\n" + request)
                result = page.evaluate("""async () => {
                  const results = [];
                  async function run(method, fetchImpl) {
                    window.fetch = fetchImpl;
                    try { await request('/test', {method}); return 'unexpected success'; }
                    catch (error) { return error.message; }
                  }
                  const lost = async () => { throw new TypeError('network lost'); };
                  const interruptedBody = async () => ({
                    headers: {get: () => 'application/json'}, ok: true,
                    json: async () => { throw new TypeError('body interrupted'); }
                  });
                  results.push(await run('POST', lost));
                  results.push(await run('PUT', interruptedBody));
                  results.push(await run('GET', lost));
                  results.push(await run('POST', async () => {
                    throw new DOMException('cancelled', 'AbortError');
                  }));
                  results.push(await run('POST', async () => ({
                    headers: {get: () => 'application/json'}, ok: false, status: 400,
                    json: async () => ({error:'Geçersiz kayıt'})
                  })));
                  return results;
                }""")
                for message in result[:2]:
                    self.assertIn("işlem gerçekleşmiş olabilir", message)
                    self.assertIn("ilgili kaydı kontrol edin", message)
                self.assertEqual(result[2:], ["network lost", "cancelled", "Geçersiz kayıt"])
            finally:
                browser.close()

    def test_shared_request_marks_malformed_and_server_error_writes_uncertain(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        request = source[source.index("async function request("):source.index("function errorCorrection(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="function errorCorrection() { return 'Tekrar deneyin'; }\n" + request)
                result = page.evaluate("""async () => {
                  async function run(method, body, status) {
                    window.fetch = async () => new Response(body, {
                      status, headers: {'content-type':'application/json'}
                    });
                    try { await request('/test', {method}); return 'unexpected success'; }
                    catch (error) { return error.message; }
                  }
                  return [
                    await run('POST', '{', 200),
                    await run('POST', '{"error":"Sunucu hatası","operation":"rapor oluşturma"}', 500),
                    await run('POST', '{', 500),
                    await run('POST', 'null', 500),
                    await run('POST', '{"error":"Geçersiz kayıt"}', 400),
                    await run('GET', '{"error":"Sunucu hatası"}', 500)
                  ];
                }""")
                for message in result[:4]:
                    self.assertIn("gerçekleşmiş olabilir", message)
                    self.assertIn("ilgili kaydı kontrol edin", message)
                    self.assertIn("Veri durumu doğrulanamadı", message)
                    self.assertNotIn("Tekrar deneyin", message)
                self.assertIn("İşlem: rapor oluşturma", result[1])
                self.assertIn("Geçersiz kayıt", result[4])
                self.assertNotIn("gerçekleşmiş olabilir", result[4])
                self.assertNotIn("gerçekleşmiş olabilir", result[5])
                statuses = page.evaluate("""async () => {
                  const found = [];
                  for (const status of [400, 409]) {
                    window.fetch = async () => new Response('{"error":"Hata"}', {
                      status, headers: {'content-type': 'application/json'}
                    });
                    try { await request('/test', {method: 'PUT'}); }
                    catch (error) { found.push(error.httpStatus); }
                  }
                  return found;
                }""")
                self.assertEqual(statuses, [400, 409])
            finally:
                browser.close()
