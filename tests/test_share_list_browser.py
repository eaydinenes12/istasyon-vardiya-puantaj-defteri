import json
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required")
class ShareListBrowserTests(unittest.TestCase):
    def test_creation_refreshes_list_or_preserves_link_on_refresh_failure(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                for fail_refresh in (False, True):
                    with self.subTest(fail_refresh=fail_refresh):
                        page = browser.new_page()
                        created = []
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))

                        def respond(route):
                            request = route.request
                            if request.url.endswith("/api/people"):
                                payload = {"people": [{"id": 1, "name": "Sentetik"}]}
                            elif request.url.endswith("/api/workspace/phone"):
                                payload = {"running": True, "urls": ["http://192.0.2.1:49172"]}
                            elif request.url.endswith("/api/document-workflows/shares"):
                                if request.method == "POST":
                                    created.append(True)
                                    payload = {"share": {"token": "synthetic-token", "expires_at": "2026-12-13"}}
                                elif created and fail_refresh:
                                    route.fulfill(status=503, content_type="application/json",
                                                  body=json.dumps({"error": "Listeye ulaşılamadı"}))
                                    return
                                else:
                                    payload = {"shares": ([{"id": "test-share", "person_name": "Sentetik",
                                                           "month": "2026-10", "active": True,
                                                           "expires_at": "2026-12-13"}] if created else [])}
                            elif request.url.endswith("/api/document-workflows/shares/test-share/revoke"):
                                created.clear()
                                payload = {"ok": True}
                            else:
                                route.fulfill(status=200, content_type="text/html", body="<html><body></body></html>")
                                return
                            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

                        page.route("**/*", respond)
                        page.goto("http://test.local/")
                        page.add_script_tag(content=source)
                        page.evaluate("window.documentWorkflows.openShares()")
                        page.locator('#easy-share-form input[name="month"]').fill("2026-10")
                        page.locator('#easy-share-form button[type="submit"]').click()
                        page.locator("#easy-share-copy").wait_for()
                        self.assertEqual(len(created), 1)
                        self.assertEqual(page.locator("#easy-share-result a").count(), 1)
                        if fail_refresh:
                            page.get_by_text("Bağlantı oluşturuldu ancak liste yenilenemedi:", exact=False).wait_for()
                            self.assertEqual(page.locator("[data-revoke-share]").count(), 0)
                        else:
                            button = page.locator('[data-revoke-share="test-share"]')
                            button.wait_for()
                            page.once("dialog", lambda dialog: dialog.accept())
                            button.click()
                            page.get_by_text("Paylaşım yok.", exact=True).wait_for()
                            self.assertEqual(created, [])
                        self.assertEqual(errors, [])
                        page.close()
            finally:
                browser.close()
