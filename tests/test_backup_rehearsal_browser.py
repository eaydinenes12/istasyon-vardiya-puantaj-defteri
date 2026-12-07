import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required")
class BackupRehearsalBrowserTests(unittest.TestCase):
    def test_future_file_time_is_not_reported_as_zero_age(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (Path(__file__).resolve().parents[1] / "web" / "document-workflows.js").read_text(encoding="utf-8")
        setup = """
          const sample = {backup_id:"manual",checks:{},completed_at:"2026-03-01",
            recovery_time_seconds:1,backup_age_seconds:null};
          window.fetch = async path => {
            let result;
            if (path === "/api/backups") result = {backups:[{id:"manual",created_at:"2026",size_bytes:10}]};
            else if (path.endsWith("/backup-rehearsal-history")) result = {history:[sample]};
            else if (path.includes("/backup-inspection")) result = {inspection:{
              id:"manual",valid:true,size_bytes:10,counts:{},months:{schedule_months:[],attendance_months:[]}}};
            else if (path.endsWith("/backup-rehearsal")) {window.rehearsalCalls = (window.rehearsalCalls || 0) + 1; result = {rehearsal:sample};}
            else throw Error("Beklenmeyen istek: " + path);
            return new Response(JSON.stringify(result),{status:200,headers:{"content-type":"application/json"}});
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content=setup + source)
                page.evaluate("window.documentWorkflows.openBackups()")
                self.assertIn("Hesaplanamadı (dosya zamanı gelecekte)",
                              page.locator("#easy-backup-history").inner_text())
                page.locator("[data-inspect-backup]").click()
                page.locator("[data-rehearse-backup]").click()
                page.wait_for_function("document.querySelector('#easy-backup-rehearsal').textContent.includes('Hesaplanamadı')")
                self.assertNotIn("karşılaştırması", page.locator("#easy-backup-rehearsal").inner_text())
                page.locator('[data-rehearsal-target="duration"]').fill("1")
                page.locator('[data-rehearsal-target="age"]').fill("5")
                page.locator("[data-rehearse-backup]").click()
                result = page.locator("#easy-backup-rehearsal")
                result.wait_for()
                page.wait_for_function("document.querySelector('#easy-backup-rehearsal').textContent.includes('karşılaştırılamadı')")
                self.assertIn("gerçek veri kaybı ve çalışır ortama dönüş bu provayla doğrulanmaz", result.inner_text())
                self.assertNotIn("0 sn", result.inner_text())
                self.assertIn("Prova süresi karşılaştırması (1 sn): değer içinde", result.inner_text())
                self.assertIn("Dosya zamanı yaşı karşılaştırması (5 sn): karşılaştırılamadı", result.inner_text())
                page.evaluate("sample.backup_age_seconds = 8")
                page.locator("[data-rehearse-backup]").click()
                page.wait_for_function("document.querySelector('#easy-backup-rehearsal').textContent.includes('değer aşıldı')")
                self.assertIn("Dosya zamanı yaşı karşılaştırması (5 sn): değer aşıldı", result.inner_text())
                page.locator('[data-rehearsal-target="duration"]').fill("-1")
                page.locator("[data-rehearse-backup]").click()
                page.wait_for_function("document.querySelector('#easy-backup-rehearsal').textContent.includes('başlatılmadı')")
                self.assertEqual(page.evaluate("window.rehearsalCalls"), 3)
            finally:
                browser.close()
