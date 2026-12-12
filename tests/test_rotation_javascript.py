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


class RotationJavascriptTests(unittest.TestCase):
    def test_rotation_explains_actual_steps_and_does_not_mislabel_changed_values(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        extras = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        rotation = extras[extras.index("async function openRotation()"):extras.index("/* ---------- Vardiya değişimi")]
        usability = (ROOT / "web" / "easy-usability.js").read_text(encoding="utf-8")
        preview = usability[usability.index("  async function previewBulk("):usability.index("  function openBulk(")]
        editor = (ROOT / "web" / "work-editor.js").read_text(encoding="utf-8")
        helpers = editor[:editor.index("function openSchedulePersonRemoval(")]
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        row_lookup = app[app.index("function scheduleRowForDay("):app.index("function updateDay(")]
        script = """
const escapeHtml = v => String(v).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const row = {row_id:"row-1", employee_id:1, section:"MARKET", slot:1,
  days:{"2026-10-02":{kind:"annual_leave"}}};
const state = {view:"schedule",scheduleMonth:"2026-10",schedule:{entries:[row]},people:[{id:1,name:"Ada"}],formatMode:false};
const scheduleRowsForPeople = () => [row];
const monthDates = () => [1,2,3].map(d => new Date(`2026-10-0${d}T12:00:00`));
const dateKey = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
const extrasMonthLabel = x => x, readableColor = () => "#000";
const entries = {work:{key:"work",label:"Gündüz",kind:"work",start:"08:00",end:"16:00"},
  off:{key:"off",label:"İzin",kind:"weekly_off",color:"#ABCDEF"}};
const allQuickEntries = () => Object.values(entries), quickEntryByKey = key => entries[key];
const quickEntryButton = entry => `<button type="button" data-cell-preset="${entry.key}">${entry.label}</button>`;
const scheduleItemForQuickEntry = entry => ({kind:entry.kind,...(entry.start ? {start:entry.start,end:entry.end} : {})});
const extrasDialog = (id) => {
  const dialog = document.createElement("dialog"); dialog.id = id;
  dialog.innerHTML = '<div data-extras-scope></div><div class="extras-body"></div><div class="extras-actions"></div>';
  document.body.append(dialog); return dialog;
};
const showExtras = dialog => dialog.setAttribute("open","");
let pending, captured;
const extrasRun = (button, fn) => { pending = fn(); };
const toast = () => {};
window.confirm = () => true;
window.previewWorkbookBulk = async (...args) => { captured = args; };
const clone = value => JSON.parse(JSON.stringify(value));
const canonical = value => Array.isArray(value) ? value.map(canonical) :
  value && typeof value === "object" ? Object.fromEntries(Object.keys(value).sort().map(key => [key,canonical(value[key])])) : value;
const same = (a,b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
const canWrite = () => true, monthFor = () => state.scheduleMonth;
const editSnapshot = () => ({entries:[clone(row)],neighborEntries:{}});
const revisionsFor = () => ({"2026-10":""});
const candidateSnapshot = (kind,cells,values) => {
  const snapshot = editSnapshot();
  cells.forEach((cell,i) => { snapshot.entries[0].days[cell.date] = clone(values[i]); });
  return snapshot;
};
const request = async (path,options) => {
  if (!options) return {profile:{rotation:["work","off"],rotation_anchor:"2026-10-01",rotation_resume_mode:"continue"}};
  const months = JSON.parse(options.body).months;
  months["2026-10"].entries[0].days["2026-10-01"] = {kind:"work",start:"09:00",end:"17:00"};
  const third = months["2026-10"].entries[0].days["2026-10-03"];
  months["2026-10"].entries[0].days["2026-10-03"] = {fill_color:third.fill_color,kind:third.kind};
  return {months,findings:[],skipped:[]};
};
const changedCells = (kind,cells) => cells;
const setBulkScope = () => {};
const cellValue = (kind,cell,snapshot) => snapshot.entries[0].days[cell.date] || null;
const valueLabel = value => value ? (value.start || value.kind) : "Boş";
const nameFor = () => "Ada";
const button = text => {const node=document.createElement("button"); node.textContent=text; return node;};
""" + helpers + row_lookup + rotation + preview + """
(async () => {
  await openRotation();
  document.querySelector("#rotation-apply").click();
  await pending;
  const [kind,cells,values,opener,explanation] = captured;
  const reason = explanation.reasons.get(JSON.stringify([1,"MARKET","2026-10-03"]));
  document.querySelector("#rotation-dialog").remove();
  await openRotation();
  document.querySelector("#rotation-resume-mode").value = "calendar";
  document.querySelector("#rotation-apply").click();
  await pending;
  const calendarReason = captured[4].reasons.get(JSON.stringify([1,"MARKET","2026-10-03"]));
  await previewBulk(kind,cells,values,opener,explanation);
  const rendered = document.querySelector("#easy-bulk-preview .extras-body").textContent;
  const headers = [...document.querySelectorAll("#easy-bulk-preview th")].map(x => x.textContent);
  await previewBulk(kind,cells,values,opener);
  const plainHeaders = [...document.querySelectorAll("#easy-bulk-preview th")].slice(-4).map(x => x.textContent);
  document.body.textContent = JSON.stringify({reason, calendarReason, note:explanation.note, rendered, headers, plainHeaders});
})();
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "rotation.html"
            page.write_text("<html><body><script>" + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertEqual(output["reason"]["value"]["kind"], "weekly_off")
        self.assertEqual(output["reason"]["value"]["fill_color"], "#abcdef")
        self.assertIn("2/2. adımı", output["reason"]["text"])
        self.assertIn("önceki 1 izin günü atlandı", output["reason"]["text"])
        self.assertEqual(output["calendarReason"]["value"]["kind"], "work")
        self.assertIn("1/2. adımı; takvim sırası kullanıldı", output["calendarReason"]["text"])
        self.assertIn("adaylar karşılaştırılmadı", output["note"])
        self.assertIn(output["reason"]["text"], output["rendered"])
        self.assertIn("Bu hücre için döngü gerekçesi yok", output["rendered"])
        self.assertEqual(output["headers"][-1], "Gerekçe")
        self.assertNotIn("Gerekçe", output["plainHeaders"])


if __name__ == "__main__":
    unittest.main()
