from pathlib import Path
import os
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class OpenShiftsBrowserTests(unittest.TestCase):
    def test_manager_approval_warnings_draft_and_stale_error(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        function = source[source.index("  async function renderOpenShifts"):source.index("  async function renderTool")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.set_content('<main id="content"></main>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const table = (headers, rows, empty) => `<table><thead><tr>${headers.map(value => `<th>${value}</th>`).join("")}</tr></thead>
                    <tbody>${rows.length ? rows.map(row => `<tr>${row.map(value => `<td>${value}</td>`).join("")}</tr>`).join("")
                      : `<tr><td>${empty}</td></tr>`}</tbody></table>`;
                  const month = "2026-10", requestSequence = 1, dialog = {open:true}, state = {};
                  const opsDate = value => value, requests = [], messages = [], confirms = [];
                  let refreshes = 0, allow = false, fail = false, delay = false, finish;
                  const toast = message => messages.push(message);
                  const renderTool = () => { refreshes++; };
                  const loadData = async () => ({sections:["MARKET"], locked:false, revision:"rev1", items:[{
                    id:"aaaaaaaaaaaaaaaaaaaaaaaa", date:"2026-10-12", section:"MARKET", start:"09:00", end:"17:00",
                    status:"open", display_status:"open", accepting:true, selected:null, applicants:[
                      {employee_id:1, name:"<img src=x onerror=alert(1)>", reasons:[], advisories:["Saat uyarısı"]},
                      {employee_id:2, name:"Bora", reasons:["Engel <b>"], advisories:[]}
                    ]
                  }]});
                  window.confirm = text => { confirms.push(text); return allow; };
                  async function request(path, options) {
                    const payload = JSON.parse(options.body);
                    requests.push(payload);
                    if (delay) await new Promise(resolve => {finish = resolve;});
                    if (fail) throw new Error("Çizelge değişti");
                    if (payload.action === "candidates") return {
                      checked_rules:["Kayıtlı uygunluk"], candidates:[
                        {employee_id:1,name:"Uygun Aday",eligible:true,reasons:[],advisories:["Tercih uyarısı"]},
                        {employee_id:2,name:"Bora",eligible:false,reasons:["Çakışma"],advisories:[]}
                      ]
                    };
                  }
                  function operationsRun(button, action) { return action().catch(error => messages.push(error.message)); }
                """ + function)
                page.evaluate("renderOpenShifts(document.querySelector('#content'), 1)")
                self.assertEqual(page.locator("img").count(), 0)
                self.assertIn("<img", page.locator("main").inner_text())
                self.assertIn("Engel <b>", page.locator("main").inner_text())
                self.assertTrue(page.locator('[data-employee="2"]').is_disabled())
                page.locator('[data-employee="1"]').click()
                self.assertEqual(page.evaluate("requests.length"), 0)
                self.assertIn("Saat uyarısı", page.evaluate("confirms[0]"))
                page.evaluate("allow = true; fail = true")
                page.locator('[data-employee="1"]').click()
                page.wait_for_function("messages.length === 1")
                self.assertIn("Çizelge değişti", page.evaluate("messages[0]"))
                self.assertEqual(page.evaluate("requests[0].revision"), "rev1")
                self.assertEqual(page.evaluate("requests[0].advisories"), ["Saat uyarısı"])
                self.assertEqual(page.evaluate("refreshes"), 0)
                page.evaluate("document.querySelector('[data-open-create]').dataset.dirty='true'; allow=false")
                page.locator("[data-open-refresh]").click()
                self.assertEqual(page.evaluate("refreshes"), 0)
                page.evaluate("allow=true")
                page.locator("[data-open-refresh]").click()
                self.assertEqual(page.evaluate("refreshes"), 1)
                page.evaluate("fail=false; delay=false")
                page.locator('[name="date"]').fill("2026-10-12")
                page.locator('[name="start"]').fill("09:00")
                page.locator('[name="end"]').fill("17:00")
                page.locator("[data-open-candidates]").click()
                page.wait_for_function("document.querySelector('[data-open-candidate-result]').textContent.includes('Uygun Aday')")
                self.assertIn("Tercih uyarısı", page.locator("[data-open-candidate-result]").inner_text())
                self.assertIn("Çakışma", page.locator("[data-open-candidate-result]").inner_text())
                self.assertEqual(page.evaluate("requests[1].action"), "candidates")
                page.evaluate("fail=false; delay=true")
                page.locator("[data-open-create] button[type=submit]").click()
                page.wait_for_function("requests.length === 3")
                self.assertTrue(page.locator('[name="date"]').is_disabled())
                self.assertEqual(page.evaluate("requests[2]"), {
                    "month": "2026-10", "action": "create", "date": "2026-10-12",
                    "section": "MARKET", "start": "09:00", "end": "17:00",
                })
                page.evaluate("finish()")
                page.wait_for_function("refreshes === 2")
                self.assertEqual(page.evaluate("refreshes"), 2)
            finally:
                browser.close()
