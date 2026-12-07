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


class DutyJavascriptTests(unittest.TestCase):
    def test_checklist_template_selection_and_draft_protection(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "insights.js").read_text(encoding="utf-8")
        start = source.index("function dutyMinutes(text)")
        end = source.index('\nif (typeof EXTRAS_MENU', start)
        script = """
let submitted=[], pending, messages=[];
const setInterval=()=>1, clearInterval=()=>{};
const filterMemoryGet=()=>"", filterMemorySet=()=>{};
const escapeHtml=value=>String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const extrasDialog=()=>{const dialog=document.createElement("dialog"); dialog.innerHTML='<div class="extras-body"></div>';
  document.body.append(dialog); return dialog;};
const showExtras=dialog=>dialog.setAttribute("open","");
const extrasRun=(button, action)=>{pending=action();};
const toast=message=>messages.push(message);
window.confirm=()=>true;
const request=async(path,options)=>{
  if(options){submitted.push({path,body:JSON.parse(options.body)}); return {};}
  return {sections:[],available_sections:["MARKET"],off:[],category:"",assignees:[{id:1,name:"Ada"}],
    shift_choices:[],notes:[],checklist_templates:[{id:"abc",name:"Kasa <kontrol>",steps:["A","B"]}]};
};
""" + source[start:end] + """
(async()=>{
  await openDutyBoard("2026-10-10");
  let form=document.querySelector("#duty-note-form");
  form.elements.kind.value="task"; form.elements.kind.dispatchEvent(new Event("change",{bubbles:true}));
  form.elements.checklist.value="Elle girilen";
  form.elements.template_id.value="abc"; form.elements.template_id.dispatchEvent(new Event("change",{bubbles:true}));
  const selected=[form.elements.checklist.value,form.elements.checklist.readOnly];
  form.elements.template_id.value=""; form.elements.template_id.dispatchEvent(new Event("change",{bubbles:true}));
  const restored=[form.elements.checklist.value,form.elements.checklist.readOnly];
  document.querySelector("[data-template-delete]").click();
  const protectedDraft=submitted.length===0 && messages.length===1 && form.elements.checklist.value==="Elle girilen";
  form.elements.template_id.value="abc"; form.elements.template_id.dispatchEvent(new Event("change",{bubbles:true}));
  form.elements.section.value="MARKET"; form.elements.shift.value="Sabah"; form.elements.assignee_id.value="1";
  form.elements.due_date.value="2026-10-10"; form.elements.text.value="Görev";
  const templateForm=document.querySelector("#duty-template-form");
  templateForm.elements.name.value="Yeni"; templateForm.elements.steps.value="Adım";
  form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})); await pending;
  const restoredTemplate=document.querySelector("#duty-template-form");
  const templateDraftPreserved=restoredTemplate.elements.name.value==="Yeni" && restoredTemplate.elements.steps.value==="Adım";
  restoredTemplate.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})); await pending;
  const clearedTemplate=document.querySelector("#duty-template-form");
  const templateDraftCleared=!clearedTemplate.elements.name.value && !clearedTemplate.elements.steps.value;
  const option=document.querySelector('[name="template_id"] option[value="abc"]');
  const escaped=option.textContent==="Kasa <kontrol>" && !option.querySelector("kontrol");
  document.body.textContent=JSON.stringify({selected,restored,protectedDraft,templateDraftPreserved,templateDraftCleared,escaped,submitted});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "duty-template.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["selected"], ["A\nB", True])
        self.assertEqual(output["restored"], ["Elle girilen", False])
        self.assertTrue(output["protectedDraft"])
        self.assertTrue(output["templateDraftPreserved"])
        self.assertTrue(output["templateDraftCleared"])
        self.assertTrue(output["escaped"])
        self.assertEqual(output["submitted"][0]["body"]["template_id"], "abc")
        self.assertNotIn("checklist", output["submitted"][0]["body"])
        self.assertEqual(output["submitted"][1]["body"], {"name": "Yeni", "steps": ["Adım"]})

    def test_task_form_fits_desktop_and_narrow_viewports(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        css = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
        html = """<html><head><style>""" + css + """</style></head>
<body><form class="duty-note-form">
<select name="kind"><option>Bilgi notu</option></select>
<select name="section"><option>Bölüm seçin</option></select>
<select name="shift_choice"><option>2026-09-30 · ÇOK UZUN BÖLÜM ADI · Çok uzun personel adı · 22:00–06:00</option></select><input name="shift"><select name="assignee_id"><option>Sorumlu seçin</option></select>
<input type="date" name="due_date"><input name="text">
<label class="duty-checklist-input">Şablon<select name="template_id"><option>ÇOK UZUN BİR GÖREV KONTROL ŞABLONU ADI VE AÇIKLAMASI</option></select></label>
<label class="duty-checklist-input">Kontrol adımları<textarea name="checklist"></textarea></label>
<label class="duty-checklist-input">Tekrar<select name="repeat"><option>Her hafta</option></select></label>
<label class="duty-checklist-input">Tekrar bitiş tarihi<input type="date" name="repeat_until"></label>
<button type="submit">Görev ekle</button></form>
<script>
const form = document.querySelector("form"), controls = [...form.children, form.elements.template_id, form.elements.repeat, form.elements.repeat_until];
const bounds = controls.map((node) => {
  const rect = node.getBoundingClientRect(); return {left:rect.left, right:rect.right, top:rect.top};
});
document.body.textContent = JSON.stringify({width:innerWidth, bounds});
</script></body></html>"""
        for width in (500, 1200):
            with self.subTest(width=width), tempfile.TemporaryDirectory() as temporary:
                page = Path(temporary) / "duty.html"
                page.write_text(html, encoding="utf-8")
                result = subprocess.run(
                    [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                     "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                     "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                     f"--window-size={width},900", "--dump-dom", page.as_uri()],
                    capture_output=True, text=True, encoding="utf-8", timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
                bounds = output["bounds"]
                self.assertTrue(all(0 <= item["left"] < item["right"] <= output["width"] for item in bounds))
                if width == 500:
                    self.assertLess(bounds[0]["top"], bounds[1]["top"])
                else:
                    self.assertEqual(bounds[0]["top"], bounds[1]["top"])

    def test_explicit_tasks_require_fields_and_submit_with_kind(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "insights.js").read_text(encoding="utf-8")
        start = source.index("function dutyMinutes(text)")
        end = source.index('\nif (typeof EXTRAS_MENU', start)
        script = """
let submitted = [], pending;
const setInterval = () => 1, clearInterval = () => {};
const filterMemoryGet = () => "";
const filterMemorySet = () => {};
const escapeHtml = (value) => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const extrasDialog = () => {
  const dialog = document.createElement("dialog");
  dialog.innerHTML = '<div class="extras-body"></div>';
  document.body.append(dialog);
  return dialog;
};
const showExtras = (dialog) => dialog.setAttribute("open", "");
const extrasRun = (button, action) => { pending = action(); };
const toast = () => {};
const request = async (path, options) => {
  if (options) { submitted.push(JSON.parse(options.body)); return {}; }
  return {sections:[], available_sections:["MARKET"], off:[], category:"", assignees:[{id:1,name:"Ayşe"}],
    shift_choices:[{row_id:"row-1",employee_id:1,section:"MARKET",name:"Ayşe",date:"2026-10-10",start:"08:00",end:"16:00"}],
    notes:[{id:"old",text:"Eski not",status:"open"},{id:"task",date:"2026-10-09",text:"Yeni iş",kind:"task",status:"open",
      shift_link:{row_id:"old",employee_id:1,start:"22:00",end:"06:00",date:"2026-10-08"},shift_link_current:false}]};
};
""" + source[start:end] + """
(async () => {
  await openDutyBoard("2026-10-10");
  const form = document.querySelector("#duty-note-form");
  const kind = form.elements.kind, fields = ["section","shift","assignee_id","due_date"];
  const initial = fields.map((name) => form.elements[name].required);
  const initiallyHidden = form.elements.shift_choice.hidden;
  kind.value = "task";
  kind.dispatchEvent(new Event("change", {bubbles:true}));
  const required = fields.map((name) => form.elements[name].required);
  const taskVisible = !form.elements.shift_choice.hidden;
  const button = form.querySelector("button[type=submit]").textContent;
  kind.value = "note";
  kind.dispatchEvent(new Event("change", {bubbles:true}));
  const optionalAgain = fields.map((name) => form.elements[name].required);
  kind.value = "task";
  kind.dispatchEvent(new Event("change", {bubbles:true}));
  form.elements.shift_choice.value = "1";
  form.elements.shift_choice.dispatchEvent(new Event("change", {bubbles:true}));
  form.elements.assignee_id.value = "1";
  form.elements.due_date.value = "2026-10-11";
  form.elements.text.value = "Sayım";
  const labels = document.querySelector(".duty-note-list").textContent;
  form.dispatchEvent(new Event("submit", {bubbles:true, cancelable:true}));
  await pending;
  document.body.textContent = JSON.stringify({initial, required, optionalAgain, initiallyHidden, taskVisible, button, labels, submitted});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "duty-form.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["initial"], [False] * 4)
        self.assertEqual(output["required"], [True] * 4)
        self.assertEqual(output["optionalAgain"], [False] * 4)
        self.assertTrue(output["initiallyHidden"])
        self.assertTrue(output["taskVisible"])
        self.assertEqual(output["button"], "Görev ekle")
        self.assertIn("Not", output["labels"])
        self.assertIn("Görev", output["labels"])
        self.assertIn("Bağlı vardiya değişmiş veya kaldırılmış", output["labels"])
        self.assertIn("Vardiya başlangıç günü: 2026-10-08", output["labels"])
        self.assertIn("Bağlanan saatler: 22:00–06:00", output["labels"])
        self.assertEqual(output["submitted"], [{
            "date": "2026-10-10", "kind": "task", "section": "MARKET", "shift": "08:00–16:00",
            "text": "Sayım", "assignee_id": 1, "due_date": "2026-10-11",
            "shift_link": {"row_id": "row-1", "employee_id": 1, "start": "08:00", "end": "16:00", "date": "2026-10-10"},
        }])

    def test_checklist_form_and_receipt_controls_use_explicit_operations(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "insights.js").read_text(encoding="utf-8")
        start = source.index("function dutyMinutes(text)")
        end = source.index('\nif (typeof EXTRAS_MENU', start)
        script = """
let submitted = [], pending;
const note = {id:"task",date:"2026-10-10",text:"Devir",kind:"task",status:"claimed",done:false,
  checklist:[{text:"Kasa <kontrolü>",checked:false}]};
const setInterval = () => 1, clearInterval = () => {};
const filterMemoryGet = () => "", filterMemorySet = () => {};
const escapeHtml = value => String(value).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const extrasDialog = () => { const dialog=document.createElement("dialog"); dialog.innerHTML='<div class="extras-body"></div>';
  document.body.append(dialog); return dialog; };
const showExtras = dialog => dialog.setAttribute("open","");
const extrasRun = (button,action) => { pending=action(); };
const toast = () => {};
window.confirm = () => true;
const request = async (path,options) => {
  if (options) {
    const body=JSON.parse(options.body); submitted.push(body);
    if ("checklist_index" in body) { note.checklist[body.checklist_index].checked=body.checked; delete note.received_by; delete note.received_at; }
    if (body.receive) { note.received_by="Yönetici"; note.received_at="2026-10-10T09:00:00+00:00"; }
    return {};
  }
  return {sections:[],available_sections:["MARKET"],off:[],category:"",assignees:[{id:1,name:"Ada"}],
    shift_choices:[],notes:[note]};
};
""" + source[start:end] + """
(async () => {
  await openDutyBoard("2026-10-10");
  let form=document.querySelector("#duty-note-form");
  const hiddenInitially=form.elements.checklist.closest("label").hidden;
  form.elements.kind.value="task"; form.elements.kind.dispatchEvent(new Event("change",{bubbles:true}));
  const visibleForTask=!form.elements.checklist.closest("label").hidden;
  form.elements.section.value="MARKET"; form.elements.shift.value="Sabah"; form.elements.assignee_id.value="1";
  form.elements.due_date.value="2026-10-10"; form.elements.text.value="Görev";
  form.elements.checklist.value="Birinci\\n İkinci ";
  form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true})); await pending;
  const disabledBefore=document.querySelector("[data-note-receive]").disabled;
  const completionDisabled=document.querySelector('[data-note-transition="completed"]').disabled;
  const safeText=document.querySelector(".duty-checklist").textContent;
  let checkbox=document.querySelector("[data-check-note]"); checkbox.checked=true;
  checkbox.dispatchEvent(new Event("change",{bubbles:true})); await pending;
  const enabledAfter=!document.querySelector("[data-note-receive]").disabled;
  document.querySelector("[data-note-receive]").click(); await pending;
  const receiptShown=document.querySelector(".duty-note").textContent.includes("Teslim teyidi veren oturum: Yönetici");
  const completionEnabled=!document.querySelector('[data-note-transition="completed"]').disabled;
  checkbox=document.querySelector("[data-check-note]"); checkbox.checked=false;
  checkbox.dispatchEvent(new Event("change",{bubbles:true})); await pending;
  const receiptCleared=!document.querySelector(".duty-note").textContent.includes("Teslim teyidi veren oturum");
  const disabledAgain=document.querySelector("[data-note-receive]").disabled;
  document.body.textContent=JSON.stringify({hiddenInitially,visibleForTask,disabledBefore,enabledAfter,
    receiptShown,receiptCleared,disabledAgain,completionDisabled,completionEnabled,safeText,submitted});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "duty-checklist.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        for field in ("hiddenInitially", "visibleForTask", "disabledBefore", "enabledAfter", "receiptShown",
                      "receiptCleared", "disabledAgain", "completionDisabled", "completionEnabled"):
            self.assertTrue(output[field], field)
        self.assertIn("Kasa <kontrolü>", output["safeText"])
        self.assertEqual(output["submitted"][0]["checklist"], ["Birinci", "İkinci"])
        self.assertEqual(output["submitted"][1:], [
            {"id": "task", "checklist_index": 0, "checked": True, "expected_checked": False},
            {"id": "task", "receive": True},
            {"id": "task", "checklist_index": 0, "checked": False, "expected_checked": True},
        ])


if __name__ == "__main__":
    unittest.main()
