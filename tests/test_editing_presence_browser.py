from pathlib import Path
import os
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class EditingPresenceBrowserTests(unittest.TestCase):
    def test_scoped_notifications_errors_and_late_results(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        function = source[source.index("function initializeEditingPresence()"):source.index("function editSnapshot(kind)")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<p id="schedule-presence" role="status" hidden></p><p id="attendance-presence" role="status" hidden></p>')
                page.add_script_tag(content="""
                  const el = selector => document.querySelector(selector);
                  const state = {view:"schedule", scheduleMonth:"2026-10", attendanceMonth:"2026-10",
                    scheduleDirty:true, attendanceDirty:false};
                  const accessState = {ready:true, enabled:true, user:{role:"admin"}};
                  const accessCan = permission => accessState.user.role === "admin";
                  let tick, calls = [], mode = "ok", pending;
                  window.setInterval = fn => { tick = fn; };
                  const request = async (path, options) => {
                    calls.push({path, ...JSON.parse(options.body)});
                    if (mode === "fail") throw new Error("offline");
                    if (mode === "delay") return new Promise(resolve => { pending = resolve; });
                    return {available:true, count:1, names:accessState.user.role === "admin" ? ["<img src=x>"] : []};
                  };
                """ + function + "\ninitializeEditingPresence();")
                page.wait_for_function("document.querySelector('#schedule-presence').textContent.includes('2026-10')")
                self.assertIn("<img src=x>", page.locator("#schedule-presence").inner_text())
                self.assertEqual(page.locator("img").count(), 0)
                self.assertTrue(page.evaluate("calls[0].editing"))
                page.evaluate("accessState.user.role='viewer'; state.scheduleDirty=false")
                page.evaluate("tick()")
                self.assertIn("1 kullanıcı", page.locator("#schedule-presence").inner_text())
                self.assertFalse(page.evaluate("calls.at(-1).editing"))
                page.evaluate("mode='fail'")
                page.evaluate("tick()")
                self.assertIn("durumu bilinmiyor", page.locator("#schedule-presence").inner_text())
                page.evaluate("mode='delay'; void tick()")
                page.wait_for_function("typeof pending === 'function'")
                page.evaluate("state.scheduleMonth='2026-11'; pending({available:true,count:0,names:[]})")
                page.wait_for_timeout(50)
                self.assertIn("durumu bilinmiyor", page.locator("#schedule-presence").inner_text())
                page.evaluate("mode='ok'; tick()")
                self.assertIn("2026-11", page.locator("#schedule-presence").inner_text())
                page.evaluate("state.view='attendance'; tick()")
                self.assertEqual(page.evaluate("calls.at(-1).path"), "/api/attendance/presence")
                self.assertFalse(page.evaluate("calls.at(-1).editing"))
            finally:
                browser.close()
