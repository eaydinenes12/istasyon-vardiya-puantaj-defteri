import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class BackupCopyBrowserTests(unittest.TestCase):
    def test_settings_transfer_preserves_running_and_completed_report_until_repreview(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        workspace = (root / "web" / "workspace.js").read_text(encoding="utf-8")
        transfer = workspace[workspace.index("function openSettingsTransfer()"):workspace.index("/* ---------- Sorun raporu")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const state = {scheduleDirty:false, attendanceDirty:false};
                  let calls = [], notices = [], resolveBackup, failGroup = false, invalidRevision = false, sent = null;
                  const escapeHtml = text => String(text);
                  const toast = text => notices.push(text);
                  const showExtras = dialog => dialog.showModal();
                  const extrasRun = async (button, action) => {
                    button.disabled = true;
                    try { await action(); } catch (error) { toast(error.message); }
                    finally { button.disabled = false; }
                  };
                  const extrasDialog = id => {
                    let dialog = document.getElementById(id);
                    if (!dialog) { dialog = document.createElement("dialog"); dialog.id = id; document.body.append(dialog); }
                    dialog.innerHTML = '<button data-extras-close>Kapat</button><div class="extras-body"></div>';
                    dialog.querySelector("[data-extras-close]").onclick = () => dialog.close();
                    return dialog;
                  };
                  const request = async (path, options) => {
                    calls.push(path);
                    if (path.endsWith("/preview")) return {changed:1, groups:[{key:"ui_settings", label:"Görünüm", recognized:true, changed:true, revision:invalidRevision ? null : "a".repeat(64)}]};
                    if (path.endsWith("/backup")) return await new Promise(resolve => { resolveBackup = resolve; });
                    sent = JSON.parse(options.body);
                    if (failGroup) throw new Error("Yanıt alınamadı");
                    return {applied:["ui_settings"], skipped:[]};
                  };
                """ + transfer)
                for failure in (False, True):
                    with self.subTest(failure=failure):
                        page.evaluate("value => { failGroup=value; calls=[]; notices=[]; openSettingsTransfer(); }", failure)
                        file_input = page.locator("#ws-settings-file")
                        file_input.set_input_files({
                            "name": "ayarlar.json", "mimeType": "application/json",
                            "buffer": b'{"format":"vardiya-puantaj-ayarlar","settings":{"ui_settings":{}}}',
                        })
                        page.locator("#ws-settings-apply").click()
                        page.wait_for_function("typeof resolveBackup === 'function'")
                        page.locator("[data-extras-close]").click()
                        page.keyboard.press("Escape")
                        page.evaluate("openSettingsTransfer()")
                        self.assertTrue(page.locator("#settings-transfer-dialog").evaluate("dialog => dialog.open"))
                        self.assertEqual(page.evaluate("calls.filter(p => p.endsWith('/backup')).length"), 1)
                        self.assertTrue(page.locator("#ws-settings-file").is_disabled())
                        page.evaluate("resolveBackup({backup:'sentetik-yedek'}); resolveBackup = undefined")
                        page.get_by_text("Yeniden aktarmadan önce ayarları kontrol edip dosyayı tekrar seçin.", exact=False).wait_for()
                        self.assertEqual(page.evaluate("sent.expected_revision"), "a" * 64)
                        self.assertIn("sentetik-yedek", page.locator("#ws-settings-report").inner_text())
                        if failure:
                            self.assertIn("Sonucu doğrulanamayan alt görev", page.locator("#ws-settings-report").inner_text())
                        page.locator("#ws-settings-apply").click()
                        self.assertEqual(page.evaluate("calls.filter(p => p.endsWith('/backup')).length"), 1)
                        self.assertIn("dosyayı tekrar seçin", page.evaluate("notices.at(-1)"))
                        file_input.set_input_files({
                            "name": "ayarlar.json", "mimeType": "application/json",
                            "buffer": b'{"format":"vardiya-puantaj-ayarlar","settings":{"ui_settings":{}}}',
                        })
                        page.locator("#ws-settings-apply").wait_for()
                        self.assertEqual(page.evaluate("calls.filter(p => p.endsWith('/preview')).length"), 2)
                        page.locator("[data-extras-close]").click()
                page.evaluate("invalidRevision=true; openSettingsTransfer()")
                page.locator("#ws-settings-file").set_input_files({
                    "name": "ayarlar.json", "mimeType": "application/json",
                    "buffer": b'{"format":"vardiya-puantaj-ayarlar","settings":{"ui_settings":{}}}',
                })
                page.get_by_text("karşılaştırma yapılamadı", exact=False).wait_for()
                self.assertTrue(page.locator('[data-key="ui_settings"]').is_disabled())
            finally:
                browser.close()

    def test_recovery_list_reports_errors_without_starting_restore(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (Path(__file__).resolve().parents[1] / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  let mode = "", calls = [];
                  window.fetch = async (path, options) => {
                    calls.push([path, options?.method || "GET"]);
                    if (mode === "network") throw new Error("offline");
                    if (mode === "status") return new Response("broken", {status:503});
                    if (mode === "malformed") return new Response("{", {status:200});
                    if (mode === "shape") return new Response('{"backups":[{}]}', {status:200});
                    return new Response('{"backups":[]}', {status:200});
                  };
                """ + source)
                for mode in ("network", "status", "malformed", "shape"):
                    with self.subTest(mode=mode):
                        page.evaluate("value => { mode=value; return window.dataContinuity.openRecovery(); }", mode)
                        status = page.locator('.continuity-status[role="alert"]')
                        self.assertIn("Yedek listesi alınamadı", status.inner_text())
                        self.assertIn("Bu ekrandan kurtarma başlatılmadı", status.inner_text())
                        self.assertNotIn("yükleniyor", page.locator(".continuity-body").inner_text())
                        self.assertEqual(page.locator("#continuity-recover").count(), 0)
                page.evaluate("mode='empty'; window.dataContinuity.openRecovery()")
                page.get_by_text("Henüz yedek yok.", exact=False).wait_for()
                self.assertEqual(page.evaluate("calls.every(([path, method]) => path === '/api/backups' && method === 'GET')"), True)
            finally:
                browser.close()

    def test_delayed_recovery_list_cannot_replace_a_newer_dialog(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (Path(__file__).resolve().parents[1] / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  let resolveList, rejectList;
                  window.fetch = () => new Promise((resolve, reject) => { resolveList = resolve; rejectList = reject; });
                """ + source)
                for outcome in ("success", "failure"):
                    with self.subTest(outcome=outcome):
                        page.evaluate("() => { window.pendingRecovery = window.dataContinuity.openRecovery(); }")
                        page.evaluate("window.dataContinuity.openFullDatabaseBackup()")
                        page.evaluate("""async outcome => {
                          if (outcome === "success") resolveList(new Response('{"backups":[{"id":"backup"}]}', {status:200}));
                          else rejectList(new Error("offline"));
                          await window.pendingRecovery;
                        }""", outcome)
                        self.assertEqual(page.locator("#data-continuity-title").inner_text(), "Şifreli tam veritabanı yedeği")
                        self.assertEqual(page.locator("#continuity-db-export").count(), 1)
                        self.assertEqual(page.locator("#continuity-backup").count(), 0)
                        self.assertEqual(page.locator(".continuity-status").inner_text(), "")
            finally:
                browser.close()

    def test_encrypted_backup_download_is_not_reported_as_database_save(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        workspace = (root / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = workspace[workspace.index("(function wsWrapFetch()"):workspace.index("/* ---------- Kaldığı yerden")]
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const wsActivity = {pending:0, timer:null};
                  let saved = 0, downloads = 0, mode = "success", requests = 0;
                  const wsSavedPill = () => saved++;
                  const wsProgress = () => ({hidden:false});
                  window.fetch = async () => {
                    requests++;
                    if (mode === "network") throw new TypeError("offline");
                    if (mode === "body") return new Response(new ReadableStream({
                      start(controller) { controller.error(new TypeError("response body interrupted")); }
                    }));
                    if (mode === "short") return new Response(new TextEncoder().encode("VPSQLDB1"), {status:200});
                    if (mode === "invalid") return new Response(new Uint8Array(52), {status:200});
                    const envelope = new Uint8Array(52);
                    envelope.set(new TextEncoder().encode("VPSQLDB1"));
                    return new Response(envelope, {status:200});
                  };
                  HTMLAnchorElement.prototype.click = function() { downloads++; };
                """ + wrapper + continuity)
                page.evaluate("window.dataContinuity.openFullDatabaseBackup()")
                page.locator("#continuity-db-export-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-db-export-confirm").fill("synthetic-passphrase")
                page.locator("#continuity-db-export").click()
                status = page.locator(".continuity-status")
                status.get_by_text("indirmesi başlatıldı", exact=False).wait_for()
                self.assertIn("Dosyanın kaydedildiğini kontrol edin", status.inner_text())
                self.assertEqual(page.evaluate("saved"), 0)
                self.assertEqual(page.evaluate("downloads"), 1)
                page.evaluate("mode='network'")
                page.locator("#continuity-db-export-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-db-export-confirm").fill("synthetic-passphrase")
                page.locator("#continuity-db-export").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("Şifreli tam yedek sunucudan alınamadı", status.inner_text())
                self.assertIn("Veritabanı değiştirilmedi", status.inner_text())
                self.assertEqual(page.evaluate("downloads"), 1)
                page.evaluate("mode='body'")
                page.locator("#continuity-db-export-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-db-export-confirm").fill("synthetic-passphrase")
                page.locator("#continuity-db-export").click()
                status.get_by_text("Şifreli tam yedek aktarımı yarıda kaldı", exact=False).wait_for()
                self.assertIn("Şifreli tam yedek aktarımı yarıda kaldı", status.inner_text())
                self.assertIn("dosya indirilmedi", status.inner_text())
                self.assertEqual(page.evaluate("downloads"), 1)
                for mode in ("short", "invalid"):
                    page.evaluate("(value) => { mode = value; }", mode)
                    page.locator("#continuity-db-export").click()
                    status.get_by_text("biçimi veya boyutu geçersiz", exact=False).wait_for()
                    self.assertIn("dosya indirilmedi", status.inner_text())
                    self.assertEqual(page.evaluate("downloads"), 1)
                    self.assertEqual(page.locator("#continuity-db-export-passphrase").input_value(), "synthetic-passphrase")
                self.assertEqual(page.evaluate("requests"), 5)
                self.assertEqual(page.evaluate("saved"), 0)
            finally:
                browser.close()

    def test_encrypted_restore_preview_is_cleared_when_file_changes(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const pending = [];
                  window.fetch = () => new Promise(resolve => pending.push(resolve));
                  function completePreview() {
                    pending.shift()(new Response(JSON.stringify({
                      preview_id:"synthetic", metadata:{size_bytes:100, schema_version:10},
                      encrypted_size_bytes:152
                    }), {status:200}));
                  }
                """ + continuity)
                page.evaluate("window.dataContinuity.openFullDatabaseBackup()")
                file_input = page.locator("#continuity-db-file")
                password = page.locator("#continuity-db-passphrase")
                def choose(name):
                    file_input.set_input_files({"name": name, "mimeType": "application/octet-stream", "buffer": b"VPSQLDB1" + b"x" * 100})
                choose("first.vpsql")
                password.fill("synthetic-passphrase")
                page.locator("#continuity-db-preview").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview()")
                page.locator("#continuity-db-restore").wait_for()
                choose("second.vpsql")
                self.assertEqual(page.locator("#continuity-db-restore").count(), 0)
                self.assertIn("yeniden doğrulayın", page.locator(".continuity-status").inner_text())

                password.fill("synthetic-passphrase")
                page.locator("#continuity-db-preview").click()
                page.wait_for_function("pending.length === 1")
                choose("third.vpsql")
                page.evaluate("completePreview()")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("doğrulama sırasında değişti", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.locator("#continuity-db-restore").count(), 0)
                file_input.set_input_files({"name": "short.vpsql", "mimeType": "application/octet-stream", "buffer": b"VPSQLDB1"})
                password.fill("synthetic-passphrase")
                page.locator("#continuity-db-preview").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("şifreli tam veritabanı dosyası seçin", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.evaluate("pending.length"), 0)
            finally:
                browser.close()

    def test_package_and_pdks_mapping_reject_unsafe_numeric_person_ids(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  let personId = Number.MAX_SAFE_INTEGER, sourceName = "Kaynak", requests = [], downloads = 0, lastPdksBody = null;
                  let invalidPackage = false, invalidEnvelope = false;
                  const pdksSourceHealthMarkup = () => "";
                  HTMLAnchorElement.prototype.click = function() { downloads++; };
                  window.fetch = async (path, options = {}) => {
                    requests.push(path);
                    let result;
                    if (path.endsWith("/status")) result = {receipts:[]};
                    else if (path.includes("/package?")) result = invalidPackage ? {} : {package:{format:"vardiya-work-package",version:1,people:[{id:personId}],base:{schedule:[]},current:{schedule:[]}}};
                    else if (path.endsWith("/package/encrypt")) result = invalidEnvelope ? {} : {envelope:{
                      format:"vardiya-encrypted-work-package",version:1,kdf:"scrypt-32768-8-1",cipher:"AES-256-GCM",
                      salt:"synthetic",nonce:"synthetic",ciphertext:"synthetic"}};
                    else if (path.endsWith("/package/decrypt")) result = {package:{format:"vardiya-work-package",version:1,people:[{id:personId}],base:{schedule:[]},current:{schedule:[]}}};
                    else if (path.endsWith("/package/matching")) result = {
                      month:"2026-01", matching:[{source:{id:1,name:"Kaynak"},candidates:[]}],
                      people:[{id:personId,name:"Hedef"}]};
                    else if (path.endsWith("/package/preview")) result = {changes:[],conflicts:0};
                    else if (path.endsWith("/pdks/preview")) {
                      lastPdksBody = JSON.parse(options.body);
                      result = Object.keys(lastPdksBody.mapping).length ? {
                        records:[], comparison:{counts:{late:0,early:0,missing_punch:0,no_show:0}}, notice:"Hazır"
                      } : {matching:[{name:sourceName,candidates:[]}], people:[{id:personId,name:"Hedef"}]};
                    }
                    else throw new Error("Beklenmeyen istek: " + path);
                    return new Response(JSON.stringify(result), {status:200});
                  };
                """ + continuity)
                page.evaluate("window.dataContinuity.openPackages()")
                page.locator("#continuity-export").click()
                page.locator(".continuity-status").get_by_text("indirmesi başlatıldı", exact=False).wait_for()
                self.assertIn("kaydedildiğini kontrol edin", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.evaluate("downloads"), 1)
                page.locator("#continuity-package-encryption").select_option("encrypted")
                page.locator("#continuity-package-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-package-passphrase-confirm").fill("synthetic-passphrase")
                page.locator("#continuity-export").click()
                page.locator(".continuity-status").get_by_text("Şifreli paket indirmesi başlatıldı", exact=False).wait_for()
                self.assertIn("kaydedildiğini kontrol edin", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.evaluate("downloads"), 2)
                page.evaluate("invalidPackage = true")
                page.locator("#continuity-export").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("paketi biçimi geçersiz", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.evaluate("downloads"), 2)
                page.evaluate("invalidPackage = false; invalidEnvelope = true")
                page.locator("#continuity-package-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-package-passphrase-confirm").fill("synthetic-passphrase")
                page.locator("#continuity-export").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("yanıtının biçimi geçersiz", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.evaluate("downloads"), 2)
                page.evaluate("invalidEnvelope = false")
                page.evaluate("personId = 9007199254740992")
                page.locator("#continuity-export").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("kimliği bu ekranda güvenle işlenemiyor", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.evaluate("downloads"), 2)

                file_input = page.locator("#continuity-package-file")
                unsafe = b'{"format":"vardiya-work-package","version":1,"people":[{"id":9007199254740993}],"base":{"schedule":[]},"current":{"schedule":[]}}'
                file_input.set_input_files({"name":"unsafe.json","mimeType":"application/json","buffer":unsafe})
                page.locator("#continuity-package-load").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.evaluate("requests.filter(p => p.endsWith('/package/matching')).length"), 0)
                unsafe_row = b'{"format":"vardiya-work-package","version":1,"people":[{"id":1}],"base":{"schedule":[]},"current":{"schedule":[{"employee_id":9007199254740993}]}}'
                file_input.set_input_files({"name":"unsafe-row.json","mimeType":"application/json","buffer":unsafe_row})
                page.locator("#continuity-package-load").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.evaluate("requests.filter(p => p.endsWith('/package/matching')).length"), 0)
                encrypted = b'{"format":"vardiya-encrypted-work-package"}'
                file_input.set_input_files({"name":"encrypted.vpe","mimeType":"application/json","buffer":encrypted})
                page.locator("#continuity-package-import-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-package-load").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.evaluate("requests.filter(p => p.endsWith('/package/matching')).length"), 0)
                safe = b'{"format":"vardiya-work-package","version":1,"people":[{"id":1}],"base":{"schedule":[]},"current":{"schedule":[]}}'
                file_input.set_input_files({"name":"safe.json","mimeType":"application/json","buffer":safe})
                page.locator("#continuity-package-load").click()
                page.locator("#continuity-package-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("9007199254740992")
                page.locator("#continuity-package-compare").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.evaluate("requests.filter(p => p.endsWith('/package/preview')).length"), 0)
                page.evaluate("personId = Number.MAX_SAFE_INTEGER")
                page.locator("#continuity-package-load").click()
                page.locator("#continuity-package-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("9007199254740991")
                page.locator("#continuity-package-compare").click()
                page.locator("#continuity-package-apply").wait_for()
                self.assertEqual(page.evaluate("requests.filter(p => p.endsWith('/package/preview')).length"), 1)

                page.evaluate("personId = 9007199254740992")
                page.evaluate("window.dataContinuity.openPdks()")
                page.locator("#continuity-pdks-file").set_input_files({
                    "name":"synthetic.csv", "mimeType":"text/csv", "buffer":b"Ad\nKaynak\n"})
                page.locator("#continuity-pdks-read").click()
                page.locator("#continuity-pdks-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("9007199254740992")
                page.locator("#continuity-pdks-compare").click()
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.evaluate("requests.filter(p => p.endsWith('/pdks/preview')).length"), 1)

                page.evaluate('personId = 1; sourceName = "__proto__"; window.dataContinuity.openPdks()')
                page.locator("#continuity-pdks-file").set_input_files({
                    "name":"synthetic.csv", "mimeType":"text/csv", "buffer":b"Ad\n__proto__\n"})
                page.locator("#continuity-pdks-read").click()
                page.locator("#continuity-pdks-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-pdks-compare").click()
                page.locator("#continuity-pdks-save").wait_for()
                self.assertTrue(page.evaluate("Object.hasOwn(lastPdksBody.mapping, '__proto__')"))
                self.assertEqual(page.evaluate("lastPdksBody.mapping['__proto__']"), 1)
            finally:
                browser.close()

    def test_pdks_preview_is_invalidated_by_file_or_month_change(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const pending = [], pdksSourceHealthMarkup = () => "";
                  window.fetch = () => new Promise(resolve => pending.push(resolve));
                  function completePreview(kind) {
                    const value = kind === "matching" ? {
                      matching:[{name:"Kaynak",candidates:[]}],people:[{id:1,name:"Hedef"}]
                    } : {preview_id:"synthetic", records:[{name:"Hedef",date:"2026-03-02",employee_id:1,
                      in:"08:00",out:"16:00",pairings:[{in:"08:00",out:"16:00",rows:[1]},
                      {in:"09:00",out:"17:00",rows:[2]}]}],
                      comparison:{counts:{late:0,early:0,missing_punch:0,no_show:0}},notice:"Hazır"};
                    pending.shift()(new Response(JSON.stringify(value), {status:200}));
                  }
                """ + continuity)
                page.evaluate("window.dataContinuity.openPdks()")
                file_input = page.locator("#continuity-pdks-file")
                def choose(name):
                    file_input.set_input_files({"name":name, "mimeType":"text/csv", "buffer":b"Ad\nKaynak\n"})
                choose("first.csv")
                page.locator("#continuity-pdks-read").click()
                page.wait_for_function("pending.length === 1")
                choose("second.csv")
                page.evaluate("completePreview('matching')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("yeniden okuyup", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.locator("#continuity-pdks-compare").count(), 0)

                page.locator("#continuity-pdks-read").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview('matching')")
                page.locator("#continuity-pdks-compare").wait_for()
                choose("third.csv")
                self.assertEqual(page.locator("#continuity-pdks-compare").count(), 0)

                page.locator("#continuity-pdks-read").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview('matching')")
                page.locator("#continuity-pdks-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-pdks-compare").click()
                page.wait_for_function("pending.length === 1")
                self.assertTrue(page.locator("[data-mapping='0']").is_disabled())
                month = page.locator("#continuity-pdks-month")
                month.fill("2026-03" if month.input_value() != "2026-03" else "2026-04")
                page.evaluate("completePreview('comparison')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("yeniden okuyup", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.locator("#continuity-pdks-save").count(), 0)

                page.locator("#continuity-pdks-read").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview('matching')")
                page.locator("#continuity-pdks-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-pdks-compare").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview('comparison')")
                page.locator("#continuity-pdks-recalculate").wait_for()
                page.locator("[data-pdks-pair='0']").select_option("1")
                page.locator("#continuity-pdks-recalculate").click()
                page.wait_for_function("pending.length === 1")
                choose("fourth.csv")
                page.evaluate("completePreview('comparison')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertIn("yeniden okuyup", page.locator(".continuity-status").inner_text())
                self.assertEqual(page.locator("#continuity-pdks-save").count(), 0)
            finally:
                browser.close()

    def test_migration_recovery_and_package_previews_follow_current_inputs(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const pending = [], calls = [];
                  window.fetch = (path, options = {}) => {
                    calls.push(path);
                    if (path === "/api/backups") return Promise.resolve(new Response(JSON.stringify({
                      backups:[{id:"first"},{id:"second"}]
                    })));
                    if (path.endsWith("/status")) return Promise.resolve(new Response(JSON.stringify({actions:[],receipts:[]})));
                    return new Promise(resolve => pending.push(resolve));
                  };
                  function completePreview(kind) {
                    const data = {
                      migration:{source:"first",target:"target",notice:"Hazır",counts:{},excluded:[],
                        template_files:[],omitted_tables:{},can_apply:true,preview_id:"migration"},
                      recovery:{selections:[],preview_id:"recovery"},
                      matching:{month:"2026-03",matching:[{source:{id:1,name:"Kaynak"},candidates:[]}],
                        people:[{id:1,name:"Hedef"}]},
                      comparison:{changes:[],conflicts:0,preview_id:"package"},
                      decrypt:{package:{format:"vardiya-work-package",version:1,people:[{id:1}],
                        base:{schedule:[]},current:{schedule:[]}}}
                    };
                    pending.shift()(new Response(JSON.stringify(data[kind]), {status:200}));
                  }
                """ + continuity)
                page.evaluate("window.dataContinuity.openMigration()")
                source = page.locator("#continuity-source")
                source.fill("first")
                page.locator("#continuity-preview").click()
                page.wait_for_function("pending.length === 1")
                source.fill("second")
                page.evaluate("completePreview('migration')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.locator("#continuity-migrate").count(), 0)
                page.locator("#continuity-preview").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview('migration')")
                page.locator("#continuity-migrate").wait_for()
                source.fill("third")
                self.assertEqual(page.locator("#continuity-migrate").count(), 0)

                page.evaluate("window.dataContinuity.openRecovery()")
                page.locator("#continuity-recovery-preview").wait_for()
                page.locator("#continuity-recovery-preview").click()
                page.wait_for_function("pending.length === 1")
                month = page.locator("#continuity-month")
                month.fill("2026-03" if month.input_value() != "2026-03" else "2026-04")
                page.evaluate("completePreview('recovery')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.locator("#continuity-recover").count(), 0)
                for selector, value in (("#continuity-backup", "second"), ("#continuity-kind", "both")):
                    page.locator("#continuity-recovery-preview").click()
                    page.wait_for_function("pending.length === 1")
                    page.evaluate("completePreview('recovery')")
                    page.locator("#continuity-recover").wait_for()
                    page.locator(selector).select_option(value)
                    self.assertEqual(page.locator("#continuity-recover").count(), 0)

                page.evaluate("window.dataContinuity.openPackages()")
                package_file = page.locator("#continuity-package-file")
                plain = b'{"format":"vardiya-work-package","version":1,"people":[{"id":1}],"base":{"schedule":[]},"current":{"schedule":[]}}'
                def choose(name, data=plain):
                    package_file.set_input_files({"name":name, "mimeType":"application/json", "buffer":data})
                choose("first.json")
                page.locator("#continuity-package-load").click()
                page.wait_for_function("pending.length === 1")
                choose("second.json")
                page.evaluate("completePreview('matching')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.locator("#continuity-package-compare").count(), 0)
                page.locator("#continuity-package-load").click()
                page.wait_for_function("pending.length === 1")
                page.evaluate("completePreview('matching')")
                page.locator("#continuity-package-compare").wait_for()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-package-compare").click()
                page.wait_for_function("pending.length === 1")
                self.assertTrue(page.locator("[data-mapping='0']").is_disabled())
                choose("third.json")
                page.evaluate("completePreview('comparison')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.locator("#continuity-package-apply").count(), 0)

                choose("encrypted.vpe", b'{"format":"vardiya-encrypted-work-package"}')
                password = page.locator("#continuity-package-import-passphrase")
                password.fill("old-password")
                page.locator("#continuity-package-load").click()
                page.wait_for_function("pending.length === 1")
                password.fill("new-password")
                page.evaluate("completePreview('decrypt')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(password.input_value(), "new-password")
                self.assertEqual(page.locator("#continuity-package-apply").count(), 0)
                self.assertTrue(page.evaluate("calls.every(path => !path.endsWith('/apply'))"))
            finally:
                browser.close()

    def test_apply_failures_lock_inputs_and_discard_all_four_previews(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const pdksSourceHealthMarkup = () => "";
                  window.confirm = () => true;
                  let finishApply;
                  window.fetch = (path, options = {}) => {
                    if (path.endsWith("/apply")) return new Promise(resolve => { finishApply = resolve; });
                    const data = {
                      "/api/backups": {backups:[{id:"first"}]},
                      "/api/continuity/status": {actions:[],receipts:[]},
                      "/api/continuity/migration/preview": {source:"source",target:"target",notice:"Hazır",
                        counts:{},excluded:[],template_files:[],omitted_tables:{},can_apply:true,preview_id:"migration"},
                      "/api/continuity/backup/preview": {selections:[],preview_id:"recovery"},
                      "/api/continuity/package/matching": {month:"2026-03",
                        matching:[{source:{id:1,name:"Kaynak"},candidates:[]}],people:[{id:1,name:"Hedef"}]},
                      "/api/continuity/package/preview": {preview_id:"package",conflicts:1,
                        changes:[{key:"one",cell:["A"],before:"a",after:"b",conflict:true}]},
                      "/api/continuity/pdks/preview": options.body && JSON.parse(options.body).mapping?.Kaynak
                        ? {preview_id:"pdks",records:[{name:"Hedef",date:"2026-03-02",employee_id:1,
                           in:"08:00",out:"16:00",pairings:[{in:"08:00",out:"16:00",rows:[1]},
                           {in:"09:00",out:"17:00",rows:[2]}]}],
                           comparison:{counts:{late:0,early:0,missing_punch:0,no_show:0}},notice:"Hazır"}
                        : {matching:[{name:"Kaynak",candidates:[]}],people:[{id:1,name:"Hedef"}]}
                    };
                    if (!(path in data)) throw Error(`Beklenmeyen istek: ${path}`);
                    return Promise.resolve(new Response(JSON.stringify(data[path]), {status:200}));
                  };
                """ + continuity)
                def fail_apply(button, inputs):
                    page.evaluate("finishApply = null")
                    page.locator(button).click()
                    page.wait_for_function("typeof finishApply === 'function'")
                    for selector in inputs:
                        self.assertTrue(page.locator(selector).is_disabled(), selector)
                    page.evaluate("finishApply(new Response(JSON.stringify({error:'sentetik hata'}), {status:500}))")
                    page.locator('.continuity-status[role="alert"]').wait_for()
                    self.assertIn("Önizleme kaldırıldı", page.locator(".continuity-status").inner_text())
                    self.assertEqual(page.locator(button).count(), 0)
                    for selector in inputs:
                        if page.locator(selector).count():
                            self.assertFalse(page.locator(selector).is_disabled(), selector)
                def complete_apply(button, response):
                    page.evaluate("finishApply = null")
                    page.locator(button).click()
                    page.wait_for_function("typeof finishApply === 'function'")
                    page.evaluate("value => finishApply(new Response(JSON.stringify(value), {status:200}))", response)
                    page.get_by_text("İşlem tamamlandı", exact=True).wait_for()

                page.evaluate("window.dataContinuity.openMigration()")
                page.locator("#continuity-source").fill("source")
                page.locator("#continuity-preview").click()
                page.locator("#continuity-migrate").wait_for()
                fail_apply("#continuity-migrate", ["#continuity-source"])
                page.locator("#continuity-preview").click()
                page.locator("#continuity-migrate").wait_for()
                page.evaluate("finishApply = null")
                page.locator("#continuity-migrate").click()
                page.wait_for_function("typeof finishApply === 'function'")
                page.evaluate("""finishApply(new Response(JSON.stringify(
                    {notice:'Aktarıldı',backup_id:'backup',action_id:'action'}), {status:200}))""")
                page.get_by_text("Aktarım tamamlandı", exact=True).wait_for()

                page.evaluate("window.dataContinuity.openRecovery()")
                page.locator("#continuity-recovery-preview").wait_for()
                page.locator("#continuity-recovery-preview").click()
                page.locator("#continuity-recover").wait_for()
                fail_apply("#continuity-recover", ["#continuity-backup", "#continuity-month", "#continuity-kind"])
                page.locator("#continuity-recovery-preview").click()
                page.locator("#continuity-recover").wait_for()
                complete_apply("#continuity-recover", {"restored":1,"safety_backup":"backup"})

                page.evaluate("window.dataContinuity.openPackages()")
                page.locator("#continuity-package-file").set_input_files({
                    "name":"work.json", "mimeType":"application/json",
                    "buffer":b'{"format":"vardiya-work-package","version":1,"people":[{"id":1}],"base":{"schedule":[]},"current":{"schedule":[]}}'
                })
                page.locator("#continuity-package-load").click()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-package-compare").click()
                page.locator("[data-conflict='0']").select_option("incoming")
                fail_apply("#continuity-package-apply",
                           ["#continuity-package-file", "#continuity-package-import-passphrase", "[data-conflict='0']"])
                page.locator("#continuity-package-load").click()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-package-compare").click()
                page.locator("[data-conflict='0']").select_option("incoming")
                complete_apply("#continuity-package-apply", {"backup_id":"backup"})

                page.evaluate("window.dataContinuity.openPdks()")
                page.locator("#continuity-pdks-file").set_input_files({
                    "name":"pdks.csv", "mimeType":"text/csv", "buffer":b"Ad\nKaynak\n"
                })
                page.locator("#continuity-pdks-read").click()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-pdks-compare").click()
                page.locator("[data-pdks-pair='0']").wait_for()
                fail_apply("#continuity-pdks-save",
                           ["#continuity-pdks-file", "#continuity-pdks-month", "[data-pdks-pair='0']"])
                page.locator("#continuity-pdks-read").click()
                page.locator("[data-mapping='0']").select_option("1")
                page.locator("#continuity-pdks-compare").click()
                page.locator("#continuity-pdks-save").wait_for()
                complete_apply("#continuity-pdks-save", {"queued":True,"records":1})
            finally:
                browser.close()

    def test_encrypted_backup_locks_password_and_restore_file_during_requests(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const pending = [];
                  window.confirm = () => true;
                  HTMLAnchorElement.prototype.click = function() {};
                  window.fetch = () => new Promise(resolve => pending.push(resolve));
                  function finishBackup(kind) {
                    if (kind === "export") {
                      const bytes = new Uint8Array(52);
                      bytes.set(new TextEncoder().encode("VPSQLDB1"));
                      pending.shift()(new Response(bytes, {status:200}));
                    } else if (kind === "preview") {
                      pending.shift()(new Response(JSON.stringify({preview_id:"synthetic",
                        metadata:{size_bytes:100,schema_version:10},encrypted_size_bytes:152}), {status:200}));
                    } else pending.shift()(new Response('{"error":"sentetik hata"}', {status:500}));
                  }
                """ + continuity)
                page.evaluate("window.dataContinuity.openFullDatabaseBackup()")
                export_password = page.locator("#continuity-db-export-passphrase")
                export_confirm = page.locator("#continuity-db-export-confirm")
                export_password.fill("synthetic-passphrase")
                export_confirm.fill("synthetic-passphrase")
                page.locator("#continuity-db-export").click()
                page.wait_for_function("pending.length === 1")
                self.assertTrue(export_password.is_disabled())
                self.assertTrue(export_confirm.is_disabled())
                page.evaluate("finishBackup('export')")
                page.get_by_text("Şifreli tam veritabanı indirmesi başlatıldı", exact=False).wait_for()
                self.assertFalse(export_password.is_disabled())

                backup_file = page.locator("#continuity-db-file")
                password = page.locator("#continuity-db-passphrase")
                backup_file.set_input_files({"name":"backup.vpsql","mimeType":"application/octet-stream",
                                             "buffer":b"VPSQLDB1" + b"x" * 100})
                password.fill("synthetic-passphrase")
                page.locator("#continuity-db-preview").click()
                page.wait_for_function("pending.length === 1")
                self.assertTrue(password.is_disabled())
                page.evaluate("finishBackup('preview')")
                page.locator("#continuity-db-restore").wait_for()
                self.assertFalse(password.is_disabled())
                password.fill("synthetic-passphrase")
                page.locator("#continuity-db-restore").click()
                page.wait_for_function("pending.length === 1")
                self.assertTrue(password.is_disabled())
                self.assertTrue(backup_file.is_disabled())
                page.evaluate("finishBackup('error')")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertFalse(password.is_disabled())
                self.assertFalse(backup_file.is_disabled())
                self.assertEqual(password.input_value(), "synthetic-passphrase")
                self.assertEqual(page.locator("#continuity-db-restore").count(), 0)
                self.assertIn("mevcut veritabanını ve işlem geçmişini kontrol edin",
                              page.locator(".continuity-status").inner_text())
            finally:
                browser.close()

    def test_package_export_locks_selection_until_success_or_error(self):
        root = Path(__file__).resolve().parents[1]
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        continuity = (root / "web" / "data-continuity.js").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  let finish, fail, selectedUrl, downloads = [];
                  HTMLAnchorElement.prototype.click = function() { downloads.push(this.download); };
                  window.fetch = path => {
                    if (path.endsWith("/status")) return Promise.resolve(new Response('{"receipts":[]}'));
                    selectedUrl = path;
                    return new Promise((resolve, reject) => { finish = resolve; fail = reject; });
                  };
                """ + continuity)
                page.evaluate("window.dataContinuity.openPackages()")
                page.locator("#continuity-package-month").fill("2026-03")
                page.locator("#continuity-export").click()
                page.wait_for_function("typeof finish === 'function'")
                selectors = ("#continuity-package-month", "#continuity-lineage", "#continuity-package-encryption",
                             "#continuity-package-passphrase", "#continuity-package-passphrase-confirm")
                for selector in selectors:
                    self.assertTrue(page.locator(selector).is_disabled())
                self.assertIn("month=2026-03", page.evaluate("selectedUrl"))
                page.evaluate("""finish(new Response(JSON.stringify({package:{format:'vardiya-work-package',version:1,
                  people:[],base:{schedule:[]},current:{schedule:[]}}})))""")
                page.get_by_text("Şifresiz JSON paket indirmesi başlatıldı", exact=False).wait_for()
                self.assertEqual(page.evaluate("downloads"), ["vardiya-calisma-paketi-2026-03.json"])
                for selector in selectors:
                    self.assertFalse(page.locator(selector).is_disabled())
                page.evaluate("finish = null")
                page.locator("#continuity-export").click()
                page.wait_for_function("typeof finish === 'function'")
                page.evaluate("fail(new TypeError('offline'))")
                page.locator('.continuity-status[role="alert"]').wait_for()
                for selector in selectors:
                    self.assertFalse(page.locator(selector).is_disabled())
                self.assertEqual(page.evaluate("downloads.length"), 1)
                page.locator("#continuity-package-encryption").select_option("encrypted")
                page.locator("#continuity-package-passphrase").fill("synthetic-passphrase")
                page.locator("#continuity-package-passphrase-confirm").fill("synthetic-passphrase")
                page.evaluate("finish = null")
                page.locator("#continuity-export").click()
                page.wait_for_function("typeof finish === 'function'")
                page.evaluate("""{ const first = finish; finish = null;
                  first(new Response(JSON.stringify({package:{format:'vardiya-work-package',version:1,
                    people:[],base:{schedule:[]},current:{schedule:[]}}}))); }""")
                page.wait_for_function("typeof finish === 'function'")
                self.assertTrue(page.evaluate("selectedUrl.endsWith('/package/encrypt')"))
                for selector in selectors:
                    self.assertTrue(page.locator(selector).is_disabled())
                page.evaluate("fail(new TypeError('offline'))")
                page.locator('.continuity-status[role="alert"]').wait_for()
                self.assertEqual(page.locator("#continuity-package-passphrase").input_value(), "synthetic-passphrase")
                for selector in selectors:
                    self.assertFalse(page.locator(selector).is_disabled())
            finally:
                browser.close()

    def test_backup_mirror_never_claims_folder_proves_cloud_sync(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        code = source[source.index("async function installBackupMirror()"):source.index("/* ---------- Değişiklik geçmişinde arama")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<form id="backup-retention-form"></form>')
                page.add_script_tag(content="""
                  const el = selector => document.querySelector(selector);
                  let detected = "";
                  const request = async () => ({folder:"", suggested:"", local_suggested:"", database_synced:detected});
                """ + code)
                page.evaluate("installBackupMirror()")
                help_text = page.locator("#backup-mirror-help").inner_text()
                self.assertIn("buluta yüklendiğini doğrulamaz", help_text)
                self.assertNotIn("bulutta kalır", help_text)
                page.evaluate("""() => {document.querySelector("#backup-mirror-form").remove();
                  detected="C:\\\\OneDrive";return installBackupMirror();}""")
                self.assertIn("Bulut eşitlemesi doğrulanmadı", page.locator("#backup-mirror-help").inner_text())
            finally:
                browser.close()

    def test_comparison_never_claims_cloud_verification_and_clears_stale_result(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (Path(__file__).resolve().parents[1] / "web" / "app.js").read_text(encoding="utf-8")
        code = source[source.index("function renderBackups()"):source.index("function renderArchive()")]
        escape = source[source.index("function escapeHtml(value)"):source.index("\nfunction ", source.index("function escapeHtml(value)") + 1)]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="backup-list"></div>')
                page.add_script_tag(content="""
                  const el = (selector) => document.querySelector(selector);
                  const state = {backups:[{id:"automatic-2026-03-16.sqlite3",created_at:"2026-03-16T12:00:00Z",size_bytes:1024,template_count:1}]};
                  let backupMirrorConfigured = false;
                  let failed = false;
                  let lastRequest = null;
                  let lastError = "";
                  const request = async (path, options) => {
                    lastRequest = {path, body: JSON.parse(options.body)};
                    if (failed) throw new Error("Kopya değişti");
                    return {local_copy_matches:true,template_count:1,cloud_sync:"unknown"};
                  };
                  const toast = (message) => { lastError = message; };
                """ + escape + "\n" + code + """
                  el("#backup-list").addEventListener("click", handleBackupClick);
                  renderBackups();
                """)
                self.assertEqual(page.locator("[data-backup-verify-copy]").count(), 0)
                page.evaluate("backupMirrorConfigured=true; renderBackups()")
                button = page.locator("[data-backup-verify-copy]")
                button.click()
                self.assertEqual(page.evaluate("lastRequest"), {
                    "path": "/api/backups/verify-copy", "body": {"id": "automatic-2026-03-16.sqlite3"}})
                self.assertIn("Bulut eşitlemesi doğrulanmadı", page.locator(".backup-copy-contents").inner_text())
                page.evaluate("failed=true")
                button.click()
                self.assertEqual(page.locator(".backup-copy-contents").count(), 0)
                self.assertEqual(page.evaluate("lastError"), "Kopya değişti")
            finally:
                browser.close()
