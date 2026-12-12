import os
from pathlib import Path
import tempfile
import threading
import unittest

from playwright.sync_api import sync_playwright

from server import create_server
from storage import Store


ROOT = Path(__file__).resolve().parents[1]
CHROME = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
SHOTS = os.environ.get("VP_SHOT_DIR", "")


@unittest.skipUnless(CHROME.exists(), "Chrome is required for desktop interaction checks")
class DesktopLiveToolsBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "synthetic.sqlite3"
        self.server = create_server(self.db, ROOT / "web")
        self.server.easy_mode = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True, executable_path=str(CHROME))
        self.open_page(1440)

    def open_page(self, width):
        self.page = self.browser.new_page(viewport={"width": width, "height": 960})
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("dialog", self.answer_dialog)
        self.page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/")
        self.page.wait_for_function("state.schedule && state.people && state.uiSettings && window.easyMenu")

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    @staticmethod
    def answer_dialog(dialog):
        dialog.accept()

    def shot(self, name, locator=None):
        if SHOTS:
            (locator or self.page).screenshot(path=str(Path(SHOTS) / f"{name}.png"))

    def seed(self):
        return self.page.evaluate("""async () => {
          const first = (await request('/api/people', {method:'POST',
            body:JSON.stringify({name:'Sentetik Birinci'})})).person;
          await request('/api/schedule', {method:'PUT', body:JSON.stringify({
            month:'2026-11', revision:'', entries:[{
              row_id:'browser-person', employee_id:first.id, section:'MARKET', slot:1, days:{
                '2026-11-16':{kind:'work',start:'08:00',end:'16:00'},
                '2026-11-17':{kind:'work',start:'23:00',end:'07:00'},
                '2026-11-18':{kind:'work',start:'08:00',end:'16:00',overtime_hours:0}
              }
            }]
          })});
          await loadPeople();
          state.scheduleMonth = '2026-11';
          state.attendanceMonth = '2026-11';
          document.querySelector('#schedule-month').value = '2026-11';
          document.querySelector('#attendance-month').value = '2026-11';
          await loadSchedule(3);
          return first.id;
        }""")

    def time_input(self, day, field):
        return self.page.locator(f'input[data-action="shift-time"][data-day="{day}"][data-field="{field}"]')

    def type_time(self, locator, text):
        locator.click()
        locator.press("Control+A")
        self.page.keyboard.type(text)

    def saved_state(self):
        with Store(self.db) as store:
            return (store.schedule_month("2026-11")["revision"], store.attendance_month("2026-11")["revision"],
                    len(store.change_history()))

    def test_time_boxes_get_a_colon_while_typing_and_keep_invalid_text_for_correction(self):
        self.seed()
        start = self.time_input("2026-11-16", "start")
        self.type_time(start, "0730")
        self.assertEqual(start.input_value(), "07:30")
        start.press("Tab")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].start"), "07:30")

        end = self.time_input("2026-11-16", "end")
        self.type_time(end, "17")
        self.assertEqual(end.input_value(), "17:")
        end.press("Tab")
        self.assertEqual(end.input_value(), "17:00")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].end"), "17:00")

        self.type_time(end, "24")
        end.press("Tab")
        self.assertEqual(end.input_value(), "24:00")

        self.type_time(start, "2575")
        self.assertEqual(start.input_value(), "2575")
        start.press("Tab")
        self.assertEqual(start.input_value(), "2575")
        self.assertEqual(start.get_attribute("aria-invalid"), "true")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].start"), "07:30")
        self.type_time(start, "8")
        start.press("Tab")
        self.assertEqual(start.input_value(), "08:00")
        self.assertIsNone(start.get_attribute("aria-invalid"))

        start.click()
        start.press("Control+A")
        self.page.keyboard.type("09")
        start.press("Home")
        self.page.keyboard.type("1")
        self.assertEqual(start.input_value(), "109:", "a digit typed before the end must not get a second colon")
        self.assertEqual(self.errors, [])

    def test_attendance_preview_shows_the_draft_without_saving_and_matches_the_saved_result(self):
        first = self.seed()
        before = self.saved_state()
        saved_hours = self.page.evaluate(
            "async () => (await request('/api/attendance?month=2026-11')).attendance.rows[0].worked_hours")
        self.page.locator("#toggle-attendance-preview").click()
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")
        self.assertIn("kayıtlı puantajla aynı", self.page.locator("#attendance-preview-status").inner_text())
        self.assertEqual(self.page.locator("#attendance-preview-badge").inner_text(), "Kayıtlı vardiyayla aynı")

        self.page.evaluate("""() => {
          const original = window.fetch;
          let calls = 0;
          window.fetch = (input, init) => {
            if (String(input).startsWith('/api/attendance/preview') && ++calls === 1) {
              return new Promise((resolve) => setTimeout(() => resolve(original(input, init)), 1200));
            }
            return original(input, init);
          };
        }""")
        end = self.time_input("2026-11-16", "end")
        self.type_time(end, "2000")
        end.press("Tab")
        self.page.wait_for_timeout(450)
        self.type_time(end, "2100")
        end.press("Tab")
        self.page.wait_for_timeout(1800)
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")
        draft_row = self.page.evaluate(f"attendancePreview.result.rows.find(row => row.employee_id === {first})")
        self.assertAlmostEqual(draft_row["worked_hours"], saved_hours + 5, places=2,
                               msg="a late response for the earlier 20:00 draft must not overwrite the 21:00 result")
        self.assertEqual(self.page.locator("#attendance-preview-badge").inner_text(), "Taslak · kaydedilmedi")
        self.assertGreater(self.page.locator("#attendance-preview-table td.is-changed").count(), 0)
        self.assertEqual(self.saved_state(), before, "preview must not change records, revisions or history")
        self.assertEqual(self.page.evaluate(
            "async () => (await request('/api/attendance?month=2026-11')).attendance.rows[0].worked_hours"), saved_hours)
        self.shot("attendance-preview", self.page.locator("#schedule-attendance-preview"))

        self.type_time(end, "2575")
        end.press("Tab")
        self.page.wait_for_function("!attendancePreview.pending && !attendancePreview.result")
        self.assertIn("geçersiz", self.page.locator("#attendance-preview-status").inner_text())
        self.assertTrue(self.page.locator("#attendance-preview-table").is_hidden())
        self.type_time(end, "2100")
        end.press("Tab")
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")

        self.page.locator("#undo-schedule").click()
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")
        undone = self.page.evaluate(f"attendancePreview.result.rows.find(row => row.employee_id === {first})")
        self.assertAlmostEqual(undone["worked_hours"], saved_hours + 4, places=2)
        self.page.locator("#redo-schedule").click()
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")
        preview = self.page.evaluate("attendancePreview.result.rows")

        self.page.locator("#save-schedule").click()
        self.page.locator("#easy-changes").get_by_role("button", name="Değişiklikleri kaydet", exact=True).click()
        self.page.wait_for_function("!state.scheduleDirty && !state.scheduleSaving")
        saved = self.page.evaluate("async () => (await request('/api/attendance?month=2026-11')).attendance.rows")
        keys = ("employee_id", "codes", "worked_hours", "overtime_hours", "night_hours", "overtime_daily_manual",
                "cross_month_shifts")
        self.assertEqual([{key: row[key] for key in keys} for row in preview],
                         [{key: row[key] for key in keys} for row in saved])
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")
        self.assertEqual(self.page.locator("#attendance-preview-badge").inner_text(), "Kayıtlı vardiyayla aynı")

        rejected = self.page.evaluate("""async () => {
          try { await request('/api/attendance/preview', {method:'POST',
            body: JSON.stringify({month:'2026-11', months:{'2026-05': []}}), vpPreview:true}); return ''; }
          catch (error) { return error.message; }
        }""")
        self.assertIn("komşu", rejected)
        self.assertEqual(self.errors, [])

    def test_ring_sizes_menu_labels_and_separate_personnel_add_section(self):
        self.seed()
        measured = {}
        for size in (160, 190, 220, 340):
            measured[size] = self.page.evaluate("""async (size) => {
              await saveUiSettings({easy_menu: {...state.uiSettings.easy_menu, ring_size: size}});
              await window.easyMenu.openRing();
              await new Promise((resolve) => setTimeout(resolve, 350));
              const wheel = document.querySelector('#easy-ring .easy-ring-wheel').getBoundingClientRect();
              const items = [...document.querySelectorAll('#easy-ring .easy-ring-item')].map((node) => node.getBoundingClientRect());
              const ring = document.querySelector('#easy-ring').getBoundingClientRect();
              const centers = items.map((box) => [box.x + box.width / 2, box.y + box.height / 2]);
              const gaps = centers.slice(1).map(([x, y], index) => Math.hypot(x - centers[index][0], y - centers[index][1]));
              window.easyMenu.closeRing();
              return {wheel: Math.round(wheel.width), item: Math.round(items[0].width), count: items.length,
                      minGap: Math.min(...gaps), inside: ring.left >= 0 && ring.top >= 0
                        && ring.right <= innerWidth && ring.bottom <= innerHeight};
            }""", size)
        if SHOTS:
            print("ring measurements:", measured)
        self.assertEqual(measured[160]["wheel"], 160)
        self.assertLess(measured[160]["wheel"], measured[190]["wheel"])
        self.assertLess(measured[190]["wheel"], measured[220]["wheel"])
        for size, box in measured.items():
            self.assertGreaterEqual(box["item"], 28, size)
            self.assertGreater(box["count"], 0, size)
            self.assertGreaterEqual(box["minGap"], box["item"], f"ring {size}: buttons overlap")
            self.assertTrue(box["inside"], size)
        self.page.evaluate("""async () => {
          await saveUiSettings({easy_menu: {...state.uiSettings.easy_menu, ring_size: 160}});
          await window.easyMenu.openRing();
        }""")
        self.page.wait_for_timeout(350)
        self.shot("ring-160-after", self.page.locator("#easy-ring"))
        self.page.evaluate("window.easyMenu.closeRing()")

        labels_visible = """() => [...document.querySelectorAll('.main-nav .nav-tab[data-menu-id]')]
          .filter((tab) => !tab.hidden && getComputedStyle(tab).display !== 'none')
          .map((tab) => ({active: tab.classList.contains('active'), shown: tab.querySelector('.easy-tab-label')?.offsetWidth > 0,
                          name: tab.getAttribute('aria-label'), title: tab.title}))"""
        nav_fits = "(() => { const nav = document.querySelector('.main-nav'); return nav.scrollWidth <= nav.clientWidth + 2; })()"
        tabs = self.page.evaluate(labels_visible)
        self.assertTrue(tabs and all(tab["shown"] for tab in tabs), tabs)
        self.assertTrue(self.page.evaluate(nav_fits))
        self.shot("menu-labels-shown", self.page.locator(".topbar"))
        self.page.evaluate("window.easyMenu.toggleLabels()")
        self.page.wait_for_function("state.uiSettings.easy_menu.labels === 'hide'")
        tabs = self.page.evaluate(labels_visible)
        self.assertTrue(all(tab["shown"] == tab["active"] for tab in tabs), tabs)
        self.assertTrue(all(tab["name"] and tab["title"] for tab in tabs), tabs)
        self.shot("menu-labels-hidden", self.page.locator(".topbar"))
        self.page.close()
        self.open_page(1024)
        self.assertEqual(self.page.evaluate("state.uiSettings.easy_menu.labels"), "hide")
        self.page.evaluate("window.easyMenu.toggleLabels()")
        self.page.wait_for_function("state.uiSettings.easy_menu.labels === 'show'")
        self.page.wait_for_timeout(100)
        tabs = self.page.evaluate(labels_visible)
        self.assertTrue(tabs and all(tab["shown"] for tab in tabs), tabs)
        self.assertTrue(self.page.evaluate(nav_fits), "narrow window keeps the strip inside; extra tabs go to Daha fazla")
        self.page.set_viewport_size({"width": 1440, "height": 960})

        self.page.evaluate("ttOpenPersonnel()")
        panel = self.page.locator(".personnel-add-panel")
        panel.wait_for()
        self.assertEqual(panel.get_by_role("heading").inner_text(), "Yeni personel ekle")
        self.assertEqual(self.page.locator("#personnel-dialog .dialog-quick-save").count(), 0,
                         "the add section is already at the top; no duplicate header button")
        count = self.page.evaluate("state.people.length")
        panel.get_by_role("button", name="Personel ekle").click()
        self.assertIn("Ad soyad yazın", panel.locator("[data-personnel-add-status]").inner_text())
        self.assertEqual(panel.locator("input[name=name]").get_attribute("aria-invalid"), "true")
        self.assertEqual(self.page.evaluate("state.people.length"), count)
        panel.locator("input[name=name]").fill("Sentetik Dördüncü")
        panel.get_by_role("button", name="Personel ekle").click()
        self.page.wait_for_function(
            "document.querySelector('[data-personnel-add-status]')?.textContent.includes('Sentetik Dördüncü eklendi')")
        panel = self.page.locator(".personnel-add-panel")
        self.assertIn("Sentetik Dördüncü eklendi", panel.locator("[data-personnel-add-status]").inner_text())
        self.assertTrue(self.page.locator("tr.is-just-added td:nth-child(2)").inner_text().startswith("Sentetik Dördüncü"))
        self.shot("personnel-add", self.page.locator("#personnel-dialog"))
        panel.locator("input[name=name]").fill("sentetik  dördüncü")
        panel.get_by_role("button", name="Personel ekle").click()
        self.page.wait_for_selector(".personnel-add-status.is-error")
        self.assertIn("Kaydedilemedi", self.page.locator(".personnel-add-status").inner_text())
        self.assertEqual(self.page.evaluate("state.people.length"), count + 1)
        self.assertEqual(self.errors, [])

    def test_personel_page_holds_every_personnel_tool_and_adds_people_directly(self):
        self.seed()
        self.page.evaluate("""async () => {
          const prefs = state.uiSettings.easy_menu || {};
          const order = prefs.order?.length ? prefs.order : ['view:schedule', 'view:attendance', 'view:archive', 'view:templates'];
          await saveUiSettings({easy_menu: {...prefs, order: [...order, 'tool:Personel ana sayfası'],
            ring_items: ['tool:Personel ana sayfası', 'tool:Personel listesi (Ctrl+Shift+P)']}});
        }""")
        self.page.close()
        self.open_page(1440)
        hub = self.page.locator("#hub-personel-view")
        slot = hub.locator(".easy-hub-slot")
        stage = hub.locator(".easy-hub-stagebar")

        self.page.locator('.main-nav .nav-tab[data-menu-id="group:Personel"]').click()
        self.page.wait_for_function("state.view === 'hub-personel'")
        self.assertEqual(hub.locator("h1").inner_text(), "Personel")
        menu_tools = self.page.evaluate("""() => [...[...document.querySelectorAll('#tools-menu .easy-tool-group')]
          .find((group) => group.querySelector('.easy-tool-heading').textContent.trim() === 'Personel')
          .querySelectorAll('.easy-tool-items button')].filter((node) => !node.hidden).map((node) => node.textContent
            .trim().replace(/\\s+/g, ' ').replace(/\\s*\\((Ctrl|Alt|Shift|F\\d)[^)]*\\)$/, ''))""")
        sections = hub.evaluate("""(view) => [...view.querySelectorAll('.easy-hub-tile-group')].map((group) => ({
          title: group.querySelector('h2').textContent, text: group.querySelector('.easy-hub-section-text')?.textContent || '',
          tools: [...group.querySelectorAll('.easy-hub-tile-label')].map((node) => node.textContent)}))""")
        self.assertEqual([section["title"] for section in sections], [
            "Liste ve arama", "Kişi özeti ve kartı", "İzin ve rapor", "Talepler ve bağlantılar",
            "Kadro kuralları ve ödünç personel", "Kimlik denetimi"])
        self.assertTrue(all(section["text"] for section in sections), sections)
        placed = [tool for section in sections for tool in section["tools"]]
        self.assertEqual(len(placed), 14)
        self.assertEqual(sorted(placed), sorted(menu_tools), "every existing personnel tool has its own heading")
        self.assertIn("Personel özeti", sections[1]["tools"])
        self.assertNotIn("Personel ana sayfası", placed)

        add = hub.locator(".easy-hub-add")
        name = add.get_by_label("Ad soyad")
        status = add.locator(".easy-hub-add-status")
        self.assertEqual(add.get_by_role("heading").inner_text(), "Yeni personel ekle")
        count = self.page.evaluate("state.people.length")
        add.get_by_role("button", name="Personel ekle").click()
        self.page.wait_for_function("document.querySelector('#hub-personel-view .easy-hub-add-status').classList.contains('is-error')")
        self.assertIn("Ad soyad yazın", status.inner_text())
        self.assertEqual(name.get_attribute("aria-invalid"), "true")
        name.fill("Sentetik Üçüncü")
        self.assertIsNone(name.get_attribute("aria-invalid"))
        name.press("Enter")
        self.page.wait_for_function("document.querySelector('#hub-personel-view .easy-hub-add-status').textContent.includes('eklendi')")
        self.assertIn("Sentetik Üçüncü eklendi", status.inner_text())
        self.assertEqual(name.input_value(), "")
        added = self.page.evaluate("state.people.find((person) => person.name === 'Sentetik Üçüncü')")
        self.assertIsNotNone(added)
        self.assertEqual(self.page.evaluate("state.people.length"), count + 1)
        with Store(self.db) as store:
            self.assertIn("Sentetik Üçüncü", [person["name"] for person in store.people()])
        name.fill("sentetik   üçüncü")
        add.get_by_role("button", name="Personel ekle").click()
        self.page.wait_for_function("document.querySelector('#hub-personel-view .easy-hub-add-status').classList.contains('is-error')")
        self.assertIn("Kaydedilemedi", status.inner_text())
        self.assertEqual(self.page.evaluate("state.people.length"), count + 1)
        name.fill("")
        self.shot("personel-page", self.page)

        add.get_by_role("button", name="Sentetik Üçüncü kartını aç").click()
        slot.locator("#employee-card-dialog[open]").wait_for()
        self.assertEqual(slot.locator("#card-person").input_value(), str(added["id"]))
        self.assertEqual(stage.locator(".easy-hub-section-crumb").inner_text(), "Kişi özeti ve kartı")
        self.assertEqual(stage.locator(".easy-hub-current").inner_text(), "Personel kartı")
        self.assertTrue(hub.locator(".easy-hub-tiles").is_hidden())
        slot.locator("#employee-card-dialog input[name=title]").wait_for()
        squeezed = self.page.evaluate("""() => [...document.querySelectorAll('#employee-card-dialog .special-status > label')]
          .filter((label) => label.offsetParent && label.querySelector(':scope > input:is([type=checkbox], [type=radio])'))
          .filter((label) => label.getBoundingClientRect().height > 30).map((label) => label.textContent.trim())""")
        self.assertEqual(squeezed, [], "card choices must stay on one readable line")
        self.shot("personel-page-card", hub)
        stage.locator(".easy-hub-section-crumb").click()
        self.page.wait_for_function("document.activeElement?.id === 'hub-personel-bolum-ozet'")
        self.assertTrue(hub.locator(".easy-hub-tiles").is_visible())

        hub.locator(".easy-hub-tile-open", has_text="Personel listesi").click()
        slot.locator("#personnel-dialog[open]").wait_for()
        slot.locator("#personnel-dialog tr", has_text="Sentetik Üçüncü").wait_for()
        self.assertEqual(stage.locator(".easy-hub-section-crumb").inner_text(), "Liste ve arama")
        self.assertEqual(slot.locator("#personnel-dialog h2").first.inner_text(), "Personel listesi")
        stage.locator(".easy-hub-back").click()
        self.page.wait_for_function("!document.querySelector('#personnel-dialog')?.open")
        hub.locator(".easy-hub-tile-open", has_text="Personel özeti").click()
        slot.locator("#personnel-home-dialog[open]").wait_for()
        self.assertEqual(slot.locator("#personnel-home-dialog h2").first.inner_text(), "Personel özeti")
        stage.locator(".easy-hub-back").click()
        self.page.wait_for_function("!document.querySelector('#personnel-home-dialog')?.open")

        prefs = self.page.evaluate("window.easyMenu.ringItems()")
        self.assertIn("tool:Personel özeti", prefs)
        self.assertNotIn("tool:Personel ana sayfası", prefs)
        schedule_tab = self.page.locator('.main-nav .nav-tab[data-view="schedule"]')
        left = "state.view === 'schedule' && !document.querySelector('dialog[open]')"
        schedule_tab.click()
        self.page.wait_for_function(left)
        pinned = self.page.locator('.main-nav [data-menu-id="tool:Personel özeti"]')
        self.assertEqual(pinned.count(), 1, "a tab pinned under the old name keeps working")
        pinned.evaluate("(tab) => tab.click()")
        self.page.wait_for_function("state.view === 'hub-personel' && document.querySelector('#hub-personel-view .easy-hub-slot #personnel-home-dialog')?.open")
        self.assertEqual(stage.locator(".easy-hub-section-crumb").inner_text(), "Kişi özeti ve kartı")

        self.page.evaluate("window.easyHubs.run('tool:Personel listesi (Ctrl+Shift+P)')")
        self.page.wait_for_function("document.querySelector('#hub-personel-view .easy-hub-slot #personnel-dialog')?.open")
        self.assertFalse(self.page.evaluate("document.querySelector('#personnel-home-dialog')?.open"))
        self.assertEqual(stage.locator(".easy-hub-section-crumb").inner_text(), "Liste ve arama")

        schedule_tab.click()
        self.page.wait_for_function(left)
        self.page.locator("#tools-menu-button").click()
        self.page.locator("#easy-tools-search").fill("Bölümler arası ödünç")
        self.page.locator(".easy-search-result > button", has_text="Bölümler arası ödünç personel").first.click()
        self.page.wait_for_function("state.view === 'hub-personel' && !!document.querySelector('#hub-personel-view .easy-hub-slot dialog[open]')")
        self.assertEqual(stage.locator(".easy-hub-section-crumb").inner_text(), "Kadro kuralları ve ödünç personel")
        self.assertFalse(self.page.evaluate("document.querySelector('#tools-menu').hidden === false"))

        refusals = []
        self.page.remove_listener("dialog", self.answer_dialog)

        def refuse(dialog):
            refusals.append(dialog.message)
            dialog.dismiss()
        self.page.on("dialog", refuse)
        self.page.evaluate("window.easyHubs.run('tool:Personel kartı')")
        slot.locator("#employee-card-dialog[open]").wait_for()
        self.page.locator("#card-person").select_option(str(added["id"]))
        field = slot.locator("#employee-card-dialog input[name=title]")
        field.wait_for()
        field.fill("Taslak değer")
        self.page.evaluate("window.easyHubs.run('tool:Personel talepleri')")
        self.page.wait_for_timeout(400)
        self.page.remove_listener("dialog", refuse)
        self.page.on("dialog", self.answer_dialog)
        self.assertTrue(refusals and "kaydedilmemiş" in refusals[0], refusals)
        self.assertTrue(self.page.evaluate("document.querySelector('#employee-card-dialog').open"),
                        "declining the unsaved-change question keeps the open tool")
        self.assertEqual(field.input_value(), "Taslak değer")
        self.page.evaluate("document.querySelector('#employee-card-dialog').close()")

        schedule_tab.click()
        self.page.wait_for_function(left)
        self.page.locator("#tools-menu-button").click()
        self.page.locator("#easy-tools-search").fill("Bugünün özeti")
        self.page.locator(".easy-search-result > button", has_text="Bugünün özeti").first.click()
        self.page.wait_for_function("document.querySelector('#dashboard-dialog')?.open")
        self.assertEqual(self.page.evaluate("state.view"), "schedule", "tools of other headings still open over the page")
        self.page.keyboard.press("Escape")
        self.page.wait_for_function("!document.querySelector('#dashboard-dialog')?.open")
        self.page.keyboard.press("Control+Shift+P")
        self.page.wait_for_function("document.querySelector('#personnel-dialog')?.matches(':modal')")
        self.assertEqual(self.page.evaluate("state.view"), "schedule", "the keyboard shortcut stays a quick window")
        self.page.keyboard.press("Escape")

        self.page.evaluate("window.easyMenu.toggleRingItem('tool:Personel kartı')")
        self.page.wait_for_function("(state.uiSettings.easy_menu.ring_items || []).includes('tool:Personel kartı')")
        saved = self.page.evaluate("state.uiSettings.easy_menu")
        self.assertIn("tool:Personel özeti", saved["ring_items"])
        self.assertNotIn("tool:Personel ana sayfası", saved["ring_items"])
        self.assertEqual(self.errors, [])

    def test_color_settings_on_the_tablo_page_and_honest_personnel_notices(self):
        self.page.wait_for_selector("#ws-sample-offer")
        self.page.locator('.main-nav .nav-tab[data-menu-id="group:Personel"]').click()
        self.page.wait_for_function("state.view === 'hub-personel'")
        add = self.page.locator("#hub-personel-view .easy-hub-add")
        add.get_by_label("Ad soyad").fill("Sentetik Yeni")
        add.get_by_role("button", name="Personel ekle").click()
        self.page.wait_for_function("document.querySelector('#hub-personel-view .easy-hub-add-status').textContent.includes('eklendi')")
        self.assertEqual(self.page.locator("#ws-sample-offer").count(), 0, "the empty-list sample offer leaves once someone is added")
        self.page.locator("#hub-personel-view .easy-hub-tile-open", has_text="Personel kartı").click()
        scope = self.page.locator("#employee-card-dialog [data-extras-scope]").inner_text()
        self.assertRegex(scope, r"^Görünüm: \S+ \d{4} · vardiya çizelgesinde \d+ personel$")
        self.page.locator("#hub-personel-view .easy-hub-back").click()
        self.page.wait_for_function("!document.querySelector('#employee-card-dialog')?.open")

        self.page.locator('.main-nav .nav-tab[data-view="schedule"]').click()
        self.page.wait_for_function("state.view === 'schedule' && !document.querySelector('dialog[open]')")
        self.page.locator(".easy-header-options > summary").click()
        self.page.locator(".easy-header-options [data-open-appearance]").click()
        self.page.wait_for_function("state.view === 'hub-tablo-ve-gorunum'"
                                    " && document.activeElement?.id === 'hub-tablo-ve-gorunum-renk-ayarlari-title'")
        hub = self.page.locator("#hub-tablo-ve-gorunum-view")
        panel = hub.locator(".easy-hub-appearance")
        self.page.wait_for_timeout(700)
        self.assertEqual(self.page.locator("#tt-tip").count(), 0, "a tip queued for the schedule does not follow the user to another page")
        self.assertEqual(panel.get_by_role("heading").inner_text(), "Renk ve görünüm")
        self.assertTrue(hub.locator(".easy-hub-ribbon").is_hidden(), "the icon ribbon only repeats the tiles on the page home")
        previews = panel.locator(".theme-swatch-preview").evaluate_all("(nodes) => nodes.map((node) => node.getBoundingClientRect().width)")
        self.assertEqual(len(previews), 12)
        self.assertGreater(min(previews), 40, "theme previews show their colors instead of a thin line")
        sections = hub.evaluate("""(view) => [...view.querySelectorAll('.easy-hub-tile-group')].map((group) => ({
          title: group.querySelector('h2').textContent,
          tools: [...group.querySelectorAll('.easy-hub-tile-label')].map((node) => node.textContent)}))""")
        self.assertEqual([section["title"] for section in sections],
                         ["Renkler ve tablo görünümü", "Tablo düzeni ve giriş", "Şablon ve biçim"])
        self.assertEqual(sum(len(section["tools"]) for section in sections), 10)
        dense = hub.locator(".easy-hub-tile-open", has_text="Sıkı / rahat")
        label_box = dense.locator(".easy-hub-tile-label").bounding_box()
        self.assertLess(label_box["height"], 24, "the tool name stays on one line next to its shortcut")
        self.assertGreater(dense.locator("kbd").bounding_box()["y"], label_box["y"])

        reset = panel.get_by_role("button", name="Varsayılana dön")
        self.assertTrue(reset.is_disabled())
        panel.locator(".theme-swatch", has_text="Orman").click()
        self.assertEqual(self.page.evaluate("document.documentElement.dataset.theme"), "forest")
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.getItem('vp-appearance')).theme"), "forest")
        self.assertIn("Tema: Orman", panel.locator(".easy-hub-add-status").inner_text())
        self.assertTrue(reset.is_enabled())

        hub.locator(".easy-hub-tile-open", has_text="Görünüm: tema").click()
        dialog = hub.locator(".easy-hub-slot #appearance-dialog[open]")
        dialog.wait_for()
        self.assertTrue(hub.locator(".easy-hub-ribbon").is_visible(), "the ribbon returns while a tool is open")
        self.assertTrue(dialog.locator('input[value="forest"]').is_checked())
        dialog.locator("label", has_text="Büyük").first.click()
        self.assertEqual(self.page.evaluate("document.documentElement.dataset.fontSize"), "large")
        self.assertEqual(panel.locator('input[value="large"]').evaluate("(input) => input.checked"), True,
                         "the page panel follows choices made in the window")
        hub.locator(".easy-hub-back").click()
        self.page.wait_for_function("!document.querySelector('#appearance-dialog')?.open")
        reset.click()
        self.assertEqual(self.page.evaluate("""() => [document.documentElement.dataset.theme,
          document.documentElement.dataset.accent || '', document.documentElement.dataset.fontSize || '',
          localStorage.getItem('vp-appearance')]"""),
                         ["light", "", "", '{"theme":"light","accent":"","size":"normal","palette":"normal"}'])
        self.assertTrue(reset.is_disabled())
        self.assertTrue(self.page.evaluate("document.activeElement?.matches('.easy-hub-appearance input[value=light]')"))
        self.shot("tablo-gorunum-page", hub)

        self.page.locator('.main-nav .nav-tab[data-view="schedule"]').click()
        self.page.wait_for_function("state.view === 'schedule' && !document.querySelector('dialog[open]')")
        self.page.locator("#tools-menu-button").click()
        self.page.locator("#easy-tools-search").fill("Vardiya türleri")
        self.page.locator(".easy-search-result > button", has_text="Vardiya türleri").first.click()
        self.page.wait_for_function("!!document.querySelector('dialog[open]')")
        self.assertEqual(self.page.evaluate("state.view"), "schedule", "table tools still open over the table")
        self.page.keyboard.press("Escape")
        self.page.locator('.main-nav .nav-tab[data-view="archive"]').click()
        self.page.wait_for_function("state.view === 'archive'")
        self.assertTrue(self.page.locator("#archive-view > .control-strip").is_hidden())
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
