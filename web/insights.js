/* Aşama 6: rapor filtre hafızası, ay grafikleri, kişisel vardiya kartı, görev panosu ve devir notları. */

/* ---------- Rapor filtre hafızası ---------- */

const FILTER_MEMORY_KEY = "vp.reportFilters";
const FILTER_MEMORY_IDS = ["report-person", "report-program-person", "history-action", "balancing-weeks",
  "pdks-tolerance", "chart-month-kind", "personal-card-person"];
const filterMemoryDispatched = new Map();
let filterMemoryRestoring = false;

function filterMemoryAll() {
  try { return JSON.parse(localStorage.getItem(FILTER_MEMORY_KEY) || "{}") || {}; } catch { return {}; }
}

function filterMemoryGet(id, fallback = "") {
  const value = filterMemoryAll()[id];
  return value === undefined ? fallback : value;
}

function filterMemorySet(id, value) {
  const all = filterMemoryAll();
  all[id] = value;
  try { localStorage.setItem(FILTER_MEMORY_KEY, JSON.stringify(all)); } catch { /* depolama kapalı */ }
}

function filterMemoryRestore(root = document) {
  const saved = filterMemoryAll();
  for (const id of FILTER_MEMORY_IDS) {
    const element = root.querySelector ? root.querySelector(`#${id}`) || (root.id === id ? root : null) : null;
    if (!element || element.dataset.memoryRestored || saved[id] === undefined) continue;
    const value = String(saved[id]);
    if (element.tagName === "SELECT" && ![...element.options].some((option) => option.value === value)) continue;
    element.dataset.memoryRestored = "1";
    if (element.value === value) continue;
    element.value = value;
    const last = filterMemoryDispatched.get(id) || 0;
    if (Date.now() - last > 1500) {
      filterMemoryDispatched.set(id, Date.now());
      filterMemoryRestoring = true;
      try { element.dispatchEvent(new Event("change", { bubbles: true })); } finally { filterMemoryRestoring = false; }
    }
  }
}

document.addEventListener("change", (event) => {
  const target = event.target;
  if (target && FILTER_MEMORY_IDS.includes(target.id) && !filterMemoryRestoring) {
    filterMemorySet(target.id, target.value);
  }
}, true);

if (typeof MutationObserver !== "undefined") {
  let pending = false;
  new MutationObserver(() => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; filterMemoryRestore(document); });
  }).observe(document.documentElement, { childList: true, subtree: true });
}

/* ---------- Ay grafikleri ---------- */

const INSIGHT_CODE_COLORS = {
  X: "#237b55", "G.Ç": "#4f8fbf", H: "#9aa7a0", S: "#d69a2d", R: "#c4574e", "Ü": "#8d6bb3", Y: "#5fb39a",
};

function insightHours(value) {
  return (Math.round((Number(value) || 0) * 10) / 10).toLocaleString("tr-TR");
}

function insightBarChart(items, { unit = "saat", max = 0, stacked = null } = {}) {
  if (!items.length) return '<p class="archive-empty">Bu ay için veri yok.</p>';
  const top = max || Math.max(1, ...items.map((item) => item.value));
  const rowHeight = 26;
  const labelWidth = 170;
  const width = 640;
  const barWidth = width - labelWidth - 70;
  const height = items.length * rowHeight + 10;
  const bars = items.map((item, index) => {
    const y = index * rowHeight + 4;
    const total = Math.max(0, item.value) / top * barWidth;
    const extra = stacked && item[stacked] ? Math.min(total, item[stacked] / top * barWidth) : 0;
    return `<g class="insight-bar"><title>${escapeHtml(item.label)}: ${insightHours(item.value)} ${unit}${extra ? ` (FM ${insightHours(item[stacked])})` : ""}</title>
      <text x="${labelWidth - 8}" y="${y + 15}" text-anchor="end">${escapeHtml(item.label.length > 24 ? `${item.label.slice(0, 23)}…` : item.label)}</text>
      <rect x="${labelWidth}" y="${y}" width="${Math.max(1, total - extra).toFixed(1)}" height="${rowHeight - 8}" rx="3" class="insight-bar-main"></rect>
      ${extra ? `<rect x="${(labelWidth + total - extra).toFixed(1)}" y="${y}" width="${extra.toFixed(1)}" height="${rowHeight - 8}" rx="3" class="insight-bar-extra"></rect>` : ""}
      <text x="${(labelWidth + total + 6).toFixed(1)}" y="${y + 15}" class="insight-bar-value">${insightHours(item.value)}</text></g>`;
  }).join("");
  return `<svg class="insight-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Çubuk grafik">${bars}</svg>`;
}

function insightCodeChart(totals) {
  const entries = Object.entries(totals).filter(([, count]) => count > 0).sort((a, b) => b[1] - a[1]);
  const sum = entries.reduce((total, [, count]) => total + count, 0);
  if (!sum) return '<p class="archive-empty">Bu ay için kod yok.</p>';
  let x = 0;
  const segments = entries.map(([code, count]) => {
    const width = count / sum * 600;
    const color = INSIGHT_CODE_COLORS[code] || "#7d8f86";
    const part = `<rect x="${x.toFixed(1)}" y="0" width="${width.toFixed(1)}" height="28" fill="${color}"><title>${escapeHtml(code)}: ${count} gün</title></rect>`;
    x += width;
    return part;
  }).join("");
  const legend = entries.map(([code, count]) => `<li><span class="insight-swatch" style="background:${INSIGHT_CODE_COLORS[code] || "#7d8f86"}"></span>${escapeHtml(code)} <strong>${count}</strong> <small>(%${Math.round(count / sum * 100)})</small></li>`).join("");
  return `<svg class="insight-chart insight-stack" viewBox="0 0 600 28" role="img" aria-label="Kod dağılımı">${segments}</svg><ul class="insight-legend">${legend}</ul>`;
}

function insightDailyChart(dates, rows) {
  if (!dates.length) return "";
  const counts = dates.map((day) => rows.reduce((total, row) => total + (["X", "G.Ç", "Y"].includes((row.codes || {})[day]) ? 1 : 0), 0));
  const top = Math.max(1, ...counts);
  const width = 640;
  const height = 150;
  const step = (width - 40) / dates.length;
  const bars = counts.map((count, index) => {
    const barHeight = count / top * (height - 40);
    const date = new Date(`${dates[index]}T12:00:00`);
    const weekend = date.getDay() === 0 || date.getDay() === 6;
    return `<g><title>${dates[index]}: ${count} kişi çalışıyor</title>
      <rect x="${(30 + index * step + 1).toFixed(1)}" y="${(height - 22 - barHeight).toFixed(1)}" width="${Math.max(2, step - 2).toFixed(1)}" height="${barHeight.toFixed(1)}" rx="2" class="${weekend ? "insight-day-weekend" : "insight-day"}"></rect>
      <text x="${(30 + index * step + step / 2).toFixed(1)}" y="${height - 8}" text-anchor="middle" class="insight-axis">${date.getDate()}</text></g>`;
  }).join("");
  return `<svg class="insight-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Günlük çalışan sayısı">
    <text x="4" y="14" class="insight-axis">${top}</text><line x1="28" x2="${width}" y1="${height - 22}" y2="${height - 22}" class="insight-axis-line"></line>${bars}</svg>`;
}

async function openMonthCharts(month = state.attendanceMonth || state.scheduleMonth) {
  const data = await request(`/api/attendance?month=${encodeURIComponent(month)}`);
  const attendance = data.attendance || data;
  const rows = attendance.rows || [];
  const dates = attendance.dates || [];
  const dialog = extrasDialog("month-charts-dialog", `Grafikler · ${extrasMonthLabel(month)}`,
    "Puantajdan hesaplanır; çubukların üzerine gelince ayrıntı görünür.");
  const body = dialog.querySelector(".extras-body");
  const codeTotals = {};
  rows.forEach((row) => Object.values(row.codes || {}).forEach((code) => { if (code) codeTotals[code] = (codeTotals[code] || 0) + 1; }));
  const hourItems = rows.map((row) => ({
    label: row.name, value: Math.max(0, (row.worked_hours || 0) - (row.break_hours || 0)), overtime: row.overtime_hours || 0,
  })).sort((a, b) => b.value - a.value);
  const overtimeItems = rows.filter((row) => row.overtime_hours > 0)
    .map((row) => ({ label: row.name, value: row.overtime_hours })).sort((a, b) => b.value - a.value);
  const totalHours = hourItems.reduce((total, item) => total + item.value, 0);
  const totalOvertime = overtimeItems.reduce((total, item) => total + item.value, 0);
  body.innerHTML = `<div class="insight-kpis">
      <div><span>Personel</span><strong>${rows.length}</strong></div>
      <div><span>Net çalışma</span><strong>${insightHours(totalHours)} sa</strong></div>
      <div><span>Fazla mesai</span><strong>${insightHours(totalOvertime)} sa</strong></div>
      <div><span>Kişi başı ortalama</span><strong>${insightHours(rows.length ? totalHours / rows.length : 0)} sa</strong></div>
    </div>
    <label class="extras-search insight-select"><span>Grafik</span><select id="chart-month-kind">
      <option value="hours">Kişi başı net çalışma (FM vurgulu)</option>
      <option value="overtime">Fazla mesai sıralaması</option>
      <option value="codes">Puantaj kod dağılımı</option>
      <option value="daily">Günlük çalışan sayısı</option>
    </select></label>
    <div class="insight-panel" id="chart-month-panel"></div>`;
  const panel = body.querySelector("#chart-month-panel");
  const select = body.querySelector("#chart-month-kind");
  const paint = () => {
    const kind = select.value;
    panel.innerHTML = kind === "overtime" ? insightBarChart(overtimeItems)
      : kind === "codes" ? insightCodeChart(codeTotals)
      : kind === "daily" ? insightDailyChart(dates, rows)
      : `${insightBarChart(hourItems, { stacked: "overtime" })}<p class="insight-note"><span class="insight-swatch insight-swatch-main"></span>Net çalışma <span class="insight-swatch insight-swatch-extra"></span>Bunun fazla mesai kısmı</p>`;
  };
  select.addEventListener("change", paint);
  paint();
  showExtras(dialog);
}

/* ---------- Kişisel vardiya kartı (PNG) ---------- */

const PERSONAL_KIND_STYLE = {
  work: ["#e6f4ed", "#1d5e3b"], weekly_off: ["#eef1ef", "#55665d"], overnight_exit: ["#e7f0f8", "#2f5f86"],
  annual_leave: ["#fff3dc", "#8a5300"], sick_leave: ["#fbe9e7", "#a4352e"], unpaid_leave: ["#f1ebf8", "#5e4486"],
};

function personalDayText(item) {
  if (!item) return ["", ""];
  if (item.kind === "work") return [`${item.start}–${item.end}`, ""];
  return ["", ""];
}

function personalCardCanvas(name, month, days, title, revision) {
  const [year, monthNumber] = month.split("-").map(Number);
  const first = new Date(year, monthNumber - 1, 1);
  const count = new Date(year, monthNumber, 0).getDate();
  const offset = (first.getDay() + 6) % 7;
  const weeks = Math.ceil((offset + count) / 7);
  const cell = 150;
  const header = 180;
  const canvas = document.createElement("canvas");
  canvas.width = cell * 7 + 40;
  canvas.height = header + 36 + weeks * (cell * 0.72) + 60;
  const ctx = canvas.getContext("2d");
  const rowHeight = cell * 0.72;
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = "#1d5e3b";
  ctx.fillRect(0, 0, canvas.width, 110);
  ctx.fillStyle = "#ffffff";
  ctx.font = "bold 38px Segoe UI, Arial, sans-serif";
  ctx.fillText(name, 24, 56);
  ctx.font = "22px Segoe UI, Arial, sans-serif";
  ctx.fillText(`Görev: ${title || "Belirtilmemiş"}`, 24, 92);
  ctx.fillText(`${extrasMonthLabel(month)} vardiya programı`, 24, 124);
  const work = Object.values(days).filter((item) => item.kind === "work").length;
  ctx.fillStyle = "#20362e";
  ctx.font = "20px Segoe UI, Arial, sans-serif";
  ctx.fillText(`${work} çalışma günü`, 24, 158);
  const names = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"];
  ctx.font = "bold 18px Segoe UI, Arial, sans-serif";
  names.forEach((label, index) => { ctx.fillStyle = index >= 5 ? "#a4352e" : "#55665d"; ctx.fillText(label, 20 + index * cell + 8, header + 24); });
  for (let day = 1; day <= count; day += 1) {
    const position = offset + day - 1;
    const x = 20 + (position % 7) * cell;
    const y = header + 36 + Math.floor(position / 7) * rowHeight;
    const iso = `${month}-${String(day).padStart(2, "0")}`;
    const item = days[iso];
    const [fill, ink] = item ? (item.fill_color && item.kind === "work" ? [item.fill_color, "#102a3d"] : PERSONAL_KIND_STYLE[item.kind] || ["#f2f5f2", "#20362e"]) : ["#fafbfa", "#9aa7a0"];
    ctx.fillStyle = fill;
    ctx.fillRect(x + 3, y + 3, cell - 6, rowHeight - 6);
    ctx.strokeStyle = "#dce5df";
    ctx.strokeRect(x + 3, y + 3, cell - 6, rowHeight - 6);
    ctx.fillStyle = "#55665d";
    ctx.font = "bold 18px Segoe UI, Arial, sans-serif";
    ctx.fillText(String(day), x + 12, y + 26);
    const [main, sub] = personalDayText(item);
    ctx.fillStyle = ink;
    ctx.font = "bold 20px Segoe UI, Arial, sans-serif";
    ctx.fillText(main.length > 13 ? `${main.slice(0, 12)}…` : main, x + 12, y + 60);
    if (sub) {
      ctx.font = "16px Segoe UI, Arial, sans-serif";
      ctx.fillText(sub.length > 16 ? `${sub.slice(0, 15)}…` : sub, x + 12, y + 84);
    }
  }
  ctx.fillStyle = "#64766e";
  ctx.font = "15px Segoe UI, Arial, sans-serif";
  ctx.fillText(`Vardiya Puantaj · Plan sürümü ${revision.slice(0, 8)} · ${new Date().toLocaleDateString("tr-TR")}`, 24, canvas.height - 22);
  return canvas;
}

function personalDays(entries, employeeId) {
  const days = {};
  entries.filter((entry) => String(entry.employee_id) === String(employeeId))
    .forEach((entry) => Object.entries(entry.days || {}).forEach(([day, item]) => {
      if (item.kind === "work" && (!days[day] || days[day].kind !== "work")) {
        days[day] = { kind: "work", start: item.start || "", end: item.end || "" };
      }
    }));
  return days;
}

function personalCardClipboardText(name, title, month, days, revision) {
  const workLines = Object.entries(days)
    .filter(([, item]) => item.kind === "work")
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([day, item]) => {
      const label = new Intl.DateTimeFormat("tr-TR", { day: "2-digit", month: "long" })
        .format(new Date(`${day}T12:00:00`));
      return `${label}: ${item.start}–${item.end}`;
    });
  return [
    `Personel: ${name}`,
    `Görev: ${title || "Belirtilmemiş"}`,
    `Dönem: ${extrasMonthLabel(month)}`,
    `Plan sürümü: ${revision.slice(0, 8)}`,
    "",
    ...workLines,
  ].join("\n");
}

function personalSafeName(text) {
  return text.normalize("NFKD").replace(/[^\w\- ]+/g, "").trim().replace(/\s+/g, "_") || "personel";
}

async function openPersonalCard(month = state.scheduleMonth || state.attendanceMonth, employeeId = "") {
  const data = await request(`/api/schedule?month=${encodeURIComponent(month)}`);
  const entries = data.entries || data.schedule?.entries || [];
  const revision = String(data.revision || "");
  if (!revision) throw new Error("Plan sürümü bulunamadı; kişisel kart oluşturulmadı.");
  const planned = [...new Set(entries.map((entry) => String(entry.employee_id)))];
  const people = state.people.filter((person) => planned.includes(String(person.id)))
    .sort((a, b) => a.name.localeCompare(b.name, "tr"));
  const dialog = extrasDialog("personal-card-dialog", `Kişisel vardiya kartı · ${extrasMonthLabel(month)}`,
    "Her çalışana kendi ayını gösteren görsel; WhatsApp veya e-postayla paylaşılabilir.");
  const body = dialog.querySelector(".extras-body");
  if (!people.length) {
    body.innerHTML = '<p class="archive-empty">Bu ay vardiya listesinde personel yok.</p>';
    showExtras(dialog);
    return;
  }
  const selected = employeeId || filterMemoryGet("personal-card-person", "");
  body.innerHTML = `<div class="personal-card-controls">
      <label class="extras-search"><span>Personel</span><select id="personal-card-person">${people.map((person) =>
        `<option value="${person.id}"${String(person.id) === String(selected) ? " selected" : ""}>${escapeHtml(person.name)}</option>`).join("")}</select></label>
      <button class="button button-primary" type="button" data-personal="download">PNG indir</button>
      <button class="button button-light" type="button" data-personal="copy">Panoya kopyala</button>
      <button class="button button-light" type="button" data-personal="copy-text">Güvenli metni kopyala</button>
      <button class="button button-light" type="button" data-personal="all">Herkesin kartını indir</button>
    </div>
    <p class="personal-card-privacy-note">Paylaşım yalnızca ad, görev, çalışma saatleri ve plan sürümünü içerir; izin türü/nedeni, notlar ve iletişim bilgileri eklenmez.</p>
    <div class="personal-card-preview" id="personal-card-preview"></div>`;
  const select = body.querySelector("#personal-card-person");
  const preview = body.querySelector("#personal-card-preview");
  let canvas = null;
  let title = "";
  let profileRequest = 0;
  const currentName = () => select.selectedOptions[0]?.textContent || "";
  const paint = () => {
    canvas = personalCardCanvas(currentName(), month, personalDays(entries, select.value), title, revision);
    preview.replaceChildren(canvas);
  };
  const loadRole = async () => {
    const employeeId = select.value;
    const requestId = ++profileRequest;
    title = "";
    paint();
    const profile = await request(
      `/api/employee-profile?employee_id=${encodeURIComponent(employeeId)}&fields=title`,
    );
    if (requestId !== profileRequest) return;
    title = typeof profile.title === "string" ? profile.title : "";
    paint();
  };
  const download = (target, name) => new Promise((resolve) => target.toBlob((blob) => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `Vardiya_${personalSafeName(name)}_${month}.png`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 4000);
    resolve();
  }, "image/png"));
  select.addEventListener("change", paint);
  body.querySelector(".personal-card-controls").addEventListener("click", (event) => {
    const action = event.target.closest("[data-personal]")?.dataset.personal;
    if (!action) return;
    extrasRun(event.target.closest("button"), async () => {
      if (action === "download") {
        await download(canvas, currentName());
      } else if (action === "copy") {
        if (!navigator.clipboard?.write || typeof ClipboardItem === "undefined") throw new Error("Bu pencere panoya görsel kopyalamayı desteklemiyor; “PNG indir” kullanın.");
        const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        toast("Kart panoya kopyalandı; WhatsApp'ta Ctrl+V ile yapıştırabilirsiniz.");
        return;
      } else if (action === "copy-text") {
        if (!navigator.clipboard?.writeText) throw new Error("Bu pencerede metni panoya kopyalama desteklenmiyor.");
        await navigator.clipboard.writeText(personalCardClipboardText(
          currentName(), title, month, personalDays(entries, select.value), revision,
        ));
        toast("Güvenli vardiya özeti panoya kopyalandı.");
        return;
      } else {
        for (const person of people) {
          const profile = await request(
            `/api/employee-profile?employee_id=${encodeURIComponent(person.id)}&fields=title`,
          );
          await download(personalCardCanvas(
            person.name, month, personalDays(entries, person.id), profile.title || "", revision,
          ), person.name);
          await new Promise((resolve) => setTimeout(resolve, 250));
        }
      }
      toast("Kart indirildi.");
    });
  });
  select.addEventListener("change", () => loadRole().catch((error) => toast(error.message, true)));
  await loadRole();
  showExtras(dialog);
}

/* ---------- Görev panosu ve vardiya devir notları ---------- */

function dutyMinutes(text) {
  const [hours, minutes] = String(text || "0:0").split(":").map(Number);
  return hours * 60 + minutes;
}

function dutyStatus(person, isToday) {
  if (!isToday) return ["", ""];
  const now = new Date();
  const minute = now.getHours() * 60 + now.getMinutes();
  const start = person.from_previous ? -1 : dutyMinutes(person.start);
  let end = dutyMinutes(person.end);
  if (!person.from_previous && person.overnight) end += 24 * 60;
  if (minute < start) return ["upcoming", "Başlayacak"];
  if (minute >= end) return ["done", "Bitti"];
  return ["now", "Şu an görevde"];
}

let dutyRefreshTimer = null;

function dutyLocalDate(date = new Date()) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

const DUTY_CATEGORY_LABELS = { official: "Resmî tatil", religious: "Dinî bayram", weekend: "Hafta sonu" };

async function openDutyBoard(day = dutyLocalDate()) {
  const dialog = extrasDialog("duty-board-dialog", "Görev panosu", "Günün vardiyaları bölüm bölüm; devir notlarıyla birlikte. Duvar ekranı için tam ekran açılabilir.");
  dialog.classList.add("duty-board-dialog");
  const body = dialog.querySelector(".extras-body");
  let shiftChoices = [];
  let checklistTemplates = [];
  let recurringTaskTemplates = [];
  let canManageRecurringTemplates = false;
  let pendingRecurring = null;
  const dateAssigneeDraft = new Map();
  const syncDateAssignees = (form) => {
    const container = form.querySelector("[data-date-assignees]");
    const enabled = form.elements.per_date_assignees.checked && form.elements.repeat.value !== "none";
    container.hidden = !enabled;
    if (!enabled) {
      container.replaceChildren();
      return;
    }
    const start = Date.parse(`${day}T00:00:00Z`);
    const end = Date.parse(`${form.elements.repeat_until.value}T00:00:00Z`);
    const step = form.elements.repeat.value === "daily" ? 1 : 7;
    const span = (end - start) / 86400000;
    const count = Math.floor(span / step) + 1;
    container.replaceChildren();
    if (!Number.isInteger(span) || span < 0 || span > 90 || count < 2 || count > 31) {
      container.textContent = "Önce 90 gün içinde 2–31 görev içeren tekrar bitiş tarihi seçin.";
      return;
    }
    for (let index = 1; index < count; index += 1) {
      const taskDate = new Date(start + index * step * 86400000).toISOString().slice(0, 10);
      const label = document.createElement("label");
      label.textContent = `${taskDate} sorumlusu`;
      const select = form.elements.assignee_id.cloneNode(true);
      select.name = `date_assignee_${taskDate}`;
      select.setAttribute("aria-label", `${taskDate} sorumlusu`);
      select.required = true;
      select.value = dateAssigneeDraft.get(taskDate) ?? form.elements.assignee_id.value;
      label.append(select);
      container.append(label);
    }
    if (canManageRecurringTemplates) {
      const suggest = document.createElement("button");
      suggest.type = "button";
      suggest.className = "button button-outline";
      suggest.dataset.recurringAssigneeSuggest = "";
      suggest.textContent = "Kayıtlı vardiyalardan sorumlu öner";
      const result = document.createElement("p");
      result.dataset.recurringAssigneeResult = "";
      result.setAttribute("role", "status");
      container.append(suggest, result);
    }
  };
  const hasDutyDraft = () => {
    const form = body.querySelector("#duty-note-form");
    return form && (["section", "shift_choice", "shift", "assignee_id", "due_date", "text", "template_id",
      "checklist", "repeat_until", "recurring_template_id", "recurring_template_name"]
      .some((name) => form.elements[name]?.value) || form.elements.repeat.value !== "none");
  };
  const shift = (offset) => {
    const date = new Date(`${day}T12:00:00`);
    date.setDate(date.getDate() + offset);
    return dutyLocalDate(date);
  };
  const render = async (savedTemplateDraft = null) => {
    const data = await request(`/api/duty-board?date=${day}`);
    const validPersonId = (id) => Number.isSafeInteger(id) && id > 0;
    const assignees = data.assignees.filter((person) => validPersonId(person.id));
    shiftChoices = (data.shift_choices || []).filter((item) => validPersonId(item.employee_id));
    const unsafePeople = assignees.length !== data.assignees.length ||
      shiftChoices.length !== (data.shift_choices || []).length;
    checklistTemplates = data.checklist_templates || [];
    recurringTaskTemplates = data.recurring_task_templates || [];
    canManageRecurringTemplates = data.can_manage_recurring_templates === true;
    const isToday = day === dutyLocalDate();
    const sectionNames = data.sections.map((section) => section.name);
    const assigneeNames = new Map(assignees.map((person) => [person.id, person.name]));
    const assigneeLabel = (id) => validPersonId(id)
      ? assigneeNames.get(id) || "Etkin olmayan personel"
      : "Kimlik güvenle okunamadığı için personel gösterilemiyor";
    const filter = filterMemoryGet("duty-section-filter", "");
    const visible = data.sections.filter((section) => !filter || section.name === filter);
    const title = new Date(`${day}T12:00:00`).toLocaleDateString("tr-TR", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const oldTemplateForm = body.querySelector("#duty-template-form");
    const unchangedTemplate = savedTemplateDraft && oldTemplateForm &&
      oldTemplateForm.elements.name.value === savedTemplateDraft.name && oldTemplateForm.elements.steps.value === savedTemplateDraft.steps;
    const templateDraft = oldTemplateForm && !unchangedTemplate
      ? {name:oldTemplateForm.elements.name.value, steps:oldTemplateForm.elements.steps.value,
         open:oldTemplateForm.closest("details").open} : null;
    body.innerHTML = `<div class="duty-toolbar">
        <button class="button button-light" type="button" data-duty="prev" aria-label="Önceki gün">‹</button>
        <input type="date" id="duty-date" value="${day}" aria-label="Gün">
        <button class="button button-light" type="button" data-duty="next" aria-label="Sonraki gün">›</button>
        <button class="button button-light" type="button" data-duty="today">Bugün</button>
        <label class="duty-filter">Bölüm <select id="duty-section-filter"><option value="">Tümü</option>${sectionNames.map((name) =>
          `<option${name === filter ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></label>
        <button class="button button-light" type="button" data-duty="fullscreen">Tam ekran</button>
      </div>
      <h3 class="duty-title">${escapeHtml(title)}${DUTY_CATEGORY_LABELS[data.category] ? ` <small>${DUTY_CATEGORY_LABELS[data.category]}</small>` : ""}</h3>
      <div class="duty-grid">${visible.length ? visible.map((section) => `<section class="duty-section">
          <h4>${escapeHtml(section.name)} <small>${section.people.length} kişi</small></h4>
          <ul>${section.people.map((person) => {
            const [status, label] = dutyStatus(person, isToday);
            return `<li class="duty-person" data-status="${status}">
              <span class="duty-dot" style="${person.color ? `background:${escapeHtml(person.color)}` : ""}"></span>
              <span class="duty-name">${escapeHtml(person.name)}</span>
              <span class="duty-time">${person.from_previous ? "dünden → " : ""}${escapeHtml(person.start)}–${escapeHtml(person.end)}${person.label ? ` · ${escapeHtml(person.label)}` : ""}</span>
              ${label ? `<span class="duty-badge">${label}</span>` : ""}</li>`;
          }).join("")}</ul></section>`).join("") : '<p class="archive-empty">Bu gün için planlanmış vardiya yok.</p>'}</div>
      ${data.off.length ? `<p class="duty-off"><strong>Çalışmayanlar:</strong> ${data.off.map((item) => `${escapeHtml(item.name)} <small>(${escapeHtml(item.status || "")})</small>`).join(", ")}</p>` : ""}
      <section class="duty-notes">
        <h4>Vardiya devir notları</h4>
        <ul class="duty-note-list">${data.notes.length ? data.notes.map((note) => `<li class="duty-note${note.done ? " is-done" : ""}">
            <p>${escapeHtml(note.text)}</p>
            <small>${escapeHtml([note.kind === "task" ? "Görev" : "Not", note.section, note.shift, note.author,
              note.template_name ? `Kontrol şablonu: ${note.template_name}` : "",
              note.recurring_request_id ? "Tekrarlanan görev serisi" : "",
              note.assignee_id ? `Sorumlu: ${assigneeLabel(note.assignee_id)}` : "",
              note.shift_link ? `Vardiya başlangıç günü: ${note.shift_link.date || note.date}` : "",
              note.shift_link ? `Vardiya personeli: ${assigneeLabel(note.shift_link.employee_id)}` : "",
              note.shift_link ? `Bağlanan saatler: ${note.shift_link.start}–${note.shift_link.end}` : "",
              note.shift_link ? (note.shift_link_current ? "Kayıtlı vardiyaya bağlı" : "Bağlı vardiya değişmiş veya kaldırılmış") : "",
              note.due_date ? `Son tarih: ${note.due_date}` : "",
              !note.done && /^\d{4}-\d{2}-\d{2}$/.test(note.due_date || "") && note.due_date < day
                ? "Seçili güne göre gecikti" : "",
              note.read_by ? `Okuyan: ${note.read_by}` : "",
              note.received_by ? `Teslim teyidi veren oturum: ${note.received_by} · ${note.received_at}` : "",
              note.claimed_by ? `Üstlenen: ${note.claimed_by}` : ""].filter(Boolean).join(" · "))}</small>
            ${note.checklist?.length ? `<div class="duty-checklist"><strong>Kontrol adımları</strong>${note.checklist.map((item, index) =>
              `<label><input type="checkbox" data-check-note="${escapeHtml(note.id)}" data-check-index="${index}" data-check-previous="${item.checked}"${item.checked ? " checked" : ""}${note.done ? " disabled" : ""}> ${escapeHtml(item.text)}${item.checked_by ? ` · ${escapeHtml(item.checked_by)}` : ""}</label>`).join("")}
              ${note.status === "claimed" && !note.received_at ? `<button class="button button-outline" type="button" data-note-receive="${escapeHtml(note.id)}"${note.checklist.every((item) => item.checked) ? "" : " disabled"}>Teslim aldığımı teyit et</button>` : ""}
              <small>Tüm adımlar ve teslim teyidi olmadan görev tamamlanmaz.</small>
              <small>Teyit açık oturum adına kaydedilir; personel kimliğinin doğrulanması değildir.</small></div>` : ""}
            <strong>${({ open: "Açık", read: "Okundu", claimed: "Üstlenildi", completed: "Tamamlandı" })[note.status] || "Açık"}</strong>
            ${note.status === "open" ? `<button class="button button-outline" type="button" data-note-transition="read" data-note-id="${escapeHtml(note.id)}">Okundu olarak işaretle</button>` : ""}
            ${["open", "read"].includes(note.status) ? `<button class="button button-outline" type="button" data-note-transition="claimed" data-note-id="${escapeHtml(note.id)}">Üstlen</button>` : ""}
            ${note.status === "claimed" ? `<button class="button button-outline" type="button" data-note-transition="completed" data-note-id="${escapeHtml(note.id)}"${note.checklist?.length && (!note.received_at || !note.checklist.every((item) => item.checked)) ? " disabled" : ""}>Tamamla</button>` : ""}
            <button class="icon-button" type="button" data-note-delete="${escapeHtml(note.id)}" aria-label="Notu sil">×</button></li>`).join("")
          : '<li class="archive-empty">Bu gün için devir notu yok.</li>'}</ul>
        <form class="duty-note-form" id="duty-note-form">
          <select name="kind" aria-label="Kayıt türü"><option value="note">Bilgi notu</option><option value="task">Takip edilecek görev</option></select>
          <select name="section" aria-label="Bölüm"><option value="">Bölüm seçin</option>${data.available_sections.map((name) =>
            `<option>${escapeHtml(name)}</option>`).join("")}</select>
          <select name="shift_choice" aria-label="Kayıtlı vardiya bağlantısı" hidden>
            <option value="">Kayıtlı vardiya seçmeden devam et</option>${shiftChoices.map((item, index) =>
              `<option value="${index + 1}">${escapeHtml(`${item.date} · ${item.section} · ${item.name} · ${item.start}–${item.end}`)}</option>`).join("")}</select>
          <input name="shift" maxlength="40" placeholder="Vardiya (ör. Akşam)" aria-label="Vardiya">
          <select name="assignee_id" aria-label="Sorumlu personel"><option value="">Sorumlu seçin</option>${assignees.map((person) =>
            `<option value="${person.id}">${escapeHtml(person.name)}</option>`).join("")}</select>
          <input name="due_date" type="date" min="${day}" aria-label="Son tarih">
          <input name="text" maxlength="500" required placeholder="Sonraki vardiyaya not (ör. kasa 2 arızalı)" aria-label="Not">
          <label class="duty-checklist-input" hidden>Görev kontrol şablonu
            <select name="template_id"><option value="">Şablon seçmeden devam et</option>${checklistTemplates.map((item) =>
              `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join("")}</select></label>
          <label class="duty-checklist-input" hidden>Kontrol adımları (isteğe bağlı; her satıra bir adım, en çok 20 adım ve adım başına 100 karakter)
            <textarea name="checklist" maxlength="2020" rows="2"></textarea></label>
          ${canManageRecurringTemplates ? `<label class="duty-checklist-input" hidden>Yinelenen görev şablonu
            <select name="recurring_template_id"><option value="">Şablon seçmeden devam et</option>${recurringTaskTemplates.map((item) =>
              `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join("")}</select></label>
            <div class="duty-checklist-input recurring-template-save" hidden>
              <input name="recurring_template_name" maxlength="80" placeholder="Yeniden kullanılabilir şablon adı" aria-label="Yinelenen görev şablonu adı">
              <button class="button button-outline" type="button" data-recurring-template-save>Şablon olarak kaydet</button>
            </div>` : ""}
          <label class="duty-checklist-input" hidden>Tekrar
            <select name="repeat"><option value="none">Tek görev</option><option value="daily">Her gün</option><option value="weekly">Her hafta</option></select></label>
          <label class="duty-checklist-input" hidden>Tekrar bitiş tarihi (dahil)
            <input name="repeat_until" type="date" min="${day}"></label>
          <label class="duty-checklist-input duty-per-date-toggle" hidden><input name="per_date_assignees" type="checkbox">
            Her tarih için farklı sorumlu seç</label>
          <div class="duty-checklist-input" data-date-assignees aria-live="polite" hidden></div>
          <button class="button button-primary" type="submit">Not ekle</button>
        </form>${unsafePeople ? '<p class="reports-warning">Kimliği güvenle okunamayan personel görev veya vardiya bağlantısı için seçilemez.</p>' : ""}<p class="controls-hint">Görevler için bölüm, vardiya, sorumlu ve son tarih zorunludur. İlk tarihte ana sorumlu kullanılır; diğer tarihler için farklı sorumlu seçilebilir. Kayıtlı vardiya seçilirse her sorumlunun ilgili tarihte aynı bölüm ve saatte tek bir kayıtlı vardiyası bulunmalıdır; aksi hâlde seri oluşturulmaz. Vardiya seçilmezse uygunluk doğrulanmaz. Son tarih aralığı her göreve aynen taşınır. Seri bir kerede oluşturulur, gelecekte otomatik görev eklenmez.</p>
        ${canManageRecurringTemplates ? `<details><summary>Yinelenen görev şablonlarını yönet</summary>
          <p>Şablonlar bölüm, vardiya, açıklama, kontrol adımları ve tekrar türünü saklar; sorumlu, görev tarihleri ve son tarih her seri için yeniden seçilir. Kaydetme görev oluşturmaz.</p>
          ${recurringTaskTemplates.length ? recurringTaskTemplates.map((item) => `<p>${escapeHtml(item.name)} <button type="button" class="button button-outline" data-recurring-template-delete="${escapeHtml(item.id)}">Şablonu sil</button></p>`).join("")
            : '<p class="archive-empty">Henüz yinelenen görev şablonu kaydedilmedi.</p>'}
        </details>` : ""}
        <details><summary>Görev kontrol şablonlarını yönet</summary>
          <p>Şablon seçilen görevde tüm adımlar zorunludur. Şablon silinirse daha önce oluşturulan görevler değişmez. Bu liste güvenlik prosedürünün yerini almaz.</p>
          <form id="duty-template-form" class="duty-note-form">
            <input name="name" maxlength="80" required aria-label="Şablon adı" placeholder="Görev türü veya şablon adı">
            <label class="duty-checklist-input">Zorunlu adımlar (her satıra bir adım; en çok 20 adım)
              <textarea name="steps" maxlength="2020" rows="2" required></textarea></label>
            <button type="submit" class="button button-primary">Şablon kaydet</button>
          </form>
          ${checklistTemplates.map((item) => `<p>${escapeHtml(item.name)} <button type="button" class="button button-outline" data-template-delete="${escapeHtml(item.id)}">Şablonu sil</button></p>`).join("")}
        </details>
      </section>`;
    if (templateDraft) {
      const form = body.querySelector("#duty-template-form");
      form.elements.name.value = templateDraft.name;
      form.elements.steps.value = templateDraft.steps;
      form.closest("details").open = templateDraft.open;
    }
  };
  body.onclick = (event) => {
    const action = event.target.closest("[data-duty]")?.dataset.duty;
    const remove = event.target.closest("[data-note-delete]");
    const transition = event.target.closest("[data-note-transition]");
    const receive = event.target.closest("[data-note-receive]");
    const removeTemplate = event.target.closest("[data-template-delete]");
    const removeRecurringTemplate = event.target.closest("[data-recurring-template-delete]");
    const saveRecurringTemplate = event.target.closest("[data-recurring-template-save]");
    const suggestAssignees = event.target.closest("[data-recurring-assignee-suggest]");
    if (action === "prev" || action === "next" || action === "today") {
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      day = action === "today" ? dutyLocalDate() : shift(action === "prev" ? -1 : 1);
      render().catch((error) => toast(error.message, true));
    } else if (action === "fullscreen") {
      if (document.fullscreenElement) document.exitFullscreen?.();
      else dialog.requestFullscreen?.().catch(() => toast("Tam ekran bu pencerede desteklenmiyor.", true));
    } else if (suggestAssignees) {
      const form = body.querySelector("#duty-note-form");
      const selected = shiftChoices[Number(form.elements.shift_choice.value) - 1];
      const assignee = Number(form.elements.assignee_id.value);
      if (!selected || !Number.isSafeInteger(assignee) || assignee !== selected.employee_id ||
          selected.section !== form.elements.section.value) {
        toast("Önce ana sorumluyla eşleşen kayıtlı vardiyayı seçin.", true);
        return;
      }
      const signature = JSON.stringify([...new FormData(form).entries()]);
      const requestedDay = day;
      const task = {date:day, kind:"task", section:selected.section, shift:`${selected.start}–${selected.end}`,
        assignee_id:assignee, due_date:day, text:"Önizleme",
        shift_link:{row_id:selected.row_id, employee_id:assignee, start:selected.start, end:selected.end, date:selected.date}};
      extrasRun(suggestAssignees, async () => {
        const preview = await request("/api/handover/recurring-assignees-preview", {
          method:"POST", vpPreview:true, vpSuppressSaved:true,
          body:JSON.stringify({task, repeat:form.elements.repeat.value, until:form.elements.repeat_until.value}),
        });
        if (!form.isConnected || !suggestAssignees.isConnected || day !== requestedDay ||
            JSON.stringify([...new FormData(form).entries()]) !== signature) {
          toast("Görev taslağı değişti; öneriler uygulanmadı.", true);
          return;
        }
        const result = form.querySelector("[data-recurring-assignee-result]");
        const missing = preview.dates.filter((item) => item.matches !== 1
          || !Number.isSafeInteger(item.employee_id) || item.employee_id < 1);
        if (missing.length) {
          result.textContent = `Öneriler uygulanmadı: ${missing.map((item) =>
            `${item.date}: ${item.matches === 1 ? "personel kimliği güvenle okunamadı"
              : item.matches ? `${item.matches} eşleşen vardiya` : "eşleşen vardiya yok"}`).join("; ")}. Sorumluları elle seçin.`;
          return;
        }
        if (preview.dates.some((item) => item.date !== day && dateAssigneeDraft.has(item.date)
            && dateAssigneeDraft.get(item.date) !== String(item.employee_id)) &&
            !confirm("Elle seçilmiş sorumluların yerine vardiya önerileri uygulansın mı?")) return;
        for (const item of preview.dates.filter((item) => item.date !== day)) {
          const field = form.elements.namedItem(`date_assignee_${item.date}`);
          if (!field || ![...field.options].some((option) => option.value === String(item.employee_id))) {
            throw new Error("Önerilen personel listesi değişti; panoyu yenileyin.");
          }
        }
        for (const item of preview.dates.filter((item) => item.date !== day)) {
          form.elements.namedItem(`date_assignee_${item.date}`).value = String(item.employee_id);
          dateAssigneeDraft.set(item.date, String(item.employee_id));
        }
        result.textContent = "Her tarihte tek eşleşen kayıtlı vardiya bulundu; önerileri kontrol edin. Vardiyalar kayıt sırasında yeniden doğrulanır.";
      });
    } else if (removeTemplate) {
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      if (!confirm("Şablon silinsin mi? Daha önce oluşturulan görevler değişmez.")) return;
      extrasRun(removeTemplate, async () => {
        await request("/api/handover-checklist-templates", {method:"POST", body:JSON.stringify({delete:removeTemplate.dataset.templateDelete})});
        await render();
      });
    } else if (removeRecurringTemplate) {
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      if (!confirm("Yinelenen görev şablonu silinsin mi? Daha önce oluşturulan görevler değişmez.")) return;
      extrasRun(removeRecurringTemplate, async () => {
        await request("/api/handover/recurring-templates", {
          method:"POST", body:JSON.stringify({delete:removeRecurringTemplate.dataset.recurringTemplateDelete}),
        });
        await render();
      });
    } else if (saveRecurringTemplate) {
      const form = body.querySelector("#duty-note-form");
      const name = form.elements.recurring_template_name.value.trim();
      const selectedChecklist = checklistTemplates.find((item) => item.id === form.elements.template_id.value);
      const checklist = selectedChecklist ? selectedChecklist.steps :
        String(form.elements.checklist.value || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
      if (form.elements.kind.value !== "task" || form.elements.repeat.value === "none") {
        toast("Yinelenen görev şablonu için günlük veya haftalık görev seçin.", true); return;
      }
      if (!name) { toast("Yinelenen görev şablonuna bir ad verin.", true); form.elements.recurring_template_name.focus(); return; }
      extrasRun(saveRecurringTemplate, async () => {
        const result = await request("/api/handover/recurring-templates", {method:"POST", body:JSON.stringify({
          name, section:form.elements.section.value, shift:form.elements.shift.value, text:form.elements.text.value,
          repeat:form.elements.repeat.value, checklist,
        })});
        recurringTaskTemplates.push(result.template);
        const option = document.createElement("option");
        option.value = result.template.id;
        option.textContent = result.template.name;
        form.elements.recurring_template_id.append(option);
        form.elements.recurring_template_id.value = result.template.id;
        form.elements.recurring_template_name.value = "";
        toast("Yinelenen görev şablonu kaydedildi; görev oluşturulmadı.");
      });
    } else if (remove) {
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      if (!confirm("Devir notu silinsin mi?")) return;
      extrasRun(remove, async () => {
        await request("/api/handover", { method: "POST", body: JSON.stringify({ id: remove.dataset.noteDelete, delete: true }) });
        await render();
      });
    } else if (receive) {
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      if (!confirm("Kontrol adımlarını tamamladığınızı ve teslim aldığınızı açık oturum adına teyit ediyor musunuz?")) return;
      extrasRun(receive, async () => {
        await request("/api/handover", { method: "POST", body: JSON.stringify({id: receive.dataset.noteReceive, receive: true}) });
        await render();
      });
    } else if (transition) {
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      extrasRun(transition, async () => {
        await request("/api/handover", { method: "POST", body: JSON.stringify({
          id: transition.dataset.noteId, status: transition.dataset.noteTransition,
        }) });
        await render();
      });
    }
  };
  body.oninput = (event) => {
    if (event.target.name === "repeat_until" && event.target.form?.id === "duty-note-form") {
      syncDateAssignees(event.target.form);
    }
  };
  body.onchange = (event) => {
    const target = event.target;
    if (target.id === "duty-date" && target.value) {
      if (hasDutyDraft()) { target.value = day; toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      day = target.value;
      render().catch((error) => toast(error.message, true));
    } else if (target.id === "duty-section-filter") {
      if (hasDutyDraft()) { target.value = filterMemoryGet("duty-section-filter", ""); toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      filterMemorySet("duty-section-filter", target.value);
      render().catch((error) => toast(error.message, true));
    } else if (target.matches("[data-check-note]")) {
      const expected = target.dataset.checkPrevious === "true";
      if (hasDutyDraft()) { target.checked = expected; toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      extrasRun(target, async () => {
        try {
          await request("/api/handover", { method: "POST", body: JSON.stringify({
            id: target.dataset.checkNote, checklist_index: Number(target.dataset.checkIndex),
            checked: target.checked, expected_checked: expected,
          }) });
        } catch (error) {
          target.checked = expected;
          throw error;
        }
        await render();
      });
    } else if (target.name === "kind" && target.form?.id === "duty-note-form") {
      for (const name of ["section", "shift", "assignee_id", "due_date"]) {
        target.form.elements[name].required = target.value === "task";
      }
      target.form.elements.shift_choice.hidden = target.value !== "task";
      target.form.elements.template_id.closest("label").hidden = target.value !== "task";
      target.form.elements.checklist.closest("label").hidden = target.value !== "task";
      target.form.elements.repeat.closest("label").hidden = target.value !== "task";
      if (target.form.elements.recurring_template_id) {
        target.form.elements.recurring_template_id.closest("label").hidden = target.value !== "task";
        target.form.elements.recurring_template_name.closest(".recurring-template-save").hidden =
          target.value !== "task" || target.form.elements.repeat.value === "none";
      }
      target.form.elements.repeat_until.closest("label").hidden = target.value !== "task" || target.form.elements.repeat.value === "none";
      target.form.elements.per_date_assignees.closest("label").hidden = target.value !== "task" || target.form.elements.repeat.value === "none";
      if (target.value !== "task") {
        target.form.elements.shift_choice.value = "";
        target.form.elements.repeat.value = "none";
        target.form.elements.repeat_until.value = "";
        target.form.elements.repeat_until.required = false;
        target.form.elements.per_date_assignees.checked = false;
        dateAssigneeDraft.clear();
        if (target.form.elements.recurring_template_id) {
          target.form.elements.recurring_template_id.value = "";
          target.form.elements.recurring_template_name.value = "";
        }
        syncDateAssignees(target.form);
      }
      target.form.querySelector("button[type='submit']").textContent = target.value === "task" ? "Görev ekle" : "Not ekle";
    } else if (target.name === "repeat" && target.form?.id === "duty-note-form") {
      target.form.elements.repeat_until.closest("label").hidden = target.value === "none";
      target.form.elements.repeat_until.required = target.value !== "none";
      target.form.elements.per_date_assignees.closest("label").hidden = target.value === "none";
      if (target.form.elements.recurring_template_name) {
        target.form.elements.recurring_template_name.closest(".recurring-template-save").hidden = target.value === "none";
        if (target.value === "none") target.form.elements.recurring_template_id.value = "";
      }
      if (target.value === "none") {
        target.form.elements.repeat_until.value = "";
        target.form.elements.per_date_assignees.checked = false;
        dateAssigneeDraft.clear();
      }
      syncDateAssignees(target.form);
    } else if ((target.name || "").startsWith("date_assignee_") && target.form?.id === "duty-note-form") {
      dateAssigneeDraft.set(target.name.slice("date_assignee_".length), target.value);
    } else if (["per_date_assignees", "repeat_until", "assignee_id"].includes(target.name)
               && target.form?.id === "duty-note-form") {
      syncDateAssignees(target.form);
    } else if (target.name === "template_id" && target.form?.id === "duty-note-form") {
      const input = target.form.elements.checklist;
      const selected = checklistTemplates.find((item) => item.id === target.value);
      if (selected) {
        if (!input.readOnly) input.dataset.manual = input.value;
        input.value = selected.steps.join("\n");
        input.readOnly = true;
      } else {
        if (input.readOnly) input.value = input.dataset.manual || "";
        input.readOnly = false;
      }
    } else if (target.name === "recurring_template_id" && target.form?.id === "duty-note-form") {
      const selected = recurringTaskTemplates.find((item) => item.id === target.value);
      if (selected) {
        const form = target.form;
        form.elements.section.value = selected.section;
        form.elements.shift.value = selected.shift;
        form.elements.text.value = selected.text;
        form.elements.repeat.value = selected.repeat;
        form.elements.repeat_until.value = "";
        form.elements.repeat_until.required = true;
        form.elements.repeat_until.closest("label").hidden = false;
        form.elements.repeat_until.min = day;
        form.elements.assignee_id.value = "";
        form.elements.due_date.value = "";
        form.elements.shift_choice.value = "";
        form.elements.template_id.value = "";
        form.elements.checklist.value = selected.checklist.join("\n");
        form.elements.checklist.readOnly = false;
        form.elements.checklist.dataset.manual = "";
        form.elements.repeat.closest("label").hidden = false;
        form.elements.recurring_template_name.closest(".recurring-template-save").hidden = false;
        form.elements.per_date_assignees.closest("label").hidden = false;
        syncDateAssignees(form);
      }
    } else if (target.name === "shift_choice" && target.form?.id === "duty-note-form") {
      const selected = shiftChoices[Number(target.value) - 1];
      if (selected) {
        target.form.elements.section.value = selected.section;
        target.form.elements.shift.value = `${selected.start}–${selected.end}`;
      }
    } else if (target.name === "section" && target.form?.id === "duty-note-form") {
      const selected = shiftChoices[Number(target.form.elements.shift_choice.value) - 1];
      if (selected && selected.section !== target.value) target.form.elements.shift_choice.value = "";
    }
  };
  body.onsubmit = (event) => {
    if (event.target.id === "duty-template-form") {
      event.preventDefault();
      if (hasDutyDraft()) { toast("Önce hazırladığınız devir notunu kaydedin veya alanları temizleyin.", true); return; }
      const form = new FormData(event.target);
      const steps = String(form.get("steps") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
      extrasRun(event.target.querySelector("button[type='submit']"), async () => {
        await request("/api/handover-checklist-templates", {method:"POST", body:JSON.stringify({name:form.get("name"), steps})});
        toast("Görev kontrol şablonu kaydedildi.");
        await render({name:form.get("name"), steps:form.get("steps")});
      });
      return;
    }
    if (event.target.id !== "duty-note-form") return;
    event.preventDefault();
    const form = new FormData(event.target);
    const formElement = event.target;
    const selected = shiftChoices[Number(form.get("shift_choice")) - 1];
    const checklist = String(form.get("checklist") || "").split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    const task = {
      date: day, kind: form.get("kind"), section: form.get("section") || "", shift: form.get("shift") || "", text: form.get("text") || "",
      assignee_id: form.get("assignee_id") ? Number(form.get("assignee_id")) : null,
      due_date: form.get("due_date") || "",
      ...(form.get("kind") === "task" && form.get("template_id") ? {template_id:form.get("template_id")} :
        form.get("kind") === "task" && checklist.length ? {checklist} : {}),
      ...(form.get("kind") === "task" && selected ? {shift_link: {
        row_id: selected.row_id, employee_id: selected.employee_id, start: selected.start, end: selected.end, date: selected.date,
      }} : {}),
    };
    const repeat = form.get("repeat");
    const recurring = task.kind === "task" && repeat !== "none";
    if (task.assignee_id !== null && (!Number.isSafeInteger(task.assignee_id) || task.assignee_id < 1)) {
      toast("Sorumlu personel kimliği güvenle okunamadı; kayıt yapılmadı.", true); return;
    }
    const until = String(form.get("repeat_until") || "");
    let assigneesByDate = null;
    if (recurring && selected && task.assignee_id !== selected.employee_id) {
      toast("Tekrarlanan bağlı görevde sorumlu, seçilen vardiyadaki personel olmalıdır.", true); return;
    }
    if (recurring) {
      const startMs = Date.parse(`${day}T00:00:00Z`), endMs = Date.parse(`${until}T00:00:00Z`);
      const span = (endMs - startMs) / 86400000;
      const count = Math.floor(span / (repeat === "daily" ? 1 : 7)) + 1;
      if (!Number.isInteger(span) || span < 0 || span > 90 || count < 2 || count > 31) {
        toast("Tekrar için 90 gün içinde 2–31 görev seçin.", true); return;
      }
      if (form.has("per_date_assignees")) {
        assigneesByDate = {[day]: task.assignee_id};
        const step = repeat === "daily" ? 1 : 7;
        for (let index = 1; index < count; index += 1) {
          const date = new Date(startMs + index * step * 86400000).toISOString().slice(0, 10);
          const id = Number(form.get(`date_assignee_${date}`));
          if (!Number.isSafeInteger(id) || id < 1) {
            toast(`${date} için geçerli bir sorumlu seçin.`, true); return;
          }
          assigneesByDate[date] = id;
        }
        if (!Number.isSafeInteger(task.assignee_id) || task.assignee_id < 1) {
          toast("İlk tarih için geçerli bir sorumlu seçin.", true); return;
        }
      }
      const shiftNotice = selected
        ? "Her tarih için seçilen sorumlunun aynı bölüm ve saatlerde tek bir kayıtlı vardiyası aranır; bulunamazsa hiçbir görev oluşturulmaz."
        : `${assigneesByDate ? "Seçilen sorumlular kullanılır" : "Aynı sorumlu tüm görevlerde kullanılır"}; vardiya uygunluğu kontrol edilmez.`;
      if (!confirm(`${day} – ${until} arasında ${count} görev oluşturulsun mu? ${shiftNotice}`)) return;
    }
    const signature = JSON.stringify({task, repeat, until, assigneesByDate});
    if (pendingRecurring && (!recurring || pendingRecurring.signature !== signature)) {
      if (!confirm("Önceki seri isteğinin sonucu doğrulanamadı; görevler oluşturulmuş olabilir. Panoyu kontrol ettiniz ve farklı bir kayıt başlatmak istiyor musunuz?")) return;
      pendingRecurring = null;
    }
    if (recurring && !pendingRecurring) pendingRecurring = {signature, requestId:newRowId()};
    extrasRun(event.target.querySelector("button[type='submit']"), async () => {
      let result;
      try {
        result = await request(recurring ? "/api/handover/recurring" : "/api/handover", { method: "POST",
          body: JSON.stringify(recurring ? {request_id:pendingRecurring.requestId, task, repeat, until,
            ...(assigneesByDate ? {assignees_by_date:assigneesByDate} : {})} : task) });
      } catch (error) {
        if (recurring) throw new Error(`${error.message} Seri sonucu doğrulanamadıysa panoyu kontrol edin; pencere açıkken aynı bilgileri yeniden göndermek yinelenmez. Pencereyi kapatırsanız yeniden göndermeden önce panoyu kontrol edin.`);
        throw error;
      }
      if (recurring) pendingRecurring = null;
      const changed = JSON.stringify([...new FormData(formElement).entries()]) !== JSON.stringify([...form.entries()]);
      if (changed || day !== task.date) {
        toast("Kayıt oluşturuldu; yeni taslağınız korundu. Listeyi daha sonra yenileyin.");
        return;
      }
      toast(recurring ? (result.replayed ? "Bu seri daha önce oluşturulmuş; yeniden eklenmedi." : `${result.ids.length} görev oluşturuldu.`)
        : task.kind === "task" ? "Görev eklendi." : "Devir notu eklendi.");
      dateAssigneeDraft.clear();
      await render();
    });
  };
  await render();
  clearInterval(dutyRefreshTimer);
  dutyRefreshTimer = setInterval(() => {
    if (!dialog.open) { clearInterval(dutyRefreshTimer); return; }
    if (!hasDutyDraft() && (!dialog.contains(document.activeElement) || document.activeElement === dialog)) render().catch(() => {});
  }, 60000);
  dialog.onclose = () => clearInterval(dutyRefreshTimer);
  showExtras(dialog);
}

async function openCustomReports(selectedReportId = "") {
  const initial = await request("/api/custom-reports");
  if (selectedReportId && !initial.reports.some((report) => report.id === selectedReportId)) {
    throw new Error("Seçilen rapor artık bulunamıyor; aramayı yenileyin.");
  }
  if (selectedReportId && document.getElementById("custom-reports-dialog")?.open) {
    throw new Error("Özel rapor penceresi zaten açık; önce oradaki değişiklikleri tamamlayıp pencereyi kapatın.");
  }
  const dialog = extrasDialog("custom-reports-dialog", "Özel raporlar",
    "Yalnız kaydedilmiş veriler kullanılır; kaydedilmemiş çizelge değişiklikleri rapora girmez.");
  const body = dialog.querySelector(".extras-body");
  body.innerHTML = `<p>Çalışma saati plandan hesaplanır, gerçek giriş-çıkış ölçümü değildir. S sayısı puantaj kodlarını sayar.
    Mesai, gece ve UBGT saatleri kayıtlı puantaj hesabından gelir. Açık görevler dönem sonuna kadar tarihli ve şu anda açık olanlardır.
    Personel durumu günceldir; geçmişteki durumu göstermez. Puantajda olmayan personelin saat ve izin alanları boş gösterilir.</p>
    <div class="forms-fields">
      <label>Kayıtlı rapor <select id="custom-report-choice"><option value="">Rapor seçin</option></select></label>
      <label>Dönem <input id="custom-report-month" type="month" value="${escapeHtml(extrasActiveMonth())}" required></label>
      <label>Karşılaştırma dönemi (isteğe bağlı) <input id="custom-report-compare-month" type="month"></label>
      <label>Personel <select id="custom-report-person"><option value="">Tüm personel</option>${(initial.people || []).map((person) =>
        `<option value="${person.id}">${escapeHtml(person.name)}${person.active ? "" : " (pasif)"}</option>`).join("")}</select></label>
      <label>En az mesai saati <input id="custom-report-min-overtime" type="number" min="0" max="1000000" step="any" inputmode="decimal"></label>
      <fieldset id="custom-report-count-codes"><legend>Ek puantaj kodu sayıları (isteğe bağlı)</legend>${initial.count_codes.map((item) =>
        `<label class="extras-check"><input type="checkbox" value="${escapeHtml(item.code)}"> ${escapeHtml(item.label)}</label>`).join("")}</fieldset>
      <label class="extras-check"><input id="custom-report-open-tasks" type="checkbox"> Yalnız açık görevi olanlar</label>
    </div>
    <p>Tanımda kaydedilen ek kodlar her çalıştırmada sayılır; yukarıdaki ek kod filtreleri yalnız bu çalıştırmaya ilave edilir. Kod sayısı izin hakkı veya fiili çalışma değildir. Mesai filtresinde puantaj kaydı olmayanlar dışlanır.
      Açık görev filtresi dönem sonuna kadar tarihli ve şu anda açık görevleri kullanır; personel durumu günceldir.</p>
    <p>Karşılaştırma seçilirse çalışma saati, kod sayıları, mesai, gece ve UBGT alanları için fark, rapor dönemi eksi karşılaştırma dönemidir.
      Filtreler rapor dönemine uygulanır; iki dönemden birinde puantaj yoksa fark hesaplanmaz. Görevler karşılaştırılmaz.</p>
    <div class="dialog-footer"><button type="button" class="button button-primary" data-custom-run>Raporu çalıştır</button>
      <button type="button" class="button button-outline" data-custom-export disabled>Görüntülenen raporu Excel'e aktar</button>
      <button type="button" class="button button-outline" data-custom-edit>Tanımı düzenle</button>
      <button type="button" class="button button-outline" data-custom-delete>Tanımı sil</button></div>
    <p>Excel dosyası personel bilgileri içerebilir; güvenli bir konumda saklayın.</p>
    <div id="custom-report-result" aria-live="polite"></div>
    <details><summary>Yeni rapor tanımı oluştur</summary>
      <form id="custom-report-form" class="forms-fields">
        <label>Rapor adı <input name="name" maxlength="80" required></label>
        <fieldset><legend>Gösterilecek alanlar</legend>${initial.fields.map((field) =>
          `<label class="extras-check"><input type="checkbox" name="fields" value="${escapeHtml(field.id)}"> ${escapeHtml(field.label)}</label>`).join("")}</fieldset>
        <fieldset><legend>Her çalıştırmada sayılacak puantaj kodları</legend>${initial.count_codes.map((item) =>
          `<label class="extras-check"><input type="checkbox" name="count_codes" value="${escapeHtml(item.code)}"> ${escapeHtml(item.label)}</label>`).join("")}</fieldset>
        <label class="extras-check"><input type="checkbox" name="active_only" checked> Yalnız şu an etkin personel</label>
        <button type="submit" class="button button-primary">Rapor tanımını kaydet</button>
      </form>
    </details>
    <details id="custom-report-edit-panel"><summary>Seçili rapor tanımını düzenle</summary>
      <p>Düzenlemek için yukarıdan rapor seçip “Tanımı düzenle” düğmesine basın.</p>
      <p id="custom-report-edit-target" aria-live="polite"></p>
      <form id="custom-report-edit-form" class="forms-fields" hidden>
        <label>Rapor adı <input name="name" maxlength="80" required></label>
        <fieldset><legend>Gösterilecek alanlar</legend>${initial.fields.map((field) =>
          `<label class="extras-check"><input type="checkbox" name="fields" value="${escapeHtml(field.id)}"> ${escapeHtml(field.label)}</label>`).join("")}</fieldset>
        <fieldset><legend>Her çalıştırmada sayılacak puantaj kodları</legend>${initial.count_codes.map((item) =>
          `<label class="extras-check"><input type="checkbox" name="count_codes" value="${escapeHtml(item.code)}"> ${escapeHtml(item.label)}</label>`).join("")}</fieldset>
        <label class="extras-check"><input type="checkbox" name="active_only"> Yalnız şu an etkin personel</label>
        <button type="submit" class="button button-primary">Değişiklikleri kaydet</button>
      </form>
    </details>`;
  const choice = body.querySelector("#custom-report-choice");
  const monthInput = body.querySelector("#custom-report-month");
  const compareInput = body.querySelector("#custom-report-compare-month");
  const personInput = body.querySelector("#custom-report-person");
  const overtimeInput = body.querySelector("#custom-report-min-overtime");
  const tasksInput = body.querySelector("#custom-report-open-tasks");
  const codeInputs = [...body.querySelectorAll("#custom-report-count-codes input")];
  const exportButton = body.querySelector("[data-custom-export]");
  const editForm = body.querySelector("#custom-report-edit-form");
  let editing = null, shown = null, exporting = false, runSequence = 0;
  const clearResult = () => {
    runSequence++;
    shown = null;
    exportButton.disabled = true;
    body.querySelector("#custom-report-result").textContent = "";
  };
  const refreshChoices = (reports, selected = "") => {
    if (choice.value !== selected) clearResult();
    choice.innerHTML = '<option value="">Rapor seçin</option>' + reports.map((report) =>
      `<option value="${escapeHtml(report.id)}">${escapeHtml(report.name)}</option>`).join("");
    choice.value = selected;
  };
  refreshChoices(initial.reports, selectedReportId);
  choice.onchange = clearResult;
  monthInput.onchange = clearResult;
  [personInput, overtimeInput, tasksInput, compareInput, ...codeInputs].forEach((input) => {
    input.addEventListener("input", clearResult);
    input.addEventListener("change", clearResult);
  });
  const filterQuery = () => {
    if (!overtimeInput.reportValidity()) throw new Error("Geçerli bir en az mesai saati girin.");
    const params = new URLSearchParams();
    if (personInput.value) params.set("person_id", personInput.value);
    if (overtimeInput.value !== "") params.set("min_overtime", overtimeInput.value);
    if (tasksInput.checked) params.set("open_tasks", "1");
    if (compareInput.value) params.set("compare_month", compareInput.value);
    codeInputs.filter((input) => input.checked).forEach((input) => params.append("count_codes", input.value));
    const text = params.toString();
    return text ? `&${text}` : "";
  };
  body.querySelector("[data-custom-edit]").onclick = (event) => extrasRun(event.currentTarget, async () => {
    const selected = choice.value;
    if (!selected) throw new Error("Önce bir rapor seçin.");
    const fresh = await request("/api/custom-reports");
    const report = fresh.reports.find((item) => item.id === selected);
    if (!report) throw new Error("Rapor bulunamadı; listeyi yenileyin.");
    if (choice.value !== selected) throw new Error("Seçilen rapor değişti; tekrar düzenleyin.");
    refreshChoices(fresh.reports, selected);
    editing = report;
    body.querySelector("#custom-report-edit-target").textContent = `Düzenlenen rapor: ${report.name}`;
    editForm.elements.name.value = report.name;
    editForm.elements.active_only.checked = report.active_only;
    editForm.querySelectorAll('input[name="fields"]').forEach((input) => { input.checked = report.fields.includes(input.value); });
    editForm.querySelectorAll('input[name="count_codes"]').forEach((input) => {
      input.checked = (report.count_codes || []).includes(input.value);
    });
    editForm.hidden = false;
    body.querySelector("#custom-report-edit-panel").open = true;
    editForm.elements.name.focus();
  });
  editForm.onsubmit = (event) => {
    event.preventDefault();
    if (!editing) { toast("Önce bir rapor seçin.", true); return; }
    const expected = editing;
    const values = new FormData(editForm);
    const selected = values.getAll("fields");
    const fields = expected.fields.filter((field) => selected.includes(field))
      .concat(selected.filter((field) => !expected.fields.includes(field)));
    const snapshot = {name:values.get("name"), fields, active_only:values.has("active_only"),
      count_codes:values.getAll("count_codes")};
    extrasRun(editForm.querySelector("button"), async () => {
      const saved = await request("/api/custom-reports", {method:"POST",
        body:JSON.stringify({id:expected.id, expected, update:snapshot})});
      if (editing === expected) {
        editing = saved.report;
        body.querySelector("#custom-report-edit-target").textContent = `Düzenlenen rapor: ${saved.report.name}`;
      }
      if (choice.value === expected.id) clearResult();
      let fresh;
      try { fresh = await request("/api/custom-reports"); }
      catch (error) { throw new Error(`Rapor güncellendi ancak liste yenilenemedi: ${error.message}`); }
      const currentChoice = choice.value;
      refreshChoices(fresh.reports, currentChoice);
      toast("Rapor tanımı güncellendi.");
    });
  };
  body.querySelector("#custom-report-form").onsubmit = (event) => {
    event.preventDefault();
    const form = event.target;
    const values = new FormData(form);
    const snapshot = {name:values.get("name"), fields:values.getAll("fields"), active_only:values.has("active_only"),
      count_codes:values.getAll("count_codes")};
    extrasRun(form.querySelector("button"), async () => {
      const saved = await request("/api/custom-reports", {method:"POST", body:JSON.stringify(snapshot)});
      let fresh;
      try { fresh = await request("/api/custom-reports"); }
      catch (error) { throw new Error(`Rapor kaydedildi ancak liste yenilenemedi: ${error.message}`); }
      refreshChoices(fresh.reports, saved.report.id);
      const current = new FormData(form);
      if (current.get("name") === snapshot.name && current.has("active_only") === snapshot.active_only &&
          JSON.stringify(current.getAll("fields")) === JSON.stringify(snapshot.fields) &&
          JSON.stringify(current.getAll("count_codes")) === JSON.stringify(snapshot.count_codes)) form.reset();
      toast("Rapor tanımı kaydedildi.");
    });
  };
  body.querySelector("[data-custom-run]").onclick = (event) => extrasRun(event.currentTarget, async () => {
    if (!choice.value) throw new Error("Önce bir rapor seçin.");
    const month = monthInput.value, id = choice.value, filters = filterQuery();
    if (!month) throw new Error("Rapor dönemini seçin.");
    clearResult();
    const sequence = runSequence;
    const result = await request(`/api/custom-reports/run?id=${encodeURIComponent(id)}&month=${encodeURIComponent(month)}${filters}`);
    if (sequence !== runSequence || choice.value !== id || monthInput.value !== month) return;
    body.querySelector("#custom-report-result").innerHTML =
      `<h3>${escapeHtml(result.name)} · ${escapeHtml(result.month)}</h3>` +
      (result.rows.length ? `<div class="continuity-scroll"><table class="archive-table"><thead><tr>${result.columns.map((column) =>
        `<th scope="col">${escapeHtml(column)}</th>`).join("")}</tr></thead><tbody>${result.rows.map((row) =>
        `<tr>${row.map((value) => `<td>${value === null ? "Puantaj kaydı yok" : escapeHtml(value)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` :
        '<p>Seçilen filtreye uygun personel yok.</p>');
    shown = {id, month, filters, fingerprint: result.fingerprint};
    exportButton.disabled = exporting;
  });
  exportButton.onclick = () => extrasRun(null, async () => {
    if (!shown) throw new Error("Önce raporu çalıştırın.");
    if (exporting) return;
    const {id, month, filters, fingerprint} = shown;
    exporting = true;
    exportButton.disabled = true;
    try {
      const path = `/api/custom-reports/xlsx?id=${encodeURIComponent(id)}&month=${encodeURIComponent(month)}&fingerprint=${encodeURIComponent(fingerprint)}${filters}`;
      await saveReportFile(path, "xlsx", `OZEL_RAPOR_${month}.xlsx`,
        () => Boolean(shown && shown.id === id && shown.month === month &&
          shown.filters === filters && shown.fingerprint === fingerprint));
    } finally {
      exporting = false;
      exportButton.disabled = !shown;
    }
  });
  body.querySelector("[data-custom-delete]").onclick = (event) => {
    if (!choice.value) { toast("Önce bir rapor seçin.", true); return; }
    if (!confirm("Seçili rapor tanımı silinsin mi? Kaynak kayıtlar değişmez.")) return;
    const selected = choice.value;
    extrasRun(event.currentTarget, async () => {
      await request("/api/custom-reports", {method:"POST", body:JSON.stringify({delete:selected})});
      let fresh;
      try { fresh = await request("/api/custom-reports"); }
      catch (error) { throw new Error(`Rapor tanımı silindi ancak liste yenilenemedi: ${error.message}`); }
      refreshChoices(fresh.reports);
      clearResult();
      toast("Rapor tanımı silindi.");
    });
  };
  showExtras(dialog);
}

if (typeof EXTRAS_MENU !== "undefined" && !EXTRAS_MENU.some((item) => item[0] === "Görev panosu ve devir notları")) {
  EXTRAS_MENU.push(
    ["Görev panosu ve devir notları", () => openDutyBoard().catch((error) => toast(error.message, true))],
    ["Özel raporlar", () => openCustomReports().catch((error) => toast(error.message, true))],
    ["Grafikler (ay özeti)", () => openMonthCharts().catch((error) => toast(error.message, true))],
    ["Kişisel vardiya kartı (PNG)", () => openPersonalCard().catch((error) => toast(error.message, true))],
  );
}
