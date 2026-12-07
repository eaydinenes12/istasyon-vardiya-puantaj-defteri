import json
import os
import subprocess
import tempfile
import unittest
from html import unescape
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BROWSERS = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
]


class AlertJavascriptTests(unittest.TestCase):
    def test_severity_is_visible_without_relying_on_color(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "alerts.js").read_text(encoding="utf-8")
        start = source.index("function alertItemRow(")
        end = source.index("\nfunction alertsRenderCenter", start)
        script = """
const ALERT_SEVERITY={error:"Hata",warning:"Uyarı",info:"Bilgi"};
const ALERT_SCOPES={once:"Bu seferlik"};
const escapeHtml=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
""" + source[start:end] + """
const records=["error","warning","info","unknown"].map(severity=>({
  severity,name:"Kişi",date:"2026-10-10",message:"Açıklama"
}));
document.body.innerHTML="<ul>"+records.map(alertItemRow).join("")+"</ul>";
document.body.textContent=JSON.stringify([...document.querySelectorAll(".alert-item")].map(node=>({
  label:node.querySelector(".alert-text strong").textContent,
  symbol:node.querySelector(".alert-symbol").textContent,
  hidden:node.querySelector(".alert-symbol").getAttribute("aria-hidden"),
  text:node.querySelector(".alert-text").textContent
})));
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "alerts.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual([row["label"] for row in rows], ["Hata", "Uyarı", "Bilgi", "Bilinmeyen önem"])
        self.assertEqual([row["symbol"] for row in rows], ["!", "▲", "i", "?"])
        self.assertTrue(all(row["hidden"] == "true" and "Açıklama" in row["text"] for row in rows))

    def test_alert_filter_announces_the_updated_result_count(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "alerts.js").read_text(encoding="utf-8")
        start = source.index("function alertItemRow(")
        render_start = source.index("\nfunction alertsRenderCenter", start)
        end = source.index("\nfunction openAlertCenter", render_start)
        script = """
const ALERTS={filter:"all",month:"2026-10",report:{
  items:[{severity:"warning",type:"preference",name:"Kişi",date:"2026-10-10",
    message:"Saat aralığı"}],
  counts:{error:0,warning:1,info:0},ignored:0
}};
const ALERT_SEVERITY={error:"Hata",warning:"Uyarı",info:"Bilgi"};
const ALERT_SCOPES={once:"Bu seferlik",person:"Bu kişi için",type:"Bu türü kapat"};
const state={attendance:null,attendanceMonth:""};
const escapeHtml=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const extrasMonthLabel=()=> "Ekim 2026";
const alertStatus=()=>["ok","Hazır"];
const alertTypeLabel=()=> "Personel tercihi / müsaitlik";
const attendanceScheduleMismatches=()=>[];
const extrasRun=()=>{};
const alertsRefresh=()=>{};
const openWarningRules=()=>Promise.resolve();
const toast=()=>{};
const alertsRevertToPlan=()=>{};
""" + source[start:end] + """
const dialog=document.createElement("dialog");
dialog.innerHTML='<div class="extras-body"></div>';
document.body.append(dialog);
alertsRenderCenter(dialog);
const before=dialog.querySelector('[role="status"]').textContent;
dialog.querySelector('[data-alert-filter="error"]').click();
const status=dialog.querySelector('[role="status"]');
document.body.textContent=JSON.stringify({
  before, after:status.textContent, live:status.getAttribute("aria-live"),
  atomic:status.getAttribute("aria-atomic")
});
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "alerts.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(status["before"], "1 uyarı gösteriliyor: Tüm önem düzeyleri")
        self.assertEqual(status["after"], "0 uyarı gösteriliyor: Hata")
        self.assertEqual((status["live"], status["atomic"]), ("polite", "true"))
