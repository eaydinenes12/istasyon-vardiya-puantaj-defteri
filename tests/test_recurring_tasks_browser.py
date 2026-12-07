import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class RecurringTasksBrowserTests(unittest.TestCase):
    def test_duty_board_does_not_assign_or_mislabel_unsafe_person_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "insights.js").read_text(encoding="utf-8")
        start = source.index("function dutyMinutes(text)")
        end = source.index("\nif (typeof EXTRAS_MENU", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const setInterval=()=>1, clearInterval=()=>{};
                  const filterMemoryGet=()=>"", filterMemorySet=()=>{};
                  const escapeHtml=value=>String(value);
                  const extrasDialog=()=>{const dialog=document.createElement("dialog"); dialog.innerHTML='<div class="extras-body"></div>';
                    document.body.append(dialog); return dialog;};
                  const showExtras=dialog=>dialog.setAttribute("open","");
                  const toast=()=>{};
                  const request=async()=>({
                    sections:[],available_sections:["MARKET"],off:[],category:"",
                    assignees:[{id:1,name:"Güvenli"},{id:9007199254740992,name:"Büyük Bir"},
                      {id:9007199254740993,name:"Büyük İki"}],
                    shift_choices:[{row_id:"big",employee_id:9007199254740993,section:"MARKET",
                      name:"Büyük İki",date:"2026-10-10",start:"08:00",end:"16:00"}],
                    notes:[{id:"saved",text:"Görev",kind:"task",status:"open",assignee_id:9007199254740993,
                      shift_link:{employee_id:9007199254740993,start:"08:00",end:"16:00",date:"2026-10-10"}}],
                    checklist_templates:[]
                  });
                """ + source[start:end])
                page.evaluate('openDutyBoard("2026-10-10")')
                self.assertEqual(page.locator('[name="assignee_id"] option').all_text_contents(),
                                 ["Sorumlu seçin", "Güvenli"])
                self.assertEqual(page.locator('[name="shift_choice"] option').count(), 1)
                self.assertIn("Kimliği güvenle okunamayan", page.locator(".reports-warning").inner_text())
                note = page.locator(".duty-note").inner_text()
                self.assertEqual(note.count("Kimlik güvenle okunamadığı için personel gösterilemiyor"), 2)
                self.assertNotIn("Büyük Bir", note)
                self.assertNotIn("Büyük İki", note)
            finally:
                browser.close()

    def test_series_uses_per_date_assignees_and_matching_shifts(self):
        import tempfile
        import threading
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                first, second = store.add_people(["Ada Synthetic", "Bora Synthetic"])
                shift = {"kind": "work", "start": "08:00", "end": "16:00"}
                store.save_schedule_month("2026-10", [
                    {"row_id": "first", "employee_id": first["id"], "section": "MARKET",
                     "days": {"2026-10-10": shift}},
                    {"row_id": "second", "employee_id": second["id"], "section": "MARKET",
                     "days": {"2026-10-17": shift}},
                ], store.schedule_month("2026-10")["revision"])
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
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openDutyBoard === 'function'")
                        page.evaluate("openDutyBoard('2026-10-10')")
                        form = page.locator("#duty-note-form")
                        form.locator('[name="kind"]').select_option("task")
                        form.locator('[name="shift_choice"]').select_option("1")
                        form.locator('[name="assignee_id"]').select_option(str(first["id"]))
                        form.locator('[name="due_date"]').fill("2026-10-10")
                        form.locator('[name="text"]').fill("Sentetik sayım")
                        form.locator('[name="repeat"]').select_option("weekly")
                        form.locator('[name="repeat_until"]').fill("2026-10-17")
                        form.locator('[name="per_date_assignees"]').check()
                        day_choice = form.locator('[name="date_assignee_2026-10-17"]')
                        def change_preview_draft(route):
                            page.evaluate("""() => {
                              document.querySelector('#duty-note-form [name=text]').value = 'Değişen taslak';
                            }""")
                            route.continue_()
                        page.route("**/api/handover/recurring-assignees-preview", change_preview_draft)
                        form.locator("[data-recurring-assignee-suggest]").click()
                        page.locator("#toast").get_by_text("Görev taslağı değişti", exact=False).wait_for()
                        self.assertEqual(day_choice.input_value(), str(first["id"]))
                        self.assertEqual(form.locator('[name="text"]').input_value(), "Değişen taslak")
                        page.unroute("**/api/handover/recurring-assignees-preview")
                        form.locator('[name="text"]').fill("Sentetik sayım")
                        form.locator("[data-recurring-assignee-suggest]").click()
                        form.locator("[data-recurring-assignee-result]").get_by_text(
                            "Her tarihte tek eşleşen", exact=False).wait_for()
                        self.assertEqual(day_choice.input_value(), str(second["id"]))
                        with Store(path) as store:
                            self.assertEqual(store.handover_notes(), [])
                            schedule = store.schedule_month("2026-10")
                            schedule["entries"][0]["days"]["2026-10-17"] = shift
                            store.save_schedule_month("2026-10", schedule["entries"], schedule["revision"])
                        form.locator("[data-recurring-assignee-suggest]").click()
                        form.locator("[data-recurring-assignee-result]").get_by_text(
                            "2 eşleşen vardiya", exact=False).wait_for()
                        self.assertEqual(day_choice.input_value(), str(second["id"]))
                        with Store(path) as store:
                            schedule = store.schedule_month("2026-10")
                            del schedule["entries"][0]["days"]["2026-10-17"]
                            store.save_schedule_month("2026-10", schedule["entries"], schedule["revision"])
                        day_choice.select_option(str(first["id"]))
                        page.once("dialog", lambda prompt: prompt.dismiss())
                        with page.expect_response(lambda response: response.url.endswith("recurring-assignees-preview")):
                            form.locator("[data-recurring-assignee-suggest]").click()
                        self.assertEqual(day_choice.input_value(), str(first["id"]))
                        page.once("dialog", lambda prompt: prompt.accept())
                        form.locator("[data-recurring-assignee-suggest]").click()
                        page.wait_for_function(
                            "(id) => document.querySelector('[name=date_assignee_2026-10-17]').value === String(id)",
                            arg=second["id"])
                        self.assertEqual(day_choice.input_value(), str(second["id"]))
                        day_choice.select_option(str(second["id"]))
                        form.locator('[name="per_date_assignees"]').uncheck()
                        self.assertEqual(day_choice.count(), 0)
                        form.locator('[name="per_date_assignees"]').check()
                        self.assertEqual(day_choice.input_value(), str(second["id"]))
                        width = page.evaluate("""() => {
                          const area = document.querySelector('#duty-board-dialog .extras-body');
                          return [area.scrollWidth, area.clientWidth];
                        }""")
                        self.assertLessEqual(width[0], width[1] + 1, str(width))
                        page.on("dialog", lambda prompt: prompt.accept())
                        with Store(path) as store, store.connection:
                            store.connection.execute("UPDATE employees SET active=0 WHERE id=?", (second["id"],))
                        form.locator('button[type="submit"]').click()
                        page.locator("#toast").get_by_text("Sorumlu personel bulunamadı veya etkin değil", exact=False).wait_for()
                        self.assertEqual(day_choice.input_value(), str(second["id"]))
                        with Store(path) as store, store.connection:
                            self.assertEqual(store.handover_notes(), [])
                            store.connection.execute("UPDATE employees SET active=1 WHERE id=?", (second["id"],))
                        def change_draft_during_request(route):
                            page.evaluate("""id => {
                              const form = document.querySelector('#duty-note-form');
                              form.elements.text.value = 'Yeni taslak';
                              const select = form.elements['date_assignee_2026-10-17'];
                              select.value = String(id);
                              select.dispatchEvent(new Event('change', {bubbles:true}));
                            }""", first["id"])
                            route.continue_()
                        page.route("**/api/handover/recurring", change_draft_during_request)
                        form.locator('button[type="submit"]').click()
                        page.locator("#toast").get_by_text("yeni taslağınız korundu", exact=False).wait_for()
                        self.assertEqual(form.locator('[name="text"]').input_value(), "Yeni taslak")
                        self.assertEqual(day_choice.input_value(), str(first["id"]))
                        with Store(path) as store:
                            notes = store.handover_notes()
                            self.assertEqual([note["assignee_id"] for note in notes], [first["id"], second["id"]])
                            self.assertTrue(all(store.handover_shift_is_current(note) for note in notes))
                        page.locator("#duty-board-dialog [data-extras-close]").first.click()
                        page.evaluate("switchView('archive')")
                        row = page.locator("#history-list tr").filter(has_text="Tekrarlanan görevler eklendi")
                        row.locator("summary").click()
                        self.assertIn(f"Sorumlu: #{first['id']}", row.inner_text())
                        self.assertIn(f"Sorumlu: #{second['id']}", row.inner_text())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

    def test_shift_linked_series_with_real_local_server(self):
        import tempfile
        import threading
        from server import create_server
        from storage import Store
        import operations

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                person, other = store.add_people(["Ada Synthetic", "Bora Synthetic"])
                shift = {"kind": "work", "start": "08:00", "end": "16:00"}
                store.save_schedule_month("2026-10", [{
                    "row_id": "ada", "employee_id": person["id"], "section": "MARKET",
                    "days": {"2026-10-10": shift, "2026-10-17": shift},
                }], store.schedule_month("2026-10")["revision"])
                operations.save_overtime_budget(store, {"month": "2026-10", "section": "MARKET", "target": 0})
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1200, "height": 900})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openDutyBoard === 'function'")
                        page.evaluate("openDutyBoard('2026-10-10')")
                        form = page.locator("#duty-note-form")
                        form.wait_for()
                        form.locator('[name="kind"]').select_option("task")
                        form.locator('[name="shift_choice"]').select_option("1")
                        form.locator('[name="assignee_id"]').select_option(str(other["id"]))
                        form.locator('[name="due_date"]').fill("2026-10-10")
                        form.locator('[name="text"]').fill("Sentetik sayım")
                        form.locator('[name="repeat"]').select_option("weekly")
                        form.locator('[name="repeat_until"]').fill("2026-10-17")
                        form.locator('button[type="submit"]').click()
                        page.locator("#toast").get_by_text("seçilen vardiyadaki personel", exact=False).wait_for()
                        with Store(path) as store:
                            self.assertEqual(store.handover_notes(), [])
                        form.locator('[name="assignee_id"]').select_option(str(person["id"]))
                        confirmations = []
                        page.on("dialog", lambda prompt: (confirmations.append(prompt.message), prompt.accept()))
                        form.locator('button[type="submit"]').click()
                        page.wait_for_function("document.querySelectorAll('#duty-note-form [name=text]')[0]?.value === ''")
                        self.assertTrue(any("aynı bölüm ve saatlerde" in text for text in confirmations))
                        with Store(path) as store:
                            notes = store.handover_notes()
                            self.assertEqual(len(notes), 2)
                            self.assertEqual([note["shift_link"]["date"] for note in notes],
                                             ["2026-10-10", "2026-10-17"])
                            self.assertTrue(all(store.handover_shift_is_current(note) for note in notes))
                        form = page.locator("#duty-note-form")
                        form.locator('[name="kind"]').select_option("task")
                        form.locator('[name="section"]').select_option("MARKET")
                        form.locator('[name="shift"]').fill("Sabah")
                        form.locator('[name="text"]').fill("Şablonlu kasa kontrolü")
                        form.locator('[name="repeat"]').select_option("weekly")
                        form.locator('[name="recurring_template_name"]').fill("Haftalık kasa")
                        form.locator("[data-recurring-template-save]").click()
                        page.wait_for_function(
                            "document.querySelector('[name=recurring_template_id] option[value]:not([value=\"\"])')"
                        )
                        template_id = form.locator('[name="recurring_template_id"]').input_value()
                        with Store(path) as store:
                            self.assertEqual(len(store.handover_notes()), 2)
                            self.assertEqual(store.recurring_handover_templates()[0]["text"],
                                             "Şablonlu kasa kontrolü")
                        form.locator('[name="recurring_template_id"]').select_option("")
                        form.locator('[name="recurring_template_id"]').select_option(template_id)
                        self.assertEqual(form.locator('[name="text"]').input_value(), "Şablonlu kasa kontrolü")
                        self.assertEqual(form.locator('[name="assignee_id"]').input_value(), "")
                        self.assertEqual(form.locator('[name="due_date"]').input_value(), "")
                        page.locator("#duty-board-dialog [data-extras-close]").first.click()
                        with Store(path) as store:
                            store.update_handover_note(notes[0]["id"], status="read")
                            store.update_handover_note(notes[0]["id"], status="claimed")
                        page.evaluate("switchView('archive')")
                        row = page.locator("#history-list tr").filter(has_text="Tekrarlanan görevler eklendi")
                        row.locator("summary").click()
                        self.assertIn("Açık → Okundu", row.inner_text())
                        self.assertIn("Okundu → Üstlenildi", row.inner_text())
                        self.assertIn("filtrelenmiş işlemler eksik olabilir", row.inner_text())
                        page.evaluate("""async ids => {
                          const created = await request("/api/linked-leave/requests/bulk", {
                            method: "POST", body: JSON.stringify({employee_ids: ids, pattern: "weekdays",
                              start: "2026-11-01", end: "2026-11-07", weekdays: [0], kind: "weekly_off"})
                          });
                          const first = created.requests[0];
                          await request(`/api/linked-leave/requests/${first.id}/approve`, {
                            method: "POST", body: JSON.stringify({revision: first.revision, status: "approved"})
                          });
                          await loadHistory();
                        }""", [person["id"], other["id"]])
                        leave_row = page.locator("#history-list tr").filter(has_text="Toplu bağlı izin talepleri oluşturuldu")
                        leave_row.locator("summary").click()
                        self.assertIn("Onaylandı", leave_row.inner_text())
                        self.assertIn("yalnız görüntülenen geçmişten", leave_row.inner_text())
                        with page.expect_response(lambda response: "/api/history?" in response.url and
                                                  "action=linked_leave." in response.url):
                            page.locator("#history-action").select_option("linked_leave.")
                        page.wait_for_function(
                            "state.history.length > 0 && state.history.every(row => row.action.startsWith('linked_leave.'))"
                        )
                        with page.expect_response(lambda response: "/api/history?" in response.url and
                                                  "action=handover." in response.url):
                            page.locator("#history-action").select_option("handover.")
                        page.wait_for_function(
                            "state.history.length > 0 && state.history.every(row => row.action.startsWith('handover.'))"
                        )
                        with page.expect_response(lambda response: "/api/history?" in response.url and
                                                  "action=access." in response.url):
                            page.locator("#history-action").select_option("access.")
                        page.wait_for_function("state.history.length === 0")
                        with page.expect_response(lambda response: "/api/history?" in response.url and
                                                  "action=operations." in response.url):
                            page.locator("#history-action").select_option("operations.")
                        page.wait_for_function(
                            "state.history.length > 0 && state.history.every(row => row.action.startsWith('operations.'))"
                        )
                        self.assertIn("Hedef yok → 0 saat", page.locator("#history-list").inner_text())
                        page.locator("#history-action").select_option("")
                        page.evaluate("""async ids => {
                          await request("/api/personnel/bulk", {
                            method: "POST", body: JSON.stringify({ids, action: "deactivate"})
                          });
                          await loadHistory();
                        }""", [person["id"], other["id"]])
                        group = page.locator("#history-list details").filter(has_text="Toplu personel işlemi").first
                        group.locator("summary").click()
                        self.assertIn("Ada Synthetic", group.inner_text())
                        self.assertIn("Bora Synthetic", group.inner_text())
                        self.assertIn("Her personelin işlemi ayrı kaydedilir", group.inner_text())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_retry_and_pending_edit_do_not_duplicate_or_discard_draft(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "insights.js").read_text(encoding="utf-8")
        start = source.index("function dutyMinutes(text)")
        end = source.index("\nif (typeof EXTRAS_MENU", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 1200, "height": 900})
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  let submitted=[], messages=[], release, fail=true;
                  const setInterval=()=>1, clearInterval=()=>{};
                  const filterMemoryGet=()=>"", filterMemorySet=()=>{};
                  const escapeHtml=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;")
                    .replaceAll(">","&gt;").replaceAll('"',"&quot;");
                  const extrasDialog=()=>{const dialog=document.createElement("dialog"); dialog.innerHTML='<div class="extras-body"></div>';
                    document.body.append(dialog); return dialog;};
                  const showExtras=dialog=>dialog.setAttribute("open","");
                  const extrasRun=(button, action)=>{button.disabled=true; action().catch(error=>toast(error.message,true))
                    .finally(()=>{button.disabled=false;});};
                  const toast=message=>messages.push(message);
                  const newRowId=()=>"test-recurring-id-12345";
                  window.confirm=()=>true;
                  const request=async(path,options)=>{
                    if(options) {
                      submitted.push({path,body:JSON.parse(options.body)});
                      if(fail) {fail=false; throw new Error("Bağlantı kesildi");}
                      await new Promise(resolve=>{release=resolve;});
                      return {ids:["1","2"],replayed:true};
                    }
                    return {sections:[],available_sections:["MARKET"],off:[],category:"",
                      assignees:[{id:1,name:"Ada"}],shift_choices:[],notes:[],checklist_templates:[]};
                  };
                """ + source[start:end])
                page.evaluate('openDutyBoard("2026-10-10")')
                page.select_option('[name="kind"]', "task")
                page.select_option('[name="section"]', "MARKET")
                page.fill('[name="shift"]', "Sabah")
                page.select_option('[name="assignee_id"]', "1")
                page.fill('[name="due_date"]', "2026-10-11")
                page.fill('[name="text"]', "Sayım")
                page.select_option('[name="repeat"]', "weekly")
                page.fill('[name="repeat_until"]', "2026-10-17")
                page.locator('#duty-note-form button[type="submit"]').click()
                page.wait_for_function("messages.some(message => message.includes('Bağlantı kesildi'))")
                page.locator('#duty-note-form button[type="submit"]').click()
                page.wait_for_function("typeof release === 'function'")
                page.fill('[name="text"]', "Yeni taslak")
                page.evaluate("release()")
                page.wait_for_function("messages.some(message => message.includes('taslağınız korundu'))")
                self.assertEqual(page.locator('[name="text"]').input_value(), "Yeni taslak")
                requests = page.evaluate("submitted")
                self.assertEqual(len(requests), 2)
                self.assertEqual(requests[0], requests[1])
                self.assertEqual(requests[0]["path"], "/api/handover/recurring")
                self.assertEqual(requests[0]["body"]["task"]["text"], "Sayım")
                self.assertEqual(requests[0]["body"]["repeat"], "weekly")
                page.locator('[data-duty="next"]').click()
                self.assertEqual(page.locator("#duty-date").input_value(), "2026-10-10")
                self.assertEqual(page.locator('[name="text"]').input_value(), "Yeni taslak")
            finally:
                browser.close()
