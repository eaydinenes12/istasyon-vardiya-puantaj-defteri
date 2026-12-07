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


class UpdateJavascriptTests(unittest.TestCase):
    def test_schema_preview_is_visible_and_escapes_schema_names(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome or Edge is required")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        start = source.index("async function openUpdate()")
        end = source.index("\n/* ---------- Bölümler ve satırlar ---------- */", start)
        script = """
let pending;
let previewAvailable=true;
let previewOptions;
const state={scheduleDirty:false,attendanceDirty:false};
const escapeHtml=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;")
  .replaceAll(">","&gt;").replaceAll('"',"&quot;").replaceAll("'","&#39;");
const extrasDialog=(id)=>{const dialog=document.createElement("dialog"); dialog.id=id;
  dialog.innerHTML='<div class="extras-body"></div>'; document.body.append(dialog); return dialog;};
const showExtras=dialog=>dialog.setAttribute("open","");
const extrasRun=(button,action)=>{button.disabled=true; pending=(async()=>{try{await action();}
  finally{button.disabled=false;}})(); return pending;};
const toast=()=>{};
window.confirm=()=>true;
const request=async(path,options)=>{
  if(path==="/api/update") return {supported:true,available:true,folder:"C:\\\\updates",
    current:{path:"C:\\\\app\\\\VardiyaPuantaj.exe",modified:"2026-12-06",size:39000000},
    candidate:{path:"C:\\\\updates\\\\VardiyaPuantaj.exe",modified:"2026-12-06",size:39010000},
    schema_compatibility:{compatible:true,preview_available:previewAvailable}};
  if(path==="/api/update/preview") { previewOptions=options; return {database_schema:2,target_schema:10,
    added_tables:["<img src=x onerror=alert(1)>"],
    added_columns:[{table:"employees",columns:["new_field"]}],
    changed_columns:[],added_objects:[{type:"index",name:"idx_name",table:"employees"}],
    changed_objects:[],tables_not_in_target:[],columns_not_in_target:[],read_only:true,
    notice:"Satır içeriği okunmadı."}; }
  return {};
};
""" + source[start:end] + """
(async()=>{
  await openUpdate();
  const previewButton=document.querySelector("#update-preview");
  const enabled=!previewButton.disabled;
  previewButton.click(); await pending;
  const result=document.querySelector("#update-preview-result");
  const first={enabled,previewOnly:previewOptions.vpPreview,heading:result.querySelector("h3").textContent,text:result.textContent,
    safe:!result.querySelector("img"),applyEnabled:!document.querySelector("#update-apply").disabled};
  document.querySelector("#update-dialog").remove();
  previewAvailable=false;
  await openUpdate();
  const disabled=document.querySelector("#update-preview").disabled;
  const unavailableCopy=document.querySelector("#update-dialog .dialog-help").textContent;
  document.body.textContent=JSON.stringify({...first,disabled,unavailableCopy});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "update.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertTrue(output["enabled"] and output["applyEnabled"] and output["safe"])
        self.assertTrue(output["previewOnly"])
        self.assertTrue(output["disabled"])
        self.assertEqual(output["heading"], "Şema 2 → 10")
        self.assertIn("<img src=x onerror=alert(1)>", output["text"])
        self.assertIn("new_field", output["text"])
        self.assertIn("Satır içeriği okunmadı.", output["text"])
        self.assertIn("envanteri içermiyor", output["unavailableCopy"])


if __name__ == "__main__":
    unittest.main()
