import os
from pathlib import Path
import tempfile
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required")
class MailStatusBrowserTests(unittest.TestCase):
    def test_pending_delay_and_problem_filter_use_loaded_snapshot(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        history = [
            {"id": 20 - index, "job_id": "job1", "attempted_at": "2026-10-12T09:00:00+03:00",
             "source": "scheduled", "kinds": ["attendance"], "month": "2026-10", "recipients": 1,
             "attempt": 1, "status": "error" if index == 19 else "sent",
             "error": "<img src=x>" if index == 19 else ""}
            for index in range(20)
        ]
        result = {
            "settings": {"host": "", "port": 587, "username": "", "from_address": "",
                         "use_ssl": False, "enabled": True, "configured": True},
            "jobs": [{"id": "job1", "kind": "attendance", "kinds": ["attendance"], "cadence": "daily",
                      "weekday": None, "month_day": None, "hour": 9, "minute": 0,
                      "to": "manager@example.test", "enabled": True, "last_status": "sent", "last_error": "",
                      "attempts": 0, "max_attempts": 4, "last_attempt_at": "2026-10-12T09:00:00+03:00",
                      "last_sent_at": "2026-10-12T09:00:00+03:00", "next_run_at": "2026-10-13T09:17:00+03:00",
                      "pending_since": "2026-10-13T09:00:00+03:00", "pending_minutes": 17,
                      "due_now": True, "can_resend": True, "can_send_now": True}],
            "history": history, "retry_policy": {"delays_minutes": [5, 15, 60], "max_retries": 3},
        }
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.route("**/api/mail-automation", lambda route: route.fulfill(json=result))
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openMailDraft === 'function'")
                        page.evaluate("openMailDraft({section:'history'})")
                        jobs = page.locator("[data-mail-auto-jobs]")
                        jobs.get_by_text("17 dakika", exact=False).wait_for()
                        history_area = page.locator("[data-mail-history]")
                        self.assertEqual(history_area.locator("tbody tr").count(), 15)
                        page.locator("[data-mail-history-problems]").check()
                        self.assertEqual(history_area.locator("tbody tr").count(), 1)
                        self.assertIn("<img src=x>", history_area.inner_text())
                        self.assertEqual(history_area.locator("img").count(), 0)
                        self.assertEqual(history_area.locator("[data-mail-resend]").count(), 0)
                        self.assertTrue(page.locator("#mail-dialog .extras-body").evaluate(
                            "(node) => node.scrollWidth <= node.clientWidth + 1"))
                        page.locator("#mail-dialog .dialog-close").click()
                        page.unroute("**/api/mail-automation")
                        page.route("**/api/mail-automation",
                                   lambda route: route.fulfill(status=503, json={"error": "SMTP durumu okunamadı"}))
                        page.evaluate("openMailDraft({section:'history'})")
                        page.locator("[data-mail-history]").get_by_text("SMTP durumu okunamadı", exact=False).wait_for()
                        self.assertIn("Pencereyi kapatıp yeniden açın", page.locator("[data-mail-auto-status]").inner_text())
                        page.locator("#mail-dialog .dialog-close").click()
                        page.unroute("**/api/mail-automation")
                        page.route("**/api/mail-automation", lambda route: route.fulfill(json=result))
                        page.evaluate("""() => {
                          const original = window.fetch;
                          let hold = true;
                          window.fetch = (...args) => {
                            if (hold && String(args[0]) === '/api/mail-automation') {
                              hold = false;
                              return new Promise(resolve => {
                                window.failOldMail = () => resolve(new Response(JSON.stringify({error:'Eski hata'}),
                                  {status:503,headers:{'Content-Type':'application/json'}}));
                              });
                            }
                            return original(...args);
                          };
                        }""")
                        page.evaluate("openMailDraft({section:'history'})")
                        page.wait_for_function("typeof window.failOldMail === 'function'")
                        page.locator("#mail-dialog .dialog-close").click()
                        page.evaluate("openMailDraft({section:'history'})")
                        page.locator("[data-mail-auto-jobs]").get_by_text("17 dakika", exact=False).wait_for()
                        page.evaluate("window.failOldMail()")
                        page.wait_for_timeout(100)
                        self.assertIn("17 dakika", page.locator("[data-mail-auto-jobs]").inner_text())
                        self.assertNotIn("Eski hata", page.locator("[data-mail-history]").inner_text())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
