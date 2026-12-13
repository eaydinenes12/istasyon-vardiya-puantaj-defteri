import os
from io import BytesIO
from pathlib import Path
import tempfile
import threading
import unittest

from playwright.sync_api import sync_playwright
from openpyxl import load_workbook

from server import create_server
from storage import Store


ROOT = Path(__file__).resolve().parents[1]
CHROME = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"


@unittest.skipUnless(CHROME.exists(), "Chrome is required for desktop interaction checks")
class DesktopWorkRulesBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server(Path(self.temp.name) / "synthetic.sqlite3", ROOT / "web")
        self.server.easy_mode = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True, executable_path=str(CHROME))
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/")
        self.page.wait_for_function("state.schedule && state.people && state.uiSettings")

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    def seed(self):
        return self.page.evaluate("""async () => {
          const first = (await request('/api/people', {method:'POST',
            body:JSON.stringify({name:'Sentetik Birinci'})})).person;
          const second = (await request('/api/people', {method:'POST',
            body:JSON.stringify({name:'Sentetik İkinci'})})).person;
          await request('/api/schedule', {method:'PUT', body:JSON.stringify({
            month:'2026-11', revision:'', entries:[{
              row_id:'browser-person', employee_id:first.id, section:'MARKET', slot:1, days:{
                '2026-11-09':{kind:'work',start:'08:00',end:'16:00'},
                '2026-11-16':{kind:'work',start:'08:00',end:'18:00'},
                '2026-11-17':{kind:'work',start:'23:00',end:'07:00'}
              }
            }]
          })});
          await loadPeople();
          state.scheduleMonth = '2026-11';
          state.attendanceMonth = '2026-11';
          document.querySelector('#schedule-month').value = '2026-11';
          document.querySelector('#attendance-month').value = '2026-11';
          await loadSchedule(3);
          return [first.id, second.id];
        }""")

    def save_schedule(self):
        self.page.locator("#save-schedule").click()
        self.page.locator("#easy-changes").get_by_role("button", name="Değişiklikleri kaydet", exact=True).click()
        self.page.wait_for_function("!state.scheduleDirty && !state.scheduleSaving")

    def test_people_shortcuts_manual_zero_and_failed_save_keep_the_final_decision(self):
        first, _ = self.seed()
        self.page.evaluate("ttOpenPersonnel()")
        form = self.page.locator("[data-personnel-add]")
        form.locator("input").fill("Sentetik Üçüncü")
        form.locator("button[type=submit]").click()
        self.page.wait_for_function("state.people.some(person => person.name === 'Sentetik Üçüncü')")
        self.page.evaluate("document.querySelector('dialog[open]').close()")

        cell = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-18"]')
        cell.focus()
        self.page.keyboard.press("h")
        self.page.wait_for_function("state.schedule.entries[0].days['2026-11-18']?.kind === 'weekly_off'")
        self.page.locator("#undo-schedule").click()
        self.assertFalse(self.page.evaluate("Boolean(state.schedule.entries[0].days['2026-11-18'])"))
        cell.focus()
        self.page.keyboard.press("Enter")
        self.page.wait_for_selector("#cell-quick-entry-dialog[open]")
        self.page.keyboard.press("h")
        self.page.wait_for_function("state.schedule.entries[0].days['2026-11-18']?.kind === 'weekly_off'")
        self.page.evaluate("document.querySelector('#cell-quick-entry-dialog').close()")
        self.save_schedule()

        self.page.locator('[data-schedule-overtime="browser-person"]').click()
        row = self.page.locator('[data-overtime-day="2026-11-16"]')
        row.locator("select").select_option("manual")
        row.locator("input").fill("0")
        self.page.locator("[data-overtime-form] button[type=submit]").click()
        self.save_schedule()
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].overtime_hours"), 0)

        end = self.page.locator('input[data-action="shift-time"][data-day="2026-11-16"][data-field="end"]')
        end.fill("19:00")
        end.press("Tab")
        self.page.route("**/api/schedule-months", lambda route: route.fulfill(
            status=503, content_type="application/json", body='{"error":"Sentetik bağlantı kesintisi"}'
        ) if route.request.method == "PUT" else route.continue_())
        self.page.locator("#save-schedule").click()
        self.page.locator("#easy-changes").get_by_role("button", name="Değişiklikleri kaydet", exact=True).click()
        self.page.wait_for_function("!state.scheduleSaving && document.querySelector('#toast').textContent.includes('Sentetik')")
        self.assertTrue(self.page.evaluate("state.scheduleDirty"))
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].end"), "19:00")
        self.page.unroute("**/api/schedule-months")
        self.save_schedule()
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].overtime_hours"), 0)
        self.assertTrue(self.page.evaluate(f"state.schedule.daily_overtime['{first}']['2026-11-16'].review"))
        cell = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-16"]')
        cell.focus()
        self.page.keyboard.press("Delete")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].kind"), "")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].overtime_hours"), 0)
        self.page.locator("#undo-schedule").click()
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].kind"), "work")

        self.page.evaluate("switchView('attendance')")
        self.page.wait_for_function("state.attendance?.month === '2026-11'")
        overtime = self.page.locator(f'input[data-action="attendance-overtime"][data-person="{first}"]')
        self.assertEqual(overtime.input_value(), "0,00")
        overtime.fill("")
        overtime.press("Tab")
        self.assertEqual(self.page.evaluate(f"state.attendance.overtime['{first}']"), 0)
        self.page.locator("#save-attendance").click()
        self.page.locator("#easy-changes").get_by_role("button", name="Değişiklikleri kaydet", exact=True).click()
        self.page.wait_for_function("!state.attendanceDirty && !state.attendanceSaving")
        with Store(self.server.data_path) as store:
            store.save_overtime_settings({**store.overtime_settings("2026-11"), "daily_limit_hours": 9})
        self.page.evaluate("loadAttendance()")
        self.page.wait_for_function("state.attendance.rows[0].overtime_monthly_review")
        self.page.locator(f'[data-overtime-confirm="{first}"]').click()
        self.page.locator("#save-attendance").click()
        self.page.locator("#easy-changes").get_by_role("button", name="Değişiklikleri kaydet", exact=True).click()
        self.page.wait_for_function("!state.attendanceDirty && !state.attendanceSaving && !state.attendance.rows[0].overtime_monthly_review")
        self.page.locator(f'[data-overtime-auto="{first}"]').click()
        self.assertTrue(self.page.evaluate(f"!Object.hasOwn(state.attendance.overtime, '{first}')"))
        self.assertEqual(self.page.evaluate("state.attendance.rows[0].overtime_hours"), 0)
        self.assertEqual(self.page.evaluate("state.attendance.rows[0].codes['2026-11-17']"), "X")
        self.assertFalse(self.page.evaluate("Boolean(state.attendance.rows[0].codes['2026-11-18'] === 'G.Ç')"))
        self.assertFalse(self.errors, self.errors)

    def test_calculation_refresh_failure_does_not_offer_stale_manual_overtime(self):
        with Store(self.server.data_path) as store:
            store.save_overtime_settings({
                "weekly_limit_hours": 0, "daily_limit_hours": 7.5, "week_start": 0, "break_rules": [],
            })
        first, _ = self.seed()
        self.assertEqual(self.page.evaluate(f"state.schedule.daily_overtime['{first}']['2026-11-16'].computed"), 150)
        end = self.page.locator('input[data-action="shift-time"][data-day="2026-11-16"][data-field="end"]')
        end.fill("19:00")
        end.press("Tab")
        self.page.route("**/api/schedule?*", lambda route: route.fulfill(
            status=503, content_type="application/json", body='{"error":"Sentetik hesap yenileme hatası"}'))
        self.save_schedule()
        self.assertEqual(self.page.locator('[data-schedule-overtime="browser-person"]').inner_text(), "Yenile")
        self.page.locator('[data-schedule-overtime="browser-person"]').click()
        self.page.wait_for_function("document.querySelector('#toast').textContent.includes('Mesai hesabı doğrulanamadı')")
        self.assertEqual(self.page.locator("#schedule-overtime-dialog[open]").count(), 0)
        self.assertFalse(self.page.evaluate("state.scheduleDirty"))
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].end"), "19:00")
        self.page.unroute("**/api/schedule?*")
        self.page.locator('[data-schedule-overtime="browser-person"]').click()
        self.page.wait_for_selector("[data-overtime-form]")
        self.assertEqual(self.page.locator('[data-overtime-day="2026-11-16"] td').nth(1).inner_text(), "3.5")
        self.assertEqual(self.page.evaluate(f"state.schedule.daily_overtime['{first}']['2026-11-16'].computed"), 210)
        self.assertFalse(self.page.evaluate("state.schedule.calculationsStale"))
        self.assertFalse(self.errors)

    def test_quick_entry_edit_is_shared_but_old_shifts_and_valid_draft_stay_unchanged(self):
        self.seed()
        before = self.page.evaluate("JSON.stringify(state.schedule.entries)")
        key = self.page.evaluate("quickEntryKey(allQuickEntries().find(item => item.start && !item.hidden))")
        self.page.evaluate("ttOpenShiftTypes()")
        self.page.locator("[data-shared-quick-entries]").click()
        self.page.locator(f'[data-edit-quick-entry="{key}"]').click()
        self.page.locator("#quick-entry-label").fill("Sentetik H")
        self.page.locator("#quick-entry-label").press("h")
        self.assertEqual(self.page.evaluate("JSON.stringify(state.schedule.entries)"), before)
        self.page.locator("#quick-entry-label").fill("Sentetik 09-17")
        self.page.locator("#quick-entry-start").fill("09:00")
        self.page.locator("#quick-entry-end").fill("17:00")
        self.page.locator("#save-quick-entry").click()
        self.page.wait_for_function("(key) => quickEntryByKey(key)?.label === 'Sentetik 09-17'", arg=key)
        self.assertEqual(self.page.evaluate("JSON.stringify(state.schedule.entries)"), before)
        self.page.locator('#quick-entry-settings-dialog [data-close-dialog="quick-entry-settings-dialog"]').first.click()
        self.assertIn("Sentetik 09-17", self.page.locator("#quick-entry-options").text_content())
        cell = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-18"]')
        cell.focus()
        self.page.keyboard.press("Enter")
        choice = self.page.locator(f'#cell-quick-entry-options [data-cell-preset="{key}"]')
        self.assertIn("Sentetik 09-17", choice.inner_text())
        choice.click()
        self.page.wait_for_function("state.schedule.entries[0].days['2026-11-18']?.start === '09:00'")
        invalid = self.page.locator('input[data-action="shift-time"][data-day="2026-11-16"][data-field="end"]')
        invalid.fill("25:99")
        invalid.press("Tab")
        self.assertEqual(invalid.input_value(), "25:99")
        self.assertEqual(invalid.get_attribute("aria-invalid"), "true")
        self.page.locator("#save-schedule").click()
        self.assertFalse(self.page.locator("#easy-changes").is_visible())
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-18'].end"), "17:00")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-16'].end"), "18:00")
        invalid.fill("19:00")
        invalid.press("Tab")
        self.save_schedule()
        self.assertFalse(self.errors, self.errors)

    def press_turkish_key(self, char):
        # Playwright's keyboard has no "ç" key; send the trusted key events a Turkish-Q keyboard produces.
        session = self.page.context.new_cdp_session(self.page)
        base = {"key": char, "code": "Period", "windowsVirtualKeyCode": 190, "nativeVirtualKeyCode": 190}
        session.send("Input.dispatchKeyEvent", {"type": "keyDown", "text": char, "unmodifiedText": char, **base})
        session.send("Input.dispatchKeyEvent", {"type": "keyUp", **base})
        session.detach()

    def test_schedule_letter_keys_are_assigned_apart_from_attendance_codes(self):
        first, _ = self.seed()
        self.page.locator('[data-page-settings="schedule"]').click()
        key_select = self.page.locator('#schedule-view .settings-tool-slot #quick-entry-key-editor [data-schedule-key-entry="work-0700"]')
        key_select.wait_for()
        self.assertEqual(self.page.evaluate("state.view"), "schedule")
        self.assertEqual(self.page.locator("dialog:modal").count(), 0)
        self.assertIn("seçim açılır", key_select.locator('option[value=""]').inner_text())
        self.assertTrue(key_select.locator('option[value="H"]').is_disabled())
        self.assertIn("Hafta tatili", key_select.locator('option[value="H"]').inner_text())
        self.page.locator("#quick-entry-label").fill("Taslak giriş")
        key_select.select_option("Ç")
        self.page.wait_for_function("quickEntryByKey('work-0700')?.schedule_key === 'Ç'")
        self.page.wait_for_function("document.querySelector('.settings-status').textContent.includes('kaydedilmemiş başka değişiklik')")
        self.assertEqual(self.page.locator("#quick-entry-label").input_value(), "Taslak giriş")
        stored = self.page.evaluate("request('/api/quick-entries').then(result => result.entries)")
        self.assertEqual(stored, [{"id": "preset-work-0700", "preset": "work-0700", "label": "07:00–15:00", "code": "X",
                                   "start": "07:00", "end": "15:00", "schedule_key": "Ç"}])
        self.assertFalse(self.page.evaluate("quickEntryByKey('work-0700').overridden"))
        late = self.page.locator('#quick-entry-key-editor [data-schedule-key-entry="work-1500"]')
        self.assertTrue(late.locator('option[value="Ç"]').is_disabled())
        late.select_option("İ")
        self.page.wait_for_function("quickEntryByKey('work-1500')?.schedule_key === 'İ'")
        self.page.locator("[data-settings-close]").click()
        self.assertEqual(self.page.locator('#quick-entry-options [data-preset-id="work-0700"] kbd.chip-key').text_content(), "Ç")

        # A real click selects the cell; the letter then applies the shift exactly like its palette chip.
        cell = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-18"]')
        cell.click()
        self.assertTrue(cell.evaluate("node => document.activeElement === node"))
        chip = self.page.locator('#cell-quick-entry-options [data-cell-preset="work-0700"]')
        self.assertEqual(chip.locator("kbd.chip-key").inner_text(), "Ç")
        self.assertIn("Vardiya tuşu: Ç", chip.get_attribute("title"))
        self.press_turkish_key("ç")
        self.page.wait_for_function("state.schedule.entries[0].days['2026-11-18']?.start === '07:00'")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-18'].end"), "15:00")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-18'].kind"), "work")
        other = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-19"]')
        other.click()
        self.page.keyboard.press("i")
        self.page.wait_for_function("state.schedule.entries[0].days['2026-11-19']?.start === '15:00'")
        rest = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-20"]')
        rest.click()
        self.page.keyboard.press("h")
        self.page.wait_for_function("state.schedule.entries[0].days['2026-11-20']?.kind === 'weekly_off'")
        before = self.page.evaluate("JSON.stringify(state.schedule.entries[0].days['2026-11-16'])")
        end = self.page.locator('input[data-action="shift-time"][data-day="2026-11-16"][data-field="end"]')
        end.click()
        self.press_turkish_key("ç")
        self.assertEqual(self.page.evaluate("JSON.stringify(state.schedule.entries[0].days['2026-11-16'])"), before)
        end.fill("18:00")
        end.press("Tab")
        self.save_schedule()

        self.page.reload()
        self.page.wait_for_function("state.schedule && state.people && state.uiSettings")
        self.page.evaluate("""async () => {
          state.scheduleMonth = state.attendanceMonth = '2026-11';
          document.querySelector('#attendance-month').value = '2026-11';
          await loadSchedule(3);
        }""")
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-18'].start"), "07:00")
        self.assertEqual(self.page.evaluate("quickEntryByKey('work-0700').schedule_key"), "Ç")
        self.page.evaluate("ttOpenShiftTypes()")
        shared = self.page.locator('#shift-types-dialog [data-schedule-key-entry="work-0700"]')
        self.assertEqual(shared.input_value(), "Ç")
        shared.select_option("")
        self.page.wait_for_function("!quickEntryByKey('work-0700').schedule_key")
        self.assertEqual(self.page.evaluate("request('/api/quick-entries').then(result => result.entries.map(item => item.id))"),
                         ["preset-work-1500"])
        self.page.evaluate("document.querySelector('#shift-types-dialog').close()")
        cell = self.page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-21"]')
        cell.click()
        self.press_turkish_key("ç")
        self.assertFalse(self.page.evaluate("Boolean(state.schedule.entries[0].days['2026-11-21']?.kind)"))

        self.page.evaluate("switchView('attendance')")
        self.page.wait_for_function("state.attendance?.month === '2026-11'")
        code = self.page.locator(f'input[data-action="attendance-code"][data-person="{first}"][data-day="2026-11-18"]')
        self.assertEqual(code.input_value(), "X")
        self.assertFalse(self.errors, self.errors)

    def test_screen_and_excel_keep_night_codes_manual_totals_and_past_weeks_identical(self):
        first, _ = self.seed()
        self.page.locator('[data-schedule-overtime="browser-person"]').click()
        for day, value in (("2026-11-16", "0"), ("2026-11-17", "0.01")):
            row = self.page.locator(f'[data-overtime-day="{day}"]')
            row.locator("select").select_option("manual")
            row.locator("input").fill(value)
        self.page.locator("[data-overtime-form] button[type=submit]").click()
        self.save_schedule()
        self.page.evaluate("selectScheduleWeek(4)")
        self.page.evaluate("openSchedulePersonRemoval('browser-person')")
        self.page.locator("[data-remove-scope] button[type=submit]").click()
        self.save_schedule()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        for week, name, total in ((3, "Sentetik Birinci", 0.01), (4, None, 0)):
            response = self.page.request.get(f"{base}/api/export?kind=schedule&month=2026-11&week={week}")
            self.assertEqual(response.status, 200)
            book = load_workbook(BytesIO(response.body()), data_only=True)
            self.assertEqual(book.active["C6"].value, name)
            self.assertEqual(float(book.active["R6"].value or 0), total)
            book.close()
        self.page.evaluate("switchView('attendance')")
        self.page.wait_for_function("state.attendance?.month === '2026-11'")
        actual = self.page.evaluate("state.attendance.rows[0]")
        self.assertEqual(actual["worked_hours"], 26)
        self.assertEqual(actual["overtime_hours"], 0.01)
        self.assertEqual(self.page.locator(f'input[data-action="attendance-overtime"][data-person="{first}"]').input_value(), "0,01")
        response = self.page.request.get(f"{base}/api/export?kind=attendance&month=2026-11")
        self.assertEqual(response.status, 200)
        book = load_workbook(BytesIO(response.body()), data_only=True)
        self.assertEqual(book.active["B4"].value, actual["name"])
        self.assertEqual(book.active["AI4"].value, actual["overtime_hours"])
        for day in range(1, 31):
            self.assertEqual(book.active.cell(4, 2 + day).value or "", actual["codes"].get(f"2026-11-{day:02}", ""))
        book.close()
        self.assertFalse(self.errors, self.errors)

    def test_night_carry_overtime_is_editable(self):
        first, _ = self.seed()
        with Store(self.server.data_path) as store:
            store.save_overtime_settings({**store.overtime_settings("2026-11"),
                                          "daily_limit_hours": 0, "weekly_limit_hours": 5})
        self.page.evaluate("loadSchedule(3)")
        self.page.locator('[data-schedule-overtime="browser-person"]').click()
        self.page.locator("[data-week-zero]").click()
        self.page.locator("[data-overtime-form] button[type=submit]").click()
        self.save_schedule()
        result = self.page.evaluate(f"state.schedule.daily_overtime['{first}']")
        self.assertEqual(result["2026-11-18"]["overtime"], 0)
        self.assertEqual(result["2026-11-18"]["worked"], 7 * 60)
        self.assertEqual(result["2026-11-17"]["worked"], 60)
        self.assertEqual(self.page.evaluate("state.schedule.entries[0].days['2026-11-18'].kind"), "")
        self.page.evaluate("switchView('attendance')")
        self.page.wait_for_function("state.attendance?.month === '2026-11'")
        self.assertEqual(self.page.evaluate("state.attendance.rows[0].codes['2026-11-17']"), "X")
        self.assertIsNone(self.page.evaluate("state.attendance.rows[0].codes['2026-11-18'] ?? null"))
        self.assertIn("haftalık sınır", self.page.evaluate("overtimeExplanation(state.attendance.rows[0])"))
        self.assertFalse(self.errors, self.errors)

    def test_neighbor_month_totals_refresh_after_saved_time_and_manual_changes(self):
        first, _ = self.seed()
        with Store(self.server.data_path) as store:
            store.save_overtime_settings({**store.overtime_settings("2026-11"), "daily_limit_hours": 7.5})
            data = store.schedule_month("2026-11")
            data["entries"][0]["days"]["2026-11-30"] = {"kind": "work", "start": "23:00", "end": "07:00"}
            store.save_schedule_month("2026-11", data["entries"], data["revision"])
            store.save_schedule_month("2026-12", [{
                "row_id": "next-month", "employee_id": first, "section": "MARKET", "slot": 1,
                "days": {"2026-12-01": {"kind": "work", "start": "23:00", "end": "07:00"}},
            }], "")
        self.page.evaluate("loadSchedule(5)")
        start = self.page.locator('input[data-action="shift-time"][data-day="2026-12-01"][data-field="start"]')
        start.fill("22:00")
        start.press("Tab")
        self.save_schedule()
        self.page.wait_for_function(f"state.neighborSchedules['2026-12'].daily_overtime['{first}']['2026-12-01'].computed === 90")
        self.page.locator('[data-schedule-overtime="browser-person"]').click()
        row = self.page.locator('[data-overtime-day="2026-12-01"]')
        row.locator("select").select_option("manual")
        row.locator("input").fill("0.25")
        self.page.locator("[data-overtime-form] button[type=submit]").click()
        self.save_schedule()
        self.page.wait_for_function(f"state.neighborSchedules['2026-12'].daily_overtime['{first}']['2026-12-01'].overtime === 15")
        self.assertFalse(self.errors, self.errors)

    def test_readable_layout_and_right_hand_panel_at_display_scales(self):
        first, _ = self.seed()
        screenshots = os.environ.get("DESKTOP26_SCREENSHOT_DIR")
        if screenshots:
            Path(screenshots).mkdir(parents=True, exist_ok=True)
        base = f"http://127.0.0.1:{self.server.server_address[1]}/"
        for label, width, scale in (("100", 1440, 1), ("125", 1152, 1.25), ("150", 960, 1.5), ("small", 430, 1)):
            with self.subTest(scale=label):
                context = self.browser.new_context(viewport={"width": width, "height": 900}, device_scale_factor=scale)
                try:
                    page = context.new_page()
                    page.on("pageerror", lambda error: self.errors.append(str(error)))
                    page.on("dialog", lambda dialog: dialog.accept())
                    page.goto(base)
                    page.wait_for_function("state.schedule && state.uiSettings")
                    page.evaluate("""async () => {
                      state.scheduleMonth='2026-11'; state.attendanceMonth='2026-11';
                      document.querySelector('#schedule-month').value='2026-11';
                      document.querySelector('#attendance-month').value='2026-11';
                      await loadSchedule(3);
                    }""")
                    page.locator('td[data-shift-row="browser-person"][data-shift-day="2026-11-16"]').focus()
                    page.keyboard.press("Enter")
                    panel = page.locator("#cell-quick-entry-dialog")
                    page.wait_for_selector("#cell-quick-entry-dialog[open]")
                    bounds = panel.bounding_box()
                    self.assertGreaterEqual(bounds["x"], 0)
                    self.assertLessEqual(bounds["x"] + bounds["width"], width + 1)
                    self.assertGreater(bounds["x"] + bounds["width"], width * .85)
                    font = page.locator('input[data-action="shift-time"]').first.evaluate("node => parseFloat(getComputedStyle(node).fontSize)")
                    self.assertGreaterEqual(font, 14)
                    self.assertEqual(page.locator('#schedule-table [data-cell-row="4"][data-cell-col="4"]').inner_text(), "PAZARTESİ")
                    if screenshots:
                        page.screenshot(path=str(Path(screenshots) / f"{label}-schedule.png"))
                    page.evaluate("document.querySelector('#cell-quick-entry-dialog').close()")
                    page.evaluate("switchView('attendance')")
                    page.wait_for_function("state.attendance?.month === '2026-11'")
                    headers = page.locator("#attendance-table [data-cell-row='3']")
                    self.assertGreater(headers.count(), 0)
                    self.assertTrue(headers.evaluate_all("nodes => nodes.every(node => getComputedStyle(node).writingMode === 'horizontal-tb')"))
                    self.assertTrue(page.locator("#attendance-table .easy-attendance-date .rotated-cell-value")
                                    .evaluate_all("nodes => nodes.every(node => node.scrollWidth <= node.clientWidth)"))
                    if screenshots:
                        page.screenshot(path=str(Path(screenshots) / f"{label}-attendance.png"))
                    if label == "small":
                        page.evaluate("(id) => openEmployeeCard(id)", first)
                        page.wait_for_selector("#card-form")
                        button = page.locator("#employee-card-dialog .dialog-quick-save button").first
                        self.assertTrue(button.is_visible())
                        self.assertLess(button.bounding_box()["y"] + button.bounding_box()["height"], 900)
                        if screenshots:
                            page.screenshot(path=str(Path(screenshots) / "small-personnel-card.png"))
                finally:
                    context.close()
        self.assertFalse(self.errors, self.errors)

    def test_week_reassignment_removal_and_copy_do_not_change_earlier_weeks(self):
        first, second = self.seed()
        self.page.locator('select[data-action="person"][data-row="browser-person"]').focus()
        self.page.locator('select[data-action="person"][data-row="browser-person"]').select_option(str(second))
        self.page.wait_for_function(f"state.schedule.entries.some(row => row.employee_id === {second})")
        self.assertEqual(self.page.evaluate(f"""() => {{
          const first = state.schedule.entries.find(row => row.employee_id === {first});
          return Object.keys(first.days);
        }}"""), ["2026-11-09"])
        self.save_schedule()
        self.page.evaluate("selectScheduleWeek(2)")
        self.page.wait_for_function("state.weekIndex === 2")
        self.assertEqual(self.page.locator('select[data-action="person"][data-section="MARKET"][data-slot="1"]').input_value(), str(first))
        self.page.evaluate("selectScheduleWeek(3)")
        self.page.wait_for_function("state.weekIndex === 3")
        row_id = self.page.evaluate(f"state.schedule.entries.find(row => row.employee_id === {second}).row_id")
        self.page.evaluate("(id) => openSchedulePersonRemoval(id)", row_id)
        self.page.locator("[data-remove-scope] button[type=submit]").click()
        self.save_schedule()
        self.page.evaluate("copyPreviousWeek()")
        self.save_schedule()
        self.assertEqual(self.page.evaluate(f"""() => state.schedule.entries
          .find(row => row.employee_id === {first} && scheduleEntryVisible(row, '2026-11-16'))
          .days['2026-11-16'].start"""), "08:00")
        self.assertEqual(self.page.evaluate(f"""() => state.schedule.entries
          .find(row => row.employee_id === {first} && row.days['2026-11-09'])
          .days['2026-11-09'].start"""), "08:00")
        self.assertFalse(self.errors, self.errors)

    def test_shared_quick_settings_display_preferences_and_small_screen_actions(self):
        first, _ = self.seed()
        before = self.page.evaluate("JSON.stringify(state.workbookSettings)")
        self.page.evaluate("document.querySelector('#open-quick-entry-settings').click()")
        self.page.wait_for_selector("#table-display-form")
        form = self.page.locator("#table-display-form")
        form.locator('[name="font"]').select_option("Arial")
        form.locator('[name="size"]').fill("16")
        form.locator('[name="weight"]').select_option("700")
        form.locator('[name="italic"]').check()
        form.locator("button[type=submit]").click()
        self.page.wait_for_function("state.uiSettings.table_display?.size === 16")
        self.assertEqual(self.page.evaluate("JSON.stringify(state.workbookSettings)"), before)
        self.page.evaluate("document.querySelector('#quick-entry-settings-dialog').close()")
        self.page.reload()
        self.page.wait_for_function("state.uiSettings.table_display?.size === 16 && state.schedule")
        self.page.evaluate("async () => { state.scheduleMonth='2026-11'; await loadSchedule(3); }")
        style = self.page.locator('input[data-action="shift-time"]').first.evaluate("""node => {
          const style = getComputedStyle(node);
          return [style.fontFamily, style.fontSize, style.fontWeight, style.fontStyle];
        }""")
        self.assertIn("Arial", style[0])
        self.assertEqual(style[1:], ["16px", "700", "italic"])
        self.page.evaluate("ttOpenShiftTypes()")
        self.page.locator("[data-shared-quick-entries]").click()
        self.assertTrue(self.page.locator("#quick-entry-settings-dialog").evaluate("node => node.open"))
        self.page.evaluate("document.querySelector('#quick-entry-settings-dialog').close()")

        self.page.evaluate("(id) => openEmployeeCard(id)", first)
        self.page.wait_for_selector("#card-form")
        proxy = self.page.locator("#employee-card-dialog .dialog-quick-save button").first
        self.assertTrue(proxy.is_visible())
        for width, scale in ((1440, 1), (1152, 1.25), (960, 1.5), (430, 1)):
            self.page.set_viewport_size({"width": width, "height": 800})
            bounds = proxy.bounding_box()
            self.assertGreaterEqual(bounds["y"], 0, (width, scale, bounds))
            self.assertLess(bounds["y"] + bounds["height"], 800, (width, scale, bounds))
        self.assertFalse(self.errors, self.errors)
