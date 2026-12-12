import os
from pathlib import Path
import tempfile
import threading
import unittest
from datetime import date

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class ScheduleAssignmentBrowserTests(unittest.TestCase):
    def test_attendance_unsafe_employee_ids_cannot_be_edited_or_bulk_changed(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1440, "height": 900})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.evaluate("switchView('attendance')")
                        page.wait_for_selector("#attendance-table td[data-cell-row]")
                        result = page.evaluate("""async () => {
                          const existing = state.attendance;
                          const day = existing.dates[0];
                          const safe = Number.MAX_SAFE_INTEGER;
                          const unsafe = safe + 1;
                          const row = (id, name) => ({employee_id:id, name, codes:{[day]:"X"},
                            baseCodes:{[day]:"X"}, automatic_codes:{[day]:"X"},
                            sources:{[day]:"schedule"}, colors:{}, holiday_hours:0,
                            overtime_hours:0, overtime_computed_hours:0, overtime_manual:false});
                          state.attendance = {...existing, rows:[row(safe,"Güvenli"),row(unsafe,"Büyük"),
                            row(unsafe + 1,"Diğer büyük")],
                            warnings:[], overrides:{}, overtime:{}, deductions:{}, calendar:{},
                            movements:[], legend:[], missingPeople:[]};
                          state.attendanceQuery = ""; state.attendanceFilter = "all";
                          renderAttendance();
                          const controls = [...document.querySelectorAll(
                            `#attendance-table input[data-person="${unsafe}"]`)];
                          const safeControl = document.querySelector(
                            `#attendance-table input[data-person="${safe}"][data-action="attendance-code"]`);
                          const before = JSON.stringify(state.attendance);
                          handleAttendanceEdit({target:{dataset:{action:"attendance-code",person:String(unsafe),day},value:"G"}});
                          grid.kind = "attendance";
                          grid.keys = new Set([`${safe}|${day}`,`${unsafe}|${day}`]);
                          const selectionRows = gridSelectedRows();
                          let bulkError = "", previewError = "", fillError = "", revertError = "";
                          try { await gridApplyNow("G"); } catch (error) { bulkError = error.message; }
                          try { await gridApply("G"); } catch (error) { previewError = error.message; }
                          try { stFillAttendance(`${safe}|${day}`, [`${safe}|${day}`,`${unsafe}|${day}`]); }
                          catch (error) { fillError = error.message; }
                          const oldMismatches = attendanceScheduleMismatches;
                          attendanceScheduleMismatches = () => [
                            {employee_id:safe,date:day},{employee_id:unsafe,date:day}];
                          try { await alertsRevertToPlan(false); } catch (error) { revertError = error.message; }
                          finally { attendanceScheduleMismatches = oldMismatches; }
                          const unchanged = JSON.stringify(state.attendance) === before;
                          const normal = document.querySelector(
                            `#attendance-table input[data-person="${safe}"][data-action="attendance-code"]`);
                          normal.value = "G";
                          handleAttendanceEdit({target:normal});
                          return {count:controls.length, disabled:controls.every(input => input.disabled),
                            blank:controls.every(input => !input.value),
                            safeEnabled:!safeControl.disabled, hint:document.querySelector("#attendance-table").textContent,
                            unchanged, safeSaved:state.attendance.overrides[day]?.[String(safe)],
                            bulkError, previewError, fillError, revertError, selectionRows};
                        }""")
                        self.assertGreater(result["count"], 2, result)
                        self.assertTrue(result["disabled"], result)
                        self.assertTrue(result["blank"], result)
                        self.assertTrue(result["safeEnabled"], result)
                        self.assertIn("bu satır düzenlenemez", result["hint"])
                        self.assertTrue(result["unchanged"], result)
                        self.assertEqual(result["safeSaved"], "G", result)
                        self.assertIn("güvenle okunamayan", result["bulkError"])
                        self.assertIn("güvenle okunamayan", result["previewError"])
                        self.assertIn("güvenle okunamayan", result["fillError"])
                        self.assertIn("güvenle okunamayan", result["revertError"])
                        self.assertEqual(result["selectionRows"][1]["person"], "Kimliği güvenle okunamayan personel")
                        self.assertTrue(result["selectionRows"][1]["protected"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_suggestion_rejection_explains_blocking_rule_and_preserves_schedule(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_selector("#schedule-table td[data-cell-row]")
                        result = page.evaluate("""async () => {
                          const month = new Date().toISOString().slice(0, 7);
                          const day = `${month}-15`;
                          const person = {id: 918273, name: "Deneme Personeli", active: true};
                          state.people = [person];
                          state.scheduleMonth = month;
                          state.schedule = {month, entries: [{
                            row_id: "diagnostic-row", employee_id: person.id, section: "MARKET", slot: 1,
                            days: {[`${month}-08`]: {kind: "work", start: "08:00", end: "16:00"}},
                          }]};
                          state.neighborSchedules = {};
                          state.scheduleFilters = {query: "", section: "", kind: "missing"};
                          state.scheduleProtections = {};
                          state.weekIndex = 0;
                          const before = JSON.stringify(state.schedule.entries);
                          const original = {request: window.request, prompt: window.prompt, confirm: window.confirm};
                          window.request = async path => {
                            if (path.startsWith("/api/employee-profile")) return {profile: {}};
                            if (path.startsWith("/api/leave-requests")) return {requests: [{
                              employee_id: person.id, status: "approved", start: day, end: day,
                            }]};
                            if (path === "/api/compliance-settings") return {legal_rest_hours: 11};
                            throw new Error("Unexpected request: " + path);
                          };
                          window.prompt = () => "15";
                          window.confirm = () => true;
                          try {
                            await suggestWeek();
                            return {message: document.querySelector("#toast").textContent,
                              unchanged: JSON.stringify(state.schedule.entries) === before};
                          } finally {
                            window.request = original.request;
                            window.prompt = original.prompt;
                            window.confirm = original.confirm;
                          }
                        }""")
                        self.assertTrue(result["unchanged"], result)
                        self.assertIn("onaylı izin talebi", result["message"])
                        self.assertIn("Deneme Personeli", result["message"])
                        self.assertIn("yasal dinlenme/çakışma kuralları otomatik aşılmadı", result["message"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_suggestion_uses_preference_matching_pattern_without_treating_it_as_hard_rule(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_selector("#schedule-table td[data-cell-row]")
                        result = page.evaluate("""async () => {
                          const month = new Date().toISOString().slice(0, 7);
                          const day = `${month}-07`;
                          const person = {id: 918274, name: "Tercih Personeli", active: true};
                          const recentDay = shiftDateKey(day, -7);
                          const olderDay = shiftDateKey(day, -14);
                          const row = {row_id: "preference-row", employee_id: person.id,
                            section: "MARKET", slot: 1, days: {}};
                          state.people = [person];
                          state.scheduleMonth = month;
                          state.schedule = {month, entries: [row]};
                          state.neighborSchedules = {[recentDay.slice(0, 7)]: {entries: [{
                            row_id: "history-row", employee_id: person.id, section: "MARKET", slot: 1,
                            days: {
                              [recentDay]: {kind: "work", start: "22:00", end: "06:00"},
                              [olderDay]: {kind: "work", start: "08:00", end: "16:00"},
                            },
                          }]}};
                          state.scheduleFilters = {query: "", section: "", kind: "missing"};
                          state.scheduleProtections = {};
                          state.weekIndex = 0;
                          let confirmation = "";
                          let secondConfirmation = "";
                          const original = {request: window.request, prompt: window.prompt, confirm: window.confirm};
                          window.request = async (path, options = {}) => {
                            if (path.startsWith("/api/employee-profile")) {
                              return {profile: {preferences: {no_night: true}}};
                            }
                            if (path.startsWith("/api/leave-requests")) return {requests: []};
                            if (path === "/api/compliance-settings") return {legal_rest_hours: 11};
                            if (path === "/api/schedule/suggestion-check") {
                              const payload = JSON.parse(options.body);
                              const night = payload.entries.some(entry =>
                                entry.days?.[`${month}-20`]?.start === "22:00");
                              return {
                                baseline: {staffing: 0, skill_coverage: 0, preferences: 0},
                                proposed: {staffing: 0, skill_coverage: 0, preferences: Number(night)},
                              };
                            }
                            throw new Error("Unexpected request: " + path);
                          };
                          window.prompt = () => "7";
                          window.confirm = message => { confirmation = message; return true; };
                          try {
                            await suggestWeek();
                            const preferenceMatched = {suggested: row.days[day], confirmation};
                            const onlyNight = {id: 918275, name: "Tek vardiya", active: true};
                            const secondDay = `${month}-20`;
                            const secondRecent = shiftDateKey(secondDay, -21);
                            const secondOlder = shiftDateKey(secondDay, -28);
                            const secondRow = {row_id: "only-night-row", employee_id: onlyNight.id,
                              section: "MARKET", slot: 1, days: {}};
                            state.people = [onlyNight];
                            state.schedule = {month, entries: [secondRow]};
                            state.neighborSchedules = {[secondRecent.slice(0, 7)]: {entries: [{
                              row_id: "only-night-history", employee_id: onlyNight.id,
                              section: "MARKET", slot: 1,
                              days: {
                                [secondRecent]: {kind: "work", start: "22:00", end: "06:00"},
                                [secondOlder]: {kind: "work", start: "22:00", end: "06:00"},
                              },
                            }]}};
                            window.prompt = () => "20";
                            window.confirm = message => { secondConfirmation = message; return true; };
                            await suggestWeek();
                            return {preferenceMatched, preferenceUnavoidable: {
                              suggested: secondRow.days[secondDay], confirmation: secondConfirmation,
                            }};
                          } finally {
                            window.request = original.request;
                            window.prompt = original.prompt;
                            window.confirm = original.confirm;
                          }
                        }""")
                        self.assertEqual(result["preferenceMatched"]["suggested"]["start"], "08:00", result)
                        self.assertIn("tercihleri mümkün olduğunca karşılayan",
                                      result["preferenceMatched"]["confirmation"])
                        self.assertIn("Personel satırları mevcut çizelgeden gelir; sistem çalışan seçmez",
                                      result["preferenceMatched"]["confirmation"])
                        self.assertIn("Tercih Personeli ·", result["preferenceMatched"]["confirmation"])
                        self.assertIn("önceki aynı gün kayıtlarında 1 eşleşme",
                                      result["preferenceMatched"]["confirmation"])
                        self.assertIn("tercih çatışması 0",
                                      result["preferenceMatched"]["confirmation"])
                        self.assertIn("tercih uyarıları: 0 → 0",
                                      result["preferenceMatched"]["confirmation"])
                        self.assertEqual(result["preferenceUnavoidable"]["suggested"]["start"], "22:00", result)
                        self.assertIn("tercih uyarıları: 0 → 1",
                                      result["preferenceUnavoidable"]["confirmation"])
                        self.assertIn("tercihler karşılanamasa da öneri engellenmez",
                                      result["preferenceUnavoidable"]["confirmation"])
                        self.assertIn("tercih çatışması 1",
                                      result["preferenceUnavoidable"]["confirmation"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_workbook_color_cache_preserves_rendering_and_recomputes_each_render(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_selector("#schedule-table td[data-cell-row]")
                        result = page.evaluate("""() => {
                          const original = readableColor, optimized = renderWorkbookTable;
                          let calls = [];
                          readableColor = color => {calls.push(color); return original(color);};
                          const cells = sheetSettings("schedule").cells;
                          cells["1:1"] = {...cells["1:1"], color:"#0000ff"};
                          cells["2:2"] = {...cells["2:2"], color:"#ffff00", font_color:"#ff0000"};
                          renderWorkbookTable = eval("(" + optimized.toString().replace(
                            "if (!foregrounds.has(color))", "if (true)") + ")");
                          renderSchedule();
                          const baseline = document.querySelector("#schedule-table").innerHTML;
                          const uncached = calls.length;
                          calls = []; renderWorkbookTable = optimized; renderSchedule();
                          const table = document.querySelector("#schedule-table");
                          const cached = calls.length, colors = new Set(calls).size;
                          const equal = baseline === table.innerHTML;
                          calls = []; renderSchedule();
                          const refreshed = calls.length;
                          readableColor = original;
                          return {equal, uncached, cached, colors, refreshed, cells:table.querySelectorAll("td").length};
                        }""")
                        self.assertTrue(result["equal"], result)
                        self.assertGreater(result["cells"], 100)
                        self.assertGreater(result["uncached"], result["cached"] * 10, result)
                        self.assertEqual(result["cached"], result["colors"])
                        self.assertEqual(result["refreshed"], result["cached"])
                        page.evaluate("switchView('attendance')")
                        page.wait_for_selector("#attendance-table td[data-cell-row]")
                        attendance = page.evaluate("""() => {
                          const original = readableColor, optimized = renderWorkbookTable;
                          let calls = [];
                          readableColor = color => {calls.push(color); return original(color);};
                          renderWorkbookTable = eval("(" + optimized.toString().replace(
                            "if (!foregrounds.has(color))", "if (true)") + ")");
                          renderAttendance();
                          const baseline = document.querySelector("#attendance-table").innerHTML;
                          const uncached = calls.length;
                          calls = []; renderWorkbookTable = optimized; renderAttendance();
                          const table = document.querySelector("#attendance-table");
                          const result = {equal:baseline === table.innerHTML, uncached,
                            cached:calls.length, colors:new Set(calls).size, cells:table.querySelectorAll("td").length};
                          readableColor = original;
                          return result;
                        }""")
                        self.assertTrue(attendance["equal"], attendance)
                        self.assertGreater(attendance["cells"], 100)
                        self.assertGreater(attendance["uncached"], attendance["cached"] * 10, attendance)
                        self.assertEqual(attendance["cached"], attendance["colors"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_schedule_selects_preserve_assignment_options(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                assigned = store.add_person("Atanan Personel")["id"]
                available = store.add_person("Başka Personel")["id"]
                month = date.today().strftime("%Y-%m")
                store.save_schedule_month(month, [{
                    "row_id": "test-row", "employee_id": assigned, "section": "MARKET",
                    "slot": 1, "days": {},
                }], "")
            server = create_server(path, ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_selector('#schedule-table select[data-row="test-row"]')
                        current = page.locator('#schedule-table select[data-row="test-row"]')
                        free = page.locator('#schedule-table select[data-action="person-slot"][data-section="MARKET"]').first
                        free.focus()
                        self.assertEqual(current.input_value(), str(assigned))
                        self.assertFalse(current.locator(f'option[value="{assigned}"]').is_disabled())
                        self.assertTrue(free.locator(f'option[value="{assigned}"]').is_disabled())
                        self.assertFalse(free.locator(f'option[value="{available}"]').is_disabled())
                        free.blur()
                        page.wait_for_load_state("networkidle")
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_schedule_person_options_are_loaded_only_for_the_focused_select(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_selector("#schedule-table td[data-cell-row]")
                        before = page.evaluate("""() => {
                          const count = 81;
                          SECTION_LIMITS.MARKET = 90;
                          SECTION_SETTINGS.max_personnel = 1000;
                          state.people = Array.from({length:count}, (_, index) => ({
                            id:index + 1, name:`Sentetik ${index + 1}`, active:true,
                          }));
                          state.schedule.entries = Array.from({length:count - 1}, (_, index) => ({
                            row_id:`sentetik-${index + 1}`, employee_id:index + 1,
                            section:"MARKET", slot:index + 1, days:{},
                          }));
                          state.scheduleFilters = {query:"", section:"", kind:""};
                          renderSchedule();
                          const table = document.querySelector("#schedule-table");
                          return {selects:table.querySelectorAll("select.employee-name-editor").length,
                            options:table.querySelectorAll("select.employee-name-editor option").length};
                        }""")
                        self.assertGreater(before["selects"], 50, before)
                        self.assertLess(before["options"], before["selects"] * 3, before)
                        select = page.locator(
                            '#schedule-table select[data-action="person-slot"][data-section="MARKET"]',
                        ).first
                        select.focus()
                        self.assertEqual(select.locator("option").count(), 82)
                        self.assertTrue(select.locator('option[value="1"]').is_disabled())
                        self.assertFalse(select.locator('option[value="81"]').is_disabled())
                        select.select_option("81")
                        page.wait_for_function(
                            "() => state.schedule.entries.some(entry => entry.employee_id === 81)",
                        )
                        self.assertEqual(
                            page.locator('#schedule-table select[data-action="person"]').last.input_value(),
                            "81",
                        )
                        select = page.locator(
                            '#schedule-table select[data-action="person"][data-section="MARKET"]',
                        ).last
                        select.blur()
                        page.wait_for_function(
                            """() => {
                              const select = document.querySelector(
                                '#schedule-table select[data-action="person"][data-section="MARKET"]');
                              return select && select.options.length <= 2
                                && select.dataset.optionsHydrated === "false";
                            }""",
                        )
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_attendance_virtual_rows_scroll_navigate_and_expand_for_range_selection(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1440, "height": 900})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.evaluate("switchView('attendance')")
                        page.wait_for_selector("#attendance-table td[data-cell-row]")
                        result = page.evaluate("""async () => {
                          const existing = state.attendance;
                          const dates = existing.dates;
                          const people = Array.from({length:110}, (_, index) => {
                            const codes = Object.fromEntries(dates.map(day => [day, "X"]));
                            return {
                              employee_id:index + 1, name:`Sentetik ${index + 1}`,
                              codes, baseCodes:codes, automatic_codes:codes,
                              sources:Object.fromEntries(dates.map(day => [day, "schedule"])),
                              colors:{}, holiday_hours:0, overtime_hours:0,
                              overtime_computed_hours:0, overtime_manual:false,
                            };
                          });
                          state.attendance = {...existing, rows:people, warnings:[], overrides:{},
                            deductions:{}, calendar:{}, movements:[], legend:[], missingPeople:[]};
                          state.attendanceQuery = "";
                          state.attendanceFilter = "all";
                          renderAttendance();
                          const table = document.querySelector("#attendance-table");
                          const frame = table.closest(".table-frame");
                          const initiallyRendered = table.querySelectorAll("tr[data-virtual-index]").length;
                          const scrollExtent = frame.scrollHeight;
                          const day = dates[0];
                          const before = table.querySelector('input[data-person="20"][data-day="' + day + '"]');
                          before.focus();
                          before.dispatchEvent(new KeyboardEvent("keydown", {
                            key:"ArrowDown", bubbles:true, cancelable:true,
                          }));
                          const navigated = document.activeElement?.dataset.person;
                          frame.scrollTop = frame.scrollHeight;
                          await new Promise(resolve => requestAnimationFrame(() =>
                            requestAnimationFrame(resolve)));
                          const lastRendered = Boolean(table.querySelector(
                            'input[data-person="110"][data-day="' + day + '"]'));
                          gridSelectRange("attendance", "20|" + day, "110|" + day);
                          const fullRows = table.querySelectorAll("tr[data-virtual-index]").length;
                          const fullMode = table.dataset.virtualFull;
                          gridClearSelection();
                          await new Promise(resolve => requestAnimationFrame(resolve));
                          return {virtualized:table.dataset.virtualized, initiallyRendered,
                            scrollExtent, navigated, lastRendered, fullRows, fullMode,
                            collapsedMode:table.dataset.virtualFull,
                            collapsedRows:table.querySelectorAll("tr[data-virtual-index]").length};
                        }""")
                        self.assertEqual(result["virtualized"], "true", result)
                        self.assertLess(result["initiallyRendered"], 45, result)
                        self.assertGreater(result["scrollExtent"], 900, result)
                        self.assertEqual(result["navigated"], "21", result)
                        self.assertTrue(result["lastRendered"], result)
                        self.assertEqual(result["fullMode"], "true", result)
                        self.assertEqual(result["fullRows"], 89, result)
                        self.assertEqual(result["collapsedMode"], "false", result)
                        self.assertLess(result["collapsedRows"], 45, result)
                        page.locator('[data-output-kind="attendance"]').click()
                        output_end = page.locator("#output-end").input_value()
                        layout_rows = page.locator("#attendance-table").get_attribute("data-layout-rows")
                        self.assertEqual(int("".join(filter(str.isdigit, output_end))), int(layout_rows))
                        page.locator("#output-preview-button").click()
                        page.wait_for_function("""() => {
                          const preview = document.querySelector("#output-preview");
                          const message = document.querySelector("#output-message").textContent;
                          return !preview.hidden || (message && !message.includes("kırılımları hesaplanıyor"));
                        }""", timeout=15000)
                        self.assertFalse(page.locator("#output-preview").is_hidden())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_schedule_virtual_rows_scroll_navigate_and_export_all_rows(self):
        from server import create_server

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            server = create_server(Path(directory) / "synthetic.sqlite3", ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1440, "height": 900})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_selector("#schedule-table td[data-cell-row]")
                        result = page.evaluate("""async () => {
                          const count = 250;
                          const sections = SECTIONS.slice(0, 3);
                          sections.forEach(section => { SECTION_LIMITS[section] = 90; });
                          const entries = [];
                          for (const section of sections) {
                            for (let slot = 1; slot <= SECTION_LIMITS[section] && entries.length < count; slot++) {
                              entries.push({row_id:`sentetik-${entries.length + 1}`,
                                employee_id:entries.length + 1, section, slot, days:{}});
                            }
                          }
                          state.people = Array.from({length:count}, (_, index) => ({
                            id:index + 1, name:`Sentetik ${index + 1}`, active:true,
                          }));
                          state.schedule.entries = entries;
                          state.scheduleFilters = {query:"", section:"", kind:"", sort:""};
                          renderSchedule();
                          const table = document.querySelector("#schedule-table");
                          const frame = table.closest(".table-frame");
                          const initiallyRendered = table.querySelectorAll("tr[data-virtual-index]").length;
                          const navigation = table.__scheduleCellNavigation;
                          const section = sections[0];
                          const current = navigation.find(item => item.section === section && item.slot === 80);
                          if (!current) throw new Error("Sentetik vardiya satırı bulunamadı.");
                          const selector = (item) => `td[data-shift-day="${item.day}"]`
                            + `[data-shift-section="${item.section}"][data-shift-slot="${item.slot}"]`;
                          table.__ensureVirtualRowIndex(current.rowIndex);
                          const cell = table.querySelector(selector(current));
                          cell.focus();
                          cell.dispatchEvent(new KeyboardEvent("keydown", {
                            key:"ArrowDown", bubbles:true, cancelable:true,
                          }));
                          const navigated = document.activeElement?.dataset.shiftSlot;
                          frame.scrollTop = frame.scrollHeight;
                          await new Promise(resolve => requestAnimationFrame(() =>
                            requestAnimationFrame(resolve)));
                          const finalEntry = entries[entries.length - 1];
                          const lastSlot = navigation.find(item => item.section === finalEntry.section
                            && item.slot === finalEntry.slot);
                          table.__ensureVirtualRowIndex(lastSlot.rowIndex);
                          const lastRendered = Boolean(table.querySelector(selector(lastSlot)));
                          const target = lastSlot;
                          gridSelectRange("schedule", `${current.day}|${section}|80`,
                            `${target.day}|${target.section}|${target.slot}`);
                          const fullRows = table.querySelectorAll("tr[data-virtual-index]").length;
                          const fullMode = table.dataset.virtualFull;
                          gridClearSelection();
                          const collapsedRows = table.querySelectorAll("tr[data-virtual-index]").length;
                          const layoutRows = Number(table.dataset.layoutRows);
                          document.querySelector('[data-output-kind="schedule"]').click();
                          const outputEnd = document.querySelector("#output-end").value;
                          return {virtualized:table.dataset.virtualized, initiallyRendered,
                            navigated, lastRendered, fullRows, fullMode, collapsedRows,
                            layoutRows, outputEnd};
                        }""")
                        self.assertEqual(result["virtualized"], "true", result)
                        self.assertLess(result["initiallyRendered"], 80, result)
                        self.assertEqual(result["navigated"], "81", result)
                        self.assertTrue(result["lastRendered"], result)
                        self.assertEqual(result["fullMode"], "true", result)
                        self.assertGreater(result["fullRows"], 80, result)
                        self.assertLess(result["collapsedRows"], 80, result)
                        self.assertEqual(
                            int("".join(filter(str.isdigit, result["outputEnd"]))),
                            result["layoutRows"],
                            result,
                        )
                        page.locator("#output-preview-button").click()
                        page.wait_for_function("""() => {
                          const preview = document.querySelector("#output-preview");
                          const message = document.querySelector("#output-message").textContent;
                          return !preview.hidden || (message && !message.includes("kırılımları hesaplanıyor"));
                        }""", timeout=15000)
                        self.assertFalse(page.locator("#output-preview").is_hidden())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_assignment_index_matches_existing_selection_rules(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        functions = source[source.index("function scheduleAssignmentIndex("):source.index("function sectionTemplateRows(")]
        helpers = (ROOT / "web" / "work-editor.js").read_text(encoding="utf-8")
        helpers = helpers[:helpers.index("function openSchedulePersonRemoval(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.add_script_tag(content=helpers + functions)
                mismatches = page.evaluate("""() => {
                  const entries = Array.from({length: 60}, (_, i) => ({
                    section: i % 2 ? "MARKET" : "AKARYAKIT",
                    employee_id: i + 1, row_id: `row-${i}`,
                  }));
                  entries.push({section: "MARKET", employee_id: 2, row_id: "duplicate"});
                  const index = scheduleAssignmentIndex(entries);
                  const mismatches = [];
                  for (const section of ["MARKET", "AKARYAKIT", "DİĞER"]) {
                    for (let person = 1; person <= 500; person++) {
                      for (const row of [undefined, "row-1", "duplicate", "other"]) {
                        const original = entries.some(entry =>
                          entry.section === section && entry.employee_id === person && entry.row_id !== row);
                        if (original !== schedulePersonAssigned(index, section, person, row))
                          mismatches.push({section, person, row});
                      }
                    }
                  }
                  return mismatches;
                }""")
                self.assertEqual(mismatches, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
