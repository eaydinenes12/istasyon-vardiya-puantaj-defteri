import os
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class PersonnelViewBrowserTests(unittest.TestCase):
    def test_linked_leave_does_not_preselect_or_mislabel_unsafe_people(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        web = Path(__file__).resolve().parents[1] / "web"
        extras = (web / "extras.js").read_text(encoding="utf-8")
        options = extras[extras.index("function extrasPeopleOptions("):extras.index("function extrasItemLabel(")]
        linked = (web / "linked-leave.js").read_text(encoding="utf-8")
        setup = """
          const state={people:[{id:1,name:"Güvenli",active:true},
            {id:9007199254740992,name:"Büyük Bir",active:true},
            {id:9007199254740993,name:"Büyük İki",active:true}]};
          const escapeHtml=value=>String(value);
          const extrasActiveMonth=()=> "2026-10";
          const extrasDialog=()=>document.querySelector("dialog");
          const showExtras=dialog=>dialog.showModal();
          const toast=message=>{window.lastToast=message};
          const extrasRun=async (_button, run)=>{try {await run()} catch(error) {toast(error.message)}};
          const request=async ()=>({requests:[
            {id:"safe",employee_id:1,pattern:"single",kind:"annual_leave",start:"2026-10-01",end:"2026-10-01",status:"pending",revision:1},
            {id:"big1",employee_id:9007199254740992,pattern:"single",kind:"annual_leave",start:"2026-10-01",end:"2026-10-01",status:"pending",revision:1},
            {id:"big2",employee_id:9007199254740993,pattern:"single",kind:"annual_leave",start:"2026-10-01",end:"2026-10-01",status:"pending",revision:1}]});
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div><div class="extras-actions"></div></dialog>')
                page.add_script_tag(content=setup + options + linked)
                page.evaluate("window.linkedLeave.open({employee_id:9007199254740993})")
                page.locator("[data-linked-list] li").first.wait_for()
                self.assertEqual(page.locator('[name="employee_ids"] option').all_text_contents(), ["Güvenli"])
                self.assertEqual(page.locator('[name="employee_ids"] option:checked').count(), 0)
                rows = page.locator("[data-linked-list] li")
                self.assertEqual(rows.nth(1).locator("strong").inner_text(), "Personel kimliği güvenle okunamıyor")
                self.assertEqual(rows.nth(2).locator("[data-linked-action]").count(), 0)
                self.assertNotIn("Büyük Bir", page.locator("[data-linked-list]").inner_text())
                page.evaluate("""() => {
                  const button=document.createElement('button');
                  button.dataset.linkedAction='edit'; button.dataset.id='big1';
                  document.querySelector('[data-linked-list]').append(button); button.click();
                }""")
                self.assertIn("güvenle okunamadı", page.evaluate("window.lastToast"))
            finally:
                browser.close()

    def test_schedule_person_options_ignore_unsafe_and_duplicate_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("function scheduleRowsForPeople()"):script.index("async function openRotation()")]
        helpers = (Path(__file__).resolve().parents[1] / "web" / "work-editor.js").read_text(encoding="utf-8")
        helpers = helpers[:helpers.index("function openSchedulePersonRemoval(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content="""
                  const state={schedule:{entries:[
                    {employee_id:1,row_id:"safe"},{employee_id:1,row_id:"duplicate"},
                    {employee_id:9007199254740991,row_id:"boundary"},
                    {employee_id:9007199254740992,row_id:"unsafe1"},
                    {employee_id:9007199254740993,row_id:"unsafe2"}]}};
                """ + helpers + script)
                self.assertEqual(page.evaluate("scheduleRowsForPeople().map(row => row.row_id)"), ["safe", "boundary"])
            finally:
                browser.close()

    def test_employee_card_ignores_stale_response_and_preserves_person_identity(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("function employeeCardCanDiscard("):script.index("/* ---------- Kişiye özel vardiya döngüsü")]
        setup = """
          window.state = {people:[{id:1,name:"Birinci",active:true},{id:2,name:"İkinci",active:true}],schedule:{entries:[]}};
          window.extrasDialog = () => document.querySelector("dialog");
          window.showExtras = dialog => dialog.showModal();
          window.escapeHtml = value => String(value ?? "");
          window.extrasPeopleOptions = () => '<option value="1">Birinci</option><option value="2">İkinci</option>';
          window.PERSON_TAG_COLORS = [["", "Yok"]];
          window.PLANNING_CARD_DAYS = ["Pt","Sa","Ça","Pe","Cu","Ct","Pa"];
          window.personInitials = name => name.slice(0, 1);
          window.controlsTable = () => "";
          window.toast = message => {window.lastToast=message};
          window.extrasRun = async (_button, run) => {try {await run()} catch (error) {toast(error.message)}};
          window.writes = [];
          window.profile = title => ({profile:{title,rotation:[],preferences:{}},months:[],swaps:[],history:[]});
          window.request = async (path, options) => {
            if (options?.method) {writes.push(JSON.parse(options.body)); return {};}
            if (path.endsWith("employee_id=1")) return await new Promise(resolve => window.releaseFirst=resolve);
            if (path.endsWith("employee_id=2")) return profile("İkinci kart");
            throw Error("Beklenmeyen istek");
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("openEmployeeCard()")
                page.locator("#card-person").select_option("1")
                page.wait_for_function("typeof releaseFirst === 'function'")
                page.locator("#card-person").select_option("2")
                page.locator('#card-form [name="title"]').wait_for()
                self.assertEqual(page.locator('#card-form [name="title"]').input_value(), "İkinci kart")
                page.evaluate("releaseFirst(profile('Birinci kart'))")
                page.wait_for_timeout(100)
                self.assertEqual(page.locator('#card-form [name="title"]').input_value(), "İkinci kart")
                page.evaluate("""() => {
                  document.querySelector('#card-person').value='1';
                  document.querySelector('#card-form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));
                }""")
                self.assertIn("Personel seçimi değişti", page.evaluate("window.lastToast"))
                self.assertEqual(page.evaluate("writes"), [])
                page.evaluate("""() => {
                  document.querySelector('#card-person').value='2';
                  document.querySelector('#card-form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));
                }""")
                page.wait_for_function("writes.length === 1")
                self.assertEqual(page.evaluate("writes[0].employee_id"), 2)
            finally:
                browser.close()

    def test_shared_person_options_exclude_unsafe_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("function extrasPeopleOptions("):script.index("function extrasItemLabel(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<select></select>")
                page.add_script_tag(content="""
                  const escapeHtml = value => String(value);
                  const state = {people:[{id:1,name:"Güvenli",active:true},
                    {id:2,name:"Pasif",active:false},{id:9007199254740992,name:"Büyük Bir",active:true},
                    {id:9007199254740993,name:"Büyük İki",active:true}]};
                """ + script)
                page.evaluate('document.querySelector("select").innerHTML=extrasPeopleOptions("",true)')
                self.assertEqual(page.locator("option").all_text_contents(), ["Güvenli"])
                page.evaluate('document.querySelector("select").innerHTML=extrasPeopleOptions("",false)')
                self.assertEqual(page.locator("option").all_text_contents(), ["Güvenli", "Pasif · pasif"])
            finally:
                browser.close()

    def test_personnel_home_ignores_stale_response_and_mismatched_asset_actions(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("async function openPersonnelHome("):script.index("window.personnelHome =")]
        setup = """
          window.extrasActiveMonth = () => "2026-10";
          window.extrasDialog = () => document.querySelector("dialog");
          window.showExtras = dialog => dialog.showModal();
          window.escapeHtml = value => String(value);
          window.dateKey = () => "2026-10-01";
          window.toast = message => {window.lastToast=message};
          window.extrasRun = async (_button, run) => {try {await run()} catch (error) {toast(error.message)}};
          window.writes = [];
          window.request = async (path, options) => {
            if (options?.method) {writes.push({path,body:JSON.parse(options.body)}); return {};}
            if (path === "/api/personnel-overview") return {people:[
              {id:1,name:"Birinci",active:true},{id:2,name:"İkinci",active:true}]};
            if (path.startsWith("/api/schedule")) return {entries:[]};
            if (path.startsWith("/api/linked-leave/requests")) return {requests:[]};
            if (path.endsWith("employee_id=1")) return await new Promise(resolve => window.releaseFirst = resolve);
            if (path.endsWith("employee_id=2")) return {assets:[
              {id:10,category:"key",item:"İkinci anahtar",issued_at:"2026-01-01",issued_by:"Test"}]};
            throw Error("Beklenmeyen istek");
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("void openPersonnelHome()")
                page.wait_for_function("typeof releaseFirst === 'function'")
                page.locator("[data-personnel-home-person]").select_option("2")
                page.get_by_role("heading", name="İkinci").wait_for()
                page.evaluate("releaseFirst({assets:[]})")
                page.wait_for_timeout(100)
                self.assertEqual(page.locator(".personnel-home-summary h3").inner_text(), "İkinci")
                self.assertEqual(page.locator("[data-personnel-asset-return]").count(), 1)
                page.evaluate("""() => {
                  const form=document.querySelector('[data-personnel-asset-form]');
                  form.dataset.person='1'; form.elements.item.value='Yanlış';
                  form.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));
                }""")
                self.assertIn("Personel kimliği", page.evaluate("window.lastToast"))
                page.evaluate("""() => {
                  document.querySelector('[data-personnel-asset-return]').dataset.person='1';
                  document.querySelector('[data-personnel-asset-return]').click();
                }""")
                self.assertIn("Personel seçimi değişti", page.evaluate("window.lastToast"))
                self.assertEqual(page.evaluate("writes"), [])
                page.evaluate("""() => {
                  const form=document.querySelector('[data-personnel-asset-form]');
                  form.dataset.person='2';
                  form.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));
                }""")
                page.wait_for_function("writes.length === 1")
                self.assertEqual(page.evaluate("writes[0].body.employee_id"), 2)
            finally:
                browser.close()

    def test_personnel_home_reopening_ignores_earlier_open_and_render(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("async function openPersonnelHome("):script.index("window.personnelHome =")]
        setup = """
          window.extrasActiveMonth = () => "2026-10";
          window.extrasDialog = () => document.querySelector("dialog");
          window.showExtras = () => {};
          window.escapeHtml = value => String(value);
          window.dateKey = () => "2026-10-01";
          window.toast = message => {window.lastToast=message};
          window.overviewCount = 0;
          window.request = async path => {
            if (path === "/api/personnel-overview") {
              if (++overviewCount === 1) return await new Promise(resolve => window.releaseOverview = resolve);
              return {people:[{id:1,name:"Birinci",active:true},{id:2,name:"İkinci",active:true}]};
            }
            if (path.startsWith("/api/schedule")) return {entries:[]};
            if (path.startsWith("/api/linked-leave/requests")) return {requests:[]};
            if (path.endsWith("employee_id=1")) return await new Promise(resolve => window.releaseAssets = resolve);
            if (path.endsWith("employee_id=2")) return {assets:[]};
            throw Error("Beklenmeyen istek");
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog open><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("void openPersonnelHome(1)")
                page.wait_for_function("typeof releaseOverview === 'function'")
                page.evaluate("void openPersonnelHome(1)")
                page.wait_for_function("typeof releaseAssets === 'function'")
                page.evaluate("void openPersonnelHome(2)")
                page.get_by_role("heading", name="İkinci").wait_for()
                page.evaluate("""() => {
                  releaseOverview({people:[{id:1,name:"Eski",active:true}]});
                  releaseAssets({assets:[]});
                }""")
                page.wait_for_timeout(100)
                self.assertEqual(page.locator(".personnel-home-summary h3").inner_text(), "İkinci")
                self.assertEqual(page.locator("[data-personnel-home-person]").input_value(), "2")
            finally:
                browser.close()

    def test_personnel_home_refresh_preserves_drafts_and_updates_person(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("async function openPersonnelHome("):script.index("window.personnelHome =")]
        setup = """
          window.extrasActiveMonth = () => "2026-10";
          window.extrasDialog = () => document.querySelector("dialog");
          window.showExtras = () => {};
          window.escapeHtml = value => String(value);
          window.dateKey = () => "2026-10-01";
          window.toast = message => {window.lastToast=message};
          window.confirm = () => window.confirmRefresh;
          window.confirmRefresh = false;
          window.overviewCount = 0;
          window.request = async path => {
            if (path === "/api/personnel-overview") {
              if (++overviewCount === 2) return await new Promise(resolve => window.releaseRefresh = resolve);
              if (overviewCount === 4) throw Error("Sunucuya ulaşılamadı");
              if (overviewCount >= 5) return {people:[]};
              return {people:[{id:1,name:overviewCount === 1 ? "Eski" : "Güncel",active:true}]};
            }
            if (path.startsWith("/api/schedule")) return {entries:[]};
            if (path.startsWith("/api/linked-leave/requests")) return {requests:[]};
            if (path.startsWith("/api/personnel-assets")) return {assets:[]};
            throw Error("Beklenmeyen istek");
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog open><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("openPersonnelHome(1)")
                page.get_by_role("heading", name="Eski").wait_for()
                item = page.locator('[data-personnel-asset-form] [name="item"]')
                refresh = page.locator("[data-personnel-home-refresh]")
                item.fill("Taslak")
                refresh.click()
                self.assertEqual(page.evaluate("overviewCount"), 1)
                self.assertEqual(item.input_value(), "Taslak")
                page.evaluate("confirmRefresh = true")
                refresh.click()
                page.wait_for_function("typeof releaseRefresh === 'function'")
                page.locator('[data-personnel-asset-form]').evaluate(
                    "(form) => form.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}))")
                self.assertIn("Yenileme tamamlanınca", page.evaluate("lastToast"))
                item.fill("Değişen taslak")
                page.evaluate('releaseRefresh({people:[{id:1,name:"Yarış",active:true}]})')
                page.wait_for_function("!document.querySelector('[data-personnel-home-refresh]').disabled")
                self.assertEqual(item.input_value(), "Değişen taslak")
                self.assertIn("taslak korundu", page.evaluate("lastToast"))
                refresh.click()
                page.get_by_role("heading", name="Güncel").wait_for()
                self.assertEqual(page.locator('[data-personnel-asset-form] [name="item"]').input_value(), "")
                self.assertEqual(page.locator("[data-personnel-home-month]").input_value(), "2026-10")
                page.evaluate('document.querySelector("[data-personnel-asset-form] [type=submit]").disabled = true')
                refresh.click()
                self.assertEqual(page.evaluate("overviewCount"), 3)
                self.assertIn("İşlem tamamlanınca", page.evaluate("lastToast"))
                page.evaluate('document.querySelector("[data-personnel-asset-form] [type=submit]").disabled = false')
                refresh.click()
                page.wait_for_function("window.lastToast === 'Sunucuya ulaşılamadı'")
                self.assertEqual(page.locator(".personnel-home-summary h3").inner_text(), "Güncel")
                refresh.click()
                self.assertIn("Güvenle seçilebilen personel kalmadı",
                              page.locator("[data-personnel-home-content]").inner_text())
            finally:
                browser.close()

    def test_personnel_home_does_not_alias_unsafe_people_or_assets(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "extras.js").read_text(encoding="utf-8")
        script = script[script.index("async function openPersonnelHome("):script.index("window.personnelHome =")]
        setup = """
          window.extrasActiveMonth = () => "2026-10";
          window.extrasDialog = () => document.querySelector("dialog");
          window.showExtras = dialog => { if (!dialog.open) dialog.showModal(); };
          window.escapeHtml = value => String(value);
          window.dateKey = () => "2026-10-01";
          window.toast = message => {window.lastToast=message};
          window.extrasRun = async (_button, run) => {try {await run()} catch (error) {toast(error.message)}};
          window.calls = [];
          window.request = async (path, options) => {
            calls.push({path, options});
            if (path === "/api/personnel-overview") return {people:[
              {id:1,name:"Güvenli",active:true},
              {id:9007199254740992,name:"Büyük Bir",active:true},
              {id:9007199254740993,name:"Büyük İki",active:true}]};
            if (path.startsWith("/api/schedule")) return {entries:[]};
            if (path.startsWith("/api/linked-leave/requests")) return {requests:[]};
            if (path.startsWith("/api/personnel-assets")) return {assets:[
              {id:9007199254740991,category:"key",item:"Güvenli",issued_at:"2026-01-01",issued_by:"Test"},
              {id:9007199254740992,category:"key",item:"Büyük",issued_at:"2026-01-01",issued_by:"Test"},
              {id:9007199254740993,category:"key",item:"Büyük İki",issued_at:"2026-01-01",issued_by:"Test"}]};
            throw Error("Beklenmeyen istek");
          };
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("openPersonnelHome()")
                self.assertEqual(page.locator("[data-personnel-home-person] option").all_text_contents(), ["Güvenli"])
                self.assertEqual(page.locator("[data-personnel-asset-return]").count(), 1)
                self.assertEqual(page.get_by_text("Zimmet kimliği güvenle okunamadığı için iade edilemez.").count(), 2)
                page.evaluate("calls.length=0; openPersonnelHome(9007199254740992)")
                self.assertIn("Personel kimliği güvenle okunamadı", page.locator(".extras-body").inner_text())
                self.assertEqual(page.evaluate("calls.map(call => call.path)"), ["/api/personnel-overview"])
            finally:
                browser.close()

    def test_unsafe_employee_ids_cannot_be_selected_or_opened(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "table-tools.js").read_text(encoding="utf-8")
        script = script[script.index("const TT_PERSONNEL_COLUMNS"):script.index("/* ---------- Kurulum ---------- */")]
        setup = """
          window.state = {uiSettings:{}};
          window.ttSettings = () => state.uiSettings;
          window.SECTIONS = [];
          window.extrasDialog = () => document.querySelector("dialog");
          window.sent = [];
          window.request = async (path, options) => {
            if (path === "/api/personnel-overview") return {people:[
              {id:9007199254740991,name:"Güvenli",active:true},
              {id:9007199254740992,name:"Büyük Bir",active:true},
              {id:9007199254740993,name:"Büyük İki",active:true}]};
            if (path === "/api/personnel-views") return {views:[],revision:"0"};
            if (path === "/api/personnel/bulk") {
              sent.push(JSON.parse(options.body));
              return {done:[],blocked:[],errors:{}};
            }
            throw Error("Beklenmeyen istek");
          };
          window.escapeHtml = value => String(value);
          window.showExtras = dialog => dialog.showModal();
          window.toast = message => {window.lastToast=message};
          window.loadPeople = async () => {};
          window.renderSchedule = () => {};
          window.renderAttendance = () => {};
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("ttOpenPersonnel()")
                rows = page.locator(".personnel-table tbody tr")
                self.assertEqual(rows.count(), 3)
                self.assertTrue(rows.nth(1).locator("[data-p-pick]").is_disabled())
                self.assertTrue(rows.nth(2).locator("[data-p-pick]").is_disabled())
                self.assertEqual(rows.nth(1).locator("[data-p-home], [data-p-card], [data-p-leave], [data-p-record]").count(), 0)
                self.assertIn("güvenle okunamadığı", rows.nth(2).inner_text())
                page.locator("[data-p-all]").check()
                page.locator('[data-p-bulk="deactivate"]').click()
                page.wait_for_function("sent.length === 1")
                self.assertEqual(page.evaluate("sent[0].ids"), [2**53 - 1])
            finally:
                browser.close()

    def test_bulk_partial_failure_reports_updated_and_blocked_people(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "table-tools.js").read_text(encoding="utf-8")
        script = script[script.index("const TT_PERSONNEL_COLUMNS"):script.index("/* ---------- Kurulum ---------- */")]
        setup = """
          window.state = {uiSettings:{}};
          window.ttSettings = () => state.uiSettings;
          window.SECTIONS = [];
          window.extrasDialog = () => document.querySelector("dialog");
          window.request = async path => {
            if (path === "/api/personnel-overview") {
              if (window.failRefresh) throw Error("Liste bağlantısı kesildi");
              return {people:[{id:1,name:"Bir",active:true},{id:2,name:"İki",active:true}]};
            }
            if (path === "/api/personnel-views") return {views:[],revision:"0"};
            if (path === "/api/personnel/bulk") {
              if (window.failBulk) throw Error("Bağlantı kesildi");
              return {done:[1],blocked:[2],errors:{"2":"Personel bulunamadı."}};
            }
            throw Error("Beklenmeyen istek");
          };
          window.escapeHtml = value => String(value);
          window.showExtras = dialog => dialog.showModal();
          window.toast = (message, error) => {window.lastToast = {message, error};};
          window.loadPeople = async () => {};
          window.renderSchedule = () => {};
          window.renderAttendance = () => {};
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_script_tag(content=setup + script)
                page.evaluate("ttOpenPersonnel()")
                page.locator("[data-p-all]").check()
                page.locator('[data-p-bulk="deactivate"]').click()
                page.wait_for_function("window.lastToast !== undefined")
                toast = page.evaluate("window.lastToast")
                self.assertTrue(toast["error"])
                self.assertIn("1 personel güncellendi", toast["message"])
                self.assertIn("1 kişi güncellenmedi", toast["message"])
                self.assertIn("İki: Personel bulunamadı", toast["message"])
                page.evaluate("window.failRefresh = true; window.lastToast = undefined")
                page.locator('[data-p-bulk="deactivate"]').click()
                page.wait_for_function("window.lastToast !== undefined")
                toast = page.evaluate("window.lastToast")
                self.assertIn("1 personel güncellendi", toast["message"])
                self.assertIn("Personel listesi yenilenemedi", toast["message"])
                self.assertIn("Liste bağlantısı kesildi", toast["message"])
                page.evaluate("window.failRefresh = false")
                page.evaluate("window.failBulk = true; window.lastToast = undefined")
                page.locator('[data-p-bulk="deactivate"]').click()
                page.wait_for_function("window.lastToast !== undefined")
                toast = page.evaluate("window.lastToast")
                self.assertTrue(toast["error"])
                self.assertIn("Bağlantı kesildi", toast["message"])
                self.assertIn("Bazı kişiler değişmiş olabilir", toast["message"])
                self.assertIn("personel listesini kontrol edin", toast["message"])
            finally:
                browser.close()

    def test_select_clear_and_delete_saved_views(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        script = (Path(__file__).resolve().parents[1] / "web" / "table-tools.js").read_text(encoding="utf-8")
        script = script[script.index("const TT_PERSONNEL_COLUMNS"):script.index("/* ---------- Kurulum ---------- */")]
        setup = """
          window.state = {uiSettings: {personnel_views: [
            {name:"İlk", filters:{search:"ilk",status:"all",section:"",staff:""}, columns:[]},
            {name:"İkinci", filters:{search:"ikinci",status:"active",section:"",staff:""}, columns:["phone","title"]}
          ]}};
          window.ttSettings = () => state.uiSettings;
          window.SECTIONS = [];
          window.extrasDialog = () => document.querySelector("dialog");
          window.viewRevision = 0;
          window.request = async (path, options) => {
            if (path === "/api/personnel-overview") return {people:[]};
            if (path !== "/api/personnel-views") throw Error("Beklenmeyen istek");
            if (options?.method === "PUT") {
              const payload = JSON.parse(options.body);
              if (payload.revision !== String(viewRevision)) throw Error("Listeleri yenileyin");
              state.uiSettings.personnel_views = payload.views;
              viewRevision++;
            }
            return {views:structuredClone(state.uiSettings.personnel_views), revision:String(viewRevision)};
          };
          window.escapeHtml = value => String(value).replace(/[&<>"']/g, c =>
            ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
          window.showExtras = dialog => dialog.showModal();
          window.toast = () => {};
          window.confirm = () => true;
          window.prompt = () => "Yeni";
        """
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<dialog><div class="extras-body"></div></dialog>')
                page.add_style_tag(path=str(Path(__file__).resolve().parents[1] / "web" / "app.css"))
                page.add_script_tag(content=setup)
                page.add_script_tag(content=script)
                page.evaluate("ttOpenPersonnel()")
                saved = page.locator('[data-p="saved"]')
                saved.select_option("1")
                self.assertEqual(saved.input_value(), "1")
                self.assertEqual(page.locator('[data-p="search"]').input_value(), "ikinci")
                self.assertTrue(page.locator('[data-p-col="phone"]').is_checked())
                self.assertEqual(page.locator(".personnel-table th").all_text_contents()[3:5], ["Görev", "Telefon"])
                saved.select_option("")
                self.assertEqual(page.locator('[data-p="search"]').input_value(), "ikinci")
                saved.select_option("0")
                self.assertEqual(saved.input_value(), "0")
                self.assertEqual(page.locator('[data-p="search"]').input_value(), "ilk")
                self.assertEqual(page.locator("[data-p-col]:checked").count(), 0)
                page.locator('[data-p-act="delete-view"]').click()
                self.assertEqual(saved.input_value(), "")
                self.assertEqual(page.evaluate("state.uiSettings.personnel_views.map(v => v.name)"), ["İkinci"])
                page.locator('[data-p-act="save-view"]').click()
                self.assertEqual(saved.input_value(), "1")
                self.assertEqual(page.evaluate("state.uiSettings.personnel_views[1].columns"), [])
                saved.select_option("0")
                page.locator(".personnel-columns summary").click()
                page.locator('[data-p-move="phone"][data-p-direction="-1"]').click()
                self.assertEqual(page.evaluate("document.activeElement.dataset.pMove"), "phone")
                page.locator('[data-p-width="phone"]').fill("240")
                page.locator('[data-p-width="phone"]').press("Tab")
                self.assertEqual(page.locator(".personnel-table th").all_text_contents()[3:5], ["Telefon", "Görev"])
                self.assertEqual(page.locator(".personnel-table col").nth(3).get_attribute("style"), "width:240px")
                self.assertAlmostEqual(page.locator(".personnel-table th").nth(3).bounding_box()["width"], 240, delta=2)
                page.locator('[data-p-act="save-view"]').click()
                self.assertEqual(page.evaluate("state.uiSettings.personnel_views[1].columns"), ["phone", "title"])
                self.assertEqual(page.evaluate("state.uiSettings.personnel_views[1].widths.phone"), 240)
                saved.select_option("0")
                saved.select_option("1")
                self.assertEqual(page.locator(".personnel-table th").all_text_contents()[3:5], ["Telefon", "Görev"])
                self.assertEqual(page.locator(".personnel-table col").nth(3).get_attribute("style"), "width:240px")
                page.locator('[data-p-width="phone"]').fill("601")
                page.locator('[data-p-width="phone"]').press("Tab")
                self.assertEqual(page.locator('[data-p-width="phone"]').input_value(), "240")
                page.locator('[data-p-width="phone"]').fill("")
                page.locator('[data-p-width="phone"]').press("Tab")
                self.assertEqual(page.locator(".personnel-table col").count(), 0)
                page.evaluate("viewRevision++")
                page.locator('[data-p-act="save-view"]').click()
                self.assertEqual(page.evaluate("state.uiSettings.personnel_views[1].widths.phone"), 240)
                page.locator('[data-p-act="refresh-views"]').click()
                self.assertEqual(page.locator(".personnel-table th").all_text_contents()[3:5], ["Telefon", "Görev"])
                self.assertEqual(page.locator(".personnel-table col").count(), 0)
                page.locator('[data-p-act="save-view"]').click()
                self.assertEqual(page.evaluate("state.uiSettings.personnel_views[1].widths"), {})
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
