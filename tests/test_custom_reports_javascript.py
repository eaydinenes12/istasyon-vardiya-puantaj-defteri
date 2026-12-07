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


class CustomReportJavascriptTests(unittest.TestCase):
    def test_save_run_and_delete_with_safe_rendering(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "insights.js").read_text(encoding="utf-8")
        start = source.index("async function openCustomReports(")
        end = source.index('\nif (typeof EXTRAS_MENU', start)
        app_source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        helpers = app_source[app_source.index("async function saveFormBlob("):
                             app_source.index("function openReportsDialog()")]
        script = """
let reports=[], sent=[], pending, downloads=[], downloadPath="", runPaths=[], delayedRun=null, releaseRun=null;
const escapeHtml=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const extrasActiveMonth=()=>"2026-10";
const extrasDialog=()=>{const dialog=document.createElement("dialog"); dialog.innerHTML='<div class="extras-body"></div>';
  document.body.append(dialog); return dialog;};
const showExtras=dialog=>dialog.setAttribute("open","");
const extrasRun=(button, action)=>{pending=action();};
const toast=()=>{};
window.confirm=()=>true;
window.showSaveFilePicker=async({suggestedName})=>({name:suggestedName,
  createWritable:async()=>({write:async()=>{downloads.push(suggestedName);},close:async()=>{}})});
const request=async(path,options)=>{
  if(options){
    const body=JSON.parse(options.body); sent.push(body);
    if(body.delete){reports=[]; return {};}
    if(body.update){const report={id:body.id,...body.update}; reports=[report]; return {report};}
    const report={id:"r1", ...body}; reports=[report]; return {report};
  }
  if(path==="/api/environment") return {desktop:false};
  if(path.includes("/xlsx?")) {downloadPath=path; return new Blob(["test"]);}
  if(path.includes("/run?")) {
    runPaths.push(path);
    if(delayedRun) await delayedRun;
    return {name:"Rapor <b>",month:"2026-10",fingerprint:"abc123",columns:["Personel","Saat"],
      rows:[["Kişi <script>",null],["Diğer",8]]};
  }
  return {reports,people:[{id:1,name:"Ada",active:true}],fields:[{id:"name",label:"Personel"},{id:"planned_hours",label:"Saat"}],
    count_codes:[{code:"Ü",label:"Ücretsiz izin · Ü"},{code:"R",label:"Raporlu · R"}]};
};
""" + helpers + source[start:end] + """
(async()=>{
  await openCustomReports();
  const form=document.querySelector("#custom-report-form");
  form.elements.name.value="Rapor";
  form.querySelector('[value="name"]').checked=true;
  form.querySelector('[value="planned_hours"]').checked=true;
  form.querySelector('input[name="count_codes"][value="R"]').checked=true;
  form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})); await pending;
  const selected=document.querySelector("#custom-report-choice").value;
  await openCustomReports("r1");
  const second=[...document.querySelectorAll("dialog")].at(-1);
  const selectedDirect=second.querySelector("#custom-report-choice").value;
  second.remove();
  let missingDirect="";
  try { await openCustomReports("missing"); } catch (error) { missingDirect=error.message; }
  const originalDialog=document.querySelector("dialog");
  originalDialog.id="custom-reports-dialog";
  let busyDirect="";
  try { await openCustomReports("r1"); } catch (error) { busyDirect=error.message; }
  originalDialog.removeAttribute("id");
  document.querySelector("[data-custom-run]").click(); await pending;
  const result=document.querySelector("#custom-report-result");
  const cells=[...result.querySelectorAll("td")].map(node=>node.textContent);
  const heading=result.querySelector("h3").textContent;
  const safe=!result.querySelector("script") && !result.querySelector("h3 b");
  const exportButton=document.querySelector("[data-custom-export]");
  const enabledAfterRun=!exportButton.disabled;
  exportButton.click(); await pending;
  const unfilteredDownload=downloadPath;
  const person=document.querySelector("#custom-report-person"), overtime=document.querySelector("#custom-report-min-overtime"),
    tasks=document.querySelector("#custom-report-open-tasks");
  person.value="1"; person.dispatchEvent(new Event("change"));
  overtime.value="0"; overtime.dispatchEvent(new Event("input"));
  tasks.checked=true; tasks.dispatchEvent(new Event("change"));
  const clearedAfterFilter=exportButton.disabled && !result.textContent;
  document.querySelector("[data-custom-run]").click(); await pending;
  exportButton.click(); await pending;
  const filteredDownload=downloadPath, filteredRun=runPaths.at(-1);
  const compare=document.querySelector("#custom-report-compare-month");
  compare.value="2026-09"; compare.dispatchEvent(new Event("change"));
  const clearedAfterCompare=exportButton.disabled && !result.textContent;
  document.querySelector("[data-custom-run]").click(); await pending;
  exportButton.click(); await pending;
  const compareDownload=downloadPath, compareRun=runPaths.at(-1);
  const code=document.querySelector('#custom-report-count-codes input[value="Ü"]');
  const otherCode=document.querySelector('#custom-report-count-codes input[value="R"]');
  code.checked=true; code.dispatchEvent(new Event("change"));
  otherCode.checked=true; otherCode.dispatchEvent(new Event("change"));
  const clearedAfterCode=exportButton.disabled && !result.textContent;
  document.querySelector("[data-custom-run]").click(); await pending;
  exportButton.click(); await pending;
  const codeDownload=downloadPath, codeRun=runPaths.at(-1);
  delayedRun=new Promise(resolve=>{releaseRun=resolve;});
  document.querySelector("[data-custom-run]").click();
  code.checked=false; code.dispatchEvent(new Event("change"));
  releaseRun(); await pending; delayedRun=null;
  const staleCodeIgnored=exportButton.disabled && !result.textContent;
  otherCode.checked=false; otherCode.dispatchEvent(new Event("change"));
  delayedRun=new Promise(resolve=>{releaseRun=resolve;});
  document.querySelector("[data-custom-run]").click();
  compare.value="2026-08"; compare.dispatchEvent(new Event("change"));
  releaseRun(); await pending; delayedRun=null;
  const staleCompareIgnored=exportButton.disabled && !result.textContent;
  compare.value=""; compare.dispatchEvent(new Event("change"));
  overtime.value="1"; overtime.dispatchEvent(new Event("input"));
  const disabledAfterFilterChange=exportButton.disabled && !result.textContent;
  delayedRun=new Promise(resolve=>{releaseRun=resolve;});
  document.querySelector("[data-custom-run]").click();
  tasks.checked=false; tasks.dispatchEvent(new Event("change"));
  releaseRun(); await pending; delayedRun=null;
  const staleFilterIgnored=exportButton.disabled && !result.textContent;
  person.value=""; overtime.value=""; tasks.checked=false;
  const month=document.querySelector("#custom-report-month");
  month.value="2026-11"; month.dispatchEvent(new Event("change"));
  const disabledAfterChange=exportButton.disabled && !result.textContent;
  month.value="2026-10";
  delayedRun=new Promise(resolve=>{releaseRun=resolve;});
  document.querySelector("[data-custom-run]").click();
  month.value="2026-11"; month.dispatchEvent(new Event("change"));
  releaseRun(); await pending; delayedRun=null;
  const staleRunIgnored=exportButton.disabled && !result.textContent;
  month.value="2026-10"; document.querySelector("[data-custom-run]").click(); await pending;
  document.querySelector("[data-custom-edit]").click(); await pending;
  const edit=document.querySelector("#custom-report-edit-form");
  const savedCodePreselected=edit.querySelector('input[name="count_codes"][value="R"]').checked;
  edit.elements.name.value="Güncel";
  edit.elements.active_only.checked=false;
  edit.querySelector('[value="planned_hours"]').checked=false;
  edit.querySelector('input[name="count_codes"][value="R"]').checked=false;
  edit.querySelector('input[name="count_codes"][value="Ü"]').checked=true;
  edit.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})); await pending;
  const updatedChoice=document.querySelector("#custom-report-choice").selectedOptions[0].textContent;
  const clearedAfterUpdate=!result.textContent;
  document.querySelector("[data-custom-delete]").click(); await pending;
  document.body.textContent=JSON.stringify({selected,selectedDirect,missingDirect,busyDirect,cells,heading,safe,sent,updatedChoice,savedCodePreselected,clearedAfterUpdate,cleared:!result.textContent,
    enabledAfterRun,disabledAfterChange,staleRunIgnored,downloads,unfilteredDownload,filteredDownload,filteredRun,
    clearedAfterFilter,disabledAfterFilterChange,staleFilterIgnored,clearedAfterCompare,staleCompareIgnored,compareRun,compareDownload,
    clearedAfterCode,staleCodeIgnored,codeRun,codeDownload});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "reports.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["selected"], "r1")
        self.assertEqual(output["selectedDirect"], "r1")
        self.assertIn("artık bulunamıyor", output["missingDirect"])
        self.assertIn("zaten açık", output["busyDirect"])
        self.assertEqual(output["cells"], ["Kişi <script>", "Puantaj kaydı yok", "Diğer", "8"])
        self.assertEqual(output["heading"], "Rapor <b> · 2026-10")
        self.assertTrue(output["safe"] and output["cleared"])
        self.assertEqual(output["updatedChoice"], "Güncel")
        self.assertTrue(output["savedCodePreselected"])
        self.assertTrue(output["clearedAfterUpdate"])
        self.assertTrue(output["enabledAfterRun"] and output["disabledAfterChange"] and output["staleRunIgnored"])
        self.assertTrue(output["clearedAfterFilter"] and output["disabledAfterFilterChange"] and output["staleFilterIgnored"])
        self.assertEqual(output["downloads"], ["OZEL_RAPOR_2026-10.xlsx"] * 4)
        self.assertIn("/api/custom-reports/xlsx?id=r1&month=2026-10&fingerprint=abc123", output["unfilteredDownload"])
        self.assertIn("person_id=1&min_overtime=0&open_tasks=1", output["filteredRun"])
        self.assertIn("person_id=1&min_overtime=0&open_tasks=1", output["filteredDownload"])
        self.assertTrue(output["clearedAfterCompare"] and output["staleCompareIgnored"])
        self.assertIn("compare_month=2026-09", output["compareRun"])
        self.assertIn("compare_month=2026-09", output["compareDownload"])
        self.assertTrue(output["clearedAfterCode"] and output["staleCodeIgnored"])
        self.assertIn("count_codes=%C3%9C&count_codes=R", output["codeRun"])
        self.assertIn("count_codes=%C3%9C&count_codes=R", output["codeDownload"])
        self.assertEqual(output["sent"], [
            {"name": "Rapor", "fields": ["name", "planned_hours"], "active_only": True, "count_codes": ["R"]},
            {"id": "r1", "expected": {"id": "r1", "name": "Rapor", "fields": ["name", "planned_hours"],
                                     "active_only": True, "count_codes": ["R"]},
             "update": {"name": "Güncel", "fields": ["name"], "active_only": False, "count_codes": ["Ü"]}},
            {"delete": "r1"},
        ])
