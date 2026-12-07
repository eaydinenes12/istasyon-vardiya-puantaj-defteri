import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class DuplicateReviewBrowserTests(unittest.TestCase):
    def test_every_pair_in_three_person_group_saves_its_own_decision(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const writes = [];
                  const people = [1,2,3].map(id => ({
                    id, name:`Sentetik ${id}`, active:true, registry_no:"", section:"", skills:[]
                  }));
                  let holdPost = false, releasePost, failPost = false, failReload = false, confirmAllowed = false;
                  window.confirm = () => confirmAllowed;
                  window.fetch = async (path, options) => {
                    if (options?.method === "POST") {
                      if (failPost) throw Error("Ağ hatası");
                      writes.push(JSON.parse(options.body));
                      if (holdPost) await new Promise(resolve => { releasePost = resolve; });
                    } else if (failReload) throw Error("Bağlantı kesildi");
                    return {ok:true, json:async () => ({groups:[{kind:"name",value:"test",people}],
                      missing_registry:[],history:[{decided_at:"2026-10-01T10:00",employee_name:"A",
                      employee_id:1,candidate_name:"B",candidate_id:2,decision:"different",
                      reason:"<gerekçe>",actor:"Yönetici"}]})};
                  };
                """)
                page.add_script_tag(path=str(ROOT / "web" / "data-continuity.js"))
                page.evaluate("window.dataContinuity.openDuplicates()")
                status = page.locator("#data-continuity-dialog .continuity-status")
                self.assertEqual(status.inner_text(), "")
                self.assertEqual(page.locator("#data-continuity-dialog thead th").all_text_contents(),
                                 ["Tarih", "Kayıtlar", "Karar", "Gerekçe", "Kim"])
                self.assertIn("<gerekçe>", page.locator("#data-continuity-dialog tbody").inner_text())
                page.locator("#continuity-match-decision-0-0-1").select_option("different")
                page.locator("#continuity-match-reason-0-0-1").fill("İlk gerekçe")
                page.locator("#continuity-match-reason-0-0-2").fill("Korunan taslak")
                page.locator("#continuity-match-save-0-0-1").click()
                self.assertEqual(page.evaluate("writes.length"), 0)
                self.assertEqual(page.locator("#continuity-match-reason-0-0-2").input_value(), "Korunan taslak")
                page.locator("#continuity-match-reason-0-0-2").fill("")
                page.evaluate("failPost = true")
                page.locator("#continuity-match-save-0-0-1").click()
                page.wait_for_function("document.querySelector('.continuity-status').textContent.includes('Kayıt sonucu belirsizse')")
                self.assertEqual(page.locator("#continuity-match-reason-0-0-1").input_value(), "İlk gerekçe")
                self.assertFalse(page.locator("#continuity-match-reason-0-0-1").is_disabled())
                page.evaluate("failPost = false")
                page.evaluate("holdPost = true; failReload = true")
                page.locator("#continuity-match-save-0-0-1").click()
                page.wait_for_function("typeof releasePost === 'function'")
                self.assertTrue(page.locator("#continuity-match-reason-0-0-2").is_disabled())
                page.evaluate("releasePost()")
                page.wait_for_function("document.querySelector('.continuity-status').textContent.includes('Karar kaydedildi ancak liste yenilenemedi')")
                self.assertIn("Bağlantı kesildi", status.inner_text())
                self.assertFalse(page.locator("#continuity-match-reason-0-0-2").is_disabled())
                page.locator("#continuity-match-save-0-0-1").click()
                self.assertEqual(page.evaluate("writes.length"), 1)
                page.evaluate("holdPost = false; failReload = false; window.dataContinuity.openDuplicates()")
                page.wait_for_function("document.querySelector('.continuity-status').textContent === ''")
                for count, (suffix, pair) in enumerate(
                        (("0-0-1", (1, 2)), ("0-0-2", (1, 3)), ("0-1-2", (2, 3))), 2):
                    page.locator(f"#continuity-match-decision-{suffix}").select_option("different")
                    page.locator(f"#continuity-match-reason-{suffix}").fill("Farklı kayıt")
                    page.locator(f"#continuity-match-save-{suffix}").click()
                    page.wait_for_function("(count) => writes.length === count", arg=count)
                    self.assertEqual(page.evaluate("writes.at(-1)"), {
                        "employee_id": pair[0], "candidate_id": pair[1],
                        "decision": "different", "reason": "Farklı kayıt"})
                    page.wait_for_function("document.querySelector('.continuity-status').textContent === ''")
            finally:
                browser.close()
