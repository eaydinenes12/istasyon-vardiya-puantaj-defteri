import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class RoundingBrowserTests(unittest.TestCase):
    def test_rounding_preview_does_not_change_records(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = Path(__file__).resolve().parents[1] / "web" / "document-workflows.js"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<html><head></head><body></body></html>")
                page.add_script_tag(content="""
                  window.state = {attendanceMonth:"2026-10", people:[{id:1,name:"Test",active:true}]};
                  window.calls = [];
                  window.rows = [
                    {date:"2026-10-01",worked_minutes:5}, {date:"2026-10-02",worked_minutes:6},
                    {date:"2026-10-03",worked_minutes:0}, {date:"2026-10-04",worked_minutes:null}
                  ];
                  window.fetch = async (path, options) => {
                    calls.push({path, method: options?.method || "GET"});
                    const result = {
                      result:{name:"Test"}, manual_overrides:[],
                      daily_rows:rows,
                      annual_leave_equation:{opening_days:0,used_days:0,remaining_days:0},
                      monthly_totals:{overtime_computed_hours:0,overtime_hours:0,overtime_manual:false},
                      overtime_settings:{daily_limit_hours:8,break_rules:[]},
                      overtime_rule_source:{daily_limit:"test",break:"test"},
                      rounding:{display:"test"}, notice:"test"
                    };
                    return new Response(JSON.stringify(result), {headers:{"Content-Type":"application/json"}});
                  };
                """)
                page.add_script_tag(path=str(script))
                page.evaluate("documentWorkflows.openCalculation()")
                page.locator("#easy-calculation-load").click()
                preview = page.locator("#easy-rounding-preview")
                self.assertIn("11 dk → 11 dk", preview.inner_text())
                self.assertIn("1 gün için dakika verisi", preview.inner_text())
                page.locator("#easy-rounding-unit").select_option("10")
                self.assertIn("11 dk → 20 dk", preview.inner_text())
                self.assertEqual(preview.locator("tbody tr").nth(0).locator("td").all_text_contents(), ["5", "10", "5"])
                page.locator("#easy-rounding-mode").select_option("down")
                self.assertIn("11 dk → 0 dk", preview.inner_text())
                page.locator("#easy-rounding-mode").select_option("up")
                self.assertIn("11 dk → 20 dk", preview.inner_text())
                page.evaluate("rows = [{date:'2026-10-01', worked_minutes:null}]")
                page.locator("#easy-calculation-load").click()
                expect(preview).to_contain_text("Önizlenecek dakika verisi yok")
                self.assertEqual(page.evaluate("calls.map(call => call.method)"), ["GET", "GET"])
                page.locator("#easy-calculation-month").fill("2026-11")
                self.assertEqual(page.locator("#easy-calculation-result").inner_text(), "")
            finally:
                browser.close()
