import os
from pathlib import Path
import tempfile
import threading
import unittest

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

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

    def test_attendance_preview_button_brings_the_panel_on_screen_without_jumping_on_later_edits(self):
        self.seed()
        self.page.set_viewport_size({"width": 1366, "height": 680})
        self.page.evaluate("window.scrollTo(0, 0)")
        measure = """() => {
          const r = document.querySelector('#schedule-attendance-preview').getBoundingClientRect();
          return {top: r.top, bottom: r.bottom, height: innerHeight, scroll: scrollY,
                  status: document.querySelector('#attendance-preview-status').textContent};
        }"""
        box = self.page.locator("#toggle-attendance-preview").bounding_box()
        self.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending")
        try:
            self.page.wait_for_function("""() => {
              const r = document.querySelector('#schedule-attendance-preview').getBoundingClientRect();
              return r.top >= 0 && r.bottom <= innerHeight + 1;
            }""", timeout=2500)
        except PlaywrightTimeoutError:
            pass
        shown = self.page.evaluate(measure)
        self.assertTrue(shown["top"] >= 0 and shown["bottom"] <= shown["height"] + 1,
                        f"clicking Puantaj önizlemesi must show the whole panel on screen: {shown}")
        self.assertIn("1 personel", shown["status"])
        self.page.wait_for_timeout(300)
        covered = self.page.evaluate("""() => {
          const top = document.querySelector('#page-back-top');
          if (!top || top.hidden) return false;
          const a = top.getBoundingClientRect();
          const b = document.querySelector('#attendance-preview-table').getBoundingClientRect();
          return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
        }""")
        self.assertFalse(covered, "the Yukarı çık button must not cover preview values")
        self.shot("attendance-preview-on-screen")

        self.page.evaluate("window.scrollTo(0, 0)")
        self.page.wait_for_function("scrollY === 0")
        end = self.time_input("2026-11-16", "end")
        self.type_time(end, "2000")
        end.press("Tab")
        self.page.wait_for_function("attendancePreview.result && !attendancePreview.pending && state.scheduleDirty")
        self.page.wait_for_timeout(600)
        self.assertEqual(self.page.evaluate("scrollY"), 0, "later live updates must not pull the page away from the table")
        self.assertEqual(self.page.locator("#attendance-preview-badge").inner_text(), "Taslak · kaydedilmedi")

        self.page.locator("#close-attendance-preview").click()
        self.assertTrue(self.page.locator("#schedule-attendance-preview").is_hidden())
        self.assertEqual(self.page.evaluate("document.activeElement.id"), "toggle-attendance-preview")
        self.assertEqual(self.page.locator("#toggle-attendance-preview").get_attribute("aria-expanded"), "false")
        self.assertEqual(self.errors, [])

    def test_ring_slider_floating_launcher_and_context_groups_persist(self):
        page = self.page
        page.evaluate("easyMenu.openRingEditor()")
        ring_settings = page.locator("#easy-ring-dialog")
        ring_settings.locator("#easy-ring-size").fill("117")
        ring_settings.locator("#easy-ring-floating").check()
        ring_settings.get_by_role("button", name="Kaydet", exact=True).click()
        float_button = page.locator(".easy-ring-floater")
        float_button.wait_for(state="visible")
        box = float_button.bounding_box()
        page.mouse.move(box["x"]+20, box["y"]+20)
        page.mouse.down()
        page.mouse.move(260, 200, steps=8)
        page.mouse.up()
        page.reload()
        float_button.wait_for(state="visible")
        self.assertAlmostEqual(float_button.bounding_box()["x"], 240, delta=2)
        page.keyboard.press("Alt+h")
        ring = page.locator("#easy-ring")
        ring.wait_for(state="visible")
        self.assertLess(ring.bounding_box()["width"], 125)
        self.assertEqual(ring.bounding_box()["height"], ring.bounding_box()["width"])
        self.assertTrue(ring.locator(".easy-ring-actions").is_hidden())
        page.keyboard.press("Escape")
        tab = page.locator('.main-nav [data-menu-id="view:schedule"]')
        tab.click(button="right")
        page.get_by_role("menuitem",name="Yeni başlık ekle…").click()
        editor = page.locator("#strip-editor")
        editor.get_by_label("Yeni başlık adı").fill("Nöbet araçları")
        editor.locator('input[value="view:attendance"]').check()
        editor.get_by_role("button",name="Kaydet",exact=True).click()
        editor.wait_for(state="hidden")
        self.assertEqual(len(page.evaluate("state.uiSettings.strip_layouts.top.groups")), 1)
        page.reload()
        self.assertEqual(page.locator('.main-nav [data-menu-id^="group:custom-"]').get_attribute("aria-label"),"Nöbet araçları")
        tab.focus()
        page.keyboard.press("Shift+F10")
        page.get_by_role("menuitem",name="Şeridi gizle",exact=True).click()
        page.get_by_role("button",name="Şeridi göster",exact=True).click()
        page.locator("#tools-menu-button").click()
        page.locator(".easy-tool-heading").filter(has_text="Personel").first.hover()
        page.locator(".easy-tool-flyout").wait_for(state="visible")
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

    def test_detailed_add_and_card_share_sections_choices_and_draft_protection(self):
        self.page.locator('.main-nav [data-menu-id="group:Personel"]').click()
        self.page.locator("#hub-personel-view [data-add-detailed]").click()
        editor = self.page.locator("#employee-card-dialog")
        editor.locator('[name="person_name"]').wait_for()
        self.assertEqual(editor.locator(".person-editor-section").count(), 6)
        editor.locator('.person-editor-nav [data-card-section="availability"]').click()
        self.page.wait_for_function("""() => {
            const heading = document.querySelector('#card-availability-title').getBoundingClientRect();
            const sticky = document.querySelector('#employee-card-dialog .dialog-heading').getBoundingClientRect();
            return heading.top >= sticky.bottom && heading.top <= sticky.bottom + 40;
        }""")
        self.assertIn("MARKET", editor.locator('[data-profile-pick="home_section"]').inner_text())
        editor.locator('[name="person_name"]').fill("Ayrıntılı Sentetik")
        editor.locator('[name="title"]').fill("Test görevi")
        editor.locator('[data-profile-pick="home_section"]').select_option("MARKET")
        editor.locator('[name="hire_date"]').fill("2025-01-02")
        editor.locator('[name="exit_date"]').fill("2025-01-01")
        editor.locator('#card-form button[type="submit"]').click()
        self.page.wait_for_selector("#card-save-status.is-error")
        self.assertIn("Çıkış tarihi", editor.locator("#card-save-status").inner_text())
        with Store(self.db) as store:
            self.assertEqual(store.people(), [])
        editor.locator('[name="exit_date"]').fill("")
        editor.locator('#card-form button[type="submit"]').click()
        self.page.wait_for_function("document.querySelector('#card-person')?.value !== ''")
        editor.locator('[name="title"]').wait_for()
        person = self.page.evaluate("state.people.find(p => p.name === 'Ayrıntılı Sentetik')")
        self.assertIsNotNone(person)
        self.assertEqual(editor.locator('[name="home_section"]').input_value(), "MARKET")
        self.assertEqual(editor.locator('[name="title"]').input_value(), "Test görevi")
        self.assertEqual(editor.locator('[name="person_name"]').count(), 0)
        with Store(self.db) as store:
            self.assertEqual(store.employee_profile(person["id"])["title"], "Test görevi")
        editor.locator('[name="notes"]').fill("Kaydedilmemiş sentetik not")
        self.page.remove_listener("dialog", self.answer_dialog)
        self.page.on("dialog", lambda dialog: dialog.dismiss())
        self.page.locator("#hub-personel-view .easy-hub-back").click()
        self.assertTrue(editor.is_visible())
        self.assertEqual(editor.locator('[name="notes"]').input_value(), "Kaydedilmemiş sentetik not")
        editor.locator('#card-form button[type="submit"]').click()
        self.page.wait_for_function("document.querySelector('#employee-card-dialog').dataset.cardDirty === 'false'")
        self.page.locator("#hub-personel-view .easy-hub-back").click()
        self.page.wait_for_function("!document.querySelector('#employee-card-dialog').open")
        self.assertEqual(self.errors, [])

    def test_local_and_central_settings_share_forms_and_preserve_drafts(self):
        self.seed()
        self.page.evaluate("switchView('hub-personel')")
        self.page.locator("#hub-personel-ekle-name").fill("Henüz eklenmeyen kişi")
        self.page.locator('[data-page-settings="hub-personel"]').click()
        self.page.wait_for_selector("#planning-limit:visible")
        self.assertEqual(self.page.evaluate("state.view"), "hub-personel")
        self.page.locator("#planning-limit").fill("3")
        self.page.locator("#planning-save").click()
        self.page.wait_for_function("document.querySelector('.settings-status').textContent.startsWith('Kaydedildi')")
        self.assertEqual(self.page.locator("#hub-personel-ekle-name").input_value(), "Henüz eklenmeyen kişi")
        self.page.locator("[data-settings-close]").click()
        self.page.evaluate("switchView('settings')")
        self.page.locator('[data-settings-page-choice="hub-personel"]').click()
        self.assertEqual(self.page.locator("#planning-limit").input_value(), "3")
        self.assertEqual(self.page.evaluate("state.view"), "settings")
        self.page.locator("#planning-limit").fill("4")
        self.page.remove_listener("dialog", self.answer_dialog)
        self.page.once("dialog", lambda dialog: dialog.dismiss())
        self.page.locator('[data-settings-tool="sections"]').click()
        self.assertEqual(self.page.locator("#planning-limit").input_value(), "4")
        self.assertEqual(self.page.locator("#page-settings-workspace").get_attribute("data-settings-page"), "hub-personel")
        self.page.on("dialog", self.answer_dialog)
        self.page.locator("#planning-save").click()
        self.page.wait_for_function("document.querySelector('.settings-status').textContent.startsWith('Kaydedildi')")
        self.page.reload()
        self.page.wait_for_function("window.pageSettings && window.easyMenu && accessState.ready")
        self.page.evaluate("switchView('hub-personel')")
        self.page.locator('[data-page-settings="hub-personel"]').click()
        self.assertEqual(self.page.locator("#planning-limit").input_value(), "4")
        self.assertEqual(self.page.locator('[data-settings-tool="appearance"]').count(), 0)
        self.page.locator("[data-settings-close]").click()
        self.page.evaluate("switchView('hub-tablo-ve-gorunum')")
        self.page.locator('[data-page-settings="hub-tablo-ve-gorunum"]').click()
        self.page.locator('[data-settings-tool="appearance"]').click()
        self.page.locator('.settings-tool-slot label:has(input[name="vp-theme"][value="warm"])').click()
        self.page.locator("[data-settings-close]").click()
        self.page.evaluate("switchView('settings')")
        self.page.locator('[data-settings-page-choice="settings"]').click()
        self.assertTrue(self.page.locator('.settings-tool-slot input[name="vp-theme"][value="warm"]').is_checked())
        self.assertEqual(self.errors, [])

    def test_all_pages_have_working_settings_without_leaving_the_page(self):
        self.seed()
        self.page.wait_for_function("window.pageSettings")
        pages = self.page.evaluate("pageSettings.pages()")
        self.assertEqual({page["view"] for page in pages},
                         set(self.page.locator("main > .view").evaluate_all("(nodes) => nodes.map(n=>n.id.replace(/-view$/, ''))")))
        opened = set()
        for page in pages:
            view = page["view"]
            with self.subTest(page=view):
                self.page.evaluate("(view) => switchView(view)", view)
                if view == "settings":
                    self.assertEqual(self.page.locator('[data-page-settings="settings"]').count(), 0)
                    self.page.locator('[data-settings-page-choice="settings"]').click()
                else:
                    self.page.locator(f'[data-page-settings="{view}"]').click()
                self.page.wait_for_function("document.querySelector('.settings-status').textContent !== 'Yükleniyor…'")
                self.assertEqual(self.page.evaluate("state.view"), view)
                for key in page["tools"]:
                    if key in opened:
                        continue
                    with self.subTest(tool=key):
                        self.page.locator(f'[data-settings-tool="{key}"]').click()
                        self.page.wait_for_function("document.querySelector('.settings-status').textContent !== 'Yükleniyor…'")
                        self.assertFalse(self.page.locator(".settings-status").evaluate("(node) => node.classList.contains('is-error')"),
                                         self.page.locator(".settings-status").inner_text())
                        self.assertGreater(self.page.locator(".settings-tool-slot > *").count(), 0)
                        self.assertEqual(self.page.locator("dialog:modal").count(), 0, key)
                        self.assertEqual(self.page.evaluate("state.view"), view)
                        opened.add(key)
                self.assertTrue(self.page.evaluate("pageSettings.close()"))
        self.assertEqual(self.errors, [])

    def test_pages_show_only_their_own_settings_and_link_to_general(self):
        self.seed()
        tools = {page["view"]: page["tools"] for page in self.page.evaluate("pageSettings.pages()")}
        app_wide = {"appearance", "menu", "ring", "shortcuts"}
        self.assertTrue(app_wide <= set(tools["settings"]))
        for view in ("schedule", "attendance", "archive", "templates", "hub-personel", "hub-vardiya-planlama"):
            self.assertFalse(app_wide & set(tools[view]), view)
        self.assertEqual(tools["schedule"][:2], ["quick", "shifts"])
        self.assertIn("quick", tools["hub-vardiya-planlama"])
        self.page.evaluate("switchView('schedule')")
        self.page.locator('[data-page-settings="schedule"]').click()
        self.page.wait_for_selector("#schedule-view .settings-tool-slot #quick-entry-key-editor select")
        hint = self.page.locator("#schedule-view .settings-general-hint")
        self.assertIn("Kısayol halkası", hint.inner_text())
        self.assertEqual(self.page.locator('#schedule-view [data-settings-tool="ring"]').count(), 0)
        # Ctrl+Shift+Q, the cell menu and the shift-type command open the same in-page editors, not a second window.
        self.page.locator("[data-settings-close]").click()
        self.page.evaluate("TT_ACTIONS.find((item) => item.id === 'quick-entries').run()")
        self.page.wait_for_selector("#schedule-view .settings-tool-slot #quick-entry-settings-dialog")
        self.page.locator(".settings-tool-slot #open-shift-types").click()
        self.page.wait_for_selector("#schedule-view .settings-tool-slot .shift-types-form")
        self.assertEqual(self.page.locator('[data-settings-tool="shifts"]').get_attribute("aria-pressed"), "true")
        self.page.locator(".settings-tool-slot [data-type-field='label']").first.fill("Değişen tür adı")
        asked = []
        self.page.remove_listener("dialog", self.answer_dialog)

        def dismiss(dialog):
            asked.append(dialog.message)
            dialog.dismiss()
        self.page.on("dialog", dismiss)
        self.page.locator(".settings-tool-slot [data-shared-quick-entries]").click()
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.page.locator(".settings-tool-slot [data-type-field='label']").first.input_value(), "Değişen tür adı")
        self.assertEqual(self.page.locator("dialog:modal").count(), 0)
        self.page.remove_listener("dialog", dismiss)
        self.page.on("dialog", self.answer_dialog)
        self.page.locator("[data-settings-close]").click()
        self.page.evaluate("TT_ACTIONS.find((item) => item.id === 'shift-types').run()")
        self.page.wait_for_selector("#schedule-view .settings-tool-slot .shift-types-form")
        self.assertEqual(self.page.locator("dialog:modal").count(), 0)
        self.page.locator("#schedule-view [data-settings-general]").click()
        self.page.wait_for_function("state.view === 'settings'")
        self.page.wait_for_selector("#settings-view .settings-tool-slot > *")
        self.assertEqual(self.page.locator("#page-settings-workspace").get_attribute("data-settings-page"), "settings")
        self.assertEqual(self.page.locator('[data-settings-tool="ring"]').count(), 1)
        self.assertEqual(self.errors, [])

    def test_tool_search_results_are_compact_horizontal_rows(self):
        self.seed()
        self.page.evaluate("switchView('settings')")
        self.page.locator('[data-settings-page-choice="settings"]').click()
        self.page.wait_for_selector("#settings-view .settings-tool-slot dialog.settings-embedded[open]")
        self.page.keyboard.press("Control+k")
        self.page.wait_for_function("!document.querySelector('#tools-menu').hidden"
                                    " && document.activeElement?.id === 'easy-tools-search'")
        self.page.keyboard.type("personel")
        self.page.wait_for_function("document.querySelectorAll('.easy-search-result').length > 3")
        layout = self.page.evaluate("""() => {
          const menu = document.querySelector('#tools-menu').getBoundingClientRect();
          const rows = [...document.querySelectorAll('.easy-search-result')];
          return {width: menu.width, right: menu.right, viewport: innerWidth,
            columns: new Set(rows.map((row) => Math.round(row.getBoundingClientRect().left))).size,
            tallest: Math.max(...rows.map((row) => row.getBoundingClientRect().height)),
            truncated: [...document.querySelectorAll('.easy-search-open')].filter((b) => b.scrollWidth > b.clientWidth + 1).length,
            headings: [...document.querySelectorAll('.easy-search-category')].map((h) => h.firstChild.textContent),
            first: document.querySelector('.easy-search-open').textContent};
        }""")
        self.assertGreater(layout["width"], 600)
        self.assertLessEqual(layout["right"], layout["viewport"] - 8)
        self.assertEqual(layout["columns"], 2)
        self.assertLessEqual(layout["tallest"], 30, "each result stays on one compact line")
        self.assertEqual(layout["truncated"], 0)
        self.assertEqual(layout["headings"][0], "Personel")
        self.assertEqual(layout["first"], "Personel özeti · Personel")
        self.page.keyboard.press("ArrowDown")
        self.assertTrue(self.page.evaluate("""document.activeElement
          === document.querySelector('.easy-search-open:not(:disabled)')"""), "↓ goes to the first usable tool")
        self.page.keyboard.press("ArrowDown")
        self.assertEqual(self.page.evaluate("document.activeElement.textContent"), "Yerini göster",
                         "the arrows keep walking through every visible button, secondary actions included")
        self.page.keyboard.press("ArrowUp")
        self.assertTrue(self.page.evaluate("document.activeElement.classList.contains('easy-search-open')"))
        self.page.locator('.easy-search-result button[aria-label="Personel kartı: kişisel şeride sabitle"]').click()
        self.page.wait_for_function("document.activeElement?.getAttribute('aria-label') === 'Personel kartı: sabiti kaldır'")
        self.page.keyboard.press("Escape")
        self.page.wait_for_function("document.querySelector('#easy-tools-search').value === ''"
                                    " && !document.querySelector('#tools-menu').classList.contains('easy-tools-searching')")
        self.assertEqual(self.page.evaluate("document.querySelector('#tools-menu').getBoundingClientRect().width"), 280)
        self.page.locator("#easy-tools-search").fill("Personel kartı")
        self.page.locator('.easy-search-result button[aria-label="Personel kartı: menüdeki yerini göster"]').click()
        self.page.wait_for_function("document.activeElement?.closest('.easy-tool-flyout')"
                                    " && document.activeElement.textContent.includes('Personel kartı')")
        self.assertEqual(self.page.locator("#easy-tools-search").input_value(), "")
        self.assertEqual(self.errors, [])

        self.open_page(700)
        self.page.evaluate("applyAppearance({theme: 'light', size: 'xlarge', palette: 'contrast'})")
        self.page.locator("#tools-menu-button").click()
        self.page.locator("#easy-tools-search").fill("personel")
        self.page.wait_for_function("document.querySelectorAll('.easy-search-result').length > 3")
        narrow = self.page.evaluate("""() => ({right: document.querySelector('#tools-menu').getBoundingClientRect().right,
          viewport: innerWidth, overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
          broken: [...document.querySelectorAll('.easy-search-name')].filter((n) => n.getClientRects().length > 1).length})""")
        self.assertLessEqual(narrow["right"], narrow["viewport"] - 7)
        self.assertFalse(narrow["overflow"])
        self.assertEqual(narrow["broken"], 0, "tool names never break across lines")
        self.assertEqual(self.errors, [])

    def test_settings_keep_attendance_draft_and_block_pending_changes(self):
        self.seed()
        self.page.evaluate("""async () => {
          await switchView('attendance');
          state.attendance.overrides['2026-11-16'] = {'1':'S'};
          setAttendanceDirty(true);
          window.keptAttendance = JSON.stringify(state.attendance);
        }""")
        self.page.locator('[data-page-settings="attendance"]').click()
        self.page.wait_for_selector(".settings-tool-slot #overtime-weekly-limit")
        self.assertTrue(self.page.evaluate("state.attendanceDirty"))
        self.assertEqual(self.page.evaluate("JSON.stringify(state.attendance)"), self.page.evaluate("keptAttendance"))
        self.page.locator("#save-overtime-settings").click()
        self.assertIn("Önce puantaj", self.page.locator("#toast").inner_text())
        self.assertEqual(self.page.evaluate("JSON.stringify(state.attendance)"), self.page.evaluate("keptAttendance"))
        self.page.locator("[data-settings-close]").click()
        self.assertEqual(self.page.locator("#attendance-view .overtime-rule").count(), 1)
        self.page.evaluate("setAttendanceDirty(false)")
        self.page.evaluate("switchView('hub-personel')")
        self.page.locator('[data-page-settings="hub-personel"]').click()
        self.page.locator("#planning-limit").fill("2")
        self.page.evaluate("""() => {
          const original = window.fetch;
          window.fetch = (url, options) => String(url) === '/api/planning-settings' && options?.method === 'PUT'
            ? new Promise(resolve => setTimeout(() => resolve(original(url,options)), 450))
            : original(url,options);
        }""")
        self.page.locator("#planning-save").click()
        self.assertTrue(self.page.locator(".settings-tool-slot").evaluate("(node)=>node.inert"))
        self.assertFalse(self.page.evaluate("switchView('settings')"))
        self.assertEqual(self.page.evaluate("state.view"), "hub-personel")
        self.page.wait_for_function("!document.querySelector('.settings-tool-slot').inert")
        self.assertIn("Kaydedildi", self.page.locator(".settings-status").inner_text())
        self.assertEqual(self.errors, [])

    def test_settings_drag_order_and_ring_link_keep_unsaved_drafts(self):
        self.page.evaluate("switchView('settings')")
        self.page.locator('[data-settings-page-choice="settings"]').click()
        self.page.locator('[data-settings-tool="menu"]').click()
        rows = self.page.locator(".settings-tool-slot .easy-menu-order > li")
        rows.first.wait_for()
        order = "(nodes) => nodes.map((node) => node.dataset.menuId)"
        before = rows.evaluate_all(order)
        height = rows.nth(2).bounding_box()["height"]
        rows.first.evaluate("(node) => node.scrollIntoView({block: 'center'})")
        rows.first.locator(".easy-menu-grip").drag_to(rows.nth(2), target_position={"x": 24, "y": height - 3})
        dragged = rows.evaluate_all(order)
        self.assertEqual(dragged[:3], [before[1], before[2], before[0]])
        asked = []
        self.page.remove_listener("dialog", self.answer_dialog)

        def dismiss(dialog):
            asked.append(dialog.message)
            dialog.dismiss()
        self.page.on("dialog", dismiss)
        self.page.locator('[data-settings-tool="appearance"]').click()
        self.assertEqual(len(asked), 1)
        self.assertEqual(rows.evaluate_all(order), dragged)
        ring_link = self.page.locator(".settings-tool-slot .easy-menu-ring-link button")
        ring_link.click()
        self.assertEqual(len(asked), 2)
        self.assertEqual(rows.evaluate_all(order), dragged)
        self.assertEqual(self.page.locator("dialog:modal").count(), 0)
        self.page.remove_listener("dialog", dismiss)
        self.page.on("dialog", self.answer_dialog)
        ring_link.click()
        self.page.wait_for_selector(".settings-tool-slot #easy-ring-dialog .easy-ring-order")
        self.assertEqual(self.page.locator("dialog:modal").count(), 0)
        self.assertEqual(self.page.evaluate("state.view"), "settings")
        workspace = self.page.locator("#page-settings-workspace")
        self.assertEqual(workspace.get_attribute("data-settings-page"), "settings")
        self.assertEqual(self.page.locator('[data-settings-tool="ring"]').get_attribute("aria-pressed"), "true")
        stored = self.page.evaluate("request('/api/ui-settings').then((result) => result.settings.easy_menu.order)")
        self.assertNotEqual(stored[:3], dragged[:3])
        self.page.evaluate("switchView('hub-kisayollar')")
        self.page.locator('[data-page-settings="hub-kisayollar"]').click()
        self.page.locator('[data-settings-tool="menu"]').click()
        self.page.locator(".settings-tool-slot .easy-menu-ring-link button").click()
        self.page.wait_for_selector("#hub-kisayollar-view .settings-tool-slot #easy-ring-dialog .easy-ring-order")
        self.assertEqual(self.page.locator("dialog:modal").count(), 0)
        self.assertEqual(self.page.evaluate("state.view"), "hub-kisayollar")
        self.assertEqual(self.errors, [])

    def test_table_pages_keep_their_layout_with_settings_in_the_ribbon(self):
        self.seed()
        measure = """(kind) => {
          const view = document.querySelector(`#${kind}-view`);
          const trigger = view.querySelector('[data-page-settings]');
          const table = view.querySelector('table');
          const strip = view.querySelector('.control-strip');
          const inRibbon = trigger.parentElement === strip;
          const shown = trigger.getClientRects().length > 0;
          const withTrigger = [table.getBoundingClientRect().top, strip.getBoundingClientRect().height];
          const next = trigger.nextSibling;
          trigger.remove();
          const without = [table.getBoundingClientRect().top, strip.getBoundingClientRect().height];
          strip.insertBefore(trigger, next);
          return {inRibbon, shown, withTrigger, without, extraBars: view.querySelectorAll('.page-settings-access').length};
        }"""
        for width in (1440, 1024):
            self.page.set_viewport_size({"width": width, "height": 900})
            for kind in ("schedule", "attendance"):
                self.page.evaluate("(kind) => switchView(kind)", kind)
                for collapsed in (False, True):
                    with self.subTest(width=width, kind=kind, collapsed=collapsed):
                        self.page.evaluate("""async ([kind, collapsed]) => {
                          await saveUiSettings({easy_ribbons: {...state.uiSettings.easy_ribbons, [kind]: !collapsed}});
                        }""", [kind, collapsed])
                        self.page.wait_for_function("([kind, collapsed]) => document.querySelector(`#${kind}-view`)"
                                                    ".classList.contains('easy-ribbon-collapsed') === collapsed", arg=[kind, collapsed])
                        result = self.page.evaluate(measure, kind)
                        self.assertTrue(result["inRibbon"])
                        self.assertTrue(result["shown"])
                        self.assertEqual(result["extraBars"], 0)
                        self.assertEqual(result["withTrigger"], result["without"])
                self.page.locator(f'[data-page-settings="{kind}"]').click()
                self.page.wait_for_selector(f"#{kind}-view .settings-tool-slot > *")
                self.assertEqual(self.page.evaluate("state.view"), kind)
                self.page.locator(f'[data-page-settings="{kind}"]').click()
                self.assertTrue(self.page.locator("#page-settings-workspace").is_hidden())
        self.assertEqual(self.errors, [])

    def test_template_editor_opened_from_central_settings_returns_to_settings(self):
        self.seed()
        self.page.evaluate("switchView('settings')")
        self.page.locator('[data-settings-page-choice="templates"]').click()
        edit = self.page.locator('.settings-tool-slot [data-template-kind="schedule"] [data-template-edit]')
        edit.click()
        self.page.wait_for_selector("dialog.template-editor-dialog:modal #schedule-view")
        self.assertEqual(self.page.evaluate("state.templateEdit"), "schedule")
        self.assertTrue(self.page.locator("#settings-view").evaluate("(node) => node.classList.contains('active')"))
        self.page.locator("dialog.template-editor-dialog .template-editor-heading button").click()
        self.page.wait_for_function("!document.querySelector('dialog.template-editor-dialog') && state.view === 'settings'")
        self.assertEqual(self.page.evaluate("document.querySelector('#schedule-view').parentElement.tagName"), "MAIN")
        workspace = self.page.locator("#page-settings-workspace")
        self.assertTrue(workspace.is_visible())
        self.assertEqual(workspace.get_attribute("data-settings-page"), "templates")
        self.assertEqual(self.page.locator('[data-settings-tool="templates"]').get_attribute("aria-pressed"), "true")
        self.assertEqual(self.page.locator(".settings-tool-slot .template-cards").count(), 1)
        self.page.evaluate("switchView('templates')")
        self.assertEqual(self.page.locator("#templates-view .template-cards").count(), 1)
        self.assertEqual(self.errors, [])

    def test_back_to_top_uses_active_page_embedded_tool_and_modal(self):
        self.seed()
        self.page.set_viewport_size({"width": 390, "height": 740})
        self.page.emulate_media(reduced_motion="reduce")
        self.page.evaluate("switchView('hub-personel')")
        self.page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
        self.page.wait_for_selector("#page-back-top:visible")
        self.page.locator("#page-back-top").click()
        self.page.wait_for_function("document.scrollingElement.scrollTop === 0")
        self.page.evaluate("easyHubs.run('tool:Personel kartı')")
        self.page.locator("#card-person").select_option("1")
        self.page.wait_for_selector("#card-form")
        self.page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
        self.page.wait_for_selector("#page-back-top:visible")
        self.assertEqual(self.page.locator("#employee-card-dialog").get_attribute("class").find("hub-embedded") >= 0, True)
        self.page.locator("#page-back-top").focus()
        self.page.keyboard.press("Enter")
        self.page.wait_for_function("document.scrollingElement.scrollTop === 0")
        self.page.evaluate("document.querySelector('#employee-card-dialog').close()")
        self.page.evaluate("switchView('archive')")
        self.page.evaluate("openEmployeeCard(1)")
        self.page.wait_for_selector("#employee-card-dialog:modal")
        self.page.evaluate("document.querySelector('#employee-card-dialog').scrollTop = 600")
        self.page.wait_for_selector("#employee-card-dialog #page-back-top:visible")
        before = self.page.evaluate("document.scrollingElement.scrollTop")
        self.page.locator("#page-back-top").click()
        self.page.wait_for_function("document.querySelector('#employee-card-dialog').scrollTop === 0")
        self.assertEqual(self.page.evaluate("document.scrollingElement.scrollTop"), before)
        self.page.evaluate("document.querySelector('#employee-card-dialog').close()")
        self.page.evaluate("switchView('templates')")
        self.page.wait_for_function("document.querySelector('#page-back-top').hidden")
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
        add.get_by_role("button", name="Personel ekle", exact=True).click()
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
        add.get_by_role("button", name="Personel ekle", exact=True).click()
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
          .filter((label) => [...label.childNodes].some((node) => {
            if (node.nodeType !== Node.TEXT_NODE || !node.textContent.trim()) return false;
            const range = document.createRange(); range.selectNodeContents(node);
            return range.getClientRects().length > 1;
          }) || label.scrollWidth > label.clientWidth + 1).map((label) => label.textContent.trim())""")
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
        add.get_by_role("button", name="Personel ekle", exact=True).click()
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
                         ["Renkler ve tablo görünümü", "Tablo düzeni ve giriş"])
        self.assertEqual(sum(len(section["tools"]) for section in sections), 8,
                         "template tools moved to the single Belgeler ve şablonlar page")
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

    def test_non_sheet_navigation_keeps_forms_open_and_respects_the_phone_viewport(self):
        page = self.page
        page.locator('.main-nav .nav-tab[data-view="archive"]').click()
        page.set_viewport_size({"width":390, "height":844})
        page.locator("body.workspace-pages").wait_for()
        page.get_by_role("navigation", name="Arşivde gezin").get_by_role("link", name="Yedekler").click()
        self.assertEqual(page.evaluate("document.activeElement.id"), "backup-title")
        page.evaluate("openDashboard()")
        dialog = page.locator("#dashboard-dialog[open]")
        jump = dialog.get_by_role("combobox", name="Bölüme git")
        jump.select_option(label="Durum")
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Durum")
        self.assertTrue(dialog.is_visible())
        self.assertEqual(dialog.evaluate("d => d.scrollWidth <= d.clientWidth + 1"), True)
        self.shot("non-sheet-dashboard-phone")
        page.keyboard.press("Escape")
        page.set_viewport_size({"width":1280, "height":900})
        page.locator('.main-nav .nav-tab[data-view="schedule"]').click()
        page.wait_for_function("!document.body.classList.contains('workspace-pages')")
        page.evaluate("openDashboard()")
        dialog.wait_for()
        self.assertFalse(dialog.locator(".form-section-jump").count())
        self.assertEqual(self.errors, [])

    def test_day_widget_hides_counts_when_session_or_connection_is_lost(self):
        page = self.page
        page.evaluate("openDashboard()")
        dialog = page.locator("#dashboard-dialog[open]")
        card = dialog.locator(".dashboard-card", has=page.locator("h3", has_text="Onay bekleyen talepler"))
        self.assertEqual(card.locator("h3 b").inner_text(), "0")
        self.assertFalse(dialog.get_by_role("button", name="Masaüstü widget’ını aç").count(),
                         "a browser without the desktop bridge must not offer the native window")
        context = self.browser.new_context()
        origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        try:
            widget, sender = context.new_page(), context.new_page()
            widget.goto(origin + "/day-widget.html")
            sender.goto(origin + "/day-widget.html")
            widget.locator("#widget-counts").wait_for()
            self.assertEqual([widget.locator(f"#widget-{k}").inner_text() for k in ("working", "off", "pending")],
                             ["0", "0", "0"])
            sender.evaluate("() => { const c = new BroadcastChannel('vp-widget-session'); c.postMessage('logout'); c.close(); }")
            widget.wait_for_function("document.querySelector('#widget-counts').hidden")
            self.assertIn("Oturum değişti", widget.locator("#widget-status").inner_text())
            widget.route("**/api/dashboard*", lambda route: route.fulfill(status=401, body='{"auth_required":true}'))
            widget.get_by_role("button", name="Yenile").click()
            widget.wait_for_function("document.querySelector('#widget-status').textContent.includes('yetkili oturum')")
            self.assertTrue(widget.locator("#widget-counts").is_hidden())
            widget.unroute("**/api/dashboard*")
            widget.route("**/api/dashboard*", lambda route: route.abort())
            widget.get_by_role("button", name="Yenile").click()
            widget.wait_for_function("document.querySelector('#widget-status').textContent.startsWith('Bağlantı yok')")
            self.assertTrue(widget.locator("#widget-counts").is_hidden())
        finally:
            context.close()
        self.assertEqual(self.errors, [])

    def test_desktop_bridge_restores_presentation_on_a_new_port_and_mirrors_changes(self):
        context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_init_script("""
          window.__saved = []; window.__widgetOpened = 0;
          window.pywebview = {api: {
            load_presentation_preferences: async () => ({
              'vp-appearance': JSON.stringify({theme:'dark', accent:'', size:'normal', palette:'normal'}),
              'vp-ring-position-v1': JSON.stringify({x:0, y:0.5}),
              'vp-workspace-brand-v1': JSON.stringify({mode:'company', name:'Köprü İstasyonu', accent:'',
                background:'', logo:'', picture:'', watermark:false})}),
            save_presentation_preference: async (key, value) => { window.__saved.push([key, value]); },
            open_day_widget: async () => { window.__widgetOpened += 1; },
          }};""")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/")
            page.wait_for_function("state.schedule && window.easyMenu && document.documentElement.classList.contains('theme-dark')")
            page.locator(".workspace-brand-name", has_text="Köprü İstasyonu").wait_for()
            self.assertEqual(page.evaluate("localStorage.getItem('vp-ring-position-v1')"), '{"x":0,"y":0.5}')
            self.assertEqual(page.evaluate("window.__saved"), [],
                             "restoring saved choices must not write them back")
            page.evaluate("applyAppearance({theme:'forest', accent:'', size:'normal', palette:'normal'})")
            page.wait_for_function("window.__saved.length === 1")
            self.assertEqual(page.evaluate("window.__saved[0]"),
                             ["vp-appearance", '{"theme":"forest","accent":"","size":"normal","palette":"normal"}'])
            page.evaluate("openDashboard()")
            page.locator("#dashboard-dialog[open]").get_by_role("button", name="Masaüstü widget’ını aç").click()
            page.wait_for_function("window.__widgetOpened === 1")
            self.assertEqual(errors, [])
        finally:
            context.close()

    def test_workspace_identity_syncs_without_uploads_and_dark_keeps_workbook_colors(self):
        import base64
        page = self.page
        page.evaluate("openAppearance()")
        d = page.locator("#appearance-dialog")
        d.get_by_role("combobox", name="Kullanım", exact=True).select_option("company")
        name = d.get_by_label("Kurum adı")
        name.fill("Deneme İstasyonu")
        name.press("Tab")
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAMAAAADCAIAAADZSiLoAAAAE0lEQVR4nGNUaWpkAAMmCIXCAgAgXwEtCfzy5QAAAABJRU5ErkJggg==")
        requests = []
        page.on("request", lambda r: requests.append(r.url) if r.method in ("POST", "PUT") else None)
        d.get_by_label("Kurum logosu").set_input_files({"name":"logo.png", "mimeType":"image/png", "buffer":png})
        page.wait_for_function("document.documentElement.hasAttribute('data-brand-logo')")
        self.assertEqual(requests, [])
        d.locator("label.theme-swatch").filter(has_text="Koyu").click()
        colors = page.evaluate("""() => [getComputedStyle(document.documentElement).filter,
            getComputedStyle(document.querySelector('#appearance-dialog')).backgroundColor,
            getComputedStyle(document.querySelector('.table-frame')).colorScheme]""")
        self.assertEqual(colors, ["none", "rgb(34, 48, 59)", "light"])
        d.get_by_label("Arka plan görseli").set_input_files({"name":"zemin.png", "mimeType":"image/png", "buffer":png})
        page.wait_for_function("document.documentElement.hasAttribute('data-brand-picture')")
        d.get_by_label("Görseli filigran olarak kullan").check()
        page.keyboard.press("Escape")
        page.evaluate("switchView('archive')")
        page.wait_for_function("document.body.classList.contains('workspace-pages')")
        self.assertIn("url(", page.evaluate(
            "getComputedStyle(document.querySelector('#archive-view > .archive-content')).backgroundImage"))
        self.assertEqual(requests, [])
        page.reload()
        page.locator(".workspace-brand-name").wait_for()
        self.assertEqual(page.locator(".workspace-brand-name").inner_text(), "Deneme İstasyonu")
        page.evaluate("openAppearance()")
        d.get_by_role("combobox", name="Kullanım", exact=True).select_option("personal")
        self.assertFalse(page.locator(".workspace-brand-name").count())
        self.assertTrue(d.get_by_label("Kurum logosu").is_hidden())
        d.get_by_role("button", name="Kimlik ayarlarını sıfırla").click()
        self.assertFalse(page.evaluate("JSON.parse(localStorage.getItem('vp-workspace-brand-v1')).logo"))
        self.assertEqual(self.errors, [])

    def test_device_organization_name_is_adopted_once_and_shared_with_documents(self):
        page = self.page
        shared = lambda: page.evaluate("async () => request('/api/organization')")
        self.assertEqual(shared(), {"name": "", "configured": False})
        page.evaluate("""localStorage.setItem('vp-workspace-brand-v1', JSON.stringify({mode:'company',
          name:'Yerel Kurum', accent:'', background:'', logo:'', picture:'', watermark:false}))""")
        page.reload()
        page.wait_for_function("organizationIdentity.name === 'Yerel Kurum'")
        self.assertEqual(shared(), {"name": "Yerel Kurum", "configured": True})
        # Another device value never overwrites the shared name once it is set.
        page.evaluate("""localStorage.setItem('vp-workspace-brand-v1', JSON.stringify({mode:'company',
          name:'Başka Cihaz', accent:'', background:'', logo:'', picture:'', watermark:false}))""")
        page.reload()
        page.wait_for_function("organizationIdentity.loaded")
        page.locator(".workspace-brand-name", has_text="Yerel Kurum").wait_for()
        self.assertEqual(shared()["name"], "Yerel Kurum")
        page.evaluate("switchView('templates')")
        page.locator("#templates-view .easy-hub-tile-open", has_text="Belge ve form bilgileri").click()
        field = page.get_by_label("Kurum adı", exact=True)
        self.assertEqual(field.input_value(), "Yerel Kurum")
        field.fill("Ortak Kurum A.Ş.")
        self.assertTrue(page.evaluate("formSettingsDirty()"))
        page.get_by_role("button", name="Kurum adını kaydet").click()
        page.locator("#form-settings-organization output", has_text="Kurum adı kaydedildi.").wait_for()
        self.assertEqual(shared()["name"], "Ortak Kurum A.Ş.")
        self.assertFalse(page.evaluate("formSettingsDirty()"))
        page.locator(".workspace-brand-name", has_text="Ortak Kurum A.Ş.").wait_for()
        page.wait_for_function("""() => document.querySelector('#form-settings-preview-frame').contentDocument
          ?.body?.innerText.includes('Ortak Kurum A.Ş.')""")
        self.assertEqual(self.errors, [])

    def test_document_template_is_previewed_live_and_updated_without_reupload(self):
        page = self.page
        page.remove_listener("dialog", self.answer_dialog)
        prompts, decisions = [], []
        def answer(dialog):
            prompts.append(dialog.message)
            (dialog.accept if (decisions.pop(0) if decisions else True) else dialog.dismiss)()
        page.on("dialog", answer)
        stored = lambda: page.evaluate("""async () => (await request('/api/forms')).forms
          .map((form) => [form.id, form.name, form.category, form.status])""")
        before = stored()
        page.evaluate("switchView('templates')")
        page.locator("#templates-view .easy-hub-tile-open", has_text="Belge ve form bilgileri").click()
        frame = page.frame_locator("#form-settings-preview-frame")
        status = page.locator("#form-settings-preview-status")
        # The first saved template opens with its preview right away.
        page.wait_for_function("document.querySelector('#form-settings-preview-frame').srcdoc.length > 50")
        first = before[0]
        self.assertIn(f"{first[1]} · kayıtlı şablon · örnek değerlerle", status.inner_text())
        self.assertEqual(page.locator("#form-settings-list [aria-current='true']").get_attribute("data-form-row"), first[0])
        page.get_by_label("Değişken adlarıyla").check()
        page.wait_for_function("document.querySelector('#form-settings-preview-status').textContent.includes('değişken adlarıyla')")
        self.assertIn("FAZLA MESAİ FORMU", frame.locator("body").inner_text())
        self.assertEqual("Kullanılan değişkenler: {{kurum_adi}}", page.inner_text("#form-settings-preview-tokens"))
        page.get_by_label("Örnek değerlerle").check()
        # A newly chosen file is previewed at once, but nothing is written until Kaydet.
        from docx import Document
        from io import BytesIO
        doc = Document()
        doc.add_paragraph("Sentetik tutanak: {{personel}} · {{durum}}")
        data = BytesIO()
        doc.save(data)
        page.set_input_files("#form-settings-file", files=[{"name": "sentetik.docx", "mimeType":
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "buffer": data.getvalue()}])
        page.wait_for_function("document.querySelector('#form-settings-preview-status').textContent.includes('henüz kaydedilmedi')")
        self.assertIn("Sentetik tutanak: Örnek Personel", frame.locator("body").inner_text())
        page.select_option("#form-settings-category", "Ü")
        page.wait_for_function("""() => document.querySelector('#form-settings-preview-frame').contentDocument
          ?.body?.innerText.includes('Ücretsiz izin')""")
        self.assertEqual(page.inner_text("#form-settings-preview-tokens"), "Kullanılan değişkenler: {{durum}}, {{personel}}")
        page.get_by_label("Değişken adlarıyla").check()
        page.wait_for_function("""() => document.querySelector('#form-settings-preview-frame').contentDocument
          ?.body?.innerText.includes('{{personel}}')""")
        page.get_by_label("Örnek değerlerle").check()
        self.assertEqual(stored(), before, "preview never writes")
        # Leaving a dirty draft asks first; dismissing keeps the draft.
        decisions.append(False)
        page.locator(f"#form-settings-list [data-form-replace='{before[1][0]}']").click()
        self.assertIn("vazgeçilsin", prompts[-1])
        self.assertEqual(page.input_value("#form-settings-id"), first[0])
        page.wait_for_function("document.querySelector('#form-settings-preview-status').textContent.includes('henüz kaydedilmedi')")
        decisions.append(False)
        page.locator("#form-settings-dialog [data-close-dialog]").click()
        self.assertTrue(page.locator("#form-settings-dialog").is_visible())
        # Switching after confirming discards the draft; updating only the name keeps the stored file.
        decisions.append(True)
        page.locator(f"#form-settings-list [data-form-replace='{before[1][0]}']").click()
        page.wait_for_function(f"document.querySelector('#form-settings-preview-status').textContent.startsWith({before[1][1]!r})")
        original = page.evaluate(f"async () => [...new Uint8Array(await (await request('/api/forms/template?id={before[1][0]}')).arrayBuffer())].join()")
        page.fill("#form-settings-name", "Sentetik yeni ad")
        page.locator("#form-settings-form button[type='submit']").click()
        page.wait_for_function("document.querySelector('#form-settings-editing').textContent.includes('Sentetik yeni ad')")
        after = {row[0]: row for row in stored()}
        self.assertEqual(after[before[1][0]][1], "Sentetik yeni ad")
        self.assertEqual(page.evaluate(f"async () => [...new Uint8Array(await (await request('/api/forms/template?id={before[1][0]}')).arrayBuffer())].join()"), original)
        self.assertFalse(page.evaluate("formSettingsDirty()"))
        # On a phone the preview sits under the form instead of beside it.
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(100)
        boxes = page.evaluate("""() => ['.form-settings-main', '.form-settings-preview'].map((s) => {
          const r = document.querySelector(`#form-settings-dialog ${s}`).getBoundingClientRect(); return [r.left, r.top, r.bottom, r.width]; })""")
        self.assertGreaterEqual(boxes[1][1], boxes[0][2] - 1)
        self.assertEqual(round(boxes[0][0]), round(boxes[1][0]))
        self.assertEqual(self.errors, [])

    def test_template_content_is_edited_in_word_and_excel_form_with_live_preview_and_versions(self):
        self.seed()
        page = self.page
        prompts = []
        page.on("dialog", lambda dialog: prompts.append(dialog.message))
        content = lambda form_id: page.evaluate(
            f"async () => [...new Uint8Array(await (await request('/api/forms/template?id={form_id}')).arrayBuffer())].length")
        frame_text = "document.querySelector('#form-settings-preview-frame').contentDocument?.body?.innerText || ''"
        status = page.locator("#form-settings-preview-status")
        page.evaluate("switchView('templates')")
        page.locator("#templates-view .easy-hub-tile-open", has_text="Belge ve form bilgileri").click()
        page.locator("#form-settings-list [data-form-replace='absence']").click()
        page.wait_for_function("document.querySelector('#form-settings-preview-status').textContent.startsWith('İşe gelmeme tutanağı ·')")
        stored_size = content("absence")
        page.get_by_role("tab", name="İçeriği düzenle").click()
        title = page.locator("#tpl-canvas textarea[data-tpl-key='p1']")
        title.wait_for()
        self.assertEqual(title.input_value(), "İşe gelmeme tutanağı")
        self.assertEqual(page.inner_text("#tpl-office-open"), "Word'de düzenle")
        # Typing changes only the preview until İçeriği kaydet.
        title.fill("Sentetik tespit tutanağı")
        page.wait_for_function(f"({frame_text}).includes('Sentetik tespit tutanağı')")
        self.assertIn("kaydedilmemiş düzenlemelerle", status.inner_text())
        self.assertTrue(page.evaluate("formSettingsDirty()"))
        self.assertEqual(content("absence"), stored_size)
        # Fields go in at the caret; new paragraphs follow the chosen one; bold is a toolbar toggle.
        body = page.locator("#tpl-canvas textarea[data-tpl-key='p4']")
        body.click()
        page.keyboard.press("End")
        page.select_option("#tpl-field", "bolum")
        self.assertTrue(body.input_value().endswith("{{bolum}}"))
        page.locator("#tpl-canvas textarea[data-tpl-key='p2']").click()
        page.locator("#tpl-add-paragraph").click()
        page.keyboard.type("Belge no: SENT-1 · {{tarih}}")
        title.click()
        page.locator("[data-tpl-format='bold']").click()
        self.assertEqual(page.get_attribute("[data-tpl-format='bold']", "aria-pressed"), "true")
        page.wait_for_function(f"({frame_text}).includes('Belge no: SENT-1')")
        self.assertIn("Örnek bölüm", page.evaluate(frame_text))
        # Removing a field is flagged in the preview and must be confirmed on save.
        sentence = page.locator("#tpl-canvas textarea[data-tpl-key='p3']")
        original_sentence = sentence.input_value()
        sentence.fill("Personel gelmedi.")
        page.wait_for_selector("#tpl-warnings:not([hidden])")
        self.assertIn("{{personel}}", page.inner_text("#tpl-warnings"))
        sentence.fill(original_sentence)
        page.wait_for_selector("#tpl-warnings", state="hidden")
        page.locator("#tpl-save").click()
        page.wait_for_function("document.querySelector('#tpl-dirty').textContent === 'Değişiklik yok.'")
        page.wait_for_function(f"({frame_text}).includes('Sentetik tespit tutanağı')")
        page.wait_for_function("document.querySelector('#form-settings-preview-status').textContent.includes('kayıtlı şablon')")
        self.assertNotEqual(content("absence"), stored_size)
        self.assertEqual(page.locator("#tpl-canvas textarea[data-tpl-key='p3']").input_value(), "Belge no: SENT-1 · {{tarih}}")
        self.assertIn("is-bold", page.get_attribute("#tpl-canvas textarea[data-tpl-key='p1']", "class"))
        # Excel forms are edited as their own cell grid; merged cells show once.
        page.locator("#form-settings-list [data-form-replace='annual']").click()
        cell = page.locator("#tpl-canvas input[data-tpl-ref='B2']")
        cell.wait_for()
        self.assertEqual(page.inner_text("#tpl-office-open"), "Excel'de düzenle")
        merged = page.evaluate("document.querySelectorAll('#tpl-canvas td.is-merged').length")
        self.assertGreater(merged, 0)
        cell.fill("SENTETİK KURUM")
        page.keyboard.press("Enter")
        self.assertEqual(page.evaluate("document.activeElement.dataset.tplRef"), "B3")
        page.wait_for_function(f"({frame_text}).includes('SENTETİK KURUM')")
        page.locator("#tpl-save").click()
        page.wait_for_function("document.querySelector('#tpl-dirty').textContent === 'Değişiklik yok.'")
        # History: preview the factory original, then return to it; the edited state is kept as a version.
        page.get_by_role("tab", name="Sürüm geçmişi").click()
        page.wait_for_selector("#tpl-version-list [data-tpl-version-restore]")
        page.locator("#tpl-factory [data-tpl-version-preview='factory']").click()
        page.wait_for_function("document.querySelector('#form-settings-preview-status').textContent.includes('fabrika şablonu (önizleme)')")
        page.wait_for_function(f"!({frame_text}).includes('SENTETİK KURUM')")
        page.locator("#tpl-factory [data-tpl-version-restore='factory']").click()
        page.wait_for_function("document.querySelector('#tpl-factory-text').textContent.includes('Şu an')")
        self.assertIn("fabrika şablonuna döndürülsün", prompts[-1])
        self.assertEqual(page.locator("#tpl-version-list [data-tpl-version-restore]").count(), 2)
        page.wait_for_function(f"!({frame_text}).includes('SENTETİK KURUM') && ({frame_text}).length > 20")
        # Phone width: tabs, toolbar and editor stay inside the dialog.
        page.get_by_role("tab", name="İçeriği düzenle").click()
        page.locator("#tpl-canvas input[data-tpl-ref='B2']").wait_for()
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(100)
        overflow = page.evaluate("""() => { const d = document.querySelector('#form-settings-dialog');
          return [d.scrollWidth - d.clientWidth, document.querySelector('.tpl-toolbar').getBoundingClientRect().right <= d.getBoundingClientRect().right + 1]; }""")
        self.assertLessEqual(overflow[0], 1)
        self.assertTrue(overflow[1])
        self.assertEqual(self.errors, [])

    def test_attendance_cell_document_window_uses_edited_word_and_excel_templates_live(self):
        from docx import Document
        from io import BytesIO
        from openpyxl import load_workbook
        person = self.seed()
        page = self.page
        frame = "document.querySelector('#easy-document-live-frame')?.contentDocument?.body?.innerText || ''"
        page.evaluate("switchView('attendance')")
        page.wait_for_selector(f'#attendance-table input[data-person="{person}"][data-day]')
        cell = page.locator(f'#attendance-table input[data-person="{person}"][data-day="2026-11-16"]')
        day = 16
        cell.click()
        page.locator("#easy-cell-actions").get_by_role("button", name="Gün işlemleri").click()
        page.locator("#easy-attendance-actions").get_by_role("button", name="Tutanak / belge hazırla").click()
        dialog = page.locator("#easy-document-workflows")
        dialog.locator(".doc-step").first.wait_for()
        self.assertEqual([t.replace("\n", "") for t in dialog.locator(".doc-step h3").all_inner_texts()],
                         ["1Belge türü", "2Personel ve tarih", "3Belge bilgileri", "4Görünürlük ve imza"])
        self.assertIn("Sentetik Birinci", dialog.locator(".easy-document-selection").inner_text())
        date = f"2026-11-{day:02d}"
        self.assertEqual(page.input_value("#easy-document-date"), date)
        # Word: pick the absence report; the live preview is the document that will be created.
        page.select_option("#easy-document-code", "G")
        page.select_option('[data-template-code="G"]', "absence")
        page.wait_for_function(f"({frame}).includes('Sentetik Birinci') && ({frame}).includes('İşe gelmeme tutanağı')")
        self.assertIn(f"{day:02d}.11.2026", page.evaluate(frame))
        page.locator('[data-edit-template="absence"]').click()
        title = page.locator("#form-settings-dialog #tpl-canvas textarea[data-tpl-key='p1']")
        title.wait_for()
        title.fill("Puantajdan düzenlenen tutanak")
        page.locator("#tpl-save").click()
        page.wait_for_function("document.querySelector('#tpl-dirty').textContent === 'Değişiklik yok.'")
        page.locator("#form-settings-dialog [data-close-dialog]").click()
        page.wait_for_function(f"({frame}).includes('Puantajdan düzenlenen tutanak')")
        # Excel: switch the code to annual leave, edit its cell grid and see it in the same window.
        page.select_option("#easy-document-code", "S")
        page.select_option('[data-template-code="S"]', "annual")
        page.wait_for_function(f"({frame}).includes('Sentetik Birinci') && ({frame}).includes('İZİN')")
        page.locator('[data-edit-template="annual"]').click()
        sheet_cell = page.locator("#form-settings-dialog #tpl-canvas input[data-tpl-ref='B2']")
        sheet_cell.wait_for()
        sheet_cell.fill("PUANTAJ KURUMU")
        page.locator("#tpl-save").click()
        page.wait_for_function("document.querySelector('#tpl-dirty').textContent === 'Değişiklik yok.'")
        page.locator("#form-settings-dialog [data-close-dialog]").click()
        page.wait_for_function(f"({frame}).includes('PUANTAJ KURUMU')")
        self.assertEqual(page.input_value('[data-template-code="S"]'), "annual", "chosen template survives the refresh")
        # Closing with filled-in fields asks first.
        page.fill("#easy-document-description", "Sentetik açıklama")
        prompts = []
        def dismiss(dialog_event):
            prompts.append(dialog_event.message)
            dialog_event.dismiss()
        page.remove_listener("dialog", self.answer_dialog)
        page.on("dialog", dismiss)
        dialog.locator(".dialog-close").click()
        self.assertTrue(dialog.is_visible())
        self.assertIn("kullanılmadı", prompts[-1])
        page.remove_listener("dialog", dismiss)
        page.on("dialog", self.answer_dialog)
        page.locator("#easy-document-generate").click()
        page.wait_for_function("document.querySelector('#easy-document-generation-result').textContent.includes('1 başarılı')")
        documents = page.evaluate("""async () => (await request('/api/document-workflows/documents?limit=10')).documents""")
        latest = documents[0]
        raw = page.evaluate(f"""async () => [...new Uint8Array(await (await fetch('/api/document-workflows/documents/{latest["id"]}/file')).arrayBuffer())]""")
        sheet = load_workbook(BytesIO(bytes(raw))).active
        self.assertEqual(sheet["B2"].value, "PUANTAJ KURUMU")
        self.assertEqual(sheet["D21"].value, "Sentetik Birinci")
        page.select_option("#easy-document-code", "G")
        page.select_option('[data-template-code="G"]', "absence")
        page.wait_for_function(f"({frame}).includes('Puantajdan düzenlenen tutanak')")
        page.locator("#easy-document-generate").click()
        listing = "async () => (await request('/api/document-workflows/documents?limit=10')).documents"
        word_doc = None
        for _ in range(50):
            word_doc = next((d for d in page.evaluate(listing) if d["template_id"] == "absence"), None)
            if word_doc:
                break
            page.wait_for_timeout(200)
        self.assertIsNotNone(word_doc, page.inner_text("#easy-document-generation-result"))
        raw = page.evaluate(f"""async () => [...new Uint8Array(await (await fetch('/api/document-workflows/documents/{word_doc["id"]}/file')).arrayBuffer())]""")
        word = Document(BytesIO(bytes(raw)))
        text = "\n".join(p.text for p in word.paragraphs) + "\n".join(c.text for t in word.tables for r in t.rows for c in r.cells)
        self.assertEqual(word.paragraphs[0].text, "Puantajdan düzenlenen tutanak")
        self.assertIn("Sentetik Birinci", text)
        self.assertIn("16.11.2026", text)
        # Wide screens show form and preview side by side; phones stack them.
        boxes = page.evaluate("""() => ['.doc-prep-form', '.doc-prep-preview'].map((s) => {
          const r = document.querySelector(`#easy-document-workflows ${s}`).getBoundingClientRect(); return [r.left, r.top]; })""")
        self.assertGreater(boxes[1][0], boxes[0][0])
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(100)
        boxes = page.evaluate("""() => ['.doc-prep-form', '.doc-prep-preview'].map((s) => {
          const r = document.querySelector(`#easy-document-workflows ${s}`).getBoundingClientRect(); return [r.left, r.bottom, r.top]; })""")
        self.assertGreater(boxes[1][2], boxes[0][1] - 1)
        self.assertEqual(self.errors, [])

    def test_documents_and_templates_are_managed_from_one_page(self):
        self.seed()
        page = self.page
        self.assertEqual(page.locator('.main-nav .nav-tab[data-view="templates"]').inner_text(), "Belgeler ve şablonlar")
        # Saved menu and ring choices from older versions keep working after the move.
        page.evaluate("""() => saveUiSettings({easy_menu: {order: ['view:schedule', 'view:attendance', 'view:archive',
          'view:templates', 'view:settings', 'group:Belgeler ve şablonlar'], hidden: [], ring_enabled: true, ring_size: 190,
          ring_items: ['group:Belgeler ve şablonlar', 'tool:Şablon kitaplığı', 'tool:Belge ve tutanak dosyası'], labels: 'show'}})""")
        page.reload()
        page.wait_for_function("state.uiSettings && window.easyMenu && window.easyHubs")
        self.assertEqual(page.evaluate("easyMenu.ringItems().slice(0, 3)"),
                         ["view:templates", "tool:Şablon kitaplığı", "tool:Belge ve tutanak dosyası"])
        self.assertEqual(page.locator(".main-nav .nav-tab", has_text="Belgeler ve şablonlar").count(), 1,
                         "the documents page never shows a second tab")
        self.assertNotIn("Belgeler ve şablonlar", [hub["label"] for hub in page.evaluate("easyHubs.list()")])
        page.evaluate("easyHubs.run('tool:Belge ve tutanak dosyası')")
        page.wait_for_function("state.view === 'templates'"
                               " && document.querySelector('#templates-view .easy-hub-slot #easy-document-workflows[open]')")
        view = page.locator("#templates-view")
        self.assertTrue(view.locator(":scope > .archive-content").is_hidden(), "the open tool takes the page")
        self.assertEqual(page.locator("dialog:modal").count(), 0)
        view.locator(".easy-hub-back").click()
        page.wait_for_function("!document.querySelector('#easy-document-workflows')?.open")
        sections = view.evaluate("""(node) => [...node.querySelectorAll('.easy-hub-tile-group')].map((group) => [
          group.querySelector('h2').textContent, [...group.querySelectorAll('.easy-hub-tile-label')].map((n) => n.textContent)])""")
        self.assertEqual(sections, [
            ["Tutanak ve belgeler", ["Belge ve tutanak dosyası", "Çıktı sürüm izleri"]],
            ["Belge ve form bilgileri", ["Belge ve form bilgileri"]],
            ["Tablo şablonları", ["Şablon kitaplığı", "Biçimi şablona sıfırla"]],
        ])
        self.assertEqual(view.locator(".template-cards .template-card").count(), 2)
        self.assertEqual(view.locator("h1").inner_text(), "Belgeler ve şablonlar")
        self.assertEqual(view.locator("#template-tables-title").inner_text(), "Vardiya ve puantaj tablo şablonları")
        view.locator(".easy-hub-tile-open", has_text="Belge ve form bilgileri").click()
        page.wait_for_selector("#templates-view .easy-hub-slot #form-settings-dialog[open]")
        view.locator(".easy-hub-back").click()
        page.evaluate("switchView('schedule')")
        page.evaluate("easyHubs.run('tool:Şablon kitaplığı')")
        page.wait_for_function("state.view === 'templates'"
                               " && document.querySelector('#templates-view .easy-hub-slot #template-library-dialog[open]')")
        view.locator(".easy-hub-back").click()
        page.evaluate("switchView('schedule')")
        page.evaluate("easyHubs.run('group:Belgeler ve şablonlar')")
        page.wait_for_function("state.view === 'templates'")
        page.locator("#tools-menu-button").click()
        page.locator("#tools-menu .easy-tool-heading", has_text="Tablo ve görünüm").click()
        flyout = page.locator(".easy-tool-flyout")
        self.assertNotIn("Şablon kitaplığı", flyout.inner_text())
        page.keyboard.press("Escape")
        page.locator("#tools-menu .easy-tool-heading", has_text="Belgeler ve şablonlar").click()
        self.assertIn("Belge ve tutanak dosyası", flyout.inner_text())
        flyout.get_by_role("menuitem", name="Belgeler ve şablonlar sayfasını aç").click()
        page.wait_for_function("state.view === 'templates' && document.activeElement?.id === 'templates-title'")
        self.assertEqual(self.errors, [])

    def test_new_features_link_to_where_they_live(self):
        self.seed()
        page = self.page
        page.evaluate("openWhatsNew(false)")
        news = page.locator("#whats-new-dialog")
        current = news.locator(".whats-new-list").first
        spots = current.locator("[data-feature-spot]").evaluate_all("(nodes) => nodes.map((n) => n.dataset.featureSpot)")
        self.assertEqual(spots, ["theme", "theme", "docs", "android"])
        self.assertEqual(news.locator('.whats-new-list[data-release="3.9.7"] [data-feature-spot]').count(), 0,
                         "older releases keep their plain text")
        current.locator('[data-feature-spot="docs"]').first.click()
        page.wait_for_function("state.view === 'templates' && !document.querySelector('#whats-new-dialog')?.open")
        page.evaluate("openWhatsNew(false)")
        news.locator('.whats-new-list[data-release="3.10.4"] [data-feature-spot="ring"]').click()
        page.wait_for_selector("#easy-ring-dialog[open]")
        help_text = page.locator("#easy-ring-dialog [data-ring-help]").inner_text()
        self.assertIn("Alt+H", help_text)
        self.assertIn("sürükleyerek", help_text)
        for control in ("#easy-ring-enabled", "#easy-ring-size", "#easy-ring-floating"):
            self.assertEqual(page.locator(f"#easy-ring-dialog {control}").count(), 1, control)
        page.keyboard.press("Escape")
        page.wait_for_function("!document.querySelector('#easy-ring-dialog')?.open")

        page.evaluate("EXTRAS_MENU.find(([label]) => label.startsWith('Başlangıç rehberi'))[1]()")
        guide = page.locator("#easy-detailed-guide .easy-guide-spots")
        self.assertEqual(guide.locator("li").count(), page.evaluate("FEATURE_SPOTS.length"))
        self.assertIn("Alt+H", guide.inner_text())
        guide.locator('[data-feature-spot="widget"]').click()
        page.wait_for_selector("#dashboard-dialog[open] [data-ws-dash-help]")
        self.assertIn("Android", page.locator("#dashboard-dialog [data-ws-dash-help]").inner_text())
        page.evaluate("document.querySelector('#dashboard-dialog').close()")

        page.evaluate("switchView('settings')")
        page.locator('[data-settings-page-choice="settings"]').click()
        page.locator('[data-settings-tool="widget"]').click()
        page.wait_for_selector(".settings-tool-slot #dashboard-dialog")
        self.assertEqual(page.locator(".settings-tool-slot #dashboard-dialog [data-ws-dash]").inner_text(), "Kartları düzenle")
        self.assertEqual(page.locator("dialog:modal").count(), 0)
        self.assertTrue(page.evaluate("pageSettings.close()"))
        page.locator("#tools-menu-button").click()
        self.assertIn("sağ tıklayarak", page.locator("#tools-menu .easy-tools-hint").inner_text())
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
