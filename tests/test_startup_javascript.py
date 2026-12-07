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


class StartupJavascriptTests(unittest.TestCase):
    def test_startup_reports_partial_and_bridge_errors_without_aborting(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        start = source.index("function reportStartupInitialization(outcome)")
        end = source.index("\nstart().catch(", start)
        features = (ROOT / "web" / "features.js").read_text(encoding="utf-8")
        feature_start = features.index("async function openTechnicalErrors()")
        feature_end = features.index("/* ---------- Yenilikler", feature_start)
        script = """
async function scenario(options) {
  const outcomes = [], errors = [];
  let ready;
  const console = { warn() {}, error(...args) { errors.push(args[0]); } };
  const report = (outcome) => { if (options.bridgeError) throw Error("bridge"); outcomes.push(outcome); return true; };
  const window = {
    pywebview: options.delayed ? undefined : { api: { report_startup_initialization: report } },
    addEventListener(name, callback) { ready = callback; },
  };
  const document = { dispatchEvent() {} };
  const state = {};
  const el = (selector) => selector === "#app-loader" ? null : { value: "", disabled: false };
  const toast = () => {};
  const registerImportEvents = () => { if (options.initError) throw Error("init"); };
  const installFormatToolbars = () => {};
  const installTableTemplatePage = () => {};
  const registerEvents = () => {};
  const setupCompactRibbon = () => {};
  const request = async (path) => {
    if (path === "/api/ui-settings" && options.settingsError) throw Error("settings");
    if (path === "/api/ui-settings") return { settings: {} };
    if (path === "/api/schedule-validation-settings") return { minimum_rest_hours: 8 };
    return {};
  };
  const loadScheduleSections = async () => {};
  const loadPeople = async () => {};
  const loadQuickEntries = async () => {};
  const loadScheduleTemplates = async () => {};
  const renderScheduleValidationStatus = () => {};
  const loadSchedule = async () => options.cancelSchedule ? false : undefined;
""" + source[start:end] + """
  await start();
  if (options.delayed) {
    window.pywebview = { api: { report_startup_initialization: report } };
    ready();
    ready();
  }
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  return { outcomes, errors };
}
async function diagnostics() {
  const body = {};
  const extrasDialog = () => ({ querySelector: () => body });
  const showExtras = () => {};
  const escapeHtml = (value) => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const request = async () => ({events: [], startup: [
    {at:"old", version:"1", total_ms:12, stages_ms:{}},
    {at:"ok", version:"1", total_ms:13, stages_ms:{}, initialization:{outcome:"complete", total_ms:42}},
    {at:"partial", version:"1", total_ms:14, stages_ms:{}, initialization:{outcome:"partial", total_ms:43}},
    {at:"bad", version:"1", total_ms:15, stages_ms:{}, initialization:{outcome:"<bad>", total_ms:-1}},
  ]});
""" + features[feature_start:feature_end] + """
  await openTechnicalErrors();
  return body.innerHTML;
}
(async () => {
  const results = [];
  for (const options of [{}, {settingsError:true}, {cancelSchedule:true},
                         {initError:true}, {delayed:true}, {bridgeError:true}]) {
    results.push(await scenario(options));
  }
  document.body.textContent = JSON.stringify({results, diagnostics: await diagnostics()});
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
        results = output["results"]
        self.assertEqual([item["outcomes"] for item in results],
                         [["complete"], ["partial"], ["partial"], ["partial"], ["complete"], []])
        self.assertIn("Arayüz başlangıç ölçümü kaydedilemedi", results[-1]["errors"][0])
        self.assertIn("42 ms · Ana akış tamamlandı", output["diagnostics"])
        self.assertIn("43 ms · Ana akış eksik", output["diagnostics"])
        self.assertEqual(output["diagnostics"].count("Ölçüm yok"), 2)


if __name__ == "__main__":
    unittest.main()
