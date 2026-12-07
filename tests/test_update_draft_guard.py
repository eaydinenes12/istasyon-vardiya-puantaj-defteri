import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]


class UpdateDraftGuardTests(unittest.TestCase):
    def test_update_and_rollback_refuse_all_unsaved_drafts(self):
        extras = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        features_source = (ROOT / "web" / "features.js").read_text(encoding="utf-8")
        update = extras[extras.index("function blockUpdateWithUnsavedChanges()"):
                        extras.index("\n/* ---------- Bölümler ve satırlar ---------- */",
                                     extras.index("function blockUpdateWithUnsavedChanges()"))]
        health = features_source[features_source.index("function healthLevelLabel("):
                                 features_source.index("\nfunction updateHealthBadge(")]
        script = """
let pending, confirmationCount=0, confirmResult=true, posts=[], notices=[];
const state={scheduleDirty:false,attendanceDirty:false,neighborDirty:new Set()};
const features={health:null};
const escapeHtml=value=>String(value);
const extrasDialog=id=>{const dialog=document.createElement("dialog");dialog.id=id;
  dialog.innerHTML='<div class="extras-body"></div>';document.body.append(dialog);return dialog;};
const showExtras=dialog=>dialog.setAttribute("open","");
const extrasRun=(button,action)=>{button.disabled=true;pending=(async()=>{try{await action();}
  finally{button.disabled=false;}})();return pending;};
const toast=(text,error)=>notices.push({text,error});
window.confirm=()=>{confirmationCount++;return confirmResult;};
const request=async(path,options)=>{
  if(path==="/api/update")return {supported:true,available:true,folder:"test",
    current:{path:"current",modified:"now",size:1},candidate:{path:"candidate",modified:"now",size:1},
    schema_compatibility:{compatible:true,preview_available:false}};
  if(path==="/api/health")return {status:"ok",people:0,size_bytes:1,issues:[],integrations:[],
    rollback_available:true,rollback_compatibility:{compatible:true}};
  posts.push({path,method:options.method});return {};
};
""" + update + "\n" + health + """
globalThis.exercise=async(kind,dirty,approved)=>{
  document.body.innerHTML="";posts=[];notices=[];confirmationCount=0;pending=null;
  state.scheduleDirty=dirty==="schedule";state.attendanceDirty=dirty==="attendance";
  state.neighborDirty=new Set(dirty==="neighbor"?["2026-11"]:[]);
  confirmResult=approved;
  if(kind==="update")await openUpdate();else await openHealth();
  document.querySelector(kind==="update"?"#update-apply":"#health-rollback").click();
  if(pending)await pending;
  return {posts,notices,confirmationCount};
};
"""
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
            try:
                page = browser.new_page()
                page.set_content("<html><body></body></html>")
                page.add_script_tag(content=script)
                for kind in ("update", "rollback"):
                    for dirty in ("schedule", "attendance", "neighbor"):
                        with self.subTest(kind=kind, dirty=dirty):
                            result = page.evaluate("([kind,dirty])=>exercise(kind,dirty,true)", [kind, dirty])
                            self.assertEqual(result["posts"], [])
                            self.assertEqual(result["confirmationCount"], 0)
                            self.assertTrue(result["notices"][0]["error"])
                    cancelled = page.evaluate("(kind)=>exercise(kind,'',false)", kind)
                    self.assertEqual(cancelled["confirmationCount"], 1)
                    self.assertEqual(cancelled["posts"], [])
                    accepted = page.evaluate("(kind)=>exercise(kind,'',true)", kind)
                    self.assertEqual(accepted["confirmationCount"], 1)
                    self.assertEqual(accepted["posts"], [{
                        "path": "/api/update/apply" if kind == "update" else "/api/update/rollback",
                        "method": "POST",
                    }])
            finally:
                browser.close()
