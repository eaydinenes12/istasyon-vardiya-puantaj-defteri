from pathlib import Path
from datetime import date
import os
import tempfile
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class TaskPointsBrowserTests(unittest.TestCase):
    def test_rotation_preview_with_local_server(self):
        from server import create_server
        from storage import Store
        import scheduling

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            period = date.today().strftime("%Y-%m")
            day = f"{period}-01"
            with Store(path) as store:
                person = store.add_person("Deneme Personeli")["id"]
                store.save_employee_profile(person, {"skills": ["Kasa", "Reyon"]})
                entries = scheduling.normalize_schedule_entries(period, [{
                    "row_id": "rotation-person", "employee_id": person, "section": "MARKET",
                    "days": {day: {"kind": "work", "start": "08:00", "end": "17:00"}},
                }], store.people())
                store.save_schedule_month(period, entries, "")
                import task_points
                first = task_points.create_point(store, "Kasa", "MARKET")["id"]
                second = task_points.create_point(store, "Reyon", "MARKET")["id"]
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
                        page.evaluate("window.operationsTools.open('taskPoints')")
                        form = page.locator("[data-task-rotation]")
                        form.locator('[name="first_id"]').select_option(first)
                        form.locator('[name="second_id"]').select_option(second)
                        form.locator('[name="first_skill"]').fill("Kasa")
                        form.locator('[name="second_skill"]').fill("Reyon")
                        form.locator('[name="start"]').fill("08:00")
                        form.locator('[name="switch"]').fill("12:00")
                        form.locator('[name="end"]').fill("17:00")
                        form.locator("button").click()
                        page.wait_for_function("document.querySelector('[data-task-rotation-result]').textContent.includes('Kasa 08:00–12:00')")
                        self.assertIn("Reyon 12:00–17:00", page.locator("[data-task-rotation-result]").inner_text())
                        page.set_viewport_size({"width": 390, "height": 844})
                        form.locator('[name="second_skill"]').fill("Eksik")
                        form.locator("button").click()
                        page.wait_for_function("document.querySelector('[data-task-rotation-result]').textContent.includes('yetkinliği kayıtlı değil')")
                        self.assertEqual(page.locator("[data-task-rotation-apply]").count(), 0)
                        form.locator('[name="second_skill"]').fill("Reyon")
                        form.locator("button").click()
                        page.wait_for_selector("[data-task-rotation-apply]")
                        page.once("dialog", lambda prompt: prompt.accept())
                        page.locator("[data-task-rotation-apply]").click()
                        page.wait_for_function("document.querySelectorAll('[data-task-cancel]').length === 2")
                        outage = page.locator("[data-task-outage]")
                        outage.locator('[name="point_id"]').select_option(first)
                        outage.locator('[name="start"]').fill("09:00")
                        outage.locator('[name="end"]').fill("10:00")
                        outage.locator('[name="reason"]').fill("Deneme bakım kaydı")
                        page.once("dialog", lambda prompt: prompt.accept())
                        outage.locator('button[type="submit"]').click()
                        page.wait_for_selector("[data-task-outage-cancel]")
                        self.assertIn("Deneme bakım kaydı", page.locator("[data-ops-content]").inner_text())
                        page.once("dialog", lambda prompt: prompt.accept())
                        page.locator("[data-task-outage-cancel]").click()
                        page.wait_for_function("document.querySelector('[data-task-outage-cancel]') === null")
                        page.wait_for_load_state("networkidle")
                    finally:
                        browser.close()
                with Store(path) as store:
                    items = task_points.list_day(store, day)["items"]
                    self.assertEqual([(item["point_id"], item["start"], item["end"]) for item in items], [
                        (first, "08:00", "12:00"), (second, "12:00", "17:00"),
                    ])
                    self.assertEqual(store.connection.execute(
                        "SELECT COUNT(*) FROM change_history WHERE action='schedule.task_point.rotation_assign'"
                    ).fetchone()[0], 1)
                    self.assertEqual(store._setting(task_points.OUTAGES_KEY, [])[0]["status"], "cancelled")
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_assignment_escaping_draft_and_request_freeze(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  async function renderTaskPoints"):source.index("  function estimateSwapCost")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.set_content('<main id="content"></main>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const table = (headers, rows, empty) => rows.length
                    ? `<table><tbody>${rows.map(row => `<tr>${row.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table>`
                    : `<p>${esc(empty)}</p>`;
                  let month = "2026-10", taskPointDate = "", requestSequence = 1, refreshes = 0, allow = false, finish;
                  const dialog = {open:true}, requests = [], messages = [];
                  const toast = message => messages.push(message);
                  const renderTool = () => { refreshes++; };
                  const loadData = async () => ({sections:["MARKET"], locked:false,
                    points:[{id:"aaaaaaaaaaaaaaaaaaaaaaaa",section:"MARKET",name:"<img src=x>"},
                            {id:"cccccccccccccccccccccccc",section:"MARKET",name:"Reyon"}],
                    people:[{id:1,name:"Ada",active:true}], items:[{
                      id:"bbbbbbbbbbbbbbbbbbbbbbbb",start:"09:00",end:"10:00",section:"MARKET",
                      point_name:"<img src=x>",employee_name:"Ada",status:"assigned",reasons:[]
                    }], outages:[], revisions:{"2026-10":"rev1"}});
                  window.confirm = () => allow;
                  async function request(path, options) {
                    const payload = JSON.parse(options.body);
                    if (["coverage", "equipment-outage", "rotation-preview"].includes(payload.action) && !options.vpSuppressSaved)
                      throw Error("Önizleme kaydedildi olarak gösterildi");
                    requests.push(payload);
                    if (payload.action === "coverage") return {
                      point:{section:"MARKET",name:"<img src=x>"},start:"09:00",end:"10:00",
                      rows:[{start:"09:00",end:"10:00",scheduled:1,on_break:1,available:0,status:"break_gap"}]
                    };
                    if (payload.action === "equipment-outage") return {
                      point:{section:"MARKET",name:"<img src=x>"},start:"09:00",end:"10:00",
                      affected:[{start:"09:00",end:"10:00",employee_name:"<img src=x>",reasons:["<b>uyarı</b>"]}]
                    };
                    if (payload.action === "rotation-preview") {
                      if (!options.vpSuppressSaved) throw Error("Önizleme kaydedildi olarak gösterildi");
                      return {candidates:[{name:"<img src=x>",eligible:false,reasons:["<b>eksik</b>"],rotation:null,
                        segments:[
                          {point_name:"<img src=x>",eligible:true},
                          {point_name:"Reyon",eligible:false}
                        ]}]};
                    }
                    await new Promise(resolve => {finish = resolve;});
                  }
                  function operationsRun(button, action) { return action().catch(error => messages.push(error.message)); }
                """ + function)
                page.evaluate("renderTaskPoints(document.querySelector('#content'), 1)")
                self.assertEqual(page.locator("img").count(), 0)
                self.assertIn("<img", page.locator("main").inner_text())
                page.locator('[data-task-create] [name="name"]').fill("Taslak")
                page.evaluate("document.querySelector('[data-task-create]').dataset.dirty='true'")
                page.locator('[data-task-assign] [name="point_id"]').select_option("aaaaaaaaaaaaaaaaaaaaaaaa")
                page.locator('[data-task-assign] [name="employee_id"]').select_option("1")
                page.locator('[data-task-assign] [name="start"]').fill("10:00")
                page.locator('[data-task-assign] [name="end"]').fill("11:00")
                page.locator("[data-task-assign] button").click()
                self.assertEqual(page.evaluate("requests.length"), 0)
                page.evaluate("allow=true")
                page.locator("[data-task-assign] button").click()
                page.wait_for_function("requests.length === 1")
                self.assertTrue(page.locator('[data-task-create] [name="name"]').is_disabled())
                self.assertEqual(page.evaluate("requests[0]"), {
                    "month": "2026-10", "action": "assign", "date": "2026-10-01",
                    "point_id": "aaaaaaaaaaaaaaaaaaaaaaaa", "employee_id": 1,
                    "start": "10:00", "end": "11:00", "revisions": {"2026-10": "rev1"},
                })
                page.evaluate("finish()")
                page.wait_for_function("refreshes === 1")
                page.locator('[data-task-preview] [name="point_id"]').select_option("aaaaaaaaaaaaaaaaaaaaaaaa")
                page.locator('[data-task-preview] [name="start"]').fill("09:00")
                page.locator('[data-task-preview] [name="end"]').fill("10:00")
                page.locator('[data-task-preview] button[value="coverage"]').click()
                page.wait_for_function("requests.length === 2")
                page.wait_for_selector("[data-task-coverage-result] table")
                self.assertIn("Molada boş", page.locator("[data-task-coverage-result]").inner_text())
                self.assertEqual(page.locator("img").count(), 0)
                self.assertEqual(page.evaluate("requests[1].action"), "coverage")
                page.locator('[data-task-preview] [name="end"]').focus()
                page.keyboard.press("Tab")
                page.keyboard.press("Tab")
                self.assertEqual(page.evaluate("document.activeElement.value"), "equipment-outage")
                page.keyboard.press("Enter")
                page.wait_for_function("requests.length === 3")
                self.assertIn("Varsayımsal arıza", page.locator("[data-task-coverage-result]").inner_text())
                self.assertIn("<b>uyarı</b>", page.locator("[data-task-coverage-result]").inner_text())
                self.assertEqual(page.locator("img, b").count(), 0)
                self.assertEqual(page.evaluate("requests[2].action"), "equipment-outage")
                page.locator('[data-task-preview] [name="start"]').fill("09:30")
                self.assertEqual(page.locator("[data-task-coverage-result]").inner_text(), "")
                rotation = page.locator("[data-task-rotation]")
                rotation.locator('[name="first_id"]').select_option("aaaaaaaaaaaaaaaaaaaaaaaa")
                rotation.locator('[name="second_id"]').select_option("cccccccccccccccccccccccc")
                rotation.locator('[name="start"]').fill("09:00")
                rotation.locator('[name="switch"]').fill("09:30")
                rotation.locator('[name="end"]').fill("10:00")
                rotation.locator('[name="second_skill"]').fill("Kasa")
                rotation.locator("button").click()
                page.wait_for_function("requests.length === 4")
                page.wait_for_selector("[data-task-rotation-result] table")
                self.assertIn("<b>eksik</b>", page.locator("[data-task-rotation-result]").inner_text())
                self.assertEqual(page.locator("img, b").count(), 0)
                self.assertEqual(page.evaluate("requests[3].second_skill"), "Kasa")
                rotation.locator('[name="second_skill"]').fill("Reyon")
                self.assertEqual(page.locator("[data-task-rotation-result]").inner_text(), "")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
