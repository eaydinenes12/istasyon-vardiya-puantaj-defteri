import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required")
class PdksEventReviewBrowserTests(unittest.TestCase):
    def test_import_locks_source_controls_and_close_until_request_finishes(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "controls.js").read_text(encoding="utf-8")
        controls = source[source.index("function controlsFileBase64"):source.index("/* ---------- A2:")]
        setup = """
          const extrasActiveMonth = () => "2026-10";
          const extrasMonthLabel = m => m;
          const accessCanAdmin = () => false, accessCan = name => name === "attendance.write";
          const escapeHtml = s => String(s ?? "");
          const extrasDialog = id => {
            const d = document.createElement("dialog"); d.id = id;
            d.innerHTML = '<div class="extras-body"></div><button data-extras-close>Kapat</button>';
            d.querySelector("[data-extras-close]").addEventListener("click", () => d.close());
            document.body.append(d); return d;
          };
          const showExtras = d => d.showModal();
          let messages = [], rejectImport, resolveImport, resolveRead, resolveClear, rejectClear, deferRead = false, payload;
          let queueFailure = false, queueReads = 0;
          const toast = text => messages.push(text);
          const extrasRun = async (button, fn) => {
            button.disabled = true;
            try { await fn(); } catch (error) { toast(error.message); }
            finally { button.disabled = false; }
          };
          const request = async (path, options) => {
            if (path.startsWith("/api/pdks/late-imports?")) {
              queueReads++;
              if (queueFailure) throw Error("inceleme kuyruğu okunamadı");
              return {items:[]};
            }
            if (path === "/api/pdks/import") {
              payload = JSON.parse(options.body);
              return new Promise((resolve, reject) => { resolveImport = resolve; rejectImport = reject; });
            }
            if (path === "/api/pdks/clear")
              return new Promise((resolve, reject) => { resolveClear = resolve; rejectClear = reject; });
            if (deferRead && path.startsWith("/api/pdks?"))
              return new Promise(resolve => { resolveRead = resolve; });
            return {imported:{file:"previous.csv",imported_at:"2026-10-01"},source_revision:"a".repeat(64),
              counts:{},unknown_names:[],records:1,tolerance_minutes:5,source_health:null,punch_records:[],
              durations:[],people:[],items:[]};
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content=setup + controls)
                page.evaluate("openPdks()")
                dialog = page.locator("#pdks-dialog")
                dialog.locator("#pdks-file").set_input_files({
                    "name":"first.csv", "mimeType":"text/csv", "buffer":b"Ad,Tarih\\nAda,2026-10-01"
                })
                dialog.locator("#pdks-import").click()
                page.wait_for_function("typeof rejectImport === 'function'")
                for selector in ("#pdks-file", "#pdks-tolerance", "#pdks-import", "#pdks-refresh", "#pdks-clear"):
                    self.assertTrue(dialog.locator(selector).is_disabled())
                self.assertEqual(page.evaluate("payload.filename"), "first.csv")
                dialog.locator("[data-extras-close]").click()
                self.assertTrue(dialog.evaluate("d => d.open"))
                page.keyboard.press("Escape")
                self.assertTrue(dialog.evaluate("d => d.open"))
                page.evaluate("rejectImport(new Error('sentetik bağlantı hatası'))")
                page.wait_for_function("messages.includes('sentetik bağlantı hatası')")
                for selector in ("#pdks-file", "#pdks-tolerance", "#pdks-import", "#pdks-refresh", "#pdks-clear"):
                    self.assertFalse(dialog.locator(selector).is_disabled())
                self.assertIn("Aktarım sonucu doğrulanamadı", dialog.locator("#pdks-result").inner_text())
                page.evaluate("resolveImport = null")
                dialog.locator("#pdks-import").click()
                page.wait_for_function("messages.some(message => message.includes('Önce karşılaştırmayı yenileyip'))")
                self.assertIsNone(page.evaluate("resolveImport"))
                dialog.locator("#pdks-clear").click()
                page.wait_for_function("messages.includes('Silinecek güncel PDKS kaydı yok; ekranı yenileyin.')")
                self.assertEqual(page.evaluate("typeof resolveClear"), "undefined")
                page.evaluate("queueFailure = true")
                dialog.locator("#pdks-refresh").click()
                page.wait_for_function("messages.includes('inceleme kuyruğu okunamadı')")
                dialog.locator("#pdks-import").click()
                self.assertIsNone(page.evaluate("resolveImport"))
                page.evaluate("queueFailure = false")
                dialog.locator("#pdks-refresh").click()
                page.wait_for_function("!document.querySelector('#pdks-refresh').disabled")
                self.assertGreaterEqual(page.evaluate("queueReads"), 3)
                dialog.locator("#pdks-import").click()
                page.wait_for_function("typeof resolveImport === 'function'")
                page.evaluate("resolveImport({queued:true,records:1})")
                page.wait_for_function("messages.includes('Geç PDKS verisi yönetici incelemesine alındı.')")
                for selector in ("#pdks-file", "#pdks-tolerance", "#pdks-import", "#pdks-refresh", "#pdks-clear"):
                    self.assertFalse(dialog.locator(selector).is_disabled())
                dialog.locator("#pdks-clear").click()
                page.wait_for_function("messages.includes('Silinecek güncel PDKS kaydı yok; ekranı yenileyin.')")
                self.assertEqual(page.evaluate("typeof resolveClear"), "undefined")
                page.evaluate("queueFailure = true; resolveImport = null; messages = []")
                dialog.locator("#pdks-import").click()
                page.wait_for_function("typeof resolveImport === 'function'")
                page.evaluate("resolveImport({queued:true,records:1})")
                page.wait_for_function("messages.includes('inceleme kuyruğu okunamadı')")
                page.evaluate("resolveImport = null")
                dialog.locator("#pdks-import").click()
                page.wait_for_function("messages.some(message => message.includes('Önce karşılaştırmayı yenileyip'))")
                self.assertIsNone(page.evaluate("resolveImport"))
                page.evaluate("queueFailure = false")
                page.evaluate("deferRead = true")
                dialog.locator("#pdks-refresh").click()
                page.wait_for_function("typeof resolveRead === 'function'")
                self.assertTrue(dialog.locator("#pdks-import").is_disabled())
                self.assertTrue(dialog.locator("#pdks-clear").is_disabled())
                page.evaluate("""resolveRead({imported:{file:'first.csv',imported_at:'2026-10-01'},
                  source_revision:'a'.repeat(64),counts:{},unknown_names:[],records:1,tolerance_minutes:5,
                  source_health:null,punch_records:[],durations:[],people:[],items:[]})""")
                page.wait_for_function("!document.querySelector('#pdks-clear').disabled")
                page.once("dialog", lambda prompt: prompt.accept())
                dialog.locator("#pdks-clear").click()
                page.wait_for_function("typeof resolveClear === 'function'")
                self.assertTrue(dialog.locator("#pdks-import").is_disabled())
                self.assertTrue(dialog.locator("#pdks-refresh").is_disabled())
                page.evaluate("rejectClear(new Error('silme yanıtı kayboldu')); resolveClear = null; messages = []")
                page.wait_for_function("messages.includes('silme yanıtı kayboldu')")
                self.assertIn("Silme sonucu doğrulanamadı", dialog.locator("#pdks-result").inner_text())
                dialog.locator("#pdks-clear").click()
                page.wait_for_function("messages.includes('Silinecek güncel PDKS kaydı yok; ekranı yenileyin.')")
                self.assertIsNone(page.evaluate("resolveClear"))
                page.evaluate("deferRead = false")
                dialog.locator("#pdks-refresh").click()
                page.wait_for_function("!document.querySelector('#pdks-refresh').disabled")
                page.once("dialog", lambda prompt: prompt.accept())
                dialog.locator("#pdks-clear").click()
                page.wait_for_function("typeof resolveClear === 'function'")
                page.evaluate("resolveClear({imported:null})")
                page.wait_for_function("!document.querySelector('#pdks-clear').disabled")
                dialog.locator("[data-extras-close]").click()
                self.assertFalse(dialog.evaluate("d => d.open"))
            finally:
                browser.close()

    def test_late_review_drafts_and_requests_are_protected(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "controls.js").read_text(encoding="utf-8")
        controls = source[source.index("function controlsDate"):source.index("/* ---------- A2:")]
        setup = """
          const extrasActiveMonth = () => "2026-10", extrasMonthLabel = m => m;
          const accessCanAdmin = () => true, accessCan = () => true;
          const escapeHtml = s => String(s ?? "");
          const extrasDialog = id => {
            const d = document.createElement("dialog"); d.id = id;
            d.innerHTML = '<div class="extras-body"></div><button data-extras-close>Kapat</button>';
            d.querySelector("[data-extras-close]").addEventListener("click", () => d.close());
            document.body.append(d); return d;
          };
          const showExtras = d => d.showModal();
          let messages = [], finishReview, finishRead, posted, posts = 0, queueReads = 0;
          let deferRead = false, confirmAnswer = false, confirmations = 0;
          window.confirm = () => { confirmations++; return confirmAnswer; };
          const toast = text => messages.push(text);
          const extrasRun = async (button, fn) => {
            button.disabled = true;
            try { await fn(); } catch (error) { toast(error.message); }
            finally { button.disabled = false; }
          };
          const request = async (path, options) => {
            if (path === "/api/pdks/late-imports") {
              posts++;
              posted = JSON.parse(options.body);
              return new Promise(resolve => {finishReview = resolve;});
            }
            if (path.startsWith("/api/pdks/late-imports?id="))
              return {id:path.split("=")[1],status:"pending",records:[]};
            if (path.startsWith("/api/pdks/late-imports?")) {
              queueReads++;
              return {items:["first","second"].map(id => ({id,file:id,record_count:1,status:"pending",
                imported_at:"2026-10-01",imported_by:"admin"}))};
            }
            if (path.startsWith("/api/pdks/event-reviews")) return {items:[]};
            if (path.startsWith("/api/pdks?") && deferRead)
              return new Promise(resolve => {finishRead = resolve;});
            return {imported:null,counts:{},unknown_names:[],records:0,tolerance_minutes:5,
              source_health:null,punch_records:[],durations:[],people:[],items:[]};
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content=setup + controls)
                page.evaluate("openPdks()")
                dialog = page.locator("#pdks-dialog")
                for name in ("first", "second"):
                    detail = dialog.locator("details").filter(has_text=name)
                    detail.locator("summary").click()
                    detail.locator("button").click()
                    detail.locator("input[name='note']").fill("Taslak " + name)
                dialog.locator("#pdks-refresh").click()
                self.assertEqual(page.evaluate("queueReads"), 1)
                self.assertEqual(dialog.locator("input[name='note']").count(), 2)
                dialog.locator("[data-extras-close]").click()
                self.assertTrue(dialog.evaluate("d => d.open"))
                first = dialog.locator("[data-late-pdks-review='first']")
                first.locator("button").click()
                self.assertEqual(page.evaluate("posts"), 0)
                self.assertEqual(first.locator("input").input_value(), "Taslak first")
                page.evaluate("confirmAnswer = true; deferRead = true")
                dialog.locator("#pdks-refresh").click()
                page.wait_for_function("typeof finishRead === 'function'")
                for field in dialog.locator("input[name='note']").all():
                    self.assertTrue(field.is_disabled())
                page.evaluate("""finishRead({imported:null,counts:{},unknown_names:[],records:0,tolerance_minutes:5,
                  source_health:null,punch_records:[],durations:[],people:[],items:[]})""")
                page.wait_for_function("queueReads === 2")
                page.evaluate("deferRead = false")
                for name in ("first", "second"):
                    detail = dialog.locator("details").filter(has_text=name)
                    detail.locator("summary").click()
                    detail.locator("button").click()
                    detail.locator("input[name='note']").fill("Taslak " + name)
                first = dialog.locator("[data-late-pdks-review='first']")
                first.locator("button").click()
                page.wait_for_function("typeof finishReview === 'function'")
                self.assertEqual(page.evaluate("posted.note"), "Taslak first")
                self.assertTrue(dialog.locator("#pdks-refresh").is_disabled())
                for field in dialog.locator("input[name='note']").all():
                    self.assertTrue(field.is_disabled())
                page.keyboard.press("Escape")
                self.assertTrue(dialog.evaluate("d => d.open"))
                page.evaluate("finishReview({status:'reviewed'})")
                page.wait_for_function("queueReads === 3")
                self.assertEqual(page.evaluate("posts"), 1)
                self.assertEqual(dialog.locator("input[name='note']").count(), 0)
            finally:
                browser.close()

    def test_review_preserves_draft_on_uncertain_result_and_escapes_history(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "controls.js").read_text(encoding="utf-8")
        controls = source[source.index("function controlsDate"):source.index("/* ---------- A2:")]
        setup = """
          const extrasActiveMonth = () => "2026-10";
          const extrasMonthLabel = m => m;
          const accessCanAdmin = () => true;
          const accessCan = () => false;
          const escapeHtml = s => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
          const extrasDialog = id => {
            const d = document.createElement("dialog");
            d.id = id;
            d.innerHTML = '<div class="extras-body"></div><button data-extras-close>Kapat</button>';
            d.querySelector("[data-extras-close]").addEventListener("click", () => d.close());
            document.body.append(d);
            return d;
          };
          const showExtras = d => d.showModal();
          const extrasRun = (button, fn) => fn();
          const toast = () => {};
          let historyCalls = 0, posts = 0, finishPost;
          const eventItem = {type:"late",date:"2026-10-05",employee_id:1,name:"Ada",
            message:"20 dk geç",review_fingerprint:"a".repeat(64)};
          const request = async (path, options) => {
            if (path.startsWith("/api/pdks/event-reviews") && !options) {
              historyCalls++;
              if (historyCalls === 2) throw Error("geçmiş bağlantısı kesildi");
              return {items: historyCalls > 2 ? [{day:"2026-10-05",event:{name:"<Ada>",message:"geç"},
                reason:"<gerekçe>",decision:"incelendi",actor:"admin",created_at:"2026-10-05"}] : []};
            }
            if (path === "/api/pdks/event-reviews") {
              posts++;
              return new Promise(resolve => {finishPost = resolve;});
            }
            return {imported:{file:"test.csv",imported_at:"2026-10-05"},counts:{},unknown_names:[],
              records:1,tolerance_minutes:5,source_health:null,punch_records:[],durations:[],people:[],
              items:[eventItem, {...eventItem,type:"early",message:"erken",review_fingerprint:"b".repeat(64)},
                {...eventItem,employee_id:9007199254740992,name:"Büyük Bir",review_fingerprint:"c".repeat(64)},
                {...eventItem,employee_id:9007199254740993,name:"Büyük İki",review_fingerprint:"d".repeat(64)}]};
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content=setup + controls)
                page.evaluate("openPdks()")
                form = page.locator("#pdks-event-review-form")
                self.assertEqual(form.locator('[name="fingerprint"] option').count(), 3)
                form.locator('[name="fingerprint"]').select_option("a" * 64)
                form.locator('[name="reason"]').fill("Personel bildirdi")
                form.locator('[name="decision"]').fill("Yönetici inceledi")
                page.once("dialog", lambda dialog: dialog.dismiss())
                form.locator('[name="fingerprint"]').select_option("b" * 64)
                self.assertEqual(form.locator('[name="fingerprint"]').input_value(), "a" * 64)
                self.assertEqual(form.locator('[name="reason"]').input_value(), "Personel bildirdi")
                page.once("dialog", lambda dialog: dialog.dismiss())
                page.locator("[data-extras-close]").click()
                self.assertTrue(page.locator("#pdks-dialog").evaluate("d => d.open"))
                page.locator("#pdks-tolerance").fill("10")
                form.locator('[type="submit"]').click()
                self.assertIn("Tolerans değişti", page.locator("[data-pdks-review-status]").inner_text())
                self.assertEqual(page.evaluate("posts"), 0)
                page.locator("#pdks-tolerance").fill("5")
                form.locator('[type="submit"]').click()
                self.assertTrue(form.locator('[name="reason"]').is_disabled())
                page.locator("[data-extras-close]").click()
                self.assertTrue(page.locator("#pdks-dialog").evaluate("d => d.open"))
                page.evaluate("finishPost({id:'1'})")
                page.get_by_text("İnceleme kaydedildi ancak", exact=False).wait_for()
                self.assertEqual(form.locator('[name="reason"]').input_value(), "Personel bildirdi")
                form.locator('[type="submit"]').click()
                self.assertEqual(page.evaluate("posts"), 1)
                form.locator("[data-pdks-reviews-refresh]").click()
                page.get_by_text("İnceleme geçmişi (1)").wait_for()
                history = page.locator("[data-pdks-review-history]")
                self.assertIn("&lt;Ada&gt;", history.inner_html())
                self.assertIn("&lt;gerekçe&gt;", history.inner_html())
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
