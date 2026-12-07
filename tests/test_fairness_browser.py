import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required")
class FairnessBrowserTests(unittest.TestCase):
    def test_missing_and_empty_months_are_distinct_from_actual_work(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (Path(__file__).resolve().parents[1] / "web" / "controls.js").read_text(encoding="utf-8")
        script = source[source.index("async function openFairness()"):source.index("async function openAttendanceImport()")]
        setup = """
          const state = {scheduleMonth:"2026-03"};
          const controlsMonthShift = () => "2026-01";
          const extrasDialog = () => document.querySelector("dialog");
          const extrasMonthLabel = month => month;
          const controlsNumber = n => String(n);
          const escapeHtml = s => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
          const controlsTable = (headers, rows) => `<table><tbody>${rows.map(row =>
            `<tr>${row.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
          const showExtras = dialog => dialog.showModal();
          const extrasRun = (button, fn) => fn();
          const result = {months:["2026-01","2026-02","2026-03"],
            missing_months:["2026-02"],empty_months:["2026-03"],religious_calendar_years:[2025,2030],
            averages:{shifts:1,hours:8,night:0,weekend:0,holiday:1},people:[]};
          const request = async () => window.delayResult
            ? new Promise(resolve => {window.finishResult = () => resolve(result);}) : result;
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("openFairness()")
                text = page.locator("#fair-result").inner_text()
                self.assertIn("Kayıtlı vardiyası olmayan aylar: 2026-02", text)
                self.assertIn("Boş kaydedilmiş vardiya ayları: 2026-03", text)
                self.assertIn("fiili çalışma veya eksiksiz geçmiş değildir", text)
                self.assertIn("2025–2030 yıllarını kapsar", text)
                self.assertIn("yalnız seçili aylarda vardiyası olan kişiler", text)
                page.evaluate("window.delayResult = true")
                page.locator("#fair-run").click()
                page.wait_for_function("window.finishResult !== undefined")
                page.locator("#fair-to").fill("2026-04")
                page.evaluate("async () => { window.finishResult(); await new Promise(resolve => setTimeout(resolve, 0)); }")
                self.assertIn("Ay seçimi değişti", page.locator("#fair-result").inner_text())
                page.evaluate("""() => {
                  window.delayResult = false;
                  result.people = [{name:"Ada",shifts:1,hours:8,night:0,weekend:0,holiday:1,
                    monthly:[{month:"2025-01",shifts:1,hours:8,night:0,weekend:0,holiday:1,status:"recorded"}],
                    availability:{unavailable_weekdays:[],unavailable_ranges:[],no_night_preference:false,
                      no_weekend_preference:false,periods:Array.from({length:13}, (_,i) =>
                        ({month:`2025-${String(i % 12 + 1).padStart(2,"0")}`,unrestricted_start_days:1,
                          night_start_days:1,weekend_start_days:1,holiday_start_days:1}))}}];
                }""")
                page.locator("#fair-run").click()
                history = page.locator("#fair-result details").filter(has_text="Aylık dağılım")
                self.assertIn("Aylık dağılım (1 ay)", history.locator("summary").inner_text())
                history.locator("summary").click()
                self.assertIn("gece 0 · hafta sonu 0 · bayram 1", history.inner_text())
                detail = page.locator("#fair-result details").filter(has_text="Ay bazında uygunluk")
                self.assertIn("13 ay", detail.locator("summary").inner_text())
                self.assertFalse(detail.evaluate("element => element.open"))
                detail.locator("summary").click()
                self.assertTrue(detail.evaluate("element => element.open"))
                self.assertIn("geçmişteki tercihler", page.locator("#fair-result").inner_text())
            finally:
                browser.close()
