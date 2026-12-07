import json
import os
import subprocess
import tempfile
import unittest
from html import unescape
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
BROWSERS = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
]


class SearchJavascriptTests(unittest.TestCase):
    def test_refresh_reloads_months_and_custom_reports_without_stale_results(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        start = source.index("function wsNormalize(text)")
        end = source.index("\n/* ---------- Bugünün özeti", start)
        script = """
const EXTRAS_MENU = [];
const calls = [];
const request = (path) => new Promise((resolve, reject) => calls.push({path, resolve, reject}));
const accessCanAdmin = () => true;
const escapeHtml = (value) => String(value);
const extrasMonthLabel = (month) => month;
const toast = () => {};
let openSearch = () => {
  const dialog = document.createElement("dialog");
  dialog.id = "search-dialog";
  dialog.innerHTML = '<div class="dialog-heading"><h2></h2></div><input id="extras-search-input"><div id="extras-search-results"></div>';
  document.body.append(dialog);
  dialog.show();
};
""" + source[start:end] + """
(async () => {
  openSearch();
  const input = document.querySelector("#extras-search-input");
  input.value = "2026";
  input.dispatchEvent(new Event("input"));
  const refresh = [...document.querySelectorAll("button")].find((item) => item.textContent === "Aramayı yenile");
  refresh.focus();
  refresh.click();
  calls[2].resolve({months:[{month:"2026-02"}]});
  calls[3].resolve({reports:[{id:"new",name:"2026 yeni rapor"}]});
  await Promise.resolve(); await Promise.resolve();
  calls[0].resolve({months:[{month:"2026-01"}]});
  calls[1].reject(Error("eski istek hatası"));
  await Promise.resolve(); await Promise.resolve();
  const text = document.querySelector("#search-dialog").textContent;
  const focus = document.activeElement === refresh;
  input.value = "2026 yeni";
  input.dispatchEvent(new Event("input"));
  await Promise.resolve(); await Promise.resolve();
  document.body.textContent = JSON.stringify({text, count:calls.length, focus,
    current:document.querySelector("#ws-search-custom").textContent});
})();
"""
        url = "data:text/html;charset=utf-8," + quote("<html><body><script>" + script + "</script></body></html>")
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", url],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["count"], 4)
        self.assertTrue(output["focus"])
        self.assertIn("2026-02", output["text"])
        self.assertIn("2026 yeni rapor", output["text"])
        self.assertIn("2026 yeni rapor", output["current"])
        self.assertNotIn("2026-01", output["text"])
        self.assertNotIn("2026 eski rapor", output["text"])
        self.assertNotIn("eski istek hatası", output["text"])

    def test_changing_query_immediately_removes_stale_results(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        start = source.index("function openSearch()")
        end = source.index("\n/* ---------- Personel kartı", start)
        script = """
let timer;
const setTimeout = (callback) => { timer = callback; return 1; };
const clearTimeout = () => { timer = null; };
let requests = [];
const request = (path) => new Promise((resolve, reject) => requests.push({path, resolve, reject}));
const extrasDialog = () => {
  const dialog = document.createElement("dialog");
  dialog.innerHTML = '<div class="extras-body"></div>';
  document.body.append(dialog);
  return dialog;
};
const showExtras = (dialog) => dialog.show();
const escapeHtml = (value) => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const extrasMonthLabel = (month) => month;
""" + source[start:end] + """
(async () => {
  openSearch();
  const input = document.querySelector("#extras-search-input");
  const results = document.querySelector("#extras-search-results");
  const search = (value) => { input.value = value; input.dispatchEvent(new Event("input")); };
  const person = (name) => ({name, id: 1, active: true, months: []});
  const revision = "a".repeat(64);
  search("Ayşe"); timer();
  requests[0].resolve({results: [person("Ayşe")], people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  const first = results.textContent;
  search("Mehmet");
  const pending = results.textContent;
  timer();
  search("İpek");
  const changing = results.textContent;
  timer();
  requests[1].resolve({results: [person("Mehmet")]});
  await Promise.resolve(); await Promise.resolve();
  const stale = results.textContent;
  requests[2].resolve({results: [person("İpek")], people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  const latest = results.textContent;
  search("Hata"); timer();
  requests[3].reject(Error("bağlantı kesildi"));
  await Promise.resolve(); await Promise.resolve();
  const error = results.textContent;
  search("Yeni"); timer();
  search("");
  requests[4].resolve({results: [person("Yeni")]});
  await Promise.resolve(); await Promise.resolve();
  const empty = results.textContent;
  search("Sayfa"); timer();
  requests[5].resolve({results: [person("Birinci")], next_offset: 8, total: 9, people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  let more = results.querySelector("[data-search-more]");
  more.focus(); more.click();
  const loading = more.textContent;
  more.click();
  const noDuplicate = requests.length === 7;
  const pagePath = requests[6].path;
  requests[6].reject(Error("sayfa hatası"));
  await Promise.resolve(); await Promise.resolve();
  const retryEnabled = more.getAttribute("aria-disabled") !== "true" && more.textContent.includes("Daha fazla")
    && results.textContent.includes("sayfa hatası");
  more.click();
  requests[7].resolve({results: [person("İkinci")], next_offset: null, total: 9, people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  const pageText = results.textContent;
  const pageFocus = document.activeElement.dataset.goSchedule;
  search("Eski"); timer();
  requests[8].resolve({results: [person("Eski")], next_offset: 8, total: 9, people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  results.querySelector("[data-search-more]").click();
  search("Yeni sorgu");
  requests[9].resolve({results: [person("Eski sonraki")], next_offset: null, total: 9});
  await Promise.resolve(); await Promise.resolve();
  const stalePage = results.textContent;
  search("Değişen"); timer();
  requests[10].resolve({results: [person("İlk")], next_offset: 8, total: 9, people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  results.querySelector("[data-search-more]").focus();
  results.querySelector("[data-search-more]").click();
  requests[11].resolve({results: [person("Karışık")], next_offset: null, total: 9, people_revision: "b".repeat(64)});
  await Promise.resolve(); await Promise.resolve();
  const changedList = results.textContent;
  const changedFocus = document.activeElement.hasAttribute("data-search-refresh");
  results.querySelector("[data-search-refresh]").click(); timer();
  requests[12].resolve({results: [person("Yenilenmiş")], next_offset: null, total: 1, people_revision: "b".repeat(64)});
  await Promise.resolve(); await Promise.resolve();
  const refreshed = results.textContent;
  search("Büyük"); timer();
  requests[13].resolve({results: [{...person("Büyük"), id: 2**53}], people_revision: revision});
  await Promise.resolve(); await Promise.resolve();
  const unsafeText = results.textContent;
  const unsafeCard = !!results.querySelector("[data-go-card]");
  document.body.textContent = JSON.stringify({first, pending, changing, stale, latest, error, empty, loading, noDuplicate, pagePath, retryEnabled, pageText, pageFocus, stalePage, changedList, changedFocus, refreshed, unsafeText, unsafeCard});
})();
"""
        url = "data:text/html;charset=utf-8," + quote("<html><body><script>" + script + "</script></body></html>")
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--dump-dom", url],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertIn("Ayşe", output["first"])
        self.assertEqual(output["pending"], "Personel aranıyor…")
        self.assertEqual(output["changing"], "Personel aranıyor…")
        self.assertEqual(output["stale"], "Personel aranıyor…")
        self.assertIn("İpek", output["latest"])
        self.assertEqual(output["error"], "bağlantı kesildi")
        self.assertEqual(output["empty"], "")
        self.assertEqual(output["loading"], "Personel yükleniyor…")
        self.assertTrue(output["noDuplicate"])
        self.assertEqual(output["pagePath"], "/api/search?q=Sayfa&offset=8")
        self.assertTrue(output["retryEnabled"])
        self.assertIn("Birinci", output["pageText"])
        self.assertIn("İkinci", output["pageText"])
        self.assertNotIn("sayfa hatası", output["pageText"])
        self.assertEqual(output["pageFocus"], "İkinci")
        self.assertEqual(output["stalePage"], "Personel aranıyor…")
        self.assertIn("Personel listesi veya kayıtlı vardiya ayları değişti", output["changedList"])
        self.assertNotIn("İlk", output["changedList"])
        self.assertNotIn("Karışık", output["changedList"])
        self.assertTrue(output["changedFocus"])
        self.assertIn("Yenilenmiş", output["refreshed"])
        self.assertIn("Personel kimliği güvenle okunamadığı için kart açılamıyor", output["unsafeText"])
        self.assertFalse(output["unsafeCard"])

    def test_enter_opens_matching_command_report_month_or_person(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "workspace.js").read_text(encoding="utf-8")
        start = source.index("function wsNormalize(text)")
        end = source.index("\n/* ---------- Bugünün özeti", start)
        easy = (ROOT / "web" / "easy-assistant.js").read_text(encoding="utf-8")
        easy_start = easy.index("  const originalCommands = wsCommands;")
        easy_end = easy.index("  const search = openSearch;", easy_start)
        script = """
let actions = [];
const EXTRAS_MENU = [
  ["Yedekler", () => actions.push("command")],
  ["Rapor (R) belgeleri", () => {}], ["Adil dağılım raporu", () => {}],
  ["Denkleştirme raporu", () => {}], ["Özel raporlar", () => {}],
  ["SGK eksik gün ve mesai", () => {}], ["Yönetici özeti (tek sayfa PDF)", () => {}],
  ["Devamsızlık örüntüsü", () => actions.push("absence-report")],
  ["Tahmini personel maliyeti", () => {}], ["Grafikler (ay özeti)", () => {}],
  ["Vardiya programı PDF", () => {}], ["Ay sonu paketi (ZIP)", () => {}]
];
const request = async (path) => path === "/api/custom-reports"
  ? {reports: [{id:"custom-1", name:"İşçi özeti"}]}
  : {months: Array.from({length: 12}, (_, i) => ({month: `2026-${String(i + 1).padStart(2, "0")}`}))};
const accessCanAdmin = () => true;
const openCustomReports = async (id) => actions.push("custom:" + id);
const extrasMonthLabel = (month) => month === "2026-02" ? "Şubat 2026" : month;
const escapeHtml = (value) => String(value);
const switchView = async () => true;
const monthEndGoTo = async (view, month) => actions.push("month:" + month);
const toast = (message) => actions.push("error:" + message);
const openReportsDialog = () => {
  const button = document.createElement("button");
  button.id = "report-yearly";
  document.body.append(button);
};
let openSearch = () => {
  document.querySelector("#search-dialog")?.remove();
  const dialog = document.createElement("dialog");
  dialog.id = "search-dialog";
  dialog.innerHTML = '<div class="dialog-heading"><h2></h2></div><input id="extras-search-input"><div id="extras-search-results"></div>';
  document.body.append(dialog);
  const input = dialog.querySelector("input"), results = dialog.querySelector("#extras-search-results");
  input.addEventListener("input", () => {
    results.innerHTML = input.value === "Ayşe" ? '<button data-go-schedule="Ayşe">Ayşe</button>' : "";
  });
  results.addEventListener("click", (event) => {
    if (event.target.closest("[data-go-schedule]")) actions.push("person");
  });
};
""" + source[start:end] + easy[easy_start:easy_end] + """
async function select(query) {
  openSearch();
  const input = document.querySelector("#extras-search-input");
  input.value = query;
  input.dispatchEvent(new Event("input"));
  await Promise.resolve(); await Promise.resolve();
  const event = new KeyboardEvent("keydown", {key:"Enter", bubbles:true, cancelable:true});
  input.dispatchEvent(event);
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  return event.defaultPrevented;
}
(async () => {
  const prevented = [];
  prevented.push(await select("yedek"));
  prevented.push(await select("yillik puantaj raporu"));
  const reportFocused = document.activeElement.id === "report-yearly";
  prevented.push(await select("2026-03"));
  prevented.push(await select("subat 2026"));
  prevented.push(await select("Ayşe"));
  prevented.push(await select("eşleşme yok"));
  prevented.push(await select("devamsizlik raporu"));
  prevented.push(await select("isci ozet"));
  const reports = wsCommands("rapor").map(item => item.label);
  openSearch();
  const menuInput = document.querySelector("#extras-search-input");
  menuInput.value = "yedekler"; menuInput.dispatchEvent(new Event("input"));
  EXTRAS_MENU.unshift(["Yanlış araç", () => actions.push("wrong")]);
  document.querySelector("#ws-command-results [data-command]").click();
  await Promise.resolve(); await Promise.resolve();
  openSearch();
  const removedInput = document.querySelector("#extras-search-input");
  removedInput.value = "yedekler"; removedInput.dispatchEvent(new Event("input"));
  EXTRAS_MENU.splice(EXTRAS_MENU.findIndex(([label]) => label === "Yedekler"), 1);
  document.querySelector("#ws-command-results [data-command]").click();
  await Promise.resolve(); await Promise.resolve();
  EXTRAS_MENU.push(["Geçici araç", () => actions.push("expired")]);
  openSearch();
  const pendingInput = document.querySelector("#extras-search-input");
  pendingInput.value = "geçici araç"; pendingInput.dispatchEvent(new Event("input"));
  document.querySelector("#ws-command-results [data-command]").click();
  EXTRAS_MENU.splice(EXTRAS_MENU.findIndex(([label]) => label === "Geçici araç"), 1);
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  for (let i = 0; i < 25; i++) EXTRAS_MENU.push([`serikod araç ${i}`, () => {}]);
  const manyCommands = wsCommands("serikod").length;
  openSearch();
  const input = document.querySelector("#extras-search-input");
  input.value = "2026"; input.dispatchEvent(new Event("input"));
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  const manyMonths = document.querySelectorAll("#ws-search-other [data-month]").length;
  document.body.textContent = JSON.stringify({actions, prevented, reportFocused, reports, manyCommands, manyMonths});
})();
"""
        url = "data:text/html;charset=utf-8," + quote("<html><body><script>" + script + "</script></body></html>")
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--dump-dom", url],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["actions"], ["command", "month:2026-03", "month:2026-02", "person", "absence-report", "custom:custom-1",
                                             "command", "error:Araç listesi değişti; aramayı yenileyin.",
                                             "error:Araç listesi değişti; aramayı yenileyin."])
        self.assertEqual(output["prevented"], [True, True, True, True, True, False, True, True])
        self.assertTrue(output["reportFocused"])
        self.assertEqual(len(output["reports"]), 11)
        self.assertEqual(len(set(output["reports"])), 11)
        self.assertIn("Ay sonu paketi (ZIP)", output["reports"])
        self.assertNotIn("Yedekler", output["reports"])
        self.assertEqual(output["manyCommands"], 25)
        self.assertEqual(output["manyMonths"], 12)


if __name__ == "__main__":
    unittest.main()
