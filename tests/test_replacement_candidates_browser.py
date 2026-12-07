import json
import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class ReplacementCandidatesBrowserTests(unittest.TestCase):
    def test_share_revoke_button_requests_confirmation_and_refreshes(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        active = [True]
        writes = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()

                def respond(route):
                    request = route.request
                    if request.url.endswith("/api/people"):
                        payload = {"people": [{"id": 1, "name": "Sentetik"}]}
                    elif request.url.endswith("/api/document-workflows/shares"):
                        payload = {"shares": [{
                            "id": "test-share", "person_name": "Sentetik", "month": "2026-10",
                            "expires_at": "2026-12-13", "active": active[0],
                        }]}
                    elif request.url.endswith("/api/document-workflows/shares/test-share/revoke"):
                        writes.append(request.method)
                        active[0] = False
                        payload = {"ok": True}
                    else:
                        route.fulfill(status=200, content_type="text/html", body="<html><body></body></html>")
                        return
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

                page.route("**/*", respond)
                page.goto("http://test.local/")
                page.add_script_tag(content=source)
                page.evaluate("window.documentWorkflows.openShares()")
                button = page.locator("[data-revoke-share]")
                button.wait_for()
                page.once("dialog", lambda dialog: dialog.dismiss())
                button.click()
                self.assertEqual(writes, [])
                page.once("dialog", lambda dialog: dialog.accept())
                button.click()
                page.get_by_text("süresi dolmuş / iptal edilmiş", exact=False).wait_for()
                self.assertEqual(writes, ["POST"])
                self.assertEqual(page.locator("[data-revoke-share]").count(), 0)
            finally:
                browser.close()

    def test_period_review_excludes_unsafe_decisions(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "access-services.js").read_text(encoding="utf-8")
        period = source[source.index("  async function periodReviews()"):source.index("  EXTRAS_MENU.push")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const body = document.querySelector("main");
                  const dialog = () => body, e = value => String(value), extrasActiveMonth = () => "2026-10";
                  const fail = (_body, error) => { body.querySelector("[data-error]").textContent = error.message; };
                  let calls = 0;
                  const call = async () => { calls++; };
                  const request = async () => ({publications:[{
                    id:"a".repeat(32), month:"2026-10", published_at:"2026-10-01", actor:"Admin",
                    people:[9007199254740991,9007199254740992,9007199254740993].map((id, i) => ({
                      id, name:"Personel " + i, response:{kind:"confirm",reason:"",at:"2026-10-01"}, decision:null
                    }))
                  }]});
                """ + period)
                page.evaluate("periodReviews()")
                page.wait_for_selector("[data-decision]", state="attached")
                page.locator("[data-publications] details").first.evaluate("(element) => { element.open = true; }")
                self.assertEqual(page.locator("[data-decision]").count(), 1)
                self.assertEqual(page.get_by_text("Personel kimliği güvenle okunamadığı için karar verilemez.").count(), 2)
                page.evaluate("""() => {
                    const form = document.querySelector("[data-decision]");
                    form.dataset.employee = "9007199254740992";
                    form.elements.note.value = "Kontrol edildi";
                    form.dispatchEvent(new SubmitEvent("submit", {bubbles:true, cancelable:true,
                      submitter: form.querySelector('button[value="accepted"]')}));
                }""")
                self.assertIn("güvenle okunamadı", page.locator("[data-error]").inner_text())
                self.assertEqual(page.evaluate("calls"), 0)
            finally:
                browser.close()

    def test_leave_and_sick_selection_excludes_unsafe_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "controls.js").read_text(encoding="utf-8")
        options = source[source.index("function controlsPeopleOptions"):source.index("async function openPayroll")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<select></select>")
                page.add_script_tag(content="""
                    const state = {people:[{id:1,name:"Güvenli",active:true},
                      {id:9007199254740992,name:"Büyük Bir",active:true},
                      {id:9007199254740993,name:"Büyük İki",active:true}]};
                    const escapeHtml = value => String(value);
                """ + options)
                page.evaluate('document.querySelector("select").innerHTML = controlsPeopleOptions()')
                self.assertEqual(page.locator("option").all_text_contents(), ["Güvenli"])
            finally:
                browser.close()

    def test_share_and_calendar_selection_excludes_unsafe_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "document-workflows.js").read_text(encoding="utf-8")
        share_screen = source[source.index("  async function openShares()"):source.index("  async function openBackups()")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                    const body = document.querySelector("main"), state = {scheduleMonth:"2026-03"}, API = "/api/document-workflows";
                    let persons = [{id:1,name:"Güvenli"}, {id:9007199254740992,name:"Büyük Bir"},
                                   {id:9007199254740993,name:"Büyük İki"}];
                    const people = async () => persons, api = async () => ({shares:[]});
                    const escape = value => String(value);
                    const openPanel = (title, hint, markup) => { body.innerHTML = markup; };
                """ + share_screen)
                page.evaluate("openShares()")
                options = page.locator('#easy-share-form select[name="employee_id"] option')
                self.assertEqual(options.all_text_contents(), ["Güvenli"])
                page.evaluate("persons = [{id:9007199254740992,name:'Büyük'}]; openShares()")
                self.assertEqual(options.all_text_contents(), ["Güvenle seçilebilen personel yok"])
                self.assertEqual(options.first.get_attribute("value"), "")
            finally:
                browser.close()

    def test_absence_cancel_with_real_server_and_browser(self):
        import tempfile
        import threading
        from unittest.mock import patch
        import operations
        import planning
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                person = store.add_people(["Ada Synthetic"])[0]
                entries = scheduling.normalize_schedule_entries("2026-10", [{
                    "row_id": "ada", "employee_id": person["id"], "section": "MARKET",
                    "days": {"2026-10-12": {"kind": "work", "start": "08:00", "end": "16:00"}},
                }], store.people())
                store.save_schedule_month("2026-10", entries, store.schedule_month("2026-10")["revision"])
                before = store.schedule_month("2026-10")
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            entered, release = threading.Event(), threading.Event()
            original = planning.skill_items

            def delayed(*args, **kwargs):
                entered.set()
                if not release.wait(10):
                    raise RuntimeError("Test hesaplaması zaman aşımına uğradı.")
                return original(*args, **kwargs)

            try:
                with patch.object(planning, "skill_items", side_effect=delayed):
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                        try:
                            page = browser.new_page(viewport={"width": 390, "height": 844})
                            page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                            page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                            page.evaluate("window.operationsTools.open('emergency')")
                            form = page.locator("[data-absence-simulation]")
                            form.wait_for()
                            form.locator('[name="employee_ids"]').select_option(str(person["id"]))
                            form.locator('[name="date"]').fill("2026-10-12")
                            form.locator('button[type="submit"]').click()
                            self.assertTrue(entered.wait(10))
                            form.locator("[data-absence-cancel]").click()
                            page.locator("[data-absence-status]").get_by_text("Durdurma istendi", exact=False).wait_for()
                            release.set()
                            page.locator("[data-absence-status]").get_by_text("Senaryo durduruldu", exact=False).wait_for()
                            self.assertEqual(page.locator("[data-absence-simulation-result]").inner_text(), "")
                            self.assertTrue(form.locator("[data-absence-cancel]").is_disabled())
                        finally:
                            release.set()
                            browser.close()
                with Store(path) as store:
                    self.assertEqual(store.schedule_month("2026-10"), before)
            finally:
                release.set()
                server.shutdown()
                thread.join()
                server.server_close()

    def test_emergency_leave_impact_real_server(self):
        import tempfile
        import threading
        from datetime import datetime, timezone
        import operations
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                operations.initialize(store.connection)
                people = store.add_people(["Ada Synthetic", "Bora Synthetic"])
                entries = scheduling.normalize_schedule_entries("2026-10", [{
                    "row_id": "ada", "employee_id": people[0]["id"], "section": "MARKET",
                    "days": {"2026-10-12": {"kind": "work", "start": "22:00", "end": "06:00"}},
                }], store.people())
                store.save_schedule_month("2026-10", entries, store.schedule_month("2026-10")["revision"])
                stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with store.connection:
                    store.connection.execute(
                        "INSERT INTO linked_leave_requests"
                        "(id,employee_id,pattern,start_date,end_date,weekdays,kind,status,note,revision,created_at,updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("approved-leave", people[0]["id"], "single", "2026-10-13", "2026-10-13",
                         "[]", "annual_leave", "approved", "", 1, stamp, stamp),
                    )
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1200, "height": 800})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("window.operationsTools.open('emergency')")
                        form = page.locator("[data-ops-emergency]")
                        form.wait_for()
                        form.locator('[name="employee_id"]').select_option(str(people[0]["id"]))
                        form.locator('[name="date"]').fill("2026-10-12")
                        form.locator('[name="reason"]').fill("Sentetik acil")
                        form.locator('button[type="submit"]').click()
                        result = page.locator("[data-ops-emergency-result]")
                        result.locator("[data-emergency-replacement]").select_option(str(people[1]["id"]))
                        self.assertIn("Kayıtlı planda bölümde vardiyalı personel bulunmayan süre", result.inner_text())
                        self.assertIn("fiili personel varlığını veya asgari kadro yeterliliğini doğrulamaz", result.inner_text())
                        result.locator("[data-emergency-apply]").click()
                        impact = result.locator("[data-emergency-impact]")
                        impact.get_by_text("Birlikte işlenecek onaylı izinler").wait_for()
                        self.assertIn("Ada Synthetic", impact.inner_text())
                        self.assertIn("2026-10-13", impact.inner_text())
                        with Store(path) as store:
                            self.assertNotIn("2026-10-13", store.schedule_month("2026-10")["entries"][0]["days"])
                        page.once("dialog", lambda prompt: prompt.accept())
                        result.locator("[data-emergency-apply]").click()
                        page.wait_for_function("!document.querySelector('[data-emergency-impact]')")
                        with Store(path) as store:
                            saved = store.schedule_month("2026-10")["entries"]
                            source = next(row for row in saved if row["row_id"] == "ada")
                            self.assertEqual(source["days"]["2026-10-13"], {"kind": "annual_leave"})
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_multiple_staffing_conflicts_on_real_server(self):
        import calendar
        import tempfile
        import threading
        from datetime import date
        import operations
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        today = date.today()
        month = today.strftime("%Y-%m")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                operations.initialize(store.connection)
                people = store.add_people(["Sentetik bir", "Sentetik iki"])
                store.save_employee_profile(people[0]["id"], {"skills": ["Kasa", "Teknik"]})
                base = {"type": "staffing", "start_date": f"{month}-01",
                        "end_date": f"{month}-{calendar.monthrange(today.year, today.month)[1]:02d}", "minimum": 1}
                operations.save_rules(store.connection, [
                    {**base, "id": "market", "section": "MARKET", "skill": "Kasa"},
                    {**base, "id": "clean", "section": "TEMİZLİK", "severity": "warning", "skill": "Kasa"},
                    {**base, "id": "osse", "section": "ÖSSE", "skill": "Teknik", "exception_reason": "İstisna"},
                ])
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.operationsTools")
                        page.evaluate("window.operationsTools.open('quality')")
                        page.locator("[data-rule-conflicts]").click()
                        output = page.locator("[data-rule-conflict-results]")
                        output.get_by_text("çoklu hedef grubu: 1", exact=False).wait_for()
                        self.assertIn("Eşleşen kural çifti: 0", output.inner_text())
                        self.assertIn("MARKET", output.inner_text())
                        self.assertIn("TEMİZLİK", output.inner_text())
                        self.assertIn("ÖSSE", output.inner_text())
                        self.assertIn("istisna gerekçesi var", output.inner_text())
                        self.assertIn("yetkin kişi sayısını aşan hedefler: 1", output.inner_text())
                        self.assertIn("Ortak yetkinlikli personeli yetersiz olan farklı bölüm hedef çiftleri: 2",
                                      output.inner_text())
                        self.assertIn("Teknik", output.inner_text())
                        self.assertIn("2 / 1", output.inner_text())
                        with Store(path) as store:
                            store.add_people(["Sentetik üç"])
                            for person in people:
                                store.save_employee_profile(person["id"], {"skills": ["Kasa", "Teknik", "Pompa"]})
                            operations.save_rules(store.connection, [
                                {**base, "id": "market", "section": "MARKET", "skill": "Kasa"},
                                {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Teknik"},
                                {**base, "id": "osse", "section": "ÖSSE", "skill": "Pompa"},
                            ])
                        for width in (390, 1280):
                            page.set_viewport_size({"width": width, "height": 844})
                            page.locator("[data-rule-conflicts]").click()
                            output.get_by_text("farklı yetkinlik içeren sınırlı ortak kişi grupları: 1",
                                               exact=False).wait_for()
                            self.assertIn("3 / 2", output.inner_text())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

    def test_staffing_rule_conflicts_ui_escapes_results_and_discards_late_response(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        quality = source[source.index("  async function renderQuality"):source.index("  async function renderRules")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const escapeHtml = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const esc = value => escapeHtml(value == null ? "" : String(value));
                  let month = "2026-10", requestSequence = 1, finish, path;
                  const dialog = {open:true}, state = {}, planScenarios = new Map();
                  const accessCanAdmin = () => true;
                  const loadData = async () => ({counts:{error:0,warning:0,info:0},findings:[],next_action:""});
                  const findingsTable = () => "", toast = () => {}, fmt = value => value;
                  const request = url => {path = url; return new Promise(resolve => {finish = resolve;});};
                """ + table + quality)
                page.evaluate("renderQuality(document.querySelector('#content'), 1)")
                page.locator("[data-rule-conflicts]").click()
                self.assertEqual(page.evaluate("path"), "/api/operations/rule-conflicts?month=2026-10")
                page.evaluate("""finish({active_people:1,total:1,truncated:false,conflicts:[{
                  rules:[{section:"<MARKET>",id:"a",minimum:1,skill:"<yetkinlik>",severity:"warning",has_exception:true},
                         {section:"TEMİZLİK",id:"b",minimum:1,skill:"",severity:"error",has_exception:false}],
                  dates:["2026-10-01"],start:"10:00",end:"12:00",required:2}],
                  group_total:1,group_truncated:false,group_conflicts:[{
                    rules:[{section:"<Üçüncü>",id:"c",minimum:1,skill:"",severity:"warning",has_exception:false}],
                    dates:["2026-10-01"],start:"10:00",end:"11:00",required:3}],
                  skill_total:1,skill_truncated:false,skill_conflicts:[{
                    skill:"<Kasa>",rules:[{section:"MARKET",id:"a",minimum:2,skill:"<Kasa>",severity:"warning",has_exception:false}],
                    dates:["2026-10-01"],start:"10:00",end:"11:00",required:2,available:1}],
                  shared_skill_total:1,shared_skill_truncated:false,shared_skill_conflicts:[{
                    rules:[{section:"MARKET",id:"a",minimum:1,skill:"<Kasa>",severity:"warning",has_exception:false},
                           {section:"TEMİZLİK",id:"b",minimum:1,skill:"<Teknik>",severity:"error",has_exception:true}],
                    dates:["2026-10-01"],start:"10:00",end:"11:00",required:2,available:1}],
                  shared_multi_skill_total:1,shared_multi_skill_truncated:false,shared_multi_skill_conflicts:[{
                    rules:[{section:"ÖSSE",id:"c",minimum:1,skill:"<Pompa>",severity:"warning",has_exception:false}],
                    dates:["2026-10-01"],start:"10:00",end:"11:00",required:3,available:2}]})""")
                result = page.locator("[data-rule-conflict-results]")
                result.get_by_text("Güncel aktif personel: 1", exact=False).wait_for()
                self.assertIn("&lt;yetkinlik&gt;", result.inner_html())
                self.assertIn("istisna gerekçesi var", result.inner_text())
                self.assertIn("&lt;Üçüncü&gt;", result.inner_html())
                self.assertIn("çoklu hedef grubu: 1", result.inner_text())
                self.assertIn("ayrı sorun sayılmamalıdır", result.inner_text())
                self.assertIn("&lt;Kasa&gt;", result.inner_html())
                self.assertIn("2 / 1", result.inner_text())
                self.assertIn("&lt;Teknik&gt;", result.inner_html())
                self.assertIn("Ortak yetkinlikli personeli yetersiz olan farklı bölüm hedef çiftleri: 1", result.inner_text())
                self.assertIn("farklı yetkinlik içeren sınırlı ortak kişi grupları: 1", result.inner_text())
                self.assertIn("&lt;Pompa&gt;", result.inner_html())
                page.locator("[data-rule-conflicts]").click()
                page.evaluate("requestSequence = 2")
                page.evaluate('finish({active_people:99,total:0,truncated:false,conflicts:[]})')
                page.wait_for_timeout(50)
                self.assertNotIn("99", result.inner_text())
            finally:
                browser.close()

    def test_read_only_simulation_does_not_show_saved_indicator(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        wrapper = source[source.index("(function wsWrapFetch()"):source.index("/* ---------- Kaldığı yerden")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const wsActivity = {pending:0, timer:null};
                  let saved = 0;
                  const wsSavedPill = () => saved++;
                  const wsProgress = () => ({hidden:false});
                  window.fetch = async () => ({ok:true});
                """ + wrapper)
                page.evaluate("""async () => {
                  await fetch("/api/operations/absence-simulation", {method:"POST"});
                  await fetch("/api/operations/absence-simulation?example=1", {method:"POST"});
                  await fetch("/api/schedule/presence", {method:"POST"});
                  await fetch("/api/attendance/presence?example=1", {method:"POST"});
                  await fetch("/api/schedule", {method:"GET"});
                }""")
                self.assertEqual(page.evaluate("saved"), 0)
                page.evaluate('fetch("/api/operations/rules", {method:"PUT"})')
                self.assertEqual(page.evaluate("saved"), 1)
            finally:
                browser.close()

    def test_absence_range_and_stale_result(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        emergency = source[source.index("  async function renderEmergency"):source.index("  async function renderPublish")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "").replaceAll("&", "&amp;")
                    .replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, dialog = {open:true};
                  const accessCanAdmin = () => true;
                  const loadData = async () => ({people:[{id:1,name:"Ada",active:true},
                    {id:9007199254740992,name:"Büyük Bir",active:true},
                    {id:9007199254740993,name:"Büyük İki",active:true}]});
                  let sent, finish;
                  const request = (path, options) => {
                    if (path.endsWith("/start")) return Promise.resolve({job_id:"test-job"});
                    sent = JSON.parse(options.body).scenario;
                    return new Promise(resolve => { finish = resolve; });
                  };
                  const operationsRun = (button, action) => action();
                """ + emergency)
                page.evaluate("renderEmergency(document.querySelector('#content'), 1)")
                form = page.locator("[data-absence-simulation]")
                self.assertEqual(form.locator('[name="employee_ids"] option').all_text_contents(), ["Ada"])
                self.assertIn("Kimliği güvenle okunamayan", page.locator(".reports-warning").inner_text())
                form.locator('[name="employee_ids"]').select_option("1")
                form.locator('[name="end_date"]').fill("2026-10-31")
                form.locator('button[type="submit"]').click()
                page.wait_for_function("typeof finish === 'function'")
                self.assertEqual(page.evaluate("sent"), {
                    "date": "2026-10-01", "end_date": "2026-10-31", "employee_ids": [1]})
                form.locator('[name="end_date"]').fill("2026-10-04")
                page.evaluate("""finish({notice:"eski",before:[],after:[]})""")
                page.wait_for_timeout(50)
                self.assertEqual(page.locator("[data-absence-simulation-result]").inner_text(), "")
                form.locator('button[type="submit"]').click()
                page.wait_for_function("sent.end_date === '2026-10-04'")
                page.evaluate("""finish({notice:"güncel",before:[],after:[
                  {date:"2026-10-04",message:"<uyarı>"}]})""")
                result = page.locator("[data-absence-simulation-result]")
                result.get_by_text("2026-10-04 · <uyarı>").wait_for()
                self.assertIn("&lt;uyarı&gt;", result.inner_html())
                form.locator('[name="end_date"]').fill("")
                self.assertEqual(result.inner_text(), "")
            finally:
                browser.close()

    def test_absence_simulation_cancel_waits_for_server_confirmation(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        emergency = source[source.index("  async function renderEmergency"):source.index("  async function renderPublish")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, dialog = {open:true};
                  const accessCanAdmin = () => true;
                  const loadData = async () => ({people:[{id:1,name:"Ada",active:true}]});
                  let rejectRun, finishCancel, rejectCancel;
                  const request = (path, options) => {
                    if (path.endsWith("/start")) return Promise.resolve({job_id:"test-job"});
                    if (path.endsWith("/cancel")) return new Promise((resolve, reject) => {
                      finishCancel = resolve; rejectCancel = reject;
                    });
                    return new Promise((resolve, reject) => {rejectRun = reject;});
                  };
                  const operationsRun = (button, action) => action();
                """ + emergency)
                page.evaluate("renderEmergency(document.querySelector('#content'), 1)")
                form = page.locator("[data-absence-simulation]")
                form.locator('[name="employee_ids"]').select_option("1")
                cancel = form.locator("[data-absence-cancel]")
                self.assertTrue(cancel.is_disabled())
                form.locator('button[type="submit"]').click()
                cancel.wait_for(state="visible")
                page.wait_for_function("typeof rejectRun === 'function'")
                self.assertTrue(cancel.is_enabled())
                cancel.click()
                self.assertIn("gönderiliyor", page.locator("[data-absence-status]").inner_text())
                page.evaluate('rejectCancel(new Error("Bağlantı kesildi"))')
                page.locator("[data-absence-status]").get_by_text("Bağlantı kesildi", exact=False).wait_for()
                self.assertTrue(cancel.is_enabled())
                cancel.click()
                page.evaluate("finishCancel({cancel_requested:true})")
                page.locator("[data-absence-status]").get_by_text("Durdurma istendi", exact=False).wait_for()
                page.evaluate('rejectRun(new Error("Senaryo durduruldu; kayıtlı plan değiştirilmedi."))')
                page.locator("[data-absence-status]").get_by_text("Senaryo durduruldu", exact=False).wait_for()
                self.assertEqual(page.locator("[data-absence-simulation-result]").inner_text(), "")
                self.assertTrue(cancel.is_disabled())
            finally:
                browser.close()

    def test_correction_hides_unsafe_names_and_only_allows_rejection(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        render = source[source.index("  async function renderCorrections"):source.index("  async function renderFatigue")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, dialog = {open:true};
                  const accessCan = () => true, accessCanAdmin = () => true;
                  const state = {people:[{id:1,name:"Ada"}, {id:9007199254740992,name:"Büyük Bir"},
                    {id:9007199254740993,name:"Büyük İki"}]};
                  let calls = [];
                  const request = async path => {
                    calls.push(path);
                    return path.includes("/corrections") ? {requests:[{id:"old",employee_id:9007199254740993,
                      day:"2026-10-12",code:"R",reason:"Eski talep",status:"pending",evidence:"x"}]} :
                      {rows:[{employee_id:1,name:"Ada"},{employee_id:9007199254740992,name:"Büyük Bir"},
                        {employee_id:9007199254740993,name:"Büyük İki"}]};
                  };
                """ + table + render)
                page.evaluate("renderCorrections(document.querySelector('#content'), 1)")
                self.assertEqual(page.locator('[name="employee"] option').all_text_contents(), ["Ada"])
                self.assertIn("Kimlik güvenle okunamıyor", page.locator("#content").inner_text())
                page.locator("[data-review-correction]").click()
                self.assertTrue(page.locator('[data-decision="approve"]').is_disabled())
                self.assertTrue(page.locator('[data-decision="reject"]').is_enabled())
                self.assertEqual(page.evaluate("calls.length"), 2)
            finally:
                browser.close()

    def test_mutual_swap_hides_unsafe_names_and_disables_approval(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        render = source[source.index("  async function renderMutualSwaps"):source.index("  async function renderOpenShifts")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, opsDate = value => value;
                  const loadData = async () => ({people:[
                    {id:1,name:"Ada",active:true}, {id:9007199254740992,name:"Büyük Bir",active:true},
                    {id:9007199254740993,name:"Büyük İki",active:true}],
                    items:[{id:"old",date:"2026-10-12",status:"pending",employees:[1,9007199254740993],
                      accepted:[1,9007199254740993],pair:[{shift:{start:"09:00",end:"17:00"}},
                        {shift:{start:"17:00",end:"23:00"}}]}]});
                """ + table + render)
                page.evaluate("renderMutualSwaps(document.querySelector('#content'), 1)")
                self.assertEqual(page.locator('[name="first_id"] option').all_text_contents(), ["Personel seçin", "Ada"])
                self.assertIn("Kimlik güvenle okunamıyor", page.locator("#content").inner_text())
                self.assertNotIn("Büyük Bir", page.locator("#content").inner_text())
                self.assertTrue(page.locator('[data-swap-action="approve"]').is_disabled())
                self.assertTrue(page.locator('[data-swap-action="cancel"]').is_enabled())
            finally:
                browser.close()

    def test_open_shift_disables_unsafe_approval_and_never_mislabels_selected(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        render = source[source.index("  async function renderOpenShifts"):source.index("  async function renderTool")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, opsDate = value => value;
                  const loadData = async () => ({locked:false, sections:["MARKET"], revision:"r", items:[
                    {id:"open", status:"open", display_status:"open", accepting:true, date:"2026-10-12",
                     section:"MARKET", start:"09:00", end:"17:00", selected:null,
                     applicants:[{employee_id:1,name:"Ada",reasons:[],advisories:[]},
                       {employee_id:9007199254740992,name:"Büyük Bir",reasons:[],advisories:[]},
                       {employee_id:9007199254740993,name:"Büyük İki",reasons:[],advisories:[]}]},
                    {id:"approved", status:"approved", display_status:"approved", date:"2026-10-12",
                     section:"MARKET", start:"09:00", end:"17:00", selected:9007199254740993,
                     applicants:[{employee_id:9007199254740992,name:"Büyük Bir",reasons:[],advisories:[]},
                       {employee_id:9007199254740993,name:"Büyük İki",reasons:[],advisories:[]}]}]});
                """ + table + render)
                page.evaluate("renderOpenShifts(document.querySelector('#content'), 1)")
                buttons = page.locator('[data-open-approve="open"]')
                self.assertEqual(buttons.count(), 3)
                self.assertTrue(buttons.nth(0).is_enabled())
                self.assertTrue(buttons.nth(1).is_disabled())
                self.assertTrue(buttons.nth(2).is_disabled())
                approved = page.locator("section").nth(1)
                self.assertNotIn(" · Atandı", approved.inner_text())
                self.assertIn("Atanan kişinin kimliği güvenle okunamıyor", approved.inner_text())
            finally:
                browser.close()

    def test_task_points_do_not_offer_unsafe_person_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        render = source[source.index("  async function renderTaskPoints"):source.index("  async function renderMutualSwaps")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1;
                  let taskPointDate = "2026-10-01";
                  const loadData = async () => ({locked:false, sections:["MARKET"], points:[], items:[], outages:[],
                    people:[{id:1,name:"Ada",active:true}, {id:9007199254740992,name:"Büyük Bir",active:true},
                      {id:9007199254740993,name:"Büyük İki",active:true}]});
                """ + table + render)
                page.evaluate("renderTaskPoints(document.querySelector('#content'), 1)")
                self.assertEqual(page.locator('[data-task-assign] [name="employee_id"] option').all_text_contents(),
                                 ["Personel seçin", "Ada"])
                self.assertIn("Kimliği güvenle okunamayan", page.locator(".reports-warning").inner_text())
            finally:
                browser.close()

    def test_activities_do_not_offer_or_misname_unsafe_person_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        render = source[source.index("  async function renderActivities"):source.index("  async function renderTaskPoints")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1;
                  let activityDate = "2026-10-01";
                  const loadData = async () => ({can_edit:true, locked:false, sections:["MARKET"],
                    people:[{id:1,name:"Ada"}, {id:9007199254740992,name:"Büyük Bir"},
                      {id:9007199254740993,name:"Büyük İki"}],
                    items:[{id:"old",employee_id:9007199254740992,recipient_id:null,
                      start:"10:00",end:"10:30",section:"MARKET",kind:"break"}],
                    findings:[], break_coverage:[], task_point_break_gaps:[], training_plans:[]});
                """ + table + render)
                page.evaluate("renderActivities(document.querySelector('#content'), 1)")
                self.assertEqual(page.locator('[name="employee_ids"] option').all_text_contents(), ["Ada · #1"])
                self.assertEqual(page.locator('[data-activity-form] [name="employee_id"] option').all_text_contents(),
                                 ["Personel seçin", "Ada"])
                self.assertEqual(page.locator('[data-training-preview] [name="employee_id"] option').all_text_contents(),
                                 ["Personel seçin", "Ada"])
                self.assertIn("Kimlik güvenle okunamıyor", page.locator("#content").inner_text())
                self.assertNotIn("Büyük İki", page.locator("#content").inner_text())
                self.assertEqual(page.locator('[data-activity-remove="old"]').count(), 1)
            finally:
                browser.close()

    def test_temporary_assignments_do_not_offer_unsafe_person_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        render = source[source.index("  async function renderTemporaryAssignments"):source.index("  async function renderLeave")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1;
                  let people = [{id:1,name:"Ada",active:true}, {id:9007199254740992,name:"Büyük Bir",active:true},
                    {id:9007199254740993,name:"Büyük İki",active:true}];
                  const loadData = async () => ({sections:["MARKET"], items:[], people});
                  let sent = [];
                  const request = async (path, options) => {
                    sent.push(JSON.parse(options.body));
                    return {days:1, conflicts:[], location:"MARKET", preview:"revision"};
                  };
                  const operationsRun = (button, action) => action();
                  const opsDate = value => value;
                """ + table + render)
                page.evaluate("renderTemporaryAssignments(document.querySelector('#content'), 1)")
                form = page.locator("[data-temporary-assignment-form]")
                self.assertEqual(form.locator('[name="employee_id"] option').all_text_contents(), ["Ada"])
                self.assertIn("Kimliği güvenle okunamayan", page.locator(".reports-warning").inner_text())
                form.locator('[name="location"]').fill("MARKET")
                form.locator('[data-assignment-preview]').click()
                page.wait_for_function("sent.length === 1")
                self.assertEqual(page.evaluate("sent[0].assignment.employee_id"), 1)
                page.evaluate("people = people.slice(1); renderTemporaryAssignments(document.querySelector('#content'), 1)")
                form = page.locator("[data-temporary-assignment-form]")
                self.assertEqual(form.locator('[name="employee_id"] option').count(), 0)
                self.assertFalse(form.locator('[name="employee_id"]').evaluate("(select) => select.checkValidity()"))
                self.assertEqual(page.evaluate("sent.length"), 1)
            finally:
                browser.close()

    def test_lifecycle_does_not_offer_unsafe_person_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        lifecycle = source[source.index("  async function renderLifecycle"):source.index("  async function renderTemporaryAssignments")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const esc = value => String(value ?? "");
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const month = "2026-10", requestSequence = 1, dialog = {open:true};
                  const loadData = async () => ({sections:["MARKET"], pending_transitions:[],
                    people:[{id:1,name:"Ada"}, {id:9007199254740992,name:"Büyük Bir"},
                      {id:9007199254740993,name:"Büyük İki"}]});
                  let sent = [];
                  const request = async (path, options) => {sent.push({path,body:options.body});};
                  const operationsRun = (button, action) => action();
                  const opsDate = value => value;
                """ + table + lifecycle)
                page.evaluate("renderLifecycle(document.querySelector('#content'), 1)")
                form = page.locator("[data-ops-lifecycle]")
                self.assertEqual(form.locator('[name="employee_id"] option').all_text_contents(), ["Seçin", "Ada"])
                self.assertIn("Kimliği güvenle okunamayan", page.locator(".reports-warning").inner_text())
                self.assertEqual(page.evaluate("sent.length"), 0)
            finally:
                browser.close()

    def test_rule_editor_sends_revision_for_add_and_delete(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        rules = source[source.index("  async function renderRules"):source.index("  async function renderEmergency")]
        table = source[source.index("  const table ="):source.index("  const minutesOfDay")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<div id="content"></div>')
                page.add_script_tag(content="""
                  const escapeHtml = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const esc = value => escapeHtml(value == null ? "" : String(value));
                  const field = (label, html) => `<label>${label}${html}</label>`;
                  const state = {scheduleSections:["MARKET"]}, month = "2026-10";
                  const requestSequence = 1, dialog = {open:true};
                  const data = {revision:"a".repeat(64),rules:[]}, writes = [];
                  const availability = {items:[],revisions:{},empty_revision:"c".repeat(64)};
                  const roster = {people:[{id:2,name:"Ada"}]};
                  let confirmResult = true, confirms = [];
                  const loadData = async () => data;
                  const request = async (path, options) => {
                    if (options) { writes.push(JSON.parse(options.body)); return {}; }
                    return path.includes("availability") ? availability : roster;
                  };
                  const operationsRun = (button, action) => action();
                  const renderTool = () => {}, toast = () => {}, opsDate = value => value;
                  window.confirm = message => {confirms.push(message); return confirmResult;};
                """ + table + rules)
                page.evaluate("renderRules(document.querySelector('#content'), 1)")
                page.locator('[data-ops-rule-form] [name="section"]').fill("MARKET")
                page.locator('[data-ops-rule-form] button[type="submit"]').click()
                self.assertEqual(page.evaluate("writes[0].revision"), "a" * 64)
                self.assertEqual(page.evaluate("writes[0].rules[0].section"), "MARKET")
                page.evaluate("""() => {
                  data.rules = [{id:"existing",type:"staffing",section:"MARKET",
                    start_date:"2026-10-01",end_date:"2026-10-31",start:"00:00",end:"23:59",
                    minimum:1,severity:"warning",exception_reason:""}];
                  data.revision = "b".repeat(64);
                  return renderRules(document.querySelector("#content"), 1);
                }""")
                page.locator("[data-rule-remove]").click()
                self.assertEqual(page.evaluate("writes[1]"), {"rules": [], "revision": "b" * 64})
                page.locator('[data-ops-availability] [name="employee_id"]').select_option("2")
                page.locator("[data-ops-availability] button[type=submit]").click()
                self.assertEqual(page.evaluate("writes[2].revision"), "c" * 64)
                page.evaluate("""() => {
                  availability.items = [{employee_id:2,start_date:"2026-10-01",end_date:"2026-10-31",
                    unavailable_weekdays:[],no_night:false,no_weekend:false,preference:true}];
                  availability.revisions = {"2":"d".repeat(64)};
                  return renderRules(document.querySelector("#content"), 1);
                }""")
                page.locator('[data-ops-availability] [name="employee_id"]').select_option("2")
                page.evaluate("confirmResult=false")
                page.locator("[data-ops-availability] button[type=submit]").click()
                self.assertEqual(page.evaluate("writes.length"), 3)
                self.assertIn("mevcut uygunluk kaydı", page.evaluate("confirms[1]"))
                page.evaluate("confirmResult=true")
                page.locator("[data-ops-availability] button[type=submit]").click()
                self.assertEqual(page.evaluate("writes[3].revision"), "d" * 64)
                page.locator("[data-availability-delete]").click()
                self.assertEqual(page.evaluate("writes[4]"), {"employee_id": 2, "delete": True, "revision": "d" * 64})
                page.evaluate("""() => {
                  roster.people.push({id:9007199254740992,name:"Büyük Bir"},
                    {id:9007199254740993,name:"Büyük İki"});
                  availability.items = [{employee_id:9007199254740993,start_date:"2026-10-01",end_date:"2026-10-31",
                    unavailable_weekdays:[],no_night:false,no_weekend:false,preference:true}];
                  return renderRules(document.querySelector("#content"), 1);
                }""")
                self.assertEqual(page.locator('[data-ops-availability] [name="employee_id"] option').all_text_contents(),
                                 ["Seçin", "Ada"])
                self.assertIn("Kimliği güvenle okunamayan", page.locator(".reports-warning").inner_text())
                self.assertEqual(page.locator("[data-availability-delete]").count(), 0)
                self.assertIn("Kimlik güvenle okunamıyor", page.locator("#content").inner_text())
                self.assertNotIn("Büyük Bir", page.locator("#content").inner_text())
                self.assertNotIn("Büyük İki", page.locator("#content").inner_text())
            finally:
                browser.close()

    def test_candidate_and_emergency_views_explain_recorded_hours(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        linked = (ROOT / "web" / "linked-leave.js").read_text(encoding="utf-8")
        linked = linked[linked.index('    body.querySelector("[data-linked-candidate-form]")'):
                        linked.index('    const hourlyForm =')]
        operations = (ROOT / "web" / "operations.js").read_text(encoding="utf-8")
        table = operations[operations.index("  const table ="):operations.index("  const minutesOfDay")]
        emergency = operations[operations.index('    const form = content.querySelector("[data-ops-emergency]")'):
                               operations.index("  async function renderPublish")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 1200, "height": 800})
                page.set_content("""
                  <div id="linked"><form data-linked-candidate-form>
                    <input name="employee_id" value="1"><input name="date" value="2026-10-12">
                    <input name="section" value="MARKET"><input name="start" value="09:00">
                    <input name="end" value="17:00"><button type="submit">Ara</button></form>
                    <div data-linked-candidates></div></div>
                  <div id="ops"><form data-ops-emergency><input name="employee_id" value="1">
                    <input name="date" value="2026-10-12"><input name="reason" value="Örnek">
                    <button type="submit">Ara</button></form><div data-ops-emergency-result></div></div>
                """)
                page.add_script_tag(content="""
                  const escapeHtml = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                    .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  const esc = value => escapeHtml(value == null ? "" : String(value));
                  const result = {checked_rules:["Dinlenme"], required_skills:[], candidates:[
                    {employee_id:2,name:"Ada <img>",eligible:true,reasons:[],advisories:["Tercih <img>"],hour_projection:{
                      weeks:[{start:"2026-10-12",end:"2026-10-18",scheduled_hours_before:8,
                        projected_hours:16,configured_limit_hours:10,limit_assessment:"exceeds_configured_limit"}],
                      unknowns:["Mola süresi düşülmedi."]}},
                    {employee_id:3,name:"Deniz",eligible:false,reasons:["İzin var"],hour_projection:{
                      weeks:[{start:"2026-10-12",end:"2026-10-18",scheduled_hours_before:0,
                        projected_hours:8,configured_limit_hours:null,limit_assessment:"unconfigured"}],
                      unknowns:["Haftalık saat sınırı yapılandırılmamış."]}}]};
                  let lastError = "", confirms = [], writes = [], completions = [], delayPreview = false, releasePreview;
                  let impacts = [], impactOptions;
                  window.confirm = text => { confirms.push(text); return true; };
                  const request = async (path, options) => {
                    if (path.endsWith("/apply")) { writes.push(JSON.parse(options.body)); return {}; }
                    if (path.endsWith("/impact")) {
                      impactOptions = options;
                      return {applications:impacts, leave_impact_hash:"a".repeat(64)};
                    }
                    if (!path.includes("emergency")) return result;
                    const preview = {warning:"Önizleme",coverage_gaps:[],alternatives:result.candidates,revision:"r"};
                    if (delayPreview) return new Promise(resolve => { releasePreview = () => resolve(preview); });
                    return preview;
                  };
                  const extrasRun = (button, action) => action();
                  const operationsRun = (button, action) => action()
                    .then(value => { completions.push(value); return value; })
                    .catch(error => {lastError=error.message;});
                  const toast = () => {}, renderTool = () => {};
                  const dialog = {open:true}, requestSequence = 1;
                  const field = (label, html) => html;
                """ + table + """
                  const body = document.querySelector("#linked");
                """ + linked + """
                  function setupOperations(content, sequence) {
                """ + emergency + """
                  setupOperations(document.querySelector("#ops"), 1);
                """)
                page.locator("[data-linked-candidate-form] button").click()
                page.locator("[data-linked-candidates] li").first.wait_for()
                linked_result = page.locator("[data-linked-candidates]")
                self.assertIn("Kayıtlı uygunluk kontrollerinde engel yok", linked_result.inner_text())
                self.assertIn("Tercih uyarısı: Tercih <img>", linked_result.inner_text())
                self.assertIn("normal çalışma eşiği 10 saat (aşılır)", linked_result.inner_text())
                self.assertIn("tek başına yasal çalışma sınırı değildir", linked_result.inner_text())
                self.assertEqual(linked_result.locator("img").count(), 0)
                page.evaluate("""result.candidates.push(
                  {employee_id:9007199254740992,name:"Büyük Bir",eligible:true,reasons:[]},
                  {employee_id:9007199254740993,name:"Büyük İki",eligible:true,reasons:[]})""")
                page.locator("[data-ops-emergency] button").click()
                page.locator("[data-ops-emergency-result] tbody tr").first.wait_for()
                emergency_result = page.locator("[data-ops-emergency-result]")
                self.assertIn("Kayıtlı planda bu aralığın tamamında", emergency_result.inner_text())
                self.assertIn("fiili personel varlığını veya asgari kadro yeterliliğini doğrulamaz", emergency_result.inner_text())
                self.assertIn("Öneri sırası: engeli olmayan adaylar önce", emergency_result.inner_text())
                self.assertIn("eşitliklerde ada göre sıralanır", emergency_result.inner_text())
                self.assertIn("normal çalışma eşiği 10 saat (aşılır)", emergency_result.inner_text())
                self.assertIn("Mola süresi düşülmedi.", emergency_result.inner_text())
                self.assertIn("Tercih uyarısı: Tercih <img>", emergency_result.inner_text())
                self.assertIn("İzin var", emergency_result.inner_text())
                self.assertEqual(emergency_result.locator("img").count(), 0)
                self.assertEqual(emergency_result.locator("[data-emergency-replacement] option").count(), 2)
                self.assertEqual(emergency_result.get_by_text("Kimlik güvenli değil").count(), 2)
                page.locator('[data-ops-emergency] [name="reason"]').fill("Değişen gerekçe")
                self.assertEqual(emergency_result.inner_text(), "")
                self.assertEqual(emergency_result.locator("[data-emergency-apply]").count(), 0)
                page.evaluate("delayPreview=true")
                page.locator("[data-ops-emergency] button").click()
                page.wait_for_function("typeof releasePreview === 'function'")
                page.locator('[data-ops-emergency] [name="reason"]').fill("Daha yeni gerekçe")
                page.evaluate("async () => { releasePreview(); await Promise.resolve(); await Promise.resolve(); }")
                page.wait_for_function("completions.includes(false)")
                self.assertEqual(emergency_result.inner_text(), "")
                self.assertEqual(page.evaluate("writes.length"), 0)
                page.evaluate("delayPreview=false")
                page.locator("[data-ops-emergency] button").click()
                emergency_result.locator("tbody tr").first.wait_for()
                emergency_result.locator("[data-emergency-apply]").click()
                self.assertEqual(page.evaluate("lastError"), "Önce bir yedek personel seçin.")
                self.assertEqual(page.evaluate("writes.length"), 0)
                emergency_result.locator("[data-emergency-replacement]").select_option("2")
                emergency_result.locator("[data-emergency-apply]").click()
                self.assertIn("Tercih uyarısı: Tercih <img>", page.evaluate("confirms[0]"))
                self.assertEqual(page.evaluate("writes[0].expected_advisories"), ["Tercih <img>"])
                self.assertTrue(page.evaluate("impactOptions.vpSuppressSaved"))
                self.assertEqual(page.evaluate("writes[0].leave_impact_hash"), "a" * 64)
                page.evaluate("""impacts = [{employee_name:'<img>',date:'2026-10-20',
                  section:'MARKET',kind:'annual_leave'}];""")
                emergency_result.locator("[data-emergency-apply]").click()
                impact_result = emergency_result.locator("[data-emergency-impact]")
                impact_result.get_by_text("Birlikte işlenecek onaylı izinler").wait_for()
                self.assertIn("<img>", impact_result.inner_text())
                self.assertEqual(impact_result.locator("img").count(), 0)
                self.assertEqual(page.evaluate("writes.length"), 1)
                emergency_result.locator("[data-emergency-apply]").click()
                self.assertEqual(page.evaluate("writes.length"), 2)
                self.assertIn("1 onaylı izin de çizelgeye işlenecek", page.evaluate("confirms[1]"))
            finally:
                browser.close()
