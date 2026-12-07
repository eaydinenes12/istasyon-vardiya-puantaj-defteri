from pathlib import Path
import os
import unittest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class BackupTierBrowserTests(unittest.TestCase):
    def test_preview_and_changed_input_discard_stale_result(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        web = Path(__file__).resolve().parents[1] / "web"
        html = (web / "index.html").read_text(encoding="utf-8")
        start = html.index('<form class="user-name-form backup-retention-form" id="backup-tier-preview-form">')
        end = html.index('<div id="backup-list"', start)
        source = (web / "app.js").read_text(encoding="utf-8")
        code = source[source.index("let backupTierSequence"):source.index("async function loadBackups()")]
        escape = source[source.index("function escapeHtml(value)"):source.index("\nfunction ", source.index("function escapeHtml(value)") + 1)]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content(html[start:end])
                page.add_script_tag(content="""
                  const el = (selector) => document.querySelector(selector);
                  window.request = (path, options) => {
                    window.requested = {path, body:JSON.parse(options.body), suppressSaved:options.vpSuppressSaved};
                    return new Promise((resolve) => window.finish = () =>
                      resolve({keep:["ok"], candidates:["<unsafe>"], protected:[]}));
                  };
                """ + escape + "\n" + code + """
                  const form = el("#backup-tier-preview-form");
                  form.addEventListener("submit", previewBackupTiers);
                  form.addEventListener("input", clearBackupTierPreview);
                """)
                page.locator("#backup-tier-preview-form button").click()
                self.assertEqual(page.evaluate("requested.body"), {"days": 7, "weeks": 4, "months": 12})
                self.assertTrue(page.evaluate("requested.suppressSaved"))
                page.evaluate("finish()")
                result = page.locator("#backup-tier-preview-result")
                expect(result).to_contain_text("1 yedek saklama dışında kalır")
                result.locator("summary").click()
                self.assertEqual(result.locator("li").inner_text(), "<unsafe>")
                self.assertEqual(result.locator("li").locator("unsafe").count(), 0)
                page.locator("#backup-tier-preview-form button").click()
                page.locator('[name="days"]').fill("8")
                page.evaluate("finish()")
                expect(page.locator("#backup-tier-preview-form button")).to_be_enabled()
                self.assertEqual(result.inner_text(), "")
            finally:
                browser.close()
