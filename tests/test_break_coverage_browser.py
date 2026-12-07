from pathlib import Path
import os
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class BreakCoverageBrowserTests(unittest.TestCase):
    def test_break_distribution_reorders_constrained_worker_on_real_server(self):
        from datetime import date
        import tempfile
        import threading
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        day = date.today().replace(day=1).isoformat()
        month = day[:7]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                people = store.add_people(["Ada Mola", "Bora Mola", "Cem Destek"])
                entries = scheduling.normalize_schedule_entries(month, [
                    {"row_id": f"worker-{person['id']}", "employee_id": person["id"], "section": "MARKET",
                     "days": {day: {"kind": "work", "start": "08:00", "end": end}}}
                    for person, end in zip(people, ("12:00", "09:30", "12:00"))
                ], store.people())
                store.save_schedule_month(month, entries, "")
                store.save_compliance_settings({"min_staffing_windows": [
                    {"section": "MARKET", "start": "09:00", "end": "10:00", "minimum": 1},
                ]})
                before = store.schedule_month(month)
                history = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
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
                        page.evaluate("operationsTools.open('activities')")
                        form = page.locator("[data-break-distribution]")
                        form.wait_for()
                        form.locator('[name="section"]').select_option(label="MARKET")
                        form.locator('[name="employee_ids"]').select_option([str(person["id"]) for person in people[:2]])
                        form.locator('[name="start"]').fill("09:00")
                        form.locator('[name="end"]').fill("10:00")
                        form.locator('[name="duration"]').fill("30")
                        form.locator("button").click()
                        result = page.locator("[data-break-distribution-result]")
                        result.get_by_text(f"Bora Mola · #{people[1]['id']}", exact=True).wait_for()
                        text = result.inner_text()
                        self.assertIn("09:30–10:00", text)
                        self.assertIn("09:00–09:30", text)
                        self.assertIn("09:30–10:00", result.locator("tr").filter(has_text="Ada Mola").inner_text())
                        self.assertIn("09:00–09:30", result.locator("tr").filter(has_text="Bora Mola").inner_text())
                        self.assertIn("tüm olasılıklar aranmaz", text)
                        self.assertTrue(form.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1"))
                    finally:
                        browser.close()
                with Store(path) as store:
                    self.assertEqual(store.schedule_month(month), before)
                    self.assertEqual(store._setting("shift_activities", {}), {})
                    self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_break_distribution_preview_displays_staggered_choices_without_writing(self):
        from datetime import date
        import tempfile
        import threading
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        day = date.today().replace(day=1).isoformat()
        month = day[:7]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                people = store.add_people(["Ada Mola", "Bora Mola"])
                entries = scheduling.normalize_schedule_entries(month, [
                    {"row_id": f"worker-{person['id']}", "employee_id": person["id"], "section": "MARKET",
                     "days": {day: {"kind": "work", "start": "08:00", "end": "12:00"}}}
                    for person in people
                ], store.people())
                store.save_schedule_month(month, entries, "")
                store.save_compliance_settings({"min_staffing_windows": [
                    {"section": "MARKET", "start": "09:00", "end": "10:00", "minimum": 1},
                ]})
                history = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1100, "height": 800})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("operationsTools.open('activities')")
                        form = page.locator("[data-break-distribution]")
                        form.wait_for()
                        day_input = page.locator("[data-activity-day]")
                        if day_input.input_value() != day:
                            day_input.fill(day)
                        form.locator('[name="section"]').select_option(label="MARKET")
                        form.locator('[name="employee_ids"]').select_option([str(person["id"]) for person in people])
                        form.locator('[name="start"]').fill("09:00")
                        form.locator('[name="end"]').fill("10:00")
                        form.locator('[name="duration"]').fill("30")
                        form.locator("button").click()
                        result = page.locator("[data-break-distribution-result]")
                        result.get_by_text(f"Ada Mola · #{people[0]['id']}", exact=True).wait_for()
                        self.assertIn("09:00–09:30", result.inner_text())
                        self.assertIn("09:30–10:00", result.inner_text())
                        self.assertIn("kayıt yapmaz", result.inner_text())
                        page.set_viewport_size({"width": 390, "height": 800})
                        self.assertTrue(form.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1"))
                        form.locator('[name="duration"]').fill("15")
                        self.assertEqual(result.inner_text(), "")
                        page.evaluate("""() => {
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (args[1]?.vpSuppressSaved) await new Promise(resolve => { window.releaseBreak = resolve; });
                            return response;
                          };
                        }""")
                        form.locator("button").click()
                        page.wait_for_function("!!window.releaseBreak")
                        form.locator('[name="duration"]').fill("20")
                        page.evaluate("window.releaseBreak()")
                        page.wait_for_function("!document.querySelector('[data-break-distribution] button').disabled")
                        self.assertEqual(result.inner_text(), "")
                        self.assertEqual(form.get_attribute("data-dirty"), "true")
                        with Store(path) as store:
                            self.assertEqual(store._setting("shift_activities", {}), {})
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_training_preview_local_server_reports_conflict_without_saving(self):
        from datetime import date
        import tempfile
        import threading
        import scheduling
        import task_points
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        day = date.today().replace(day=1).isoformat()
        month = day[:7]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                person = store.add_person("Eğitim Testi")
                entries = scheduling.normalize_schedule_entries(month, [{
                    "row_id": "test", "employee_id": person["id"], "section": "MARKET",
                    "days": {day: {"kind": "work", "start": "08:00", "end": "17:00"}},
                }], store.people())
                store.save_schedule_month(month, entries, "")
                point = task_points.create_point(store, "Kasa", "MARKET")
                task_points.assign(store, {"point_id": point["id"], "employee_id": person["id"], "date": day,
                    "start": "09:00", "end": "10:00", "revisions": task_points.list_day(store, day)["revisions"]})
                with store.connection:
                    store._write_setting("leave_requests", [
                        {"employee_id": person["id"], "start": day, "end": day, "code": "S", "status": "approved"}])
                history = store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1100, "height": 800})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("operationsTools.open('activities')")
                        month_input = page.locator("[data-ops-month]")
                        if month_input.input_value() != month:
                            month_input.fill(month)
                        page.locator("[data-training-preview]").wait_for()
                        day_input = page.locator("[data-activity-day]")
                        if day_input.input_value() != day:
                            day_input.fill(day)
                        form = page.locator("[data-training-preview]")
                        form.locator('[name="title"]').fill("Kasa eğitimi")
                        form.locator('[name="section"]').select_option(label="MARKET")
                        form.locator('[name="employee_id"]').select_option(str(person["id"]))
                        form.locator('[name="start"]').fill("09:15")
                        form.locator('[name="end"]').fill("09:30")
                        form.locator("button").click()
                        result = page.locator("[data-training-result]")
                        result.get_by_text("Kasa", exact=True).wait_for()
                        self.assertIn("eğitim veya mola kaydedilmez", result.inner_text())
                        self.assertIn("Onaylı izin talebi eğitim gününü kapsıyor", result.inner_text())
                        self.assertIn("kapsam doğrulanamadı", result.inner_text())
                        self.assertIn("Kasa / MARKET", result.inner_text())
                        self.assertIn("Mola veya eğitim nedeniyle boş", result.inner_text())
                        form.locator('[name="end"]').fill("09:45")
                        self.assertEqual(result.inner_text(), "")
                        page.evaluate("""() => {
                          const original = window.fetch;
                          window.fetch = async (...args) => {
                            const response = await original(...args);
                            if (args[1]?.vpSuppressSaved && !window.trainingSuppressedOnce) {
                              window.trainingSuppressedOnce = true;
                              await new Promise(resolve => { window.releaseTraining = resolve; });
                            }
                            return response;
                          };
                        }""")
                        form.locator("button").click()
                        page.wait_for_function("!!window.releaseTraining")
                        form.locator('[name="end"]').fill("09:50")
                        page.evaluate("window.releaseTraining()")
                        page.wait_for_function("!document.querySelector('[data-training-preview] button').disabled")
                        self.assertEqual(result.inner_text(), "")
                        self.assertEqual(form.get_attribute("data-dirty"), "true")
                        with Store(path) as store:
                            self.assertEqual(store._setting("shift_activities", {}), {})
                            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], history)
                        form.locator('[name="start"]').fill("09:15")
                        form.locator('[name="end"]').fill("09:30")
                        form.locator("button").click()
                        plan_button = page.locator("[data-training-plan-save]")
                        plan_button.wait_for()
                        page.on("dialog", lambda dialog: dialog.accept())
                        plan_button.click()
                        page.get_by_text("Planlandı", exact=True).wait_for()
                        self.assertIn("Kasa eğitimi", page.locator("[data-training-plans]").inner_text())
                        page.locator("[data-training-plan-cancel]").click()
                        page.get_by_text("İptal edildi", exact=True).wait_for()
                        with Store(path) as store:
                            plan = store.connection.execute(
                                "SELECT status,cancelled_at FROM operations_training_plans"
                            ).fetchone()
                            self.assertEqual(plan["status"], "cancelled")
                            self.assertTrue(plan["cancelled_at"])
                            self.assertEqual(store._setting("shift_activities", {}), {})
                            store.set_period_locked(month, True, "Sentetik test")
                        page.reload()
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("operationsTools.open('activities')")
                        locked_form = page.locator("[data-training-preview]")
                        locked_form.wait_for()
                        locked_form.locator('[name="title"]').fill("Kilitli dönem eğitimi")
                        locked_form.locator('[name="section"]').select_option(label="MARKET")
                        locked_form.locator('[name="employee_id"]').select_option(str(person["id"]))
                        locked_form.locator('[name="start"]').fill("09:15")
                        locked_form.locator('[name="end"]').fill("09:30")
                        locked_form.locator("button").click()
                        locked_result = page.locator("[data-training-result]")
                        locked_result.get_by_text("Dönem kilitli; eğitim planı kaydedilemez.").wait_for()
                        self.assertEqual(locked_result.locator("[data-training-plan-save]").count(), 0)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_optional_task_coverage_control_submits_boolean_and_disables_for_handover(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  async function renderActivities"):source.index("  function estimateSwapCost")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.set_content('<main id="content"></main>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const table = () => "";
                  const month = "2026-10"; let activityDate = "2026-10-01";
                  const model = {can_edit:true, locked:false, people:[{id:1,name:"Ada"},{id:2,name:"Bora"}],
                    sections:["MARKET"],items:[],findings:[],coverage_window_count:0,break_coverage:[]};
                  const loadData = async () => model;
                  let submitted = null;
                  const request = async (path, options) => { submitted = JSON.parse(options.body); };
                  const requestSequence = 1, dialog = {open:true};
                  const operationsRun = (button, fn) => fn();
                  const renderTool = () => {};
                  const toast = () => {};
                  const hasDirtyDraft = () => false;
                """ + function)
                page.evaluate("renderActivities(document.querySelector('#content'), 1)")
                form = page.locator("[data-activity-form]")
                checkbox = form.locator('[name="protect_task_coverage"]')
                self.assertFalse(checkbox.is_checked())
                self.assertIn("sonraki değişiklikler otomatik engellenmez", form.inner_text())
                form.locator('[name="employee_id"]').select_option("1")
                form.locator('[name="start"]').fill("09:00")
                form.locator('[name="end"]').fill("09:15")
                checkbox.check()
                form.locator('button[type="submit"]').click()
                page.wait_for_function("submitted !== null")
                self.assertIs(page.evaluate("submitted.protect_task_coverage"), True)
                form.locator('[name="kind"]').select_option("handover")
                self.assertTrue(checkbox.is_disabled())
                form.locator('[name="recipient_id"]').select_option("2")
                page.evaluate("submitted = null")
                form.locator('button[type="submit"]').click()
                page.wait_for_function("submitted !== null")
                self.assertIs(page.evaluate("submitted.protect_task_coverage"), False)
            finally:
                browser.close()

    def test_configured_coverage_and_missing_configuration_are_distinct(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  async function renderActivities"):source.index("  function estimateSwapCost")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.set_content('<main id="content"></main>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const table = (heads, rows, empty) => rows.length
                    ? `<table><thead><tr>${heads.map(h=>`<th>${h}</th>`).join("")}</tr></thead>
                       <tbody>${rows.map(row=>`<tr>${row.map(c=>`<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`
                    : `<p>${empty}</p>`;
                  const month = "2026-10"; let activityDate = "2026-10-01";
                  const model = {can_edit:false, locked:false, people:[], sections:[], items:[], findings:[],
                    coverage_window_count:1, break_coverage:[
                      {section:"<img src=x>",start:"09:00",end:"09:15",scheduled:2,on_break:1,available:1,minimum:2,status:"break_gap"},
                      {section:"MARKET",start:"10:00",end:"10:15",scheduled:1,on_break:1,available:0,minimum:2,status:"existing_gap"}
                    ], task_point_break_gaps:[
                      {section:"MARKET",point_name:"<img src=x>",start:"09:15",end:"09:30"}
                    ]};
                  const loadData = async () => model;
                """ + function)
                page.evaluate("renderActivities(document.querySelector('#content'), 1)")
                text = page.locator("main").inner_text()
                self.assertIn("Mola sırasında eksik", text)
                self.assertIn("Mola öncesinde de eksik", text)
                self.assertIn("Görev noktasında moladan kaynaklı boşluklar", text)
                self.assertIn("09:15–09:30", text)
                self.assertIn("<img src=x>", text)
                self.assertEqual(page.locator("img").count(), 0)
                page.evaluate("model.break_coverage=[]; model.coverage_window_count=0; renderActivities(document.querySelector('#content'), 1)")
                self.assertIn("kapsam değerlendirilemedi", page.locator("main").inner_text())
                page.evaluate("model.coverage_window_count=1; renderActivities(document.querySelector('#content'), 1)")
                self.assertIn("Ayarlı kadro aralığında kayıtlı mola yok", page.locator("main").inner_text())
            finally:
                browser.close()
