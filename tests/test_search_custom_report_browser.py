import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required")
class CustomReportSearchBrowserTests(unittest.TestCase):
    def test_report_catalog_search_opens_real_reports(self):
        import tempfile
        import threading
        import custom_reports
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                report = custom_reports.create(store, {"name": "Yakıt özeti", "fields": ["name"], "active_only": False})
                for index in range(1, 50):
                    last_report = custom_reports.create(store, {
                        "name": f"Rapor {index:02}", "fields": ["name"], "active_only": False,
                    })
                store.add_people(["Sentetik Personel"])
                store.add_people([f"Arama Personel {index:02}" for index in range(10)])
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openSearch === 'function'")
                        for width in (390, 1280):
                            page.set_viewport_size({"width": width, "height": 844})
                            page.evaluate("openSearch()")
                            dialog = page.locator("#search-dialog")
                            self.assertGreater(dialog.locator("#ws-command-results [data-command]").count(), 0)
                            self.assertGreater(dialog.locator("#ws-search-other [data-report]").count(), 0)
                            self.assertGreater(dialog.locator("#ws-search-other [data-operations-report]").count(), 0)
                            page.locator("#extras-search-input").press("Enter")
                            self.assertTrue(dialog.evaluate("(node) => node.open"))
                            dialog.locator('#ws-search-other [data-report="3"]').click()
                            page.locator("#reports-dialog[open]").wait_for()
                            page.wait_for_function("document.activeElement === document.querySelector('#report-yearly')")
                            page.locator('#reports-dialog [data-close-dialog="reports-dialog"]').first.click()
                        page.set_viewport_size({"width": 390, "height": 844})
                        page.evaluate("openSearch()")
                        page.locator("#extras-search-input").fill("Arama Personel")
                        page.locator("#extras-search-results [data-search-more]").wait_for()
                        page.evaluate("""async () => {
                          await request("/api/people", {method:"POST", body:JSON.stringify({name:"Arama Personel 11"})});
                        }""")
                        page.locator("#extras-search-results [data-search-more]").click()
                        page.get_by_text("Personel listesi veya kayıtlı vardiya ayları değişti", exact=False).wait_for()
                        self.assertEqual(page.locator("#extras-search-results .search-result").count(), 0)
                        page.locator("#extras-search-results [data-search-refresh]").click()
                        page.locator("#extras-search-results [data-search-more]").wait_for()
                        page.evaluate("""async () => {
                          const people = await request('/api/search?q=Arama%20Personel');
                          const month = '2026-10';
                          const schedule = await request('/api/schedule?month=' + month);
                          await request('/api/schedule', {method:'PUT', body:JSON.stringify({
                            month, revision:schedule.revision, entries:[{
                              row_id:'search-snapshot', employee_id:people.results[0].id,
                              section:'MARKET', slot:1, days:{'2026-10-05':{kind:'weekly_off'}}
                            }]
                          })});
                        }""")
                        page.locator("#extras-search-results [data-search-more]").click()
                        page.get_by_text("Personel listesi veya kayıtlı vardiya ayları değişti", exact=False).wait_for()
                        self.assertEqual(page.locator("#extras-search-results .search-result").count(), 0)
                        page.locator("#extras-search-results [data-search-refresh]").click()
                        page.locator("#extras-search-results [data-month='2026-10']").first.wait_for()
                        page.locator("#extras-search-input").fill("raporlar")
                        page.wait_for_function("document.querySelectorAll('#ws-search-custom [data-custom-search]').length === 50")
                        with Store(path) as store:
                            renamed = custom_reports.update(store, last_report["id"], last_report, {
                                "name": "Yenilenmiş rapor", "fields": ["name"], "active_only": False,
                            })
                        self.assertEqual(page.locator("#ws-search-custom").get_by_text("Yenilenmiş rapor").count(), 0)
                        page.locator("#search-dialog").get_by_role("button", name="Aramayı yenile", exact=True).click()
                        page.locator("#ws-search-custom").get_by_text("Yenilenmiş rapor").wait_for()
                        self.assertEqual(page.locator("#extras-search-input").input_value(), "raporlar")
                        with Store(path) as store:
                            custom_reports.update(store, renamed["id"], renamed, {
                                "name": "Rapor 49", "fields": ["name"], "active_only": False,
                            })
                        page.locator("#search-dialog .dialog-close").click()
                        page.evaluate("openSearch()")
                        page.locator("#extras-search-input").fill("raporlar")
                        page.locator("#ws-command-results").get_by_text("Denkleştirme raporu").click()
                        page.locator("#balancing-report-dialog[open]").wait_for()
                        balancing = page.locator("#balancing-report-dialog")
                        self.assertIn("kayıtlı vardiyalar", balancing.inner_text().lower())
                        self.assertIn("fiili çalışma, bordro veya yasal uygunluk kanıtı değildir", balancing.inner_text())
                        self.assertIn("elle girilen fazla mesai", balancing.inner_text())
                        self.assertIn("sabit çalışma düzeni", balancing.inner_text())
                        self.assertIn("puantaj koduyla değişmez", balancing.inner_text())
                        self.assertIn("Eşik aşımı", balancing.inner_text())
                        page.locator("#balancing-report-dialog .dialog-close").click()
                        export_requests = []
                        page.on("request", lambda request: export_requests.append(request.url)
                                if request.method == "POST" and "/api/reports/" in request.url else None)
                        for query, label, selector in (
                            ("bordro csv", "Bordro aktarımı (CSV)", '[data-report-payroll="csv"]'),
                            ("personel aylik pdf", "Personel aylık özeti", "#report-person-pdf"),
                            ("yillik puantaj xlsx", "Yıllık puantaj özeti", "#report-yearly"),
                        ):
                            page.evaluate("openSearch()")
                            page.locator("#extras-search-input").fill(query)
                            page.locator("#ws-search-other").get_by_text(label, exact=False).click()
                            page.locator("#reports-dialog[open]").wait_for()
                            page.wait_for_function("(selector) => document.activeElement === document.querySelector(selector)", arg=selector)
                            if selector == "#report-person-pdf":
                                self.assertIn("devam sayfasında yer alır", page.locator("#person-report-title").locator("..").inner_text())
                            page.locator('#reports-dialog [data-close-dialog="reports-dialog"]').first.click()
                        for query, label, tool in (
                            ("plan kalite rapor", "Plan kalite", "quality"),
                            ("asgari personel rapor", "Kadro kuralları", "rules"),
                            ("acil devamsızlık rapor", "Acil devamsızlık", "emergency"),
                            ("yayımlanan plan rapor", "Yayın farkı", "publish"),
                            ("puantaj onay rapor", "Ay kapanışı", "closing"),
                            ("dinlenme rapor", "Yorgunluk örüntüsü", "fatigue"),
                            ("mesai eğilim rapor", "Dönem eğilimleri", "trends"),
                            ("şube karşılaştırma rapor", "Şube karşılaştırma", "branch"),
                            ("bütçe simülasyon rapor", "Maliyet simülasyonu", "cost"),
                            ("işe giriş rapor", "Personel geçişi", "lifecycle"),
                            ("geçici görevlendirme rapor", "Geçici görevlendirme", "assignments"),
                            ("izin çakışma rapor", "İzin çakışmaları", "leave"),
                            ("puantaj düzeltme rapor", "Puantaj düzeltme kutusu", "corrections"),
                            ("mola kapsama rapor", "Mola ve görev devri", "activities"),
                            ("kasa pompa rapor", "Görev noktaları", "taskPoints"),
                            ("vardiya değişim rapor", "Karşılıklı vardiya takası", "mutualSwaps"),
                            ("eksik personel rapor", "Açık vardiyalar", "openShifts"),
                        ):
                            page.evaluate("openSearch()")
                            page.locator("#extras-search-input").fill(query)
                            if tool == "fatigue":
                                page.locator("#ws-search-other").get_by_text(label, exact=False).wait_for()
                                page.locator("#extras-search-input").press("Enter")
                            else:
                                page.locator("#ws-search-other").get_by_text(label, exact=False).click()
                            dialog = page.locator("#operations-center[open]")
                            dialog.locator(f'[data-ops-tool="{tool}"][aria-pressed="true"]').wait_for()
                            dialog.locator("[data-ops-content] [aria-label='Yükleniyor']").wait_for(state="hidden")
                            self.assertEqual(dialog.locator("[data-ops-content] [role='alert']").count(), 0)
                            if tool == "cost":
                                self.assertIn("sabit çalışma düzeninden", dialog.locator("[data-ops-content]").inner_text())
                            dialog.locator("[data-extras-close]").first.click()
                        page.evaluate("openSearch()")
                        page.locator("#extras-search-input").fill("dinlenme rapor")
                        page.locator("#ws-search-other [data-operations-report]").wait_for()
                        page.evaluate("window.originalAccessCanAdmin = accessCanAdmin; accessCanAdmin = () => false")
                        page.locator("#ws-search-other [data-operations-report]").click()
                        self.assertEqual(page.locator("#operations-center[open]").count(), 0)
                        page.evaluate("openSearch()")
                        self.assertEqual(page.locator("#ws-search-other [data-operations-report]").count(), 0)
                        self.assertGreater(page.locator("#ws-search-other [data-report]").count(), 0)
                        page.locator("#extras-search-input").fill("dinlenme rapor")
                        self.assertEqual(page.locator("#ws-search-other [data-operations-report]").count(), 0)
                        page.locator("#search-dialog .dialog-close").click()
                        page.evaluate("accessCanAdmin = window.originalAccessCanAdmin")
                        self.assertEqual(export_requests, [])
                        page.evaluate("openSearch()")
                        page.locator("#extras-search-input").fill("raporlar")
                        page.locator("#ws-search-custom").get_by_text("Yakıt özeti").click()
                        choice = page.locator("#custom-report-choice")
                        choice.wait_for()
                        self.assertEqual(choice.input_value(), report["id"])
                        page.locator("#custom-report-month").fill("2026-10")
                        page.locator("#custom-report-compare-month").fill("2026-09")
                        page.locator('#custom-report-count-codes input[value="R"]').check()
                        page.locator('#custom-report-count-codes input[value="Ü"]').check()
                        page.locator("[data-custom-run]").click()
                        result = page.locator("#custom-report-result")
                        result.get_by_text("Ek puantajdaki R kodu sayısı", exact=True).wait_for()
                        self.assertTrue(result.get_by_text("Ek puantajdaki Ü kodu sayısı", exact=True).is_visible())
                        dimensions = page.evaluate("""() => {
                          const body = document.querySelector('#custom-reports-dialog .extras-body');
                          return [body.scrollWidth, body.clientWidth];
                        }""")
                        self.assertLessEqual(dimensions[0], dimensions[1] + 1)
                        page.locator("#custom-reports-dialog .dialog-close").click()
                        page.evaluate("openSearch()")
                        page.locator("#extras-search-input").fill("raporlar")
                        page.wait_for_function("document.querySelectorAll('#ws-search-custom [data-custom-search]').length === 50")
                        page.locator("#ws-search-custom").get_by_text("Rapor 49").click()
                        page.wait_for_function("id => document.querySelector('#custom-reports-dialog[open] #custom-report-choice')?.value === id",
                                               arg=last_report["id"])
                        self.assertEqual(page.locator("#custom-report-choice").input_value(), last_report["id"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_custom_report_result_scrolls_without_widening_mobile_dialog(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        css = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.set_content("""<dialog id="custom-reports-dialog" class="extras-dialog quick-entry-dialog" open>
                  <div class="extras-body">
                    <p>Rapor açıklaması bu pencerenin içinde okunabilir kalmalıdır.</p>
                    <div class="forms-fields"><label>Ek puantaj kodu sayısı<select><option>Raporlu</option></select></label></div>
                    <div class="dialog-footer"><button>Raporu çalıştır</button><button>Görüntülenen raporu Excel'e aktar</button>
                      <button>Tanımı düzenle</button><button>Tanımı sil</button></div>
                    <div id="custom-report-result"><div class="continuity-scroll"><table class="archive-table">
                      <tr><th>Personel</th><th>Ek puantajdaki R kodu sayısı</th>
                        <th>Ek puantajdaki R kodu sayısı · 2026-09</th><th>Ek puantajdaki R kodu sayısı · fark</th></tr>
                      <tr><td>Sentetik personel</td><td>2</td><td>1</td><td>1</td></tr>
                    </table></div></div>
                  </div></dialog>""")
                page.add_style_tag(content=css)
                dimensions = page.evaluate("""() => {
                  const dialog = document.querySelector('#custom-reports-dialog');
                  const body = dialog.querySelector('.extras-body');
                  const scroll = dialog.querySelector('.continuity-scroll');
                  return {dialog:dialog.clientWidth, body:body.scrollWidth, bodyClient:body.clientWidth,
                    table:scroll.scrollWidth, tableClient:scroll.clientWidth};
                }""")
                self.assertLessEqual(dimensions["body"], dimensions["bodyClient"] + 1, dimensions)
                self.assertGreater(dimensions["table"], dimensions["tableClient"])
            finally:
                browser.close()

    def test_search_is_scoped_safe_and_opens_selected_report(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        source = source[source.index("function wsNormalize(text)"):source.index("/* ---------- Bugünün özeti")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const EXTRAS_MENU = [];
                  let admin = true, finish, opened = "", customCalls = 0;
                  const accessCanAdmin = () => admin;
                  const escapeHtml = v => String(v).replaceAll("&","&amp;").replaceAll("<","&lt;")
                    .replaceAll(">","&gt;").replaceAll('"',"&quot;");
                  const extrasMonthLabel = month => month;
                  const request = async path => path === "/api/archive" ? {months:[]} :
                    (++customCalls, new Promise(resolve => {finish = resolve;}));
                  const openCustomReports = async id => {opened = id;};
                  const toast = message => {opened = "error:" + message;};
                  const switchView = async () => true;
                  const openReportsDialog = () => {};
                  const monthEndGoTo = async () => {};
                  let openSearch = () => {
                    document.querySelector("#search-dialog")?.remove();
                    const dialog = document.createElement("dialog"); dialog.id = "search-dialog";
                    dialog.innerHTML = '<div class="dialog-heading"><h2></h2></div><input id="extras-search-input"><div id="extras-search-results"></div>';
                    document.body.append(dialog); dialog.showModal();
                  };
                """ + source)
                page.evaluate("openSearch()")
                search = page.locator("#extras-search-input")
                search.fill("eski")
                page.wait_for_function("typeof finish === 'function'")
                search.fill("Yakıt")
                page.evaluate("""finish({reports:[
                  {id:"r1",name:"Yakıt <img src=x>"},
                  {id:"r2",name:"Eski rapor"}]})""")
                result = page.locator("#ws-search-custom")
                result.get_by_text("Yakıt <img src=x>").wait_for()
                self.assertEqual(result.locator("img").count(), 0)
                self.assertNotIn("Eski rapor", result.inner_text())
                page.keyboard.press("Enter")
                page.wait_for_function("opened === 'r1'")
                page.evaluate("admin=false; openSearch()")
                page.locator("#extras-search-input").fill("Yakıt")
                page.wait_for_timeout(50)
                self.assertEqual(page.locator("#ws-search-custom").inner_text(), "")
                self.assertEqual(page.evaluate("customCalls"), 1)
                page.evaluate("admin=true; finish=undefined; openSearch()")
                page.locator("#extras-search-input").fill("Yakıt")
                page.wait_for_function("typeof finish === 'function'")
                page.evaluate('admin=false; finish({reports:[{id:"r1",name:"Yakıt"}]})')
                page.wait_for_timeout(50)
                self.assertEqual(page.locator("#ws-search-custom").inner_text(), "")
                page.evaluate("""() => {
                  admin = true; finish = undefined;
                  for (const label of ["Adil dağılım raporu", "Denkleştirme raporu",
                    "Excel çıktı önizlemesi", "Kişisel vardiya kartı (PNG)",
                    "PDKS ↔ plan mutabakatı", "Yayınlanan plan farkı"]) {
                    EXTRAS_MENU.push([label, () => {opened = label;}]);
                  }
                  openSearch();
                }""")
                search = page.locator("#extras-search-input")
                search.fill("raporlar")
                page.wait_for_function("typeof finish === 'function'")
                page.evaluate('finish({reports:[{id:"r1",name:"Yakıt"}]})')
                commands = page.locator("#ws-command-results")
                for label in ("Adil dağılım raporu", "Denkleştirme raporu", "Excel çıktı önizlemesi",
                              "Kişisel vardiya kartı (PNG)", "PDKS ↔ plan mutabakatı", "Yayınlanan plan farkı"):
                    self.assertEqual(commands.get_by_text(label, exact=False).count(), 1)
                self.assertEqual(page.locator("#ws-search-custom").get_by_text("Yakıt").count(), 1)
                commands.get_by_text("Adil dağılım raporu", exact=False).click()
                page.wait_for_function("opened === 'Adil dağılım raporu'")
                page.evaluate("admin=true; finish=undefined; openSearch()")
                page.locator("#extras-search-input").fill("rapor")
                page.wait_for_function("typeof finish === 'function'")
                page.evaluate("""finish({reports:Array.from({length:50}, (_, i) =>
                  ({id:'r'+i, name:'Rapor '+String(i+1).padStart(2,'0')}))})""")
                page.wait_for_function("document.querySelectorAll('#ws-search-custom [data-custom-search]').length > 0")
                self.assertEqual(page.locator("#ws-search-custom [data-custom-search]").count(), 50)
                page.locator("#ws-search-custom").get_by_text("Rapor 50").click()
                page.wait_for_function("opened === 'r49'")
            finally:
                browser.close()
