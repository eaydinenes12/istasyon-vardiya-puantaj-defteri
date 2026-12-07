import json
import os
import subprocess
import tempfile
import unittest
from html import unescape
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]
BROWSERS = [
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
]


class HistoryJavascriptTests(unittest.TestCase):
    @unittest.skipUnless(sync_playwright, "Playwright gerekli")
    def test_form_template_history_displays_transitions_without_private_content(self):
        browser_path = next((path for path in BROWSERS if path.is_file()), None)
        if browser_path is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        start = source.index("function historyChangeDetails(item)")
        end = source.index("function renderBackups()", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(browser_path))
            try:
                page = browser.new_page()
                page.add_script_tag(content=source[start:end])
                item = {"action": "form_template.save", "details": {
                    "before": {"category": "G", "extension": "docx", "status": "draft"},
                    "after": {"category": "S", "extension": "xlsx", "status": "active"},
                    "name_changed": True, "content_changed": True,
                }}
                text = page.evaluate("item => historyChangeDetails(item)", item)
                self.assertIn("Tür: G; dosya: DOCX; durum: Taslak", text)
                self.assertIn("Tür: S; dosya: XLSX; durum: Kullanımda", text)
                self.assertIn("Şablon adı değişti", text)
                self.assertIn("Dosya içeriği değişti", text)
                item["details"]["before"] = None
                self.assertIn("Şablon yok →", page.evaluate("item => historyChangeDetails(item)", item))
                item["details"]["after"]["category"] = "<unsafe>"
                self.assertEqual(page.evaluate("item => historyChangeDetails(item)", item), "")
                request = {"action": "access.portal.submit", "details": {
                    "request_id": "42", "kind": "leave", "previous_status": None, "status": "pending",
                    "start_date": "2026-10-12", "end_date": "2026-10-13",
                }}
                text = page.evaluate("item => historyChangeDetails(item)", request)
                self.assertIn("Kayıt yok → Bekliyor · İzin · 2026-10-12 – 2026-10-13", text)
                request["details"]["kind"] = "<unsafe>"
                self.assertEqual(page.evaluate("item => historyChangeDetails(item)", request), "")
                receipt = {"action": "access.portal.plan_read", "details": {
                    "month": "2026-10", "previous_revision": None, "revision": "a" * 32,
                }}
                self.assertEqual(page.evaluate("item => historyChangeDetails(item)", receipt),
                                 "2026-10 okunan sürüm: Yok → " + "a" * 32)
                receipt["details"]["previous_revision"] = "<unsafe>"
                self.assertEqual(page.evaluate("item => historyChangeDetails(item)", receipt), "")
                settings = {"action": "settings.table_display", "details": {"changes": {
                    "half_day_max_hours": {"before": 5, "after": 6.5},
                    "auto_type_color": {"before": True, "after": False},
                    "density": {"before": "comfortable", "after": "compact"},
                    "hide_empty_rows": {"before": True, "after": False},
                }}}
                text = page.evaluate("item => historyChangeDetails(item)", settings)
                self.assertIn("Yarım gün üst sınırı (saat): 5 → 6.5", text)
                self.assertIn("Otomatik vardiya rengi: Açık → Kapalı", text)
                self.assertIn("Görünüm yoğunluğu: Rahat → Sıkı", text)
                self.assertIn("Boş satırları gizle: Açık → Kapalı", text)
                settings["details"]["changes"]["density"]["after"] = "<unsafe>"
                self.assertEqual(page.evaluate("item => historyChangeDetails(item)", settings), "")
            finally:
                browser.close()

    @unittest.skipUnless(sync_playwright, "Playwright gerekli")
    def test_pdks_filter_uses_operation_month(self):
        browser_path = next((path for path in BROWSERS if path.is_file()), None)
        if browser_path is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        start = source.index("function installHistorySearch()")
        end = source.index("/* ---------- Raporlar:", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(browser_path))
            try:
                page = browser.new_page()
                page.set_content('<div id="history-list"></div>')
                page.add_script_tag(content="""
                  const el = (selector) => document.querySelector(selector);
                  const state = {};
                  let latestRequest = "";
                  const request = async (url) => { latestRequest = url; return {history:[],permission_labels:{}}; };
                  const extrasRun = async (_button, run) => await run();
                  const renderHistory = () => {};
                """ + source[start:end])
                page.evaluate("installHistorySearch()")
                self.assertEqual(page.locator("label:has(#history-period) span").inner_text(), "İşlem ayı")
                page.locator("#history-period").fill("2026-03")
                page.locator("#history-action").select_option("pdks.")
                page.wait_for_function("new URLSearchParams(latestRequest.split('?')[1]).get('action') === 'pdks.'")
                self.assertEqual(page.evaluate("new URLSearchParams(latestRequest.split('?')[1]).get('period')"), "2026-03")
            finally:
                browser.close()

    def test_existing_values_and_missing_historical_details(self):
        browser = next((path for path in BROWSERS if path.is_file()), None)
        if browser is None:
            self.skipTest("Chrome veya Edge gerekli")
        source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        start = source.index("function renderHistory()")
        end = source.index("function renderBackups()", start)
        escape_start = source.index("function escapeHtml(value)")
        escape_end = source.index("\nfunction ", escape_start + 1)
        script = """
const list = {};
const el = () => list;
const base = {occurred_at:"2026-01-01T00:00:00Z", actor:"<actor>", summary:"<summary>"};
const state = {historyPermissionLabels: {"attendance.write": "Puantaj düzenleme"}, history: [
  {...base, action:"document.attachment_status", details:{document_id:"belge_1",attachment_id:"ek_1",previous_status:"draft",status:"printed"}},
  {...base, action:"document.share_created", details:{share_id:"paylasim_1",employee_id:1,month:"2026-03",previous_status:null,status:"not_revoked"}},
  {...base, action:"document.share_revoked", details:{share_id:"paylasim_1",employee_id:1,month:"2026-03",previous_status:"not_revoked",status:"revoked"}},
  {...base, action:"document.share_revoked", details:{share_id:"<shareunsafe>",employee_id:1,month:"2026-03",previous_status:"not_revoked",status:"revoked"}},
  {...base, action:"document.attachment_status", details:{document_id:"<unsafe-attachment>",attachment_id:"ek_2",previous_status:"draft",status:"printed"}},
  {...base, action:"archive.period_lock", details:{month:"2026-10",previous_locked:false,locked:true}},
  {...base, action:"archive.period_lock", details:{month:"2026-10",previous_locked:true,locked:false}},
  {...base, action:"archive.period_lock", details:{month:"2026-10",locked:true}},
  {...base, action:"employee.profile", details:{employee_id:1,changes:{
    home_section:{before:"",after:"<Market>"},staff_type:{before:"shift",after:"nonshift"}}}},
  {...base, action:"employee.profile", details:{employee_id:2,changes:{staff_type:{before:"fake",after:"nonshift"}}}},
  {...base, action:"employee_asset.issue", details:{asset_id:1,previous_status:null,status:"issued"}},
  {...base, action:"employee_asset.return", details:{asset_id:1,previous_status:"issued",status:"returned"}},
  {...base, action:"employee_asset.return", details:{asset_id:2,status:"returned"}},
  {...base, action:"employee_asset.return", details:{asset_id:9007199254740992,previous_status:"issued",status:"returned"}},
  {...base, action:"sick_report.add", details:{id:"a".repeat(12),previous_status:null,status:"active",report_no:"GİZLİ"}},
  {...base, action:"sick_report.delete", details:{id:"a".repeat(12),previous_status:"active",status:null}},
  {...base, action:"sick_report.delete", details:{id:"b".repeat(12)}},
  {...base, action:"leave_request.add", details:{id:"a".repeat(12),previous_status:null,status:"pending"}},
  {...base, action:"leave_request.status", details:{id:"a".repeat(12),previous_status:"unknown",status:"approved"}},
  {...base, action:"leave_request.delete", details:{id:"a".repeat(12),previous_status:"approved",status:null}},
  {...base, action:"leave_request.status", details:{id:"b".repeat(12),status:"approved"}},
  {...base, action:"access.portal.review", details:{request_id:"9007199254740993",previous_status:"pending",status:"accepted"}},
  {...base, action:"access.portal.review", details:{request_id:"<unsafe>",previous_status:"pending",status:"accepted"}},
  {...base, action:"attendance.correction_request", details:{id:"9".repeat(32),previous_status:null,status:"pending"}},
  {...base, action:"attendance.correction_approve", details:{id:"9".repeat(32),previous_status:"pending",status:"approved"}},
  {...base, action:"attendance.correction_reject", details:{id:"9".repeat(32)}},
  {...base, action:"attendance.period_review.respond", details:{id:"4".repeat(32),month:"2026-03",employee_id:1,previous_status:"unanswered",status:"object"}},
  {...base, action:"attendance.period_review.decide", details:{id:"4".repeat(32),month:"2026-03",employee_id:1,previous_status:"pending",status:"rejected"}},
  {...base, action:"attendance.period_review.respond", details:{id:"3".repeat(32),month:"2026-03",employee_id:9007199254740992,previous_status:"unanswered",status:"confirm"}},
  {...base, action:"pdks.event_review", details:{id:"7".repeat(32),date:"2026-03-02",employee_id:1,kind:"late"}},
  {...base, action:"pdks.event_review", details:{id:"8".repeat(32),date:"2026-03-02",employee_id:9007199254740992,kind:"late"}},
  {...base, action:"pdks.late_import_queued", details:{id:"a".repeat(32),month:"2026-03",records:2,previous_status:null,status:"pending"}},
  {...base, action:"pdks.late_import_reviewed", details:{id:"a".repeat(32),month:"2026-03",previous_status:"pending",status:"reviewed"}},
  {...base, action:"pdks.late_import_reviewed", details:{id:"8".repeat(32),month:"2026-03"}},
  {...base, action:"pdks.import", details:{previous_source:false,previous_records:null,records:2}},
  {...base, action:"pdks.matched_import", details:{previous_source:true,previous_records:2,records:3}},
  {...base, action:"pdks.clear", details:{previous_source:true,previous_records:null,records:null}},
  {...base, action:"pdks.import", details:{records:99}},
  {...base, action:"schedule.mutual_swap.response", details:{swap_id:"2".repeat(24),employee_id:1,previous_status:"pending",status:"pending",previous_acceptances:0,acceptances:1}},
  {...base, action:"schedule.mutual_swap", details:{swap_id:"2".repeat(24),previous_status:"pending",status:"approved"}},
  {...base, action:"schedule.mutual_swap", details:{swap_id:"2".repeat(24)}},
  {...base, action:"schedule.task_point.equipment_outage_cancel", details:{outage_id:"0".repeat(24),point_id:"7".repeat(24),date:"2026-10-01",start:"01:00",end:"01:30",previous_status:"active",status:"cancelled"}},
  {...base, id:50, action:"schedule.task_point.rotation_assign", details:{employee_id:1,segments:[
    {id:"6".repeat(24),point_id:"7".repeat(24),date:"2026-10-01",start:"00:30",end:"01:00"},
    {id:"8".repeat(24),point_id:"7".repeat(24),date:"2026-10-01",start:"01:00",end:"02:00"}]}},
  {...base, id:51, summary:"<Rotasyon iptal>", action:"schedule.task_point.cancel", details:{assignment_id:"6".repeat(24),point_id:"7".repeat(24),employee_id:1,date:"2026-10-01",start:"00:30",end:"01:00",previous_status:"assigned",status:"cancelled"}},
  {...base, id:52, summary:"Farklı çalışan", action:"schedule.task_point.cancel", details:{assignment_id:"6".repeat(24),point_id:"7".repeat(24),employee_id:2,date:"2026-10-01"}},
  {...base, action:"schedule.task_point.rotation_assign", details:{employee_id:1}},
  {...base, action:"schedule.task_point.cancel", details:{assignment_id:"3".repeat(24),point_id:"4".repeat(24),employee_id:1,date:"2026-10-01",start:"00:30",end:"02:00",previous_status:"assigned",status:"cancelled"}},
  {...base, action:"schedule.task_point.assign", details:{assignment_id:"5".repeat(24)}},
  {...base, action:"schedule.open_shift.response", details:{offer_id:"a".repeat(24),employee_id:1,previous_status:"none",status:"volunteered"}},
  {...base, action:"schedule.open_shift.cancel", details:{offer_id:"a".repeat(24),previous_status:"open",status:"cancelled"}},
  {...base, action:"schedule.open_shift.approve", details:{offer_id:"1".repeat(24)}},
  {...base, action:"document.generated", summary:"Birinci belge", details:{batch_id:"9".repeat(32)}},
  {...base, action:"document.generated", summary:"İkinci belge", details:{batch_id:"9".repeat(32)}},
  {...base, action:"document.retention_policy_changed", details:{previous_retention_days:null,retention_days:30}},
  {...base, action:"document.retention_policy_changed", details:{retention_days:30}},
  {...base, action:"document.printed", details:{document_id:"belge_1",previous_status:"draft",status:"printed"}},
  {...base, action:"document.signer_signed", details:{document_id:"belge_1",signer_id:"imzaci_1",previous_status:"pending",status:"signed"}},
  {...base, action:"document.signed", details:{document_id:"eski"}},
  {...base, action:"settings.workbook", details:{previous_sheets:1,sheets:2,changed_sheets:2,previous_colors:1,colors:2,changed_colors:2}},
  {...base, action:"settings.workbook", details:{}},
  {...base, action:"schedule.publish", details:{month:"2026-10",discarded_month:"2023-01"}},
  {...base, action:"schedule.publish", details:{month:"2026-10",discarded_month:null}},
  {...base, id:41, action:"schedule.scenario.create", details:{month:"2026-10",scenario_id:"e".repeat(32),previous_rows:null,rows:1}},
  {...base, id:42, summary:"<Senaryo silindi>", action:"schedule.scenario.delete", details:{month:"2026-10",scenario_id:"e".repeat(32),previous_rows:1,rows:null}},
  {...base, id:43, summary:"Başka ay", action:"schedule.scenario.delete", details:{month:"2026-11",scenario_id:"e".repeat(32)}},
  {...base, id:40, summary:"Daha eski", action:"schedule.scenario.delete", details:{month:"2026-10",scenario_id:"e".repeat(32)}},
  {...base, action:"schedule.scenario.create", details:{month:"2026-10",scenario_id:"f".repeat(32)}},
  {...base, summary:"<Toplu bir>", action:"employee.profile", details:{employee_id:1,batch_id:"d".repeat(32)}},
  {...base, summary:"Toplu iki", action:"employee.profile", details:{employee_id:2,batch_id:"d".repeat(32)}},
  {...base, summary:"Eski kayıt", action:"employee.profile", details:{employee_id:3}},
  {...base, action:"operations.payroll_adjustment_request", details:{month:"2026-10",id:"a".repeat(32),delivery_id:3,previous_status:null,status:"pending"}},
  {...base, action:"operations.payroll_adjustment_approved", details:{month:"2026-10",id:"a".repeat(32),delivery_id:3,previous_status:"pending",status:"approved"}},
  {...base, action:"operations.payroll_adjustment_rejected", details:{month:"2026-10",id:"b".repeat(32),delivery_id:3,previous_status:"pending",status:"rejected"}},
  {...base, action:"operations.payroll_adjustment_approved", details:{month:"2026-10",id:"c".repeat(32),delivery_id:3}},
  {...base, action:"handover.claimed", details:{note_id:"<id>",previous_status:"open",status:"claimed"}},
  {...base, action:"handover.delete", details:{note_id:"id",previous_status:"claimed",status:null}},
  {...base, action:"handover.open", details:{note_id:"id",previous_status:"open",status:"open"}},
  {...base, action:"handover.add", details:{note_id:"id",previous_status:null,status:"open"}},
  {...base, action:"schedule.activities", details:{date:"2026-10-01",before:[],after:[
    {kind:"break",section:"<MARKET>",start:"10:00",end:"10:30",employee_id:1,recipient_id:null}]}},
  {...base, action:"schedule.activities", details:{}},
  {...base, action:"settings.user", details:{previous:"<önceki>", current:"Yeni ad"}},
  {...base, action:"settings.user", details:{previous:"Eski kayıt"}},
  {...base, action:"operations.close_step", details:{name:"Yeni",previous_name:"<eski>",previous_stale:true}},
  {...base, action:"operations.close_step", details:{name:"Yeni",previous_name:null,previous_stale:false}},
  {...base, action:"operations.close_step", details:{name:"Yeni"}},
  {...base, action:"operations.overtime_budget", details:{month:"2026-10",section:"<MARKET>",previous_target:null,target:0}},
  {...base, action:"operations.overtime_budget", details:{month:"2026-10",section:"MARKET",target:0}},
  {...base, action:"linked_leave.hourly_rule", details:{previous_configured:false,previous_effective_date:"",
    configured:true,effective_date:"2026-10-01",description_changed:true}},
  {...base, action:"linked_leave.hourly_rule", details:{configured:true,effective_date:"<bad>"}},
  {...base, action:"settings.schedule_templates", details:{
    before:[{id:"s1",name:"<eski>",rows:1}],after:[{id:"s1",name:"<eski>",rows:1}],
    modified_entries:["s1"]}},
  {...base, action:"settings.schedule_templates", details:{
    before:[{id:"a",name:"A",rows:1},{id:"b",name:"B",rows:1}],
    after:[{id:"b",name:"B",rows:1},{id:"a",name:"A",rows:1}],modified_entries:[]}},
  {...base, action:"settings.schedule_templates", details:{}},
  {...base, action:"access.permissions", details:{before:["schedule.read","<removed>"],after:["schedule.read","attendance.write"]}},
  {...base, action:"access.permissions", details:{after:["backup"]}},
  {...base, action:"access.permissions", details:{before:["a","a"],after:[]}},
  {...base, action:"handover.recurring_template.add", details:{name:"<şablon>",repeat:"weekly",section:"MARKET",shift:"Sabah"}},
  {...base, action:"handover.recurring_template.delete", details:{id:"eski"}},
  {...base, action:"handover.template.delete", details:{name:"<kontrol>",step_count:2}},
  {...base, action:"handover.template.add", details:{id:"eski"}},
  {...base, action:"settings.backup_mirror", details:{before:"",after:"<klasör>"}},
  {...base, action:"settings.backup_mirror", details:{after:"eski"}},
  {...base, action:"analytics.chart_note", details:{month:"2026-10",chart_key:"worked_hours",before:"<eski not>",after:"Yeni not"}},
  {...base, action:"analytics.chart_note", details:{month:"2026-10",chart_key:"worked_hours",after:"Yeni not"}},
  {...base, action:"settings.backup", details:{previous_keep_automatic:0, keep_automatic:7}},
  {...base, action:"settings.backup", details:{}},
  {...base, action:"employee.status", details:{previous_active:true, active:false}},
  {...base, action:"balance.opening", details:{previous_annual_leave_days:null, annual_leave_days:5.5, previous_overtime_hours:null, overtime_hours:2}},
  {...base, action:"balance.opening", details:{previous_annual_leave_days:5.5, annual_leave_days:6, previous_overtime_hours:2, overtime_hours:3.5}},
  {...base, action:"employee.status", details:{active:true}},
  {...base, action:"balance.opening", details:{annual_leave_days:10}},
  {...base, action:"employee.status", details:{previous_active:"<bad>", active:true}},
  {...base, action:"settings.users", details:{previous_role:"viewer", role:"operator"}},
  {...base, action:"settings.users", details:{previous_role:"viewer", role:"operator", password_updated:true}},
  {...base, action:"settings.users", details:{previous_role:"admin", role:"admin", password_updated:true}},
  {...base, action:"settings.users", details:{previous_role:null, role:"admin", password_updated:true}},
  {...base, action:"settings.users", details:{previous_role:null, role:"admin"}},
  {...base, action:"settings.users", details:{previous_role:"admin", role:null}},
  {...base, action:"settings.users", details:{role:"admin"}},
  {...base, action:"settings.users", details:{previous_role:"<bad>", role:"admin"}},
  {...base, action:"settings.schedule_validation", details:{previous_rest_hours:0, rest_hours:11.5}},
  {...base, action:"custom_report.update", details:{
    before:{fields:["name"],active_only:false,count_codes:["S"]},
    after:{fields:["active","name"],active_only:true,count_codes:["R"]},name_changed:true}},
  {...base, action:"custom_report.add", details:{before:null,after:{fields:["<unsafe>"],active_only:true,count_codes:[]}}},
  {...base, action:"custom_report.delete", details:{id:"old"}},
  {...base, action:"settings.schedule_validation", details:{}},
  {...base, action:"settings.overtime", details:{before:{weekly_limit_hours:40,daily_limit_hours:8,week_start:0,break_rules:[[4,30]]},
    after:{weekly_limit_hours:45,daily_limit_hours:9,week_start:6,break_rules:[]}}},
  {...base, action:"settings.overtime_transition", details:{effective_date:"2027-01-01",
    before:{weekly_limit_hours:40,daily_limit_hours:8,week_start:0,break_rules:[[4,30]]},
    after:{weekly_limit_hours:45,daily_limit_hours:9,week_start:6,break_rules:[]}}},
  {...base, action:"settings.overtime_transition", details:{effective_date:"2026-01-01"}},
  {...base, action:"settings.overtime", details:{}},
  {...base, action:"settings.overtime", details:{before:{weekly_limit_hours:40,daily_limit_hours:8,week_start:0,break_rules:[["<bad>",30]]},
    after:{weekly_limit_hours:45,daily_limit_hours:9,week_start:6,break_rules:[]}}},
  {...base, action:"settings.overtime", details:{before:{weekly_limit_hours:40,daily_limit_hours:8,week_start:0,break_rules:[[25,999]]},
    after:{weekly_limit_hours:45,daily_limit_hours:9,week_start:6,break_rules:[]}}},
  {...base, action:"settings.compliance", details:{before:{legal_rest_hours:11,max_night_weeks:2,balancing_weeks:8,
    min_staffing:{},min_staffing_windows:[]},after:{legal_rest_hours:10,max_night_weeks:1,balancing_weeks:4,
    min_staffing:{"<market>":2},min_staffing_windows:[{section:"<market>",start:"08:00",end:"09:00",minimum:1}]}}},
  {...base, action:"settings.compliance", details:{legal_rest_hours:10}},
  {...base, action:"settings.planning", details:{before:{daily_limit:0,skill_requirements:[]},
    after:{daily_limit:3,skill_requirements:[{section:"<market>",skill:"Kasa"}]}}},
  {...base, action:"settings.planning", details:{daily_limit:3,skill_rules:1}},
  {...base, action:"settings.warning_rules", details:{
    before:{once:0,person:1,type:2},after:{once:1,person:0,type:3}}},
  {...base, action:"settings.warning_rules", details:{
    before:{once:0,person:"<unsafe>",type:2},after:{once:1,person:0,type:3}}},
  {...base, action:"settings.warning_rules", details:{after:{once:1,person:0,type:3}}},
  {...base, action:"settings.schedule_sections", details:{before:null,after:[
    {name:"MARKET",rows:6},{name:"TEMİZLİK",rows:1},{name:"<KASA>",rows:2}]}},
  {...base, action:"settings.schedule_sections", details:{before:[
    {name:"MARKET",rows:6},{name:"TEMİZLİK",rows:1},{name:"ÖSSE",rows:11}],after:[
    {name:"MARKET",rows:8},{name:"TEMİZLİK",rows:1},{name:"ÖSSE",rows:11}]}},
  {...base, action:"settings.schedule_sections", details:{after:[
    {name:"MARKET",rows:8},{name:"TEMİZLİK",rows:1},{name:"ÖSSE",rows:11}]}},
  {...base, action:"settings.quick_entries", details:{before:[
    {id:"early",label:"<eski>",code:"X",start:"06:00",end:"14:00"},
    {id:"removed",label:"Silinen",code:"H",start:"",end:""}], after:[
    {id:"early",label:"Yeni",code:"X",start:"07:00",end:"15:00",hidden:true},
    {id:"added",label:"Eklenen",code:"H",start:"",end:""}]}},
  {...base, action:"settings.quick_entries", details:{}},
  {...base, action:"settings.quick_entries", details:{before:[null],after:[]}},
  {...base, action:"settings.import_profiles", details:{before:[
    {id:"p1",name:"<eski profil>",mapping:{person_col:1}}],after:[
    {id:"p1",name:"Yeni",mapping:{person_col:2}}]}},
  {...base, action:"settings.import_profiles", details:{}},
  {...base, action:"settings.holidays", details:{before:[
    {date:"2026-10-01",kind:"public",name:"<old>"},
    {date:"2026-10-02",kind:"eve",name:"Silinen"}],after:[
    {date:"2026-10-01",kind:"workday",name:"Yeni"},
    {date:"2026-10-03",kind:"religious",name:"Eklenen"}]}},
  {...base, action:"settings.holidays", details:{}},
  {...base, action:"operations.availability", details:{employee_id:4, before:null, after:{
    start_date:"2026-10-01",end_date:"2026-10-31",unavailable_weekdays:[5],
    unavailable_ranges:[],no_night:false,no_weekend:true,preference:true}}},
  {...base, action:"operations.availability.delete", details:{employee_id:4, before:{
    start_date:"2026-10-01",end_date:"2026-10-31",unavailable_weekdays:[5],
    unavailable_ranges:[{start:"<bad>",end:"2026-10-10"}],no_night:false,no_weekend:true,preference:false}, after:null}},
  {...base, action:"operations.availability", details:{employee_id:4}},
  {...base, action:"operations.availability", details:{employee_id:4,before:{},after:null}},
  {...base, action:"operations.rules", details:{changes:[{id:"market",before:{minimum:1},after:{minimum:2,skill:"<bad>"}}]}},
  {...base, action:"operations.rules", details:{rules:1}},
  {...base, action:"handover.recurring.add", details:{assignee_id:3,recurring_request_id:"<series>",tasks:[
    {id:"<task>",date:"2026-10-01",due_date:"2026-10-02"},
    {id:"id-2",date:"2026-10-08",due_date:"2026-10-09"}]}},
  {...base, action:"handover.recurring.add", details:{count:2}},
  {...base, action:"handover.recurring.add", details:{assignee_id:3,tasks:[null,null]}},
  {...base, action:"handover.recurring.add", details:{assignee_id:3,tasks:[
    {id:"old-1",date:"2026-09-01",due_date:"2026-09-01"},
    {id:"old-2",date:"2026-09-02",due_date:"2026-09-02"}]}},
  {...base, action:"handover.read", details:{recurring_request_id:"<series>",note_id:"<task>",previous_status:"open",status:"read"}},
  {...base, action:"handover.delete", details:{recurring_request_id:"<series>",note_id:"<task>",previous_status:"read",status:null}},
  {...base, action:"handover.read", details:{recurring_request_id:"<series>",note_id:"<unrelated>",previous_status:"open",status:"read"}},
  {...base, action:"handover.read", details:{recurring_request_id:"other",note_id:"<task>",previous_status:"open",status:"read"}},
  {...base, action:"linked_leave.bulk_create", details:{requests:[
    {employee_name:"<person>", start:"2026-10-01", end:"2026-10-03", request_id:"id-1"},
    {employee_name:"Other", start:"2026-10-01", end:"2026-10-03", request_id:"id-2"}
  ]}},
  {...base, action:"linked_leave.bulk_create", details:{requests:[null]}},
  {...base, summary:"<izin durumu>", action:"linked_leave.status", details:{request_id:"id-1",status:"approved"}},
  {...base, summary:"Uygulanan hücre", action:"linked_leave.applications", details:{applications:[
    {request_id:"id-2"}, {request_id:"outside"}]}},
  {...base, summary:"İlgisiz izin", action:"linked_leave.status", details:{request_id:"outside",status:"cancelled"}},
  {...base, action:"employee.create", details:{names:["<new>", "İkinci"]}},
  {...base, action:"employee.create", details:{names:["<bad>", null]}},
  {...base, action:"people.exit_close", details:{employees:[
    {employee_id:1, name:"<exited>", exit_date:"2026-10-01"}
  ]}},
  {...base, action:"people.exit_close", details:{people:[1]}},
  {...base, action:"people.exit_close", details:{employees:[null]}}
]};
""" + source[escape_start:escape_end] + "\n" + source[start:end] + """
renderHistory();
document.body.textContent = JSON.stringify(list.innerHTML);
"""
        with tempfile.TemporaryDirectory() as temporary:
            page = Path(temporary) / "history.html"
            page.write_text('<meta charset="utf-8"><html><body><script>' + script + "</script></body></html>", encoding="utf-8")
            result = subprocess.run(
                [str(browser), "--headless", "--disable-gpu", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync", "--disable-quic", "--no-first-run",
                 "--proxy-server=http://127.0.0.1:0", f"--user-data-dir={temporary}",
                 "--dump-dom", page.as_uri()],
                capture_output=True, text=True, encoding="utf-8", timeout=45,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(unescape(result.stdout.split("<body>", 1)[1].split("</body>", 1)[0]))
        self.assertIn("Bölüm: Belirtilmedi → &lt;Market&gt; · Personel türü: Vardiyalı → Vardiya dışı", output)
        self.assertNotIn("Personel türü: fake", output)
        self.assertIn("Zimmet #1: Kayıt yok → Teslim edildi", output)
        self.assertIn("Zimmet #1: Teslim edildi → İade edildi", output)
        self.assertNotIn("Zimmet #2:", output)
        self.assertNotIn("Zimmet #9007199254740992:", output)
        self.assertIn(f"Rapor kaydı {'a' * 12}: Kayıt yok → Kayıtlı", output)
        self.assertIn(f"Rapor kaydı {'a' * 12}: Kayıtlı → Silindi", output)
        self.assertNotIn("GİZLİ", output)
        self.assertNotIn(f"Rapor kaydı {'b' * 12}", output)
        self.assertIn(f"İzin talebi {'a' * 12}: Kayıt yok → Bekliyor", output)
        self.assertIn(f"İzin talebi {'a' * 12}: Bilinmiyor → Onaylandı", output)
        self.assertIn(f"İzin talebi {'a' * 12}: Onaylandı → Silindi", output)
        self.assertNotIn(f"İzin talebi {'b' * 12}", output)
        self.assertIn("Personel talebi #9007199254740993: Bekliyor → Kabul edildi", output)
        self.assertNotIn("&lt;unsafe&gt;", output)
        self.assertIn(f"Puantaj düzeltmesi {'9' * 32}: Kayıt yok → Bekliyor", output)
        self.assertIn(f"Puantaj düzeltmesi {'9' * 32}: Bekliyor → Onaylandı", output)
        self.assertIn(f"Puantaj teyidi {'4' * 32} · 2026-03 · Personel #1: Yanıt yok → İtiraz edildi", output)
        self.assertIn(f"Puantaj teyidi {'4' * 32} · 2026-03 · Personel #1: Bekliyor → Reddedildi", output)
        self.assertNotIn(f"Puantaj teyidi {'3' * 32}", output)
        self.assertIn(f"PDKS incelemesi {'7' * 32} · 2026-03-02 · Personel #1 · Geç giriş.", output)
        self.assertIn(f"Geç PDKS {'a' * 32} · 2026-03 · 2 kayıt: Kayıt yok → Bekliyor; kaynak otomatik uygulanmaz.", output)
        self.assertIn(f"Geç PDKS {'a' * 32} · 2026-03: Bekliyor → İncelendi; kaynak otomatik uygulanmaz.", output)
        self.assertNotIn("8" * 32, output)
        self.assertIn("PDKS kaynak kayıt sayısı: Kaynak yok → 2 kayıt", output)
        self.assertIn("PDKS kaynak kayıt sayısı: 2 kayıt → 3 kayıt", output)
        self.assertIn("PDKS kaynak kayıt sayısı: Sayı bilinmiyor → Kaynak yok", output)
        self.assertEqual(output.count("PDKS kaynak kayıt sayısı:"), 3)
        self.assertIn(f"Takas {'2' * 24} · Personel #1 · Kabul sayısı 0 → 1: Bekliyor → Bekliyor", output)
        self.assertIn(f"Takas {'2' * 24}: Bekliyor → Uygulandı", output)
        self.assertIn(f"Yönetici kesinti bildirimi {'0' * 24} · Nokta {'7' * 24} · 2026-10-01 01:00–01:30: Etkin → Kaldırıldı", output)
        self.assertEqual(output.count("Görev rotasyonu · Personel #1"), 1)
        self.assertIn(f"Görev {'6' * 24} · Nokta {'7' * 24} · 2026-10-01 00:30–01:00: Kayıt yok → Atandı", output)
        self.assertIn(f"Görev {'3' * 24} · Nokta {'4' * 24} · Personel #1 · 2026-10-01 00:30–02:00: Atandı → İptal edildi", output)
        self.assertNotIn("5" * 24, output)
        self.assertIn(f"Açık vardiya {'a' * 24} · Personel #1: Başvuru yok → Gönüllü", output)
        self.assertIn(f"Açık vardiya {'a' * 24}: Açık → İptal edildi", output)
        self.assertNotIn("1" * 24, output)
        self.assertEqual(output.count("Toplu belge üretimi · gösterilen 2 kayıt"), 1)
        self.assertIn("Her belge ayrı kaydedilir.", output)
        self.assertIn("Belge saklama inceleme süresi: Belirlenmemiş → 30 gün; belgeler silinmez", output)
        self.assertEqual(output.count("Belge saklama inceleme süresi:"), 1)
        self.assertIn("Belge belge_1: Taslak → Yazdırıldı", output)
        self.assertIn("Belge belge_1 · İmzacı imzaci_1: Bekliyor → İmzalandı", output)
        self.assertIn("Bu seferlik: 0 → 1", output)
        self.assertIn("Personel: 1 → 0", output)
        self.assertIn("Uyarı türü: 2 → 3", output)
        self.assertEqual(output.count("Uyarı kurallarının önceki ve yeni sayıları"), 1)
        self.assertIn("Sayfa ayarı: 1 → 2 (değişen 2) · Hızlı renk: 1 → 2 (değişen 2)", output)
        self.assertEqual(output.count("Sayfa ayarı:"), 1)
        self.assertIn("Yerel kullanıcı adı: &lt;önceki&gt; → Yeni ad", output)
        self.assertIn("2026-10 yayımlandı · 2023-01 yayın kaydı onayla kaldırıldı; kayıtlı çizelge korunur", output)
        self.assertIn(f"2026-10 · Senaryo {'e' * 32}: Kayıt yok → 1 satır", output)
        self.assertIn(f"2026-10 · Senaryo {'e' * 32}: 1 satır → Silindi", output)
        self.assertNotIn("f" * 32, output)
        self.assertEqual(output.count("Toplu personel işlemi · gösterilen 2 kayıt"), 1)
        self.assertIn("&lt;Toplu bir&gt;", output)
        self.assertIn("başarısız veya geçmiş oluşturmayan seçimler dahil değildir", output)
        self.assertIn(f"2026-10 · Teslim #3 · Fiş {'a' * 32}: Kayıt yok → Bekliyor", output)
        self.assertIn(f"2026-10 · Teslim #3 · Fiş {'a' * 32}: Bekliyor → Onaylandı", output)
        self.assertIn(f"2026-10 · Teslim #3 · Fiş {'b' * 32}: Bekliyor → Reddedildi", output)
        self.assertNotIn("c" * 32, output)
        self.assertIn("Kayıt: &lt;id&gt; · İşlem: Üstlenildi · Açık → Üstlenildi", output)
        self.assertIn("Kayıt: id · İşlem: Silindi · Üstlenildi → Silindi", output)
        self.assertIn("Kayıt: id · İşlem: Açık · Açık → Açık", output)
        self.assertIn("Kayıt: id · İşlem: Oluşturuldu · Kayıt yok → Açık", output)
        self.assertIn("2026-10-01: Kayıt yok → Mola · &lt;MARKET&gt; · 10:00–10:30 · personel #1", output)
        self.assertIn("Kapanış sorumlusu: &lt;eski&gt; (önceki kontrol eski) → Yeni", output)
        self.assertIn("Kapanış sorumlusu: Önceki kontrol yok → Yeni", output)
        self.assertIn("2026-10 · &lt;MARKET&gt; mesai hedefi: Hedef yok → 0 saat", output)
        self.assertIn("Saatlik izin açıklaması: Tanımlı değil → Yürürlük: 2026-10-01 · Açıklama değişti", output)
        self.assertIn("s1: &lt;eski&gt; · 1 satır → &lt;eski&gt; · 1 satır · Satır içeriği değişti", output)
        self.assertIn("Personel satırları ve hücre notları geçmişe eklenmez.", output)
        self.assertIn("Haftalık şablon sıralaması", output)
        self.assertIn("Şablonların sırası değişti.", output)
        self.assertIn("Yedek kopyası klasörü: Kapalı → &lt;klasör&gt;", output)
        self.assertIn("Grafik açıklaması (2026-10, Çalışma saati): &lt;eski not&gt; → Yeni not", output)
        self.assertIn("Otomatik yedek saklama: Sınırsız → Son 7 yedek", output)
        self.assertEqual(output.count("Otomatik yedek saklama:"), 1)
        self.assertNotIn("Yerel kullanıcı adı: Eski kayıt", output)
        self.assertIn("Belge belge_1 · Ek ek_1: Taslak → Yazdırıldı", output)
        self.assertIn("Paylaşım paylasim_1 · Personel #1 · 2026-03: Kayıt yok → İptal edilmemiş", output)
        self.assertIn("İptal edilmemiş → İptal edildi", output)
        self.assertNotIn("&lt;shareunsafe&gt;", output)
        self.assertNotIn("&lt;unsafe-attachment&gt;", output)
        self.assertIn("Personel durumu: Etkin → Pasif", output)
        self.assertIn("Yıllık izin açılışı: Kayıt yok → 5,5 gün", output)
        self.assertIn("Yıllık izin açılışı: 5,5 gün → 6 gün", output)
        self.assertIn("Fazla mesai açılışı: Kayıt yok → 2 saat", output)
        self.assertIn("Fazla mesai açılışı: 2 saat → 3,5 saat", output)
        self.assertIn("Kullanıcı rolü: Yalnız görüntüleme → Özel yetkili", output)
        self.assertIn("Kullanıcı rolü: Yalnız görüntüleme → Özel yetkili · Parola güncellendi", output)
        self.assertEqual(output.count("Parola güncellendi"), 2)
        self.assertIn("Kullanıcı rolü: Hesap yok → Yönetici", output)
        self.assertIn("Kullanıcı rolü: Yönetici → Hesap yok", output)
        self.assertIn("Asgari dinlenme: 0 → 11,5 saat", output)
        self.assertIn("Alanlar: Personel; Tüm personel; sayılan kodlar: S → Alanlar: Personel durumu, Personel; Yalnız aktif personel; sayılan kodlar: R · Rapor adı değiştirildi", output)
        self.assertNotIn("&lt;unsafe&gt;", output)
        self.assertIn("2026-10 dönem kilidi: Kilit açık → Kilitli", output)
        self.assertIn("2026-10 dönem kilidi: Kilitli → Kilit açık", output)
        self.assertEqual(output.count("2026-10 dönem kilidi:"), 2)
        self.assertEqual(output.count("<small>"), 74)
        self.assertIn("Yetkiler · Eklenen: Puantaj düzenleme (attendance.write) · Kaldırılan: &lt;removed&gt;", output)
        self.assertIn("Şablon: &lt;şablon&gt; · Haftalık · MARKET · Sabah", output)
        self.assertIn("Kontrol şablonu: &lt;kontrol&gt; · 2 adım", output)
        self.assertIn("Personel #4: Kayıt yok → 2026-10-01–2026-10-31; tercih; çalışılamayan günler: Cmt", output)
        self.assertIn("kesin kısıt; çalışılamayan günler: Cmt", output)
        self.assertIn("&lt;bad&gt;–2026-10-10", output)
        self.assertIn("&lt;actor&gt;", output)
        self.assertIn("&lt;summary&gt;", output)
        self.assertNotIn("<bad>", output)
        self.assertIn("Oluşturulan talepler (2)", output)
        self.assertIn("&lt;person&gt;", output)
        self.assertIn("Oluşturulduğunda: Bekliyor · id-1", output)
        self.assertIn("Eklenen personel (2)", output)
        self.assertIn("&lt;new&gt;", output)
        self.assertIn("Pasife alınan personel (1)", output)
        self.assertIn("&lt;exited&gt; · Çıkış: 2026-10-01 · Etkin → Pasif", output)
        self.assertEqual(output.count("Senaryonun sonraki işlemleri"), 1)
        self.assertEqual(output.count("&lt;Senaryo silindi&gt;"), 2)
        self.assertEqual(output.count("Başka ay"), 1)
        self.assertEqual(output.count("Daha eski"), 1)
        self.assertEqual(output.count("&lt;Rotasyon iptal&gt;"), 2)
        self.assertEqual(output.count("Farklı çalışan"), 1)
        self.assertEqual(output.count("<details>"), 22)
        self.assertIn("Yürürlük tarihi: 2027-01-01", output)
        self.assertIn("Haftalık normal saat: 40 → 45", output)
        self.assertIn("Hafta başlangıcı: Pazartesi → Pazar", output)
        self.assertIn("Önceki mola düşümü: 4 saat üzeri: 30 dk", output)
        self.assertIn("Yeni mola düşümü: Kapalı", output)
        self.assertIn("Dinlenme saati: 11 → 10", output)
        self.assertIn("Yeni günlük kadro: &lt;market&gt;: 2", output)
        self.assertIn("Yeni saat aralıkları: &lt;market&gt; 08:00–09:00: 1", output)
        self.assertIn("Günlük izin sınırı: 0 → 3 (0: kapalı)", output)
        self.assertIn("Önceki yetkinlik kuralları: Yok", output)
        self.assertIn("Yeni yetkinlik kuralları: &lt;market&gt;: Kasa", output)
        self.assertEqual(output.count("Bölüm ayarlarının önceki ve yeni durumu"), 2)
        self.assertIn("Özel ayar yok; varsayılan bölümler kullanılıyordu.", output)
        self.assertIn("&lt;KASA&gt;: 2 satır", output)
        self.assertIn("Önceki: MARKET: 6 satır; TEMİZLİK: 1 satır; ÖSSE: 11 satır", output)
        self.assertIn("Değişen hızlı girişler (3)", output)
        self.assertIn("Değişen içe aktarma profilleri (1)", output)
        self.assertIn("&lt;eski profil&gt;", output)
        self.assertIn("early: &lt;eski&gt; · Kod: X · Saat: 06:00–14:00", output)
        self.assertIn("Yeni · Kod: X · Saat: 07:00–15:00 · Tür: Yok · Hazır giriş: Yok · Gizli", output)
        self.assertIn("removed: Silinen", output)
        self.assertIn("added: Kayıt yok → Eklenen", output)
        self.assertIn("Değişen tatil günleri (3)", output)
        self.assertIn("2026-10-01: Resmî: &lt;old&gt; → İş günü: Yeni", output)
        self.assertIn("2026-10-02: Arife: Silinen → Kayıt yok", output)
        self.assertIn("2026-10-03: Kayıt yok → Dinî: Eklenen", output)
        self.assertEqual(output.count("Oluşturulan görevler (2)"), 2)
        self.assertIn("personel #3", output)
        self.assertIn("2026-10-01 · Son tarih: 2026-10-02 · &lt;task&gt;", output)
        self.assertIn("yalnız görüntülenen geçmişteki sonraki işlemler", output)
        self.assertIn("Seri kimliği: &lt;series&gt;", output)
        self.assertEqual(output.count("Seri: &lt;series&gt; · Görev: &lt;task&gt; · İşlem: Okundu · Açık → Okundu"), 2)
        self.assertEqual(output.count("Seri: &lt;series&gt; · Görev: &lt;task&gt; · İşlem: Silindi · Okundu → Silindi"), 2)
        self.assertEqual(output.count("Seri: &lt;series&gt; · Görev: &lt;unrelated&gt; · İşlem: Okundu"), 1)
        self.assertEqual(output.count("Seri: other · Görev: &lt;task&gt; · İşlem: Okundu"), 1)
        self.assertIn("Sonraki işlemler yalnız görüntülenen geçmişten gösterilir", output)
        self.assertIn("&lt;izin durumu&gt; · Onaylandı · id-1", output)
        self.assertIn("Uygulanan hücre · id-2", output)
        self.assertEqual(output.count("İlgisiz izin"), 1)
        self.assertIn("Değişen kurallar (1)", output)
        self.assertIn("market: Asgari: 1 → Asgari: 2; Yetkinlik: &lt;bad&gt;", output)


if __name__ == "__main__":
    unittest.main()
