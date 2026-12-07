from pathlib import Path
import os
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class SwapCostBrowserTests(unittest.TestCase):
    def test_cost_is_explicit_local_and_rejects_missing_or_stale_hours(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        functions = source[source.index("  function estimateSwapCost"):source.index("  async function renderTool")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 1200, "height": 900})
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const escapeHtml = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const esc = value => escapeHtml(value == null ? "" : value);
                  const fmt = value => Number(value || 0).toLocaleString("tr-TR", {maximumFractionDigits:2});
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, dialog = {open:true}, state = {};
                  const opsDate = value => value, renderTool = () => {}, toastMessages = [], requests = [];
                  const toast = message => toastMessages.push(message);
                  const people = [{id:1,name:"Ada",active:true},{id:2,name:"Bora",active:true}];
                  const result = {
                    date:"2026-10-12", notice:"Önizleme", blockers:[], findings:[], can_create:true,
                    fingerprint:"example", swaps:[
                      {employee_id:1,name:"Ada",from:{start:"08:00",end:"16:00"},to:{start:"09:00",end:"18:00"}},
                      {employee_id:2,name:"Bora",from:{start:"09:00",end:"18:00"},to:{start:"08:00",end:"16:00"}}],
                    attendance_impacts:[
                      {employee_id:1,name:"Ada",worked_hours_before:8,worked_hours_after:9,
                       overtime_hours_before:2,overtime_hours_after:3,cost_hours:{
                         before:{worked_hours:8,overtime_hours:2,ubgt_hours:1},
                         after:{worked_hours:9,overtime_hours:3,ubgt_hours:1},overtime_manual:true}},
                      {employee_id:2,name:"Bora",worked_hours_before:10,worked_hours_after:9,
                       overtime_hours_before:1,overtime_hours_after:1,cost_hours:{
                         before:{worked_hours:10,overtime_hours:1,ubgt_hours:1},
                         after:{worked_hours:9,overtime_hours:1,ubgt_hours:1},overtime_manual:false}}]
                  };
                  const loadData = async () => ({people,items:[]});
                  let delay = false, finish;
                  async function request(path, options) {
                    if (JSON.parse(options.body).action === "preview" && !options.vpSuppressSaved)
                      throw Error("Önizleme kaydedildi olarak gösterildi");
                    requests.push(JSON.parse(options.body));
                    if (delay) await new Promise(resolve => {finish = resolve;});
                    return result;
                  }
                  function operationsRun(button, action) { return action(); }
                """ + table + functions)
                page.evaluate("renderMutualSwaps(document.querySelector('#content'), 1)")
                page.locator('[name="date"]').fill("2026-10-12")
                page.locator('[name="first_id"]').select_option("1")
                page.locator('[name="second_id"]').select_option("2")
                page.locator("[data-swap-preview]").click()
                page.locator("[data-swap-cost] summary").click()
                page.locator("[data-swap-cost-calculate]").click()
                self.assertIn("Tüm saatlik tutarları girin", page.locator("[data-swap-cost-result]").inner_text())
                for index, amounts in enumerate((("100", "50", "20"), ("80", "40", "0"))):
                    for field, amount in zip(("base", "overtime", "holiday"), amounts):
                        page.locator(f'[data-cost-person="{index}"] [name="{field}"]').fill(amount)
                page.locator("[data-swap-cost-calculate]").click()
                result = page.locator("[data-swap-cost-result]").inner_text()
                self.assertIn("Elle girilen fazla mesai", result)
                self.assertIn("150", result)
                self.assertIn("-80", result)
                self.assertIn("toplam tahmini fark: 70", result)
                self.assertEqual(page.evaluate("requests.length"), 1)
                self.assertEqual(set(page.evaluate("Object.keys(requests[0])")),
                                 {"month", "action", "date", "first_id", "second_id"})
                page.locator('[data-cost-person="0"] [name="base"]').fill("-1")
                page.locator("[data-swap-cost-calculate]").click()
                self.assertIn("Tüm saatlik tutarları girin", page.locator("[data-swap-cost-result]").inner_text())
                page.locator('[data-cost-person="0"] [name="base"]').fill("0")
                page.locator("[data-swap-cost-calculate]").click()
                self.assertIn("toplam tahmini fark", page.locator("[data-swap-cost-result]").inner_text())
                page.evaluate("window.confirm = () => true")
                page.locator('[data-mutual-create] button[type="submit"]').click()
                self.assertEqual(page.evaluate("requests.length"), 2)
                self.assertEqual(set(page.evaluate("Object.keys(requests[1])")),
                                 {"month", "action", "date", "first_id", "second_id", "fingerprint"})
                page.locator('[data-cost-person="0"] [name="base"]').fill("101")
                self.assertEqual(page.locator("[data-swap-cost-result]").inner_text(), "")
                page.evaluate("result.attendance_impacts[0].cost_hours = null")
                page.locator("[data-swap-cost-calculate]").click()
                self.assertIn("eksiksiz hesaplanamadı", page.locator("[data-swap-cost-result]").inner_text())
                page.evaluate("delay = true")
                prior_toasts = page.evaluate("toastMessages.length")
                page.locator("[data-swap-preview]").click()
                page.locator('[name="date"]').fill("2026-10-13")
                page.evaluate("finish()")
                page.wait_for_function("(count) => toastMessages.length > count", arg=prior_toasts)
                self.assertEqual(page.locator("[data-swap-cost]").count(), 0)
                self.assertIn("Seçim değişti", page.evaluate("toastMessages.at(-1)"))
            finally:
                browser.close()
