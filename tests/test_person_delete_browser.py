import os
from pathlib import Path
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class PersonDeleteBrowserTests(unittest.TestCase):
    def test_single_person_selector_excludes_unsafe_ids(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        app = (Path(__file__).resolve().parents[1] / "web" / "app.js").read_text(encoding="utf-8")
        selector = app[app.index("function renderPersonSelectors()"):app.index("async function personDeletionRequest(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<select id="existing-person"></select><button id="deactivate-person"></button>'
                                 '<button id="activate-person"></button><button id="delete-person"></button>')
                page.add_script_tag(content="""
                  const el = selector => document.querySelector(selector);
                  const escapeHtml = value => String(value);
                  const state = {people:[{id:9007199254740991,name:"Güvenli",active:true},
                    {id:9007199254740992,name:"Büyük Bir",active:true},
                    {id:9007199254740993,name:"Büyük İki",active:false}]};
                """ + selector)
                page.evaluate("renderPersonSelectors()")
                options = page.locator("#existing-person option")
                self.assertEqual(options.count(), 3)
                self.assertIn("güvenle okunamıyor", options.nth(1).inner_text())
                self.assertTrue(options.nth(1).is_disabled())
                self.assertEqual(options.nth(2).inner_text(), "Güvenli")
                page.locator("#existing-person").select_option("9007199254740991")
                page.evaluate("updatePersonActions()")
                self.assertTrue(page.locator("#delete-person").is_enabled())
            finally:
                browser.close()

    def test_single_and_bulk_delete_send_current_confirmations(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        web = Path(__file__).resolve().parents[1] / "web"
        app = (web / "app.js").read_text(encoding="utf-8")
        single = app[app.index("const personDeletionPending = "):app.index("async function ensureTemplate(")]
        tools = (web / "table-tools.js").read_text(encoding="utf-8")
        start = tools.index("  const bulk = async (action, value) => {")
        end = tools.index('  dialog.addEventListener("input"', start)
        bulk = tools[start:end].replace("const bulk = async", "window.testBulk = async", 1)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<select id="existing-person"><option value="1" selected>Test</option></select>'
                                 '<button id="deactivate-person"></button><button id="activate-person"></button>'
                                 '<button id="delete-person"></button>')
                page.add_script_tag(content="""
                  const el = (selector) => document.querySelector(selector);
                  const state = {people:[{id:1,name:"Test"}], view:"other"};
                  const selected = new Set([1, 2]);
                  const people = [{id:1,name:"Test"},{id:2,name:"İkinci"}];
                  const calls = [], prompts = [], messages = [];
                  const toast = (message, error) => messages.push({message, error});
                  const renderPersonSelectors = () => {};
                  const renderSchedule = () => {};
                  const renderAttendance = () => {};
                  const loadPeople = async () => {};
                  const load = async () => {};
                  const render = () => {};
                  window.confirm = (message) => { prompts.push(message); return true; };
                  const records = {schedule_months:1,attendance_months:0,events:0,openings:0};
                  window.fetch = async (path, options) => {
                    calls.push(JSON.parse(options.body));
                    const body = calls.length === 1
                      ? {has_records:true,name:"Güncel Test",records,confirmation:"single-token"}
                      : {error:"Kayıt değişti"};
                    return {status:calls.length === 1 ? 409 : 400,ok:false,json:async () => body};
                  };
                  const request = async (path, options) => {
                    calls.push(JSON.parse(options.body));
                    return calls.length === 1
                      ? {done:[],blocked:[1,2],previews:{"1":{name:"Güncel Test",records,confirmation:"one"},"2":{name:"İkinci",records,confirmation:"two"}},errors:{}}
                      : {done:[2],blocked:[1],previews:{},errors:{"1":"Kayıt değişti"}};
                  };
                """ + single + "\n" + bulk)
                page.evaluate("deleteSelectedPerson()")
                self.assertEqual(page.evaluate("calls[1]"), {"force": True, "confirmation": "single-token"})
                self.assertIn("Güncel Test", page.evaluate("prompts[1]"))
                self.assertEqual(page.evaluate("state.people.length"), 1)
                self.assertIn("Kayıt değişti", page.evaluate("messages.at(-1).message"))
                page.evaluate("calls.length=0; messages.length=0; prompts.length=0")
                page.evaluate("testBulk('delete')")
                self.assertEqual(page.evaluate("calls[1].confirmations"), {"1": "one", "2": "two"})
                self.assertIn("1 vardiya ayı", page.evaluate("prompts[1]"))
                self.assertIn("Güncel Test", page.evaluate("prompts[1]"))
                self.assertIn("Kayıt değişti", page.evaluate("messages.at(-1).message"))
                self.assertEqual(page.evaluate("[...selected]"), [1])
                page.evaluate("""() => {
                  calls.length=0; messages.length=0; prompts.length=0;
                  window.saved = 0;
                  window.fetch = async (path, options) => {
                    calls.push(JSON.parse(options.body));
                    return {status:200, ok:true, json:async () => ({deleted:1,name:"Test",records:{}}),
                            vpShowSaved:() => saved++};
                  };
                }""")
                page.evaluate("deleteSelectedPerson()")
                self.assertEqual(page.evaluate("state.people.length"), 0)
                self.assertEqual(page.evaluate("saved"), 1)
                self.assertIn("silindi", page.evaluate("messages.at(-1).message"))
                page.evaluate("""() => {
                  state.people = [{id:1,name:"Test"}]; calls.length=0; messages.length=0; saved=0;
                  document.querySelector('#existing-person').value='1';
                  window.fetch = async (path, options) => {
                    calls.push(JSON.parse(options.body));
                    return {status:200, ok:true, json:async () => ({deleted:2}), vpShowSaved:() => saved++};
                  };
                }""")
                page.evaluate("deleteSelectedPerson()")
                self.assertEqual(page.evaluate("state.people.length"), 1)
                self.assertEqual(page.evaluate("saved"), 0)
                self.assertIn("işlem gerçekleşmiş olabilir", page.evaluate("messages.at(-1).message"))
                self.assertTrue(page.locator("#delete-person").is_disabled())
            finally:
                browser.close()
