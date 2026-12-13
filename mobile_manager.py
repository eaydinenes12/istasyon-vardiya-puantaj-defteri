"""Narrow, authenticated mobile manager views; no desktop HTTP or native bridge."""
from copy import deepcopy
from datetime import date, timedelta
from html import escape
from io import BytesIO
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
import re
import secrets

import attendance_snapshot
import export_preview
import operations
import scheduling


PAGES = {
    "/manager/schedule": "Vardiya Listesi",
    "/manager/attendance": "Puantaj Listesi",
    "/manager/people": "Personel",
    "/manager/tasks": "Devir ve görevler",
    "/manager/publish": "Plan yayımla",
    "/manager/archive": "Arşiv",
    "/manager/templates": "Tablo şablonları",
}
POST_PAGES = {
    "/manager/schedule-cell": "/manager/schedule",
    "/manager/schedule-row": "/manager/schedule",
    "/manager/attendance-cell": "/manager/attendance",
    "/manager/people-add": "/manager/people",
    "/manager/task-add": "/manager/tasks",
    "/manager/task-state": "/manager/tasks",
    "/manager/publish-plan": "/manager/publish",
    "/manager/period-lock": "/manager/archive",
    "/manager/template-print": "/manager/templates",
}
EXPORT = "/manager/attendance.xlsx"
EXPORTS = {EXPORT, "/manager/template-schedule.xlsx", "/manager/template-attendance.xlsx"}
STYLE = """
body.manager{background:#edf4ee;color:#1d3445}
.manager header{background:#174b37;border-bottom:3px solid #237b55}
.manager.workspace>header{display:none}
.manager main{max-width:94rem;padding:1rem}
.manager .panel{border-radius:4px;border-color:#d3e1d5}
.manager input,.manager select,.manager textarea,.manager button,.manager summary{min-height:48px}
.manager button{background:#237b55}.manager button+button{margin-top:8px}
.manager .workspace-nav{grid-column:1/-1;display:flex;flex-wrap:nowrap;overflow:auto;gap:8px}
.manager .workspace-nav a{display:flex;align-items:center;min-height:48px;border-radius:4px;white-space:nowrap}
.manager .workspace-nav [aria-current]{background:#174b37;color:white}
.manager .manager-sheet{grid-column:1/-1;min-width:0}
.manager .manager-sheet>h1{font-size:1.3rem;margin:0 0 1rem}
.manager .period-picker{display:flex;gap:12px;align-items:end;flex-wrap:wrap;margin-bottom:1rem}
.manager .period-picker label{flex:1;min-width:9rem;margin:0}
.manager .period-picker button{width:auto}
.manager .sheet-region{overflow:auto;max-height:65vh;border:1px solid #afc7b4}
.manager .manager-grid{border-collapse:separate;border-spacing:0;width:100%;font-size:1rem}
.manager .manager-grid th,.manager .manager-grid td{padding:8px;border-right:1px solid #d3e1d5;
border-bottom:1px solid #d3e1d5;text-align:left;vertical-align:top;min-width:7rem;background:white}
.manager .manager-grid thead th{position:sticky;top:0;background:#e5f1e7;z-index:2}
.manager .manager-grid th:first-child{position:sticky;left:0;min-width:10rem;max-width:12rem;z-index:1}
.manager .manager-grid thead th:first-child{z-index:3}
.manager .manager-grid summary{cursor:pointer;padding:8px;white-space:nowrap}
.manager .manager-grid details[open]{min-width:13rem}
.manager [data-screen=attendance] .manager-grid td,.manager [data-screen=attendance] .manager-grid th:not(:first-child){min-width:3.5rem}
.manager .manager-grid label{font-size:.9rem}
.manager .manager-grid small{display:block;font-weight:normal}
.manager .manager-sheet>p{line-height:1.5;max-width:75ch}
.manager .manager-sheet li{padding:1rem 0}
.manager input[type=checkbox]{width:24px;min-height:24px}
.manager .secondary{background:white;color:#174b37}
.manager .scope-note{grid-column:1/-1;padding:12px;border:1px solid #afc7b4;background:#fff}
.manager .scope-note summary{cursor:pointer;padding:14px 0;font-weight:600}
.manager .xl-preview{border-collapse:collapse;table-layout:fixed;min-width:max-content;background:white;color:#202020}
.manager .xl-preview td{padding:2px 4px;border:1px solid #d3e1d5}
.manager .xl-page-guide{padding:8px;text-align:left;white-space:normal;max-width:70ch}
.manager .archive-versions a{display:inline-flex;align-items:center;min-height:48px;padding:8px}
.manager .check-label{display:flex;gap:10px;align-items:center;min-height:48px}
.manager .check-label input{flex:none}
@media(min-width:64rem){.manager .period-picker{max-width:48rem}}
.manager .manager-sheet:not([data-screen=schedule],[data-screen=attendance]){
  border-radius:12px;padding:clamp(1rem,3vw,2rem);background:white}
.manager .manager-sheet:not([data-screen=schedule],[data-screen=attendance])>h1{
  font-size:clamp(1.45rem,3vw,2rem);margin-bottom:1.25rem}
.manager .manager-sheet:not([data-screen=schedule],[data-screen=attendance])>details{
  margin-top:1.25rem;padding-block:1rem;border-top:1px solid #acbeb3}
.manager .manager-sheet:not([data-screen=schedule],[data-screen=attendance])>details>summary{
  font-weight:650;cursor:pointer}
.manager .people-directory{margin-block:1.25rem}
.manager .people-directory li{display:flex;align-items:baseline;justify-content:space-between;gap:1rem}
.manager .people-directory small{color:#40584c;white-space:nowrap}
.manager .manager-sheet form label{min-width:0}
@media(min-width:48rem){
 .manager .manager-sheet:not([data-screen=schedule],[data-screen=attendance])>details>form{
   display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.5rem 1.25rem;max-width:64rem}
 .manager .manager-sheet>details>form :is(button,label:has(textarea)){grid-column:1/-1}
 .manager .manager-sheet>details>form button{width:fit-content;min-width:10rem}
}
"""


def _hidden(**values):
    return "".join(f'<input type="hidden" name="{escape(key)}" value="{escape(str(value), quote=True)}">'
                   for key, value in values.items())


def _form(action, body, csrf, month, week=0):
    query = urlencode({"mode": "auto", "client": "manager", "month": month, "week": week})
    return (f'<form method="post" action="{action}?{escape(query, quote=True)}">'
            f'{_hidden(csrf=csrf)}{body}</form>')


def navigation(month, current="/"):
    links = {**PAGES, "/": "Talepler ve onaylar"}
    return '<nav class="workspace-nav" aria-label="Yönetici ekranları">' + "".join(
        f'<a href="{path}?{escape(urlencode({"mode": "auto", "client": "manager", "month": month}), quote=True)}"'
        f'{" aria-current=page" if path == current else ""}>{label}</a>'
        for path, label in links.items()
    ) + "</nav>"


def _picker(path, month, week=None):
    fields = (f'<label>Ay<input type="month" name="month" value="{month}" required></label>'
              + _hidden(mode="auto", client="manager"))
    if week is not None:
        options = "".join(
            f'<option value="{i}"{" selected" if i == week else ""}>'
            f'{start.strftime("%d.%m")} – {(start + timedelta(days=6)).strftime("%d.%m")}</option>'
            for i, start in enumerate(scheduling.week_starts(month)))
        fields += f'<label>Hafta<select name="week">{options}</select></label>'
    return f'<form class="period-picker" method="get" action="{path}">{fields}<button>Göster</button></form>'


def _grid(headings, rows, label):
    return (f'<div class="sheet-region" role="region" aria-label="{escape(label)}" tabindex="0">'
            '<table class="manager-grid"><thead><tr>'
            + "".join(f'<th scope="col">{escape(str(h))}</th>' for h in headings)
            + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def _cell_style(day, color=None):
    color = scheduling.normalize_color(color or scheduling.ATTENDANCE_CATEGORY_COLORS[
        scheduling.attendance_day_category(date.fromisoformat(day))])
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in channels]
    luminance = sum(weight * value for weight, value in zip((.2126, .7152, .0722), linear))
    ink = "#000000" if luminance > .179 else "#ffffff"
    return f' style="background:{color};color:{ink}"'


def render(store, path, month, week, csrf, kind="schedule", revision=""):
    month = scheduling.validate_month(month)
    weeks = scheduling.week_starts(month)
    if path != "/manager/templates" and not 0 <= week < len(weeks):
        raise ValueError("Seçilen hafta bu ayda bulunmuyor.")
    picker = _picker(path, month, week if path == "/manager/schedule" else None)
    if path == "/manager/schedule":
        body = _schedule(store, month, weeks[week], week, csrf)
    elif path == "/manager/attendance":
        body = _attendance(store, month, csrf)
    elif path == "/manager/people":
        body = _people(store, month, csrf)
    elif path == "/manager/tasks":
        body = _tasks(store, month, csrf)
    elif path == "/manager/publish":
        body = _publish(store, month, csrf)
    elif path == "/manager/archive":
        body = _archive(store, month, csrf, kind, revision)
    elif path == "/manager/templates":
        picker = ""
        body = _templates(store, month, week, csrf, kind)
    else:
        raise ValueError("Yönetici ekranı bulunamadı.")
    limits = (
        '<details class="scope-note"><summary>Mobil kapsam ve sürüm</summary>'
        '<p>Bu ekranlar yönetici sunucu adayı v2 gerektirir. Kayıtlı vardiya, puantaj, personel listesi ve '
        'tekil görev, plan yayımlama ve dönem kilidi işlemleri ortak masaüstü kurallarıyla çalışır. '
        'Arşiv karşılaştırması ve genel şablonun baskı ayarları kullanılabilir. Toplu işlemler, '
        'personel kartının ayrıntıları, bordro, arşiv/şablon dosyası geri yükleme, yazıcı ve yerel dosya araçları Windows’ta kalır. '
        'Çevrimdışı değişiklik kaydedilmez; belirsiz işlem sonucunda önce güncel kaydı kontrol edin.</p></details>'
    )
    return (navigation(month, path) + f'<section class="panel manager-sheet" data-screen="{path.rsplit("/", 1)[1]}"><h1>{PAGES[path]}</h1>'
            + picker + body + "</section>" + limits)


def _schedule(store, month, start, week, csrf):
    saved = store.schedule_month(month)
    names = {person["id"]: person for person in store.people()}
    days = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    locked = month in store.locked_periods()
    rows = []
    for row in saved["entries"]:
        person = names[row["employee_id"]]
        cells = [f'<th scope="row">{escape(person["name"])}<small>{escape(row["section"])}</small></th>']
        for day in days:
            shift = row["days"].get(day, {})
            style = _cell_style(day, shift.get("fill_color"))
            label = (f'{shift["start"]}–{shift["end"]}' if shift.get("kind") == "work"
                     else shift.get("custom_code", scheduling.KIND_CODES.get(shift.get("kind"), "—")))
            if day[:7] != month or locked or not person["active"]:
                cells.append(f'<td{style}>{escape(label) if day[:7] == month else "Diğer ay"}</td>')
                continue
            choices = {"": "Boş", **scheduling.CODE_LABELS}
            options = "".join(f'<option value="{kind}"{" selected" if kind == shift.get("kind", "") else ""}>'
                              f'{escape(title)}</option>' for kind, title in choices.items())
            fields = _hidden(day=day, row_id=row["row_id"], revision=saved["revision"])
            fields += (f'<label>Tür<select name="kind">{options}</select></label>'
                       f'<label>Başlangıç<input name="start" type="time" value="{escape(shift.get("start", ""))}"></label>'
                       f'<label>Bitiş (24:00 olabilir)<input name="end" maxlength="5" value="{escape(shift.get("end", ""))}"></label>'
                       f'<label>Özel kod<input name="custom_code" maxlength="8" value="{escape(shift.get("custom_code", ""))}"></label>'
                       '<button>Günü kaydet</button>')
            cells.append(f'<td data-day="{day}"{style}><details><summary>{escape(label)}</summary>'
                         + _form("/manager/schedule-cell", fields, csrf, month, week) + "</details></td>")
        rows.append(f'<tr data-person="{person["id"]}">{"".join(cells)}</tr>')
    body = ('<p>Bir güne dokunarak düzenleyin. Yalnız seçili ay değiştirilir; diğer ayı ay seçicisinden açın. '
            'Kayıt personel yayınını değiştirmez; “Plan yayımla” ekranından ayrıca onaylayın.</p>')
    if locked:
        body += '<p role="status">Dönem kilitli; çizelge salt okunur.</p>'
    body += (_grid(["Personel / bölüm", *[day[5:] for day in days]], rows, "Haftalık vardiya; yana kaydırılabilir")
             if rows else "<p>Bu ayda kayıtlı vardiya satırı yok.</p>")
    if not locked:
        people = "".join(f'<option value="{p["id"]}">{escape(p["name"])}</option>'
                         for p in names.values() if p["active"] and 0 < p["id"] < 2**53)
        sections = "".join(f'<option>{escape(s)}</option>' for s in scheduling.section_names())
        fields = (_hidden(month=month, revision=saved["revision"])
                  + f'<label>Personel<select name="employee_id" required>{people}</select></label>'
                  + f'<label>Bölüm<select name="section">{sections}</select></label><button>Satır ekle</button>')
        body += '<details><summary>Çizelgeye personel ekle</summary>' + _form(
            "/manager/schedule-row", fields, csrf, month, week) + "</details>"
    return body


def _attendance(store, month, csrf):
    attendance, _, saved = attendance_snapshot.calculate(store, month)
    locked = month in store.locked_periods()
    rows = []
    for person in attendance["rows"]:
        cells = [f'<th scope="row">{escape(person["name"])}</th>']
        for day in attendance["dates"]:
            code = person["codes"].get(day, "")
            style = _cell_style(day, person["colors"].get(day))
            if locked:
                cells.append(f'<td data-day="{day}"{style}>{escape(code)}</td>')
                continue
            fields = (_hidden(day=day, employee_id=person["employee_id"], revision=saved["revision"])
                      + f'<label>Kod<input name="code" maxlength="8" value="{escape(code)}"></label>'
                      '<button name="action" value="save">Kodu kaydet</button>'
                      '<button class="secondary" name="action" value="automatic">Plana dön</button>')
            cells.append(f'<td data-day="{day}" data-code="{escape(code)}"{style}><details>'
                         f'<summary>{escape(code) or "—"}</summary>'
                         + _form("/manager/attendance-cell", fields, csrf, month) + "</details></td>")
        cells.extend(f'<td data-total="{key}">{person[key]}</td>'
                     for key in ("worked_hours", "overtime_hours", "night_hours", "ubgt_hours"))
        rows.append(f'<tr data-person="{person["employee_id"]}">{"".join(cells)}</tr>')
    body = '<p>Masaüstüyle aynı kayıt, kadro ve hesaplama kullanılır. Çalışma saati plandan hesaplanır; PDKS ölçümü değildir.</p>'
    if locked:
        body += '<p role="status">Dönem kilitli; puantaj salt okunur.</p>'
    body += (_grid(["Personel", *[day[-2:] for day in attendance["dates"]], "Çalışma sa.", "FM sa.", "Gece sa.", "UBGT sa."],
                   rows, "Aylık puantaj; yana kaydırılabilir") if rows else "<p>Bu ayda puantaj personeli yok.</p>")
    body += "".join(f'<p role="status">{escape(str(warning))}</p>' for warning in attendance["warnings"])
    return body + f'<p><a href="{EXPORT}?month={month}&amp;client=manager">Puantaj Excel dosyasını indir</a></p>'


def _people(store, month, csrf):
    rows = [f'<li><strong>{escape(p["name"])}</strong><small>{"Aktif" if p["active"] else "Arşivde"}</small></li>'
            for p in store.people()]
    directory = ('<ul class="people-directory" aria-label="Personel listesi">' + "".join(rows) + "</ul>"
                 if rows else "<p>Henüz personel kaydı yok.</p>")
    return (directory
            + '<p>Arşivleme, kart ayrıntıları ve toplu değişiklikler Windows’tan yapılır.</p>'
            + _form("/manager/people-add", '<label>Yeni personelin adı<input name="name" maxlength="80" required>'
                    '</label><button>Personel ekle</button>', csrf, month))


def _tasks(store, month, csrf):
    people = {p["id"]: p for p in store.people()}
    notes = [n for n in store.handover_notes(end=scheduling.month_dates(month)[-1].isoformat())
             if n["status"] != "completed" or n["date"] >= month + "-01"]
    rows = []
    labels = {"open": "Açık", "read": "Okundu", "claimed": "Üstlenildi", "completed": "Tamamlandı"}
    for note in notes[-200:]:
        name = people.get(note.get("assignee_id"), {}).get("name", "Atanmamış")
        body = (f'<strong>{escape(note["date"])} · {escape(note["section"])} · {labels[note["status"]]}</strong>'
                f'<p>{escape(note["text"])}</p><p>{escape(name)} · Son tarih: {escape(note.get("due_date") or "Yok")}</p>')
        transitions = {"open": ("read", "claimed"), "read": ("claimed",), "claimed": ("completed",), "completed": ()}
        for state in transitions[note["status"]]:
            action = {"read": "Okundu işaretle", "claimed": "Üstlen", "completed": "Tamamla"}[state]
            body += _form("/manager/task-state", _hidden(id=note["id"], action=state)
                          + f'<button>{action}</button>', csrf, month)
        for i, step in enumerate(note.get("checklist", [])):
            if note["status"] == "completed":
                body += f'<p>Tamamlandı: {escape(step["text"])}</p>'
                continue
            body += _form("/manager/task-state", _hidden(
                id=note["id"], action="check", index=i, expected="1" if step["checked"] else "0")
                + f'<button class="secondary">{"Tamamlandı" if step["checked"] else "Yapılacak"}: '
                  f'{escape(step["text"])}</button>', csrf, month)
        if note.get("checklist") and note["status"] == "claimed" and not note.get("received_at"):
            body += _form("/manager/task-state", _hidden(id=note["id"], action="receive")
                          + '<button>Teslimi teyit et</button>', csrf, month)
        rows.append(f'<li>{body}</li>')
    choices = "".join(f'<option value="{p["id"]}">{escape(p["name"])}</option>'
                      for p in people.values() if p["active"] and 0 < p["id"] < 2**53)
    fields = (f'<label>Gün<input type="date" name="date" value="{month}-01" required></label>'
              '<label>Bölüm<input name="section" maxlength="60" required></label>'
              '<label>Vardiya açıklaması<input name="shift" maxlength="40" required></label>'
              f'<label>Sorumlu<select name="assignee_id">{choices}</select></label>'
              '<label>Son tarih<input name="due_date" type="date" required></label>'
              '<label>Görev<textarea name="text" maxlength="500" required></textarea></label>'
              '<button>Görev oluştur</button>')
    return (f'<p>{len(notes)} kayıttan son {min(200, len(notes))} gösteriliyor. Önceki açık işler dahildir.</p>'
            '<p>Görev teyidi açık yönetici hesabına aittir. Vardiya bağlantısı, seri ve kontrol şablonu oluşturma Windows’ta kalır.</p>'
            f'<ul>{"".join(rows) or "<li>Görev yok.</li>"}</ul>'
            '<details><summary>Tekil görev oluştur</summary>'
            + _form("/manager/task-add", fields, csrf, month) + "</details>")


def _person_id(value):
    if not re.fullmatch(r"[0-9]{1,16}", value) or not 0 < int(value) < 2**53:
        raise ValueError("Personel kimliği geçersiz.")
    return int(value)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _published_fingerprint(store, month):
    return _fingerprint(store._setting("published_plans", {}).get(month))


def _publish(store, month, csrf):
    diff = operations.publish_diff(store, month)
    changes = [f'<tr><th scope="row">{escape(change["name"])}<small>{escape(change["section"])}</small></th>'
               f'<td>{escape(change["date"])}</td><td>{escape(change["before"]) or "Boş"}</td>'
               f'<td>{escape(change["after"]) or "Boş"}</td></tr>' for change in diff["changes"]]
    body = (f'<p>Son yayın: {escape(diff["published_at"] or "Henüz yok")}. '
            f'{len(changes)} günlük değişiklik. Yayımlama personelin tarayıcı görünümünü ve kurum içi bildirimleri günceller; '
            'vardiya veya puantaj hesabını değiştirmez.</p>')
    body += (_grid(["Personel / bölüm", "Gün", "Şu an yayımlanan", "Yayımlanacak"], changes, "Yayın farkı")
             if changes else "<p>Yayımlanan planla günlük fark yok.</p>")
    if not diff["revision"] or month in store.locked_periods():
        return body + "<p>Dönem kilitli veya kayıtlı plan yok; yayımlama kapalı.</p>"
    retention = diff["retention"] if diff["retention"]["discard_month"] is not None else None
    warning = ""
    if retention:
        warning = (f' 24 yayın sınırı nedeniyle {escape(retention["discard_month"])} ayının eski personel yayını kaldırılacak; '
                   'asıl çizelge ve puantaj silinmeyecek.')
    fields = (_hidden(month=month, revision=diff["revision"], previous=_published_fingerprint(store, month),
                      retention=json.dumps(retention, separators=(",", ":")))
              + '<label class="check-label"><input type="checkbox" name="confirm" value="yes" required>'
              + f'Bu farkları personele yayımlamayı onaylıyorum.{warning}</label>'
              + '<button>Onaylanan planı yayımla</button>')
    return body + _form("/manager/publish-plan", fields, csrf, month)


def _archive(store, month, csrf, kind, revision):
    months = store.archive_months()
    rows = []
    for item in months:
        period = item["month"]
        links = (f'<a href="/manager/schedule?month={period}&amp;client=manager">Vardiya</a> · '
                 f'<a href="/manager/attendance?month={period}&amp;client=manager">Puantaj</a> · '
                 f'<a href="/manager/archive?month={period}&amp;client=manager">Geçmiş</a>')
        rows.append(f'<tr><th scope="row">{period}</th><td>{"Kilitli" if item["locked"] else "Açık"}</td><td>{links}</td></tr>')
    body = (_grid(["Ay", "Dönem", "Aç"], rows, "Kayıtlı aylar") if rows else "<p>Arşivde kayıtlı ay yok.</p>")
    if not any(item["month"] == month for item in months):
        return body
    locked = month in store.locked_periods()
    action = "Kilidi aç" if locked else "Dönemi kilitle"
    fields = (_hidden(month=month, expected="1" if locked else "0", locked="0" if locked else "1")
              + f'<label>Gerekçe<input name="reason" maxlength="200"{" required" if locked else ""}></label>'
              + f'<label class="check-label"><input type="checkbox" name="confirm" value="yes" required>{month}: {action} işlemini onaylıyorum.</label>'
              + f'<button>{action}</button>')
    body += _form("/manager/period-lock", fields, csrf, month)
    for history_kind, label in (("schedule", "Vardiya"), ("attendance", "Puantaj")):
        history = store.archive_revisions(history_kind, month)
        links = "".join(
            f'<li><a href="/manager/archive?{escape(urlencode({"month": month, "kind": history_kind, "revision": item["revision"], "client": "manager"}), quote=True)}">'
            f'{escape(item["recorded_at"])} · {escape(item["revision"][:8])} · Karşılaştır</a></li>'
            for item in history["revisions"])
        body += f'<h2>{label} kayıt geçmişi</h2><ul class="archive-versions">{links or "<li>Önceki sürüm yok.</li>"}</ul>'
    if revision:
        comparison = store.compare_archive_revision(kind, month, revision)
        names = {p["id"]: p["name"] for p in store.people()}
        if kind == "schedule":
            changes = operations._publication_changes(month, comparison["previous"], comparison["current"] or [], names)
            rows = [f'<tr><th scope="row">{escape(c["name"])}</th><td>{c["date"]}</td>'
                    f'<td>{escape(c["before"]) or "Boş"}</td><td>{escape(c["after"]) or "Boş"}</td></tr>' for c in changes]
        else:
            before, after = comparison["previous"], comparison["current"] or {}
            rows = []
            for day in sorted(set(before.get("overrides", {})) | set(after.get("overrides", {}))):
                old, new = before.get("overrides", {}).get(day, {}), after.get("overrides", {}).get(day, {})
                for person in sorted(set(old) | set(new)):
                    if old.get(person) != new.get(person):
                        rows.append(f'<tr><th scope="row">{escape(names.get(int(person), person))}</th><td>{escape(day)}</td>'
                                    f'<td>{escape(old.get(person, "Otomatik"))}</td><td>{escape(new.get(person, "Otomatik"))}</td></tr>')
            for key, label in (("deductions", "Kesintiler"), ("overtime", "Elle mesai"), ("roster", "Kadro / sıralama")):
                if before.get(key, {}) != after.get(key, {}):
                    rows.append(f'<tr><th scope="row">{label}</th><td>Personel kimlikleriyle</td>'
                                f'<td>{escape(json.dumps(before.get(key, {}), ensure_ascii=False))}</td>'
                                f'<td>{escape(json.dumps(after.get(key, {}), ensure_ascii=False))}</td></tr>')
        body += (f'<h2>{escape(comparison["previous_recorded_at"])} ile güncel kayıt</h2>'
                 + (_grid(["Personel / alan", "Gün", "Önceki", "Güncel"], rows, "Arşiv farkı")
                    if rows else "<p>Günlük kod, saat ve listelenen alanlarda fark yok.</p>"))
        if comparison["previous"] != comparison["current"]:
            body += ('<details><summary>Tam kayıt ayrıntısı (not, renk, sıralama ve personel kimlikleri dahil)</summary>'
                     '<div class="sheet-region"><h3>Önceki kayıt</h3><pre>'
                     + escape(json.dumps(comparison["previous"], ensure_ascii=False, indent=2))
                     + '</pre><h3>Güncel kayıt</h3><pre>'
                     + escape(json.dumps(comparison["current"], ensure_ascii=False, indent=2))
                     + "</pre></div></details>")
    return body + "<p>Arşiv silme ve önceki sürüme geri yükleme burada yapılmaz; Windows’taki ayrıntılı onay akışını kullanın.</p>"


def template_excel(store, kind, month, week):
    from openpyxl import load_workbook
    status = scheduling.table_template_status(kind)
    if not 0 <= week < len(status["sheets"]):
        raise ValueError("Şablon sayfası bulunamadı.")
    settings = scheduling.normalize_workbook_settings(store.workbook_settings())
    book = load_workbook(BytesIO(scheduling.table_template_bytes(kind)))
    try:
        for index, sheet in enumerate(book.worksheets):
            scheduling._apply_workbook_settings(sheet, settings, kind, "template", index)
            scheduling._insert_worksheet_cells(sheet, settings, kind, "template", index)
            scheduling._apply_cell_colors(sheet, settings, kind, "template", index)
            scheduling._apply_page_setup(sheet, scheduling.sheet_settings_for(settings, kind, "template", index))
        book.active = week
        output = BytesIO()
        book.save(output)
        return output.getvalue(), f"SABLON_{kind}.xlsx"
    finally:
        book.close()


def _templates(store, month, week, csrf, kind):
    from openpyxl import load_workbook
    status = scheduling.table_template_status(kind)
    if not 0 <= week < len(status["sheets"]):
        raise ValueError("Şablon sayfası bulunamadı; ilk sayfadan yeniden açın.")
    kinds = "".join(
        f'<a href="/manager/templates?month={month}&amp;kind={value}&amp;client=manager"'
        f'{" aria-current=page" if kind == value else ""}>{label}</a>'
        for value, label in (("schedule", "Vardiya"), ("attendance", "Puantaj")))
    pages = "".join(f'<option value="{i}"{" selected" if week == i else ""}>{escape(name)}</option>'
                   for i, name in enumerate(status["sheets"]))
    selector = (f'<nav class="workspace-nav" aria-label="Şablon türü">{kinds}</nav>'
                '<form class="period-picker" method="get" action="/manager/templates">'
                + _hidden(month=month, client="manager", kind=kind)
                + f'<label>Sayfa<select name="week">{pages}</select></label><button>Şablonu göster</button></form>')
    content, _ = template_excel(store, kind, month, week)
    book = load_workbook(BytesIO(content))
    try:
        sheet = book.active
        settings = store.workbook_settings()
        setup = settings.get("sheets", {}).get(f"{kind}:template:{week}", {}).get("page_setup", {})
        orientation = setup.get("orientation") or sheet.page_setup.orientation or "landscape"
        paper = setup.get("paper") or {9: "A4", 8: "A3", 11: "A5", 1: "Letter"}.get(sheet.page_setup.paperSize, "A4")
    finally:
        book.close()
    options = lambda values, selected: "".join(
        f'<option value="{value}"{" selected" if value == selected else ""}>{label}</option>' for value, label in values)
    fields = (_hidden(kind=kind, index=week, snapshot=_fingerprint(settings))
              + f'<label>Yön<select name="orientation">{options((("landscape", "Yatay"), ("portrait", "Dikey")), orientation)}</select></label>'
              + f'<label>Kâğıt<select name="paper">{options(((v, v) for v in ("A4", "A3", "A5", "Letter")), paper)}</select></label>'
              + '<p>Boş sığdırma alanı mevcut şablon ayarını korur; 0 o ekseni sınırlamaz.</p>'
              + "".join(f'<label>{label}<input type="number" min="0" max="20" name="{key}" value="{setup.get(key, "")}"></label>'
                        for key, label in (("fit_width", "Genişlik: sayfa"), ("fit_height", "Yükseklik: sayfa")))
              + '<button>Genel şablonun baskı ayarlarını kaydet</button>')
    return (selector + f'<p>{"Özel" if status["custom"] else "Standart"} Excel kaynağı · {len(status["sheets"])} sayfa. '
            'Önizleme sabit hücreleriyle Excel şablonudur; personel kayıtları değişmez. Genel şablon ayarları gösterilir; '
            'aya özel baskı ayarları varsa gerçek çıktıda onlar önceliklidir. Sayfalama yaklaşık önizlemedir, gerçek yazıcı ölçümü değildir.</p>'
            '<div class="sheet-region" role="region" aria-label="Excel şablon önizlemesi" tabindex="0">'
            + export_preview.workbook_html(content) + "</div>"
            + _form("/manager/template-print", fields, csrf, month, week)
            + f'<p><a href="/manager/template-{kind}.xlsx?month={month}&amp;week={week}&amp;client=manager">Excel şablonunu indir</a></p>'
            '<p>Şablon dosyası içe aktarma, sıfırlama ve hücre tasarımı Windows’ta kalır.</p>')


def write(store, path, fields, authorize):
    if path == "/manager/publish-plan" and set(fields) == {"month", "revision", "previous", "retention", "confirm"}:
        month = scheduling.validate_month(fields["month"])
        if fields["confirm"] != "yes":
            raise ValueError("Yayın farkını açıkça onaylayın.")
        retention = json.loads(fields["retention"])

        def authorize_publish():
            authorize()
            if _published_fingerprint(store, month) != fields["previous"]:
                raise ValueError("Önceki yayın değişti; yayın farkını yeniden açın.")

        operations.publish_in_transaction(store, month, fields["revision"], retention=retention, authorize=authorize_publish)
        return "Plan personele yayımlandı.", month + "-01"
    if path == "/manager/period-lock" and set(fields) == {"month", "expected", "locked", "reason", "confirm"}:
        month = scheduling.validate_month(fields["month"])
        if fields["confirm"] != "yes" or fields["expected"] not in ("0", "1") or fields["locked"] not in ("0", "1"):
            raise ValueError("Dönem kilidi isteğini açıkça onaylayın.")
        locked = fields["locked"] == "1"
        reason = " ".join(fields["reason"].split())
        if len(reason) > 200 or (not locked and not reason):
            raise ValueError("Kilidi açarken gerekçe yazın; en fazla 200 karakter olabilir.")

        def authorize_lock():
            authorize()
            if (month in store.locked_periods()) != (fields["expected"] == "1"):
                raise ValueError("Dönemin kilit durumu değişti; arşivi yeniden açın.")

        store.set_period_locked(month, locked, reason, authorize=authorize_lock, require_archive=True)
        return "Dönem kilidi güncellendi.", month + "-01"
    if path == "/manager/template-print" and set(fields) == {
        "kind", "index", "snapshot", "orientation", "paper", "fit_width", "fit_height",
    }:
        kind = fields["kind"]
        if kind not in ("schedule", "attendance") or not re.fullmatch(r"[0-5]", fields["index"]):
            raise ValueError("Şablon seçimi geçersiz.")
        if fields["orientation"] not in ("portrait", "landscape") or fields["paper"] not in ("A4", "A3", "A5", "Letter"):
            raise ValueError("Baskı yönü veya kâğıt boyutu geçersiz.")
        index = int(fields["index"])
        if index >= len(scheduling.table_template_status(kind)["sheets"]):
            raise ValueError("Şablon sayfası bulunamadı.")
        current = store.workbook_settings()
        settings = deepcopy(current)
        sheet = settings.setdefault("sheets", {}).setdefault(
            f"{kind}:template:{index}", {"cells": {}, "hide_notes": False, "zoom": 55 if kind == "schedule" else 100})
        setup = sheet.setdefault("page_setup", {})
        setup.update(orientation=fields["orientation"], paper=fields["paper"])
        for key in ("fit_width", "fit_height"):
            if fields[key]:
                if not re.fullmatch(r"[0-9]{1,2}", fields[key]):
                    raise ValueError("Sığdırma değeri 0–20 arasında olmalıdır.")
                setup[key] = int(fields[key])
        settings = scheduling.normalize_workbook_settings(settings)

        def authorize_template():
            authorize()
            if _fingerprint(store.workbook_settings()) != fields["snapshot"]:
                raise ValueError("Şablon ayarları başka bir işlemde değişti; önizlemeyi yenileyin.")

        store.save_workbook_settings(settings, authorize=authorize_template)
        return "Genel şablonun baskı ayarları kaydedildi.", None
    if path == "/manager/people-add" and set(fields) == {"name"}:
        store.add_person(fields["name"], authorize=authorize)
        return "Personel eklendi.", None
    if path == "/manager/task-add" and set(fields) == {"date", "section", "shift", "assignee_id", "due_date", "text"}:
        store.add_handover_note({**fields, "kind": "task", "assignee_id": _person_id(fields["assignee_id"])},
                                authorize=authorize)
        return "Görev oluşturuldu.", fields["date"]
    if path == "/manager/task-state":
        action = fields.get("action")
        if action == "check" and set(fields) == {"id", "action", "index", "expected"}:
            if not re.fullmatch(r"[0-9]{1,2}", fields["index"]) or fields["expected"] not in ("0", "1"):
                raise ValueError("Kontrol adımı geçersiz.")
            expected = fields["expected"] == "1"
            store.update_handover_note(fields["id"], checklist_index=int(fields["index"]), checked=not expected,
                                       expected_checked=expected, authorize=authorize)
        elif set(fields) == {"id", "action"} and action == "receive":
            store.update_handover_note(fields["id"], receive=True, authorize=authorize)
        elif set(fields) == {"id", "action"} and action in ("read", "claimed", "completed"):
            store.update_handover_note(fields["id"], status=action, authorize=authorize)
        else:
            raise ValueError("Görev işlemi geçersiz.")
        return "Görev durumu kaydedildi.", None
    if path == "/manager/schedule-row" and set(fields) == {"month", "revision", "employee_id", "section"}:
        month = scheduling.validate_month(fields["month"])
        person_id = _person_id(fields["employee_id"])
        row_id = secrets.token_hex(16)

        def prepare_row():
            people = store.people()
            if person_id not in {p["id"] for p in people if p["active"]}:
                raise ValueError("Aktif personel seçilmelidir.")
            entries = store.schedule_month(month)["entries"]
            entries.append({"row_id": row_id, "employee_id": person_id, "section": fields["section"], "days": {}})
            return scheduling.normalize_schedule_entries(month, entries, people)

        if not re.fullmatch(r"(?:[a-f0-9]{32})?", fields["revision"]):
            raise ValueError("Çizelge sürümü geçersiz.")
        revision = store.save_schedule_month(month, [], fields["revision"], prepare_payload=prepare_row, authorize=authorize)
        if revision is None:
            raise ValueError("Çizelge değişti; güncel ayı yeniden açın.")
        return "Vardiya satırı eklendi.", month + "-01"
    if path == "/manager/attendance-cell" and set(fields) == {"day", "employee_id", "revision", "code", "action"}:
        day = date.fromisoformat(fields["day"]).isoformat()
        month = scheduling.validate_month(day[:7])
        person_id = _person_id(fields["employee_id"])
        if fields["action"] not in ("save", "automatic") or not re.fullmatch(r"(?:[a-f0-9]{32})?", fields["revision"]):
            raise ValueError("Puantaj hücre isteği geçersiz.")

        def prepare_cell():
            attendance, _, saved = attendance_snapshot.calculate(store, month)
            if person_id not in {row["employee_id"] for row in attendance["rows"]}:
                raise ValueError("Personel bu ayın puantajında bulunamadı.")
            codes = saved["overrides"].setdefault(day, {})
            if fields["action"] == "automatic":
                codes.pop(str(person_id), None)
                if not codes:
                    saved["overrides"].pop(day)
            else:
                codes[str(person_id)] = scheduling.normalize_attendance_code(fields["code"])
            saved["overrides"] = scheduling.normalize_attendance_overrides(month, saved["overrides"], store.people())
            return {key: saved[key] for key in ("overrides", "deductions", "roster", "overtime")}

        revision = store._save_month("attendance_months", month, None, fields["revision"],
                                    "attendance.mobile_edit", f"Mobil puantaj hücresi düzenlendi: {day}",
                                    prepare_payload=prepare_cell, authorize=authorize)
        if revision is None:
            raise ValueError("Puantaj değişti; güncel ayı yeniden açın.")
        return "Puantaj hücresi kaydedildi.", day
    raise ValueError("Yönetici işlemi veya alanları geçersiz.")


def attendance_excel(store, month):
    attendance, _, _ = attendance_snapshot.calculate(store, scheduling.validate_month(month))
    with TemporaryDirectory() as directory:
        path = Path(directory) / f"PUANTAJ_{month}.xlsx"
        scheduling.export_attendance_xlsx(path, month, attendance,
                                          scheduling.repair_workbook_settings(store.workbook_settings()))
        return path.read_bytes(), path.name
