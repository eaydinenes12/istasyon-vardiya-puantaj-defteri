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


class PreferenceWindowJavascriptTests(unittest.TestCase):
    def test_manager_can_publish_revoke_and_safely_render_portal_announcements(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "access-services.js").read_text(encoding="utf-8")
        start = source.index("  async function links()")
        end = source.index("  async function reviews()", start)
        script = """
let announcements=[{id:1,id_text:"1",audience:"<scr"+"ipt>",title:"Duyuru <x>",message:"Satır <scr"+"ipt>",created_at:1900000000,
  expires_at:2000000000,revoked_at:null}], calls=[], confirms=[];
const e=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const request=async(path)=>{
  if(path==="/api/access/portal-links") return {links:[]};
  if(path==="/api/access/device-sessions") return {sessions:[]};
  if(path==="/api/access/announcements") return {announcements};
  throw new Error(path);
};
const call=async(path,method,payload)=>{
  calls.push({path,method,payload});
  if(path==="/api/access/announcements"){
    announcements=[{id:2,id_text:"2",audience:"Tüm aktif personel",title:payload.title,message:payload.message,
      created_at:1900000000,expires_at:2000000000,revoked_at:null},...announcements];
    return {id:2,expires_at:2000000000};
  }
  if(path==="/api/access/announcements/revoke") announcements=announcements.map(item=>
    item.id_text===payload.id?{...item,revoked_at:1900000000}:item);
  return {origins:[],path:"/employee-portal/token"};
};
const extrasPeopleOptions=()=>'<option value="1">Ali</option>';
const buttonStyle="";
const extrasDialog=()=>{const dialog=document.createElement("dialog"), body=document.createElement("div");
  body.className="extras-body";dialog.append(body);document.body.append(dialog);return dialog};
const showExtras=()=>{};
const dialog=(id,title,description)=>{
  const box=extrasDialog(id,title,description), body=box.querySelector(".extras-body");
  body.innerHTML='<p role="status">Yükleniyor…</p>';showExtras(box);return body;
};
const fail=(body,error)=>{body.querySelector("[data-error]").textContent=error.message};
const confirm=message=>{confirms.push(message);return true};
""" + source[start:end] + """
(async()=>{
  await links();
  const body=document.body.lastElementChild.querySelector(".extras-body");
  const form=body.querySelector("[data-announcement-form]");
  form.elements.employee_id.value="all"; form.elements.namedItem("title").value="Genel <bilgi>";
  form.elements.namedItem("message").value="İlk satır\\nİkinci <scr"+"ipt>"; form.elements.days.value="7";
  form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}));
  await new Promise(resolve=>setTimeout(resolve,20));
  const safe=!body.querySelector("[data-announcements] scr"+"ipt") &&
    body.querySelector("[data-announcements]").textContent.includes("Duyuru <x>");
  body.querySelector('[data-announcement-revoke="2"]').click();
  await new Promise(resolve=>setTimeout(resolve,20));
  document.body.textContent=JSON.stringify({calls,confirms,safe,remaining:announcements.map(item=>item.id)});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "portal-announcements.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--virtual-time-budget=3000", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0])
        self.assertTrue(rendered.startswith("{"), result.stdout + result.stderr)
        output = json.loads(rendered)
        self.assertTrue(output["safe"])
        self.assertEqual(output["remaining"], [2, 1])
        self.assertEqual(output["calls"], [
            {"path": "/api/access/announcements", "method": "POST",
             "payload": {"employee_id": None, "title": "Genel <bilgi>",
                         "message": "İlk satır\nİkinci <script>", "days": 7}},
            {"path": "/api/access/announcements/revoke", "method": "POST", "payload": {"id": "2"}},
        ])
        self.assertEqual(len(output["confirms"]), 2)

    def test_period_review_preview_publish_decision_and_stale_preview(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "access-services.js").read_text(encoding="utf-8")
        start = source.index("  async function periodReviews()")
        end = source.index("  EXTRAS_MENU.push", start)
        script = """
let publications=[], sent=[], delayed=null, release=null;
const e=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const fail=(body,error)=>{body.querySelector("[data-error]").textContent=error.message};
const dialog=()=>{const body=document.createElement("div"); document.body.append(body); return body};
const extrasActiveMonth=()=>"2026-10";
window.confirm=()=>true;
const request=async(path)=>{
  if(path.includes("/preview?")){
    if(delayed) await delayed;
    return {month:"2026-10",fingerprint:"abc",people:[{id:1,name:"Kişi <script>",
      planned_hours:8,overtime_hours:0,codes:{"2026-10-12":"X"}}]};
  }
  return {publications};
};
const call=async(path,method,payload)=>{
  sent.push({path,payload});
  if(path.endsWith("/publish")) publications=[{id:"id1",month:"2026-10",published_at:"2026-10-01",
    actor:"Admin",people:[{id:1,name:"Kişi <script>",response:{kind:"object",reason:"Kod hatalı",at:"2026-10-02"},decision:null}]}];
  if(path.endsWith("/decision")) publications[0].people[0].decision={kind:payload.kind,note:payload.note,actor:"Admin",at:"2026-10-03"};
};
""" + source[start:end] + """
(async()=>{
  await periodReviews();
  const body=document.body.lastElementChild, form=body.querySelector("[data-preview]");
  const input=form.elements.month, box=body.querySelector("[data-preview-result]");
  delayed=new Promise(resolve=>{release=resolve;});
  form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}));
  input.value="2026-11"; input.dispatchEvent(new Event("change"));
  release(); await new Promise(resolve=>setTimeout(resolve,10)); delayed=null;
  const staleIgnored=!box.textContent;
  input.value="2026-10"; form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}));
  await new Promise(resolve=>setTimeout(resolve,10));
  const safe=!box.querySelector("script") && box.textContent.includes("Kişi <script>");
  box.querySelector("[data-publish]").click(); await new Promise(resolve=>setTimeout(resolve,10));
  const decision=body.querySelector("[data-decision]"); decision.elements.note.value="Ayrıca incelenecek";
  decision.requestSubmit(decision.querySelector('[value="accepted"]'));
  await new Promise(resolve=>setTimeout(resolve,10));
  document.body.textContent=JSON.stringify({staleIgnored,safe,sent,text:body.textContent});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "period-review.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--virtual-time-budget=3000", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertTrue(output["staleIgnored"] and output["safe"])
        self.assertEqual(output["sent"], [
            {"path": "/api/attendance-period-reviews/publish",
             "payload": {"month": "2026-10", "fingerprint": "abc"}},
            {"path": "/api/attendance-period-reviews/decision",
             "payload": {"id": "id1", "employee_id": 1, "kind": "accepted", "note": "Ayrıca incelenecek"}},
        ])
        self.assertIn("Yönetici: Kabul", output["text"])

    def test_collection_controls_and_late_request_rendering(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "access-services.js").read_text(encoding="utf-8")
        start = source.index("  async function reviews()")
        end = source.index("  async function notifications()", start)
        script = """
let canOpen=true, opened=false, sent=null;
const e=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const buttonStyle="";
const fail=(body,error)=>{body.querySelector("[data-error]").textContent=error.message};
const dialog=()=>{const body=document.createElement("div"); document.body.append(body); return body};
const request=async(path)=>path.endsWith("/requests") ? {requests:[{
  id:1,name:"Kişi <script>",kind:"preference",start_date:"2026-01-05",end_date:"2026-01-05",
  details:"geç",status:"pending",preference_collection:"late"
}]} : {can_open:canOpen,windows:opened?[{week:"2026-01-05",deadline:1767430800,closed:false,
  submissions:[{name:"Kişi <script>",kind:"preference",start_date:"2026-01-05",end_date:"2026-01-05",details:"Sabah"}]}]:[]};
const call=async(path,method,payload)=>{sent={path,method,payload}; opened=true; return {}};
""" + source[start:end] + """
(async()=>{
  await reviews();
  const body=document.body.lastElementChild;
  const form=body.querySelector("[data-preference-window]");
  form.elements.week.value="2026-01-05";
  form.elements.deadline.value="2026-01-03T09:00";
  form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}));
  await new Promise(resolve=>setTimeout(resolve,20));
  const after={sent, text:body.textContent, reset:!form.elements.week.value,
               safe:!body.querySelector("script")};
  canOpen=false; await reviews();
  after.viewerHasForm=!!document.body.lastElementChild.querySelector("[data-preference-window]");
  document.body.textContent=JSON.stringify(after);
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "preference-window.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--virtual-time-budget=3000", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["sent"]["path"], "/api/access/preference-windows")
        self.assertEqual(output["sent"]["payload"]["week"], "2026-01-05")
        self.assertTrue(output["sent"]["payload"]["deadline"].endswith("Z"))
        self.assertIn("Son tarih sonrası değişiklik talebi", output["text"])
        self.assertIn("Kişi <script>", output["text"])
        self.assertTrue(output["safe"] and output["reset"])
        self.assertFalse(output["viewerHasForm"])
