from pathlib import Path
import os
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class NavigationBrowserTests(unittest.TestCase):
    def test_holiday_dialog_protects_unsaved_and_inflight_changes(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        start = source.index("let holidaysOpening = false;")
        end = source.index("\n/* ----------", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const state = {view: "schedule"};
                  let permitClose = false, prompts = 0, saveResolve, openResolve, openingReads = 0, messages = [];
                  window.confirm = () => { prompts++; return permitClose; };
                  function extrasDialog(id) {
                    let dialog = document.getElementById(id);
                    if (!dialog) { dialog = document.createElement("dialog"); dialog.id = id; document.body.append(dialog); }
                    dialog.innerHTML = '<button data-extras-close>Close</button><div class="extras-body"></div>';
                    dialog.querySelector("[data-extras-close]").addEventListener("click", () => dialog.close());
                    return dialog;
                  }
                  function showExtras(dialog) { if (!dialog.open) dialog.showModal(); }
                  function escapeHtml(value) { return String(value); }
                  function toast(message) { messages.push(message); }
                  function extrasRun(button, action) { return action().catch(error => toast(error.message)); }
                  async function request(url, options) {
                    if (options) return new Promise(resolve => { saveResolve = () =>
                      resolve({custom: JSON.parse(options.body).holidays, revision: "b".repeat(64)}); });
                    openingReads++;
                    const data = {year: 2026, labels: {public: "Resmî"}, builtin: [], religious_known: true,
                      revision: "a".repeat(64), custom: [{date: "2026-01-01", kind: "public", name: "Eski"}]};
                    if (openingReads === 1) return new Promise(resolve => { openResolve = () => resolve(data); });
                    return data;
                  }
                """ + source[start:end])
                page.evaluate("openHolidays(2026); openHolidays(2026);")
                self.assertEqual(page.evaluate("openingReads"), 1)
                page.evaluate("openResolve()")
                page.locator('[data-field="name"]').wait_for()
                page.locator('[data-field="name"]').fill("Taslak")
                page.locator("[data-extras-close]").click()
                self.assertTrue(page.locator("dialog").evaluate("(dialog) => dialog.open"))
                page.keyboard.press("Escape")
                self.assertTrue(page.locator("dialog").evaluate("(dialog) => dialog.open"))
                self.assertEqual(page.evaluate("prompts"), 2)
                page.evaluate("openHolidays(2026)")
                self.assertEqual(page.locator('[data-field="name"]').input_value(), "Taslak")
                page.locator("#holiday-save").click()
                page.locator("[data-extras-close]").click()
                self.assertTrue(page.locator("dialog").evaluate("(dialog) => dialog.open"))
                self.assertEqual(page.evaluate("prompts"), 2)
                page.evaluate("saveResolve()")
                page.wait_for_function("messages.includes('Tatil takvimi kaydedildi.')")
                page.locator("[data-extras-close]").click()
                self.assertFalse(page.locator("dialog").evaluate("(dialog) => dialog.open"))
                page.evaluate("openHolidays(2026)")
                page.locator('[data-field="name"]').fill("Yeni taslak")
                page.evaluate("permitClose = true")
                page.keyboard.press("Escape")
                self.assertFalse(page.locator("dialog").evaluate("(dialog) => dialog.open"))
            finally:
                browser.close()

    def test_holiday_year_change_preserves_draft_and_ignores_stale_responses(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        start = source.index("let holidaysOpening = false;")
        end = source.index("\n/* ----------", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const state = {view: "schedule"};
                  const pending = {}, messages = [];
                  let saved, resolveSave, rejectSave, saveCount = 0;
                  function calendar(year) {
                    return {year, labels: {public: "Resmî", religious: "Dinî"}, builtin: [],
                      religious_known: true, revision: (year === 2026 ? "a" : "d").repeat(64),
                      custom: [{date: "2026-01-01", kind: "public", name: "Eski"}]};
                  }
                  function extrasDialog() {
                    const dialog = document.createElement("div");
                    dialog.innerHTML = '<div class="extras-body"></div>';
                    document.querySelector("main").append(dialog);
                    return dialog;
                  }
                  function showExtras() {}
                  function escapeHtml(value) { return String(value); }
                  function toast(message) { messages.push(message); }
                  function extrasRun(button, action) { return action().catch(error => toast(error.message)); }
                  async function request(url, options) {
                    if (options) {
                      saveCount++;
                      saved = JSON.parse(options.body);
                      return new Promise((resolve, reject) => { resolveSave = resolve; rejectSave = reject; });
                    }
                    const year = Number(url.split("=")[1]);
                    if (year === 2026) return calendar(year);
                    return new Promise((resolve, reject) => { pending[year] = {resolve, reject}; });
                  }
                """ + source[start:end])
                page.evaluate("openHolidays(2026)")
                page.locator('[data-field="name"]').fill("Taslak")
                page.locator("#holiday-year").fill("2027")
                page.locator("#holiday-year").dispatch_event("change")
                page.locator('[data-field="name"]').fill("Yüklenirken değişti")
                page.evaluate("pending[2027].resolve(calendar(2027))")
                page.get_by_text("Hazır liste (2027)").wait_for()
                self.assertEqual(page.locator('[data-field="name"]').input_value(), "Yüklenirken değişti")
                page.locator("#holiday-year").fill("2028")
                page.locator("#holiday-year").dispatch_event("change")
                page.locator("#holiday-year").fill("2029")
                page.locator("#holiday-year").dispatch_event("change")
                page.evaluate("pending[2029].resolve(calendar(2029))")
                page.get_by_text("Hazır liste (2029)").wait_for()
                page.evaluate("pending[2028].resolve(calendar(2028))")
                page.wait_for_timeout(50)
                self.assertEqual(page.locator("#holiday-year").input_value(), "2029")
                self.assertTrue(page.get_by_text("Hazır liste (2029)").is_visible())
                self.assertEqual(page.locator('[data-field="name"]').input_value(), "Yüklenirken değişti")
                page.locator("#holiday-year").fill("2030")
                page.locator("#holiday-year").dispatch_event("change")
                page.evaluate("pending[2030].reject(new Error('Yıl yüklenemedi'))")
                page.wait_for_function("messages.includes('Yıl yüklenemedi')")
                self.assertEqual(page.locator("#holiday-year").input_value(), "2029")
                self.assertEqual(page.locator('[data-field="name"]').input_value(), "Yüklenirken değişti")
                page.locator("#holiday-save").click()
                self.assertEqual(page.evaluate("saved.holidays[0].name"), "Yüklenirken değişti")
                self.assertEqual(page.evaluate("saved.expected_revision"), "a" * 64)
                page.locator('[data-field="name"]').fill("Kaydederken değişti")
                page.evaluate('resolveSave({custom: saved.holidays, revision: "b".repeat(64)})')
                page.wait_for_function("messages.some(message => message.includes('ayrıca kaydedin'))")
                self.assertEqual(page.locator('[data-field="name"]').input_value(), "Kaydederken değişti")
                page.locator("#holiday-save").click()
                self.assertEqual(page.evaluate("saved.expected_revision"), "b" * 64)
                self.assertEqual(page.evaluate("saved.holidays[0].name"), "Kaydederken değişti")
                page.evaluate('resolveSave({custom: saved.holidays, revision: "c".repeat(64)})')
                page.wait_for_function("messages.includes('Tatil takvimi kaydedildi.')")
                page.locator('[data-field="name"]').fill("Geçersiz taslak")
                page.locator("#holiday-save").click()
                page.evaluate('rejectSave(Object.assign(new Error("Geçersiz gün"), {httpStatus: 400}))')
                page.wait_for_function("messages.includes('Geçersiz gün')")
                page.locator('[data-field="name"]').fill("Düzeltilmiş taslak")
                page.locator("#holiday-save").click()
                self.assertEqual(page.evaluate("saveCount"), 4)
                self.assertEqual(page.evaluate("saved.expected_revision"), "c" * 64)
                page.locator('[data-field="name"]').fill("Çakışan taslak")
                page.evaluate('rejectSave(new Error("Takvim değişti"))')
                page.wait_for_function("messages.includes('Takvim değişti')")
                self.assertEqual(page.locator('[data-field="name"]').input_value(), "Çakışan taslak")
                page.locator("#holiday-save").click()
                page.wait_for_function("messages.some(message => message.includes('sürümü doğrulanamadı'))")
                self.assertEqual(page.evaluate("saveCount"), 4)
            finally:
                browser.close()

    def test_cancelled_view_switch_stops_schedule_tools_and_menu_actions(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        functions = []
        for name in ("openRotation", "openSwap", "openScheduleScenarios"):
            start = source.index(f"async function {name}(")
            end = source.index("\n/* ----------", start)
            functions.append(source[start:end])
        actions = []
        for label in ("Eksik / hatalı gün kontrolü", "Yazdırma önizlemesi", "Bulut yedeği ayarı"):
            start = source.index(f'["{label}", async () => {{')
            start = source.index("async () => {", start)
            end = source.index("\n  }],", start) + len("\n  }")
            actions.append(source[start:end])
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content("<main></main>")
                page.add_script_tag(content="""
                  const state = {view: "attendance", schedule: {}, scheduleMonth: "2026-10"};
                  let allowed = false, calls = [];
                  async function switchView(view) {
                    calls.push("switch:" + view);
                    if (allowed) state.view = view;
                    return allowed;
                  }
                  function scheduleRowsForPeople() { calls.push("rows"); throw Error("reached"); }
                  function el(selector) {
                    calls.push("element:" + selector);
                    return {click() { calls.push("click"); }, focus() { calls.push("focus"); },
                      scrollIntoView() { calls.push("scroll"); }};
                  }
                  async function request() { calls.push("request"); throw Error("reached"); }
                  Object.defineProperty(window, "localStorage", {value: {getItem() { return null; }}});
                """ + "\n".join(functions) + "\nconst actions = [" + ",".join(actions) + "];")
                result = page.evaluate("""async () => {
                  const tools = [openRotation, openSwap, openScheduleScenarios];
                  const results = [];
                  for (const [index, action] of [...tools, ...actions].entries()) {
                    for (const accept of [false, true]) {
                      state.view = index === 5 ? "schedule" : "archive"; allowed = accept; calls = [];
                      try { await action(); } catch (error) {
                        if (error.message !== "reached") throw error;
                      }
                      results.push({accept, calls: [...calls]});
                    }
                  }
                  return results;
                }""")
                for index in range(0, len(result), 2):
                    self.assertEqual(len(result[index]["calls"]), 1, result[index])
                    self.assertTrue(result[index]["calls"][0].startswith("switch:"))
                    self.assertGreater(len(result[index + 1]["calls"]), 1, result[index + 1])
            finally:
                browser.close()

    def test_new_month_refuses_dirty_or_unavailable_view_before_writing(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        start = source.index("function wsNextMonth(")
        end = source.index("\n/* ----------", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<input id="schedule-month" type="month">')
                page.add_script_tag(content="""
                  const state = {view: "attendance", scheduleMonth: "2026-10", scheduleDirty: false,
                    attendanceDirty: false, neighborDirty: new Set()};
                  let allowed = true, requests = 0, message = "", dirtyDuringRequest = false,
                    dirtyDuringSwitch = false, failureStatus = 0, pending;
                  function extrasMonthLabel(month) { return month; }
                  function extrasDialog() {
                    document.querySelector("dialog")?.remove();
                    const dialog = document.createElement("dialog");
                    dialog.innerHTML = '<div class="extras-body"></div><div class="extras-actions"></div>';
                    dialog.close = () => {};
                    document.body.append(dialog);
                    return dialog;
                  }
                  function showExtras() {}
                  function extrasRun(button, action) {
                    button.disabled = true;
                    pending = action().catch(error => { message = error.message; })
                      .finally(() => { button.disabled = false; });
                    return pending;
                  }
                  async function switchView(view) {
                    if (allowed) state.view = view;
                    if (dirtyDuringSwitch) state.scheduleDirty = true;
                    return allowed;
                  }
                  async function request() {
                    requests++;
                    if (dirtyDuringRequest) state.scheduleDirty = true;
                    if (failureStatus) {
                      const error = new Error("Önceki adım kaydedildi; kayıtları kontrol edin.");
                      if (failureStatus > 0) error.httpStatus = failureStatus;
                      throw error;
                    }
                    return {rows: 1, filled_days: 0, locked: false};
                  }
                  function el(selector) { return document.querySelector(selector); }
                  function toast() {}
                """ + source[start:end])
                result = page.evaluate("""async () => {
                  async function attempt() {
                    openNewMonthWizard();
                    document.querySelector(".extras-actions button").click();
                    await pending;
                    await Promise.resolve();
                    return {requests, message, view: state.view, dirty: state.scheduleDirty,
                      disabled: document.querySelector(".extras-actions button").disabled,
                      note: document.querySelector("#ws-nm-note").textContent};
                  }
                  const out = [];
                  for (const field of ["scheduleDirty", "attendanceDirty", "neighborDirty"]) {
                    state.scheduleDirty = false; state.attendanceDirty = false; state.neighborDirty = new Set();
                    if (field === "neighborDirty") state.neighborDirty.add("2026-09");
                    else state[field] = true;
                    message = ""; out.push(await attempt());
                  }
                  state.scheduleDirty = false; state.attendanceDirty = false; state.neighborDirty.clear();
                  allowed = false; message = ""; out.push(await attempt());
                  allowed = true; dirtyDuringSwitch = true; message = ""; out.push(await attempt());
                  state.view = "attendance"; state.scheduleDirty = false;
                  dirtyDuringSwitch = false; dirtyDuringRequest = true; message = ""; out.push(await attempt());
                  state.scheduleDirty = false; dirtyDuringRequest = false;
                  failureStatus = 400; message = ""; out.push(await attempt());
                  failureStatus = 500; message = ""; out.push(await attempt());
                  document.querySelector("#ws-nm-month").dispatchEvent(new Event("input", {bubbles:true}));
                  document.querySelector(".extras-actions button").click();
                  out.push({requests, note:document.querySelector("#ws-nm-note").textContent});
                  failureStatus = -1; message = ""; out.push(await attempt());
                  return out;
                }""")
                for item in result[:3]:
                    self.assertEqual(item["requests"], 0)
                    self.assertIn("yeni ay hazırlanmadı", item["message"])
                self.assertEqual(result[3]["requests"], 0)
                self.assertEqual(result[3]["view"], "attendance")
                self.assertEqual(result[4]["requests"], 0)
                self.assertIn("yeni ay hazırlanmadı", result[4]["message"])
                self.assertTrue(result[4]["dirty"])
                self.assertEqual(result[5]["requests"], 1)
                self.assertTrue(result[5]["dirty"])
                self.assertEqual(result[6]["requests"], 2)
                self.assertFalse(result[6]["disabled"])
                self.assertEqual(result[7]["requests"], 3)
                self.assertTrue(result[7]["disabled"])
                self.assertIn("Önceki adım kaydedildi", result[7]["note"])
                self.assertEqual(result[8]["requests"], 3)
                self.assertIn("Önceki adım kaydedildi", result[8]["note"])
                self.assertEqual(result[9]["requests"], 4)
                self.assertTrue(result[9]["disabled"])
            finally:
                browser.close()

    def test_assistant_does_not_change_period_after_failed_navigation(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "live-assistant.js").read_text(encoding="utf-8")
        start = source.index("  function hasUnsavedChanges()")
        end = source.index("  function findPerson(", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<input id="schedule-month" type="month">')
                page.add_script_tag(content="""
                  const state = {view: "attendance", scheduleMonth: "2026-10", attendanceDirty: false};
                  let allowed = false, loads = 0;
                  async function switchView(view) { if (allowed) state.view = view; return allowed; }
                  async function loadSchedule() { loads++; }
                  async function loadAttendance() { loads++; }
                """ + source[start:end])
                result = page.evaluate("""async () => {
                  let error = "";
                  try { await loadTargetPeriod("schedule", "2026-11"); }
                  catch (failure) { error = failure.message; }
                  const failed = {error, month: state.scheduleMonth, loads};
                  allowed = true;
                  await loadTargetPeriod("schedule", "2026-11");
                  return {failed, month: state.scheduleMonth, loads};
                }""")
                self.assertIn("dönem değiştirilmedi", result["failed"]["error"])
                self.assertEqual((result["failed"]["month"], result["failed"]["loads"]), ("2026-10", 0))
                self.assertEqual((result["month"], result["loads"]), ("2026-11", 1))
            finally:
                browser.close()
