"use strict";

function scheduleWeekKey(day = null) {
  const start = day ? new Date(`${day}T12:00:00`) : weekStarts(state.scheduleMonth)[state.weekIndex];
  const monday = new Date(start);
  monday.setDate(monday.getDate() - (monday.getDay() + 6) % 7);
  return dateKey(monday);
}

function scheduleEntryVisible(row, week) {
  return !Array.isArray(row.weeks) || row.weeks.includes(week || scheduleWeekKey());
}

function schedulePersonAvailable(person, day) {
  return person && (!person.hire_date || person.hire_date <= day)
    && (!person.exit_date || day <= person.exit_date) && (person.active || Boolean(person.exit_date));
}

function scheduleDayAllowed(row, day) {
  const person = state.people.find((item) => item.id === row.employee_id);
  if (schedulePersonAvailable(person, day)) return true;
  toast(`${person?.name || "Personel"} · ${day}: işe giriş ve son çalışma günü (dahil) dışına yeni çalışma eklenemez.`, true);
  return false;
}

function copyScheduleItem(item, previous = null) {
  const result = structuredClone(item);
  delete result.overtime_hours;
  delete result.overtime_basis;
  delete result.overtime_confirmed;
  if (previous && Object.hasOwn(previous, "overtime_hours")) {
    result.overtime_hours = previous.overtime_hours;
    if (previous.overtime_basis) result.overtime_basis = previous.overtime_basis;
    if (previous.overtime_confirmed) result.overtime_confirmed = true;
  }
  return result;
}

function clearScheduleItem(row, day) {
  const previous = row.days[day];
  if (previous && Object.hasOwn(previous, "overtime_hours")) {
    row.days[day] = copyScheduleItem({ kind: "" }, previous);
  } else {
    delete row.days[day];
  }
}

function detachScheduleWeek(row, week = scheduleWeekKey()) {
  const changed = [];
  for (const [period, data] of [[state.scheduleMonth, state.schedule], ...Object.entries(state.neighborSchedules)]) {
    for (const entry of data.entries) {
      if (entry.employee_id !== row.employee_id || entry.section !== row.section
          || !scheduleEntryVisible(entry, week)) continue;
      if (!weekStarts(period).some((day) => dateKey(day) === week)) continue;
      entry.weeks = (entry.weeks || weekStarts(period).map(dateKey)).filter((key) => key !== week);
      for (const day of Object.keys(entry.days)) {
        if (scheduleWeekKey(day) === week) {
          changed.push({ day, item: structuredClone(entry.days[day]) });
          delete entry.days[day];
        }
      }
      if (period !== state.scheduleMonth) state.neighborDirty.add(period);
    }
  }
  return changed;
}

function openSchedulePersonRemoval(rowId) {
  if (!accessCan("schedule.write")) return toast("Vardiya düzenleme yetkisi gereklidir.", true);
  const row = state.schedule?.entries.find((entry) => entry.row_id === rowId);
  if (!row) return;
  const week = scheduleWeekKey();
  const month = state.scheduleMonth;
  const person = state.people.find((item) => item.id === row.employee_id);
  const snapshot = JSON.stringify(editSnapshot("schedule"));
  const dialog = extrasDialog("schedule-person-scope", "Personeli çizelgeden çıkar",
    `${person?.name || "Personel"} · ${row.section}`);
  dialog.querySelector(".extras-body").innerHTML = `<form data-remove-scope>
    <label class="dialog-field">İşlem kapsamı<select name="scope">
      <option value="week">Yalnız seçili hafta · ${week}</option>
      <option value="month">Bu ayın tamamı · ${month}</option>
      <option value="archive">Son çalışma günüyle personeli arşivle</option>
    </select></label>
    <label class="dialog-field" data-exit-day hidden>Son çalışma günü (dahil)
      <input type="date" name="last_day" value="${person?.exit_date || dateKey(new Date())}" required>
    </label>
    <p data-scope-impact role="status"></p>
    <div class="dialog-actions"><button class="button button-primary" type="submit">Önizlemeyi onayla</button>
      <button class="button button-light" type="button" data-scope-cancel>Vazgeç</button></div>
  </form>`;
  const form = dialog.querySelector("form");
  const update = () => {
    const scope = form.elements.scope.value;
    form.querySelector("[data-exit-day]").hidden = scope !== "archive";
    const entries = scope === "week"
      ? [state.schedule, ...Object.values(state.neighborSchedules)].flatMap((data) =>
        data.entries.filter((item) => item.employee_id === row.employee_id && item.section === row.section))
      : state.schedule.entries.filter((entry) => entry.employee_id === row.employee_id && entry.section === row.section);
    const count = entries.reduce((total, item) => total + Object.keys(item.days)
      .filter((day) => scope !== "week" || scheduleWeekKey(day) === week).length, 0);
    form.querySelector("[data-scope-impact]").textContent = scope === "archive"
      ? "Hiçbir vardiya silinmez. Son çalışma günü ve o gün başlayan gece vardiyası korunur. Sonraki yeni planlarda personel seçilemez."
      : `${count} günlük vardiya/izin ve bu günlere ait manuel mesai ${row.section} satırından çıkarılacak. `
        + (scope === "week" ? "Diğer haftalar ve aylar korunur; ay sınırında yalnız bu haftanın komşu ay günleri de kapsama girer."
          : "Yalnız bu ay etkilenir; önceki ve sonraki aylar korunur.")
        + " İşlem önce taslağa uygulanır; geri alınabilir ve Kaydet ile kalıcı olur.";
  };
  form.elements.scope.addEventListener("change", update);
  form.querySelector("[data-scope-cancel]").onclick = () => dialog.close();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = event.submitter;
    submit.disabled = true;
    try {
      if (state.scheduleMonth !== month || JSON.stringify(editSnapshot("schedule")) !== snapshot) {
        throw new Error("Açık çizelge değişti; kapsam önizlemesini yeniden açın.");
      }
      const scope = form.elements.scope.value;
      if (scope === "archive") {
        if (state.scheduleDirty || state.neighborDirty.size) throw new Error("Arşivlemeden önce vardiya taslağını kaydedin.");
        const payload = { employee_id: row.employee_id, action: "exit", effective_date: form.elements.last_day.value };
        const preview = await request("/api/operations/lifecycle/preview", { method: "POST", body: JSON.stringify(payload) });
        const future = preview.future_work.map((item) => `${item.date} ${item.start}–${item.end}`).join("\n");
        if (!confirm(`${person.name} · Son çalışma günü: ${payload.effective_date}\n${preview.warning}`
          + (future ? `\n\nAyrılıştan sonra kayıtlı vardiyalar (kendiliğinden silinmez):\n${future}` : "")
          + "\n\nPersonel arşivleme işlemini kaydet?")) return;
        await request("/api/operations/lifecycle/apply", { method: "POST",
          body: JSON.stringify({ ...payload, revision: preview.revision, confirm: true }) });
        await loadPeople();
        dialog.close();
        renderSchedule();
        toast("Son çalışma günü kaydedildi. Geçmiş vardiyalar korunuyor.");
        return;
      }
      if (!confirm(`${person?.name} · ${form.querySelector("[data-scope-impact]").textContent}`)) return;
      if (scope === "week") detachScheduleWeek(row, week);
      else state.schedule.entries = state.schedule.entries.filter((entry) =>
        entry.employee_id !== row.employee_id || entry.section !== row.section);
      setScheduleDirty();
      dialog.close();
      renderSchedule();
      toast("Seçilen kapsam taslağa uygulandı. Kaydet veya Ctrl+Z ile geri al.");
    } catch (error) {
      toast(error.message, true);
    } finally {
      submit.disabled = false;
    }
  });
  update();
  showExtras(dialog);
}

async function refreshScheduleCalculations() {
  const month = state.scheduleMonth;
  const periods = [month, ...Object.keys(state.neighborSchedules)];
  const owners = periods.map((period) => period === month ? state.schedule : state.neighborSchedules[period]);
  const snapshot = JSON.stringify(editSnapshot("schedule"));
  owners.forEach((owner) => { owner.calculationsStale = true; });
  const fresh = await Promise.all(periods.map((period) => request(`/api/schedule?month=${encodeURIComponent(period)}`)));
  if (state.scheduleMonth !== month || JSON.stringify(editSnapshot("schedule")) !== snapshot
      || owners.some((owner, index) => owner.revision !== fresh[index].revision)
      || fresh.some((data) => periods.some((period, index) => Object.hasOwn(data.source_revisions, period)
        && data.source_revisions[period].schedule !== owners[index].revision))) {
    throw new Error("Hesabın kaynak kayıtları değişti. Çizelgeyi yeniden yükleyip mesai ekranını açın.");
  }
  owners.forEach((owner, index) => {
    for (const key of ["week_totals", "daily_overtime", "monthly_overtime", "source_revisions", "leave_remaining"]) {
      owner[key] = fresh[index][key];
    }
    owner.calculationsStale = false;
  });
}

async function openScheduleOvertime(rowId) {
  if (!accessCan("schedule.write")) return toast("Vardiya düzenleme yetkisi gereklidir.", true);
  if (state.scheduleDirty || state.neighborDirty.size) {
    if (!confirm("Mesai hesabını güncel vardiyadan almak için önce açık taslak kaydedilsin mi?")) return;
    await saveSchedule();
    if (state.scheduleDirty || state.neighborDirty.size) return;
  }
  try {
    await refreshScheduleCalculations();
  } catch (error) {
    renderSchedule();
    return toast(`Mesai hesabı doğrulanamadı: ${error.message}`, true);
  }
  renderSchedule();
  const row = state.schedule.entries.find((entry) => entry.row_id === rowId);
  if (!row) return;
  const week = scheduleWeekKey();
  const month = state.scheduleMonth;
  const name = state.people.find((person) => person.id === row.employee_id)?.name || "Personel";
  const snapshot = JSON.stringify(editSnapshot("schedule"));
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = new Date(`${week}T12:00:00`);
    date.setDate(date.getDate() + index);
    const key = dateKey(date);
    const owner = key.slice(0, 7) === month ? state.schedule : state.neighborSchedules[key.slice(0, 7)];
    const detail = owner?.daily_overtime?.[String(row.employee_id)]?.[key];
    return { day: key, owner, detail };
  }).filter((item) => item.detail);
  if (!days.length) return toast("Bu haftada mesaisi düzenlenecek kayıtlı çalışma yok.", true);
  const hours = (minutes) => Math.round(Number(minutes || 0) / 60 * 100) / 100;
  const dialog = extrasDialog("schedule-overtime-dialog", "Günlük ve haftalık mesai",
    `${name} · ${week} haftası · gerçek vardiya saatleri değişmez`);
  const monthly = [...new Set(days.map(({ day, detail }) => {
    const period = detail.accounting_month || day.slice(0, 7);
    const owner = period === month ? state.schedule : state.neighborSchedules[period];
    return owner?.monthly_overtime?.[String(row.employee_id)] != null ? period : "";
  }).filter(Boolean))];
  dialog.querySelector(".extras-body").innerHTML = `<form data-overtime-form>
    <p>Manuel saat otomatik mesainin yerine geçer; eklenmez. Sıfır kalıcı bir karardır. Otomatiğe dönüş ayrı seçimdir.</p>
    ${monthly.length ? `<p class="reports-warning">${monthly.map(escapeHtml).join(", ")} döneminde aylık puantaj düzeltmesi var. Buradan yeni mesai kararı kaydedilirse o kişinin ilgili aylık düzeltmesi kaldırılır; son karar kullanılır ve geçmişe kaydedilir.</p>` : ""}
    <div class="controls-table-wrap"><table class="archive-table"><thead><tr><th>Gün</th><th>Çalışma</th><th>Otomatik FM</th><th>Hesap seçimi</th><th>Son FM (saat)</th></tr></thead><tbody>
    ${days.map(({ day, detail }) => `<tr data-overtime-day="${day}">
      <th scope="row">${day}${detail.accounting_month !== day.slice(0, 7) ? `<br>Puantaj: ${escapeHtml(detail.accounting_month)}` : ""}${detail.review ? "<br>Kaynak değişti: kontrol edin" : ""}</th>
      <td>${hours(detail.worked)}</td><td>${hours(detail.computed)}</td>
      <td><select aria-label="${day} mesai hesabı" data-overtime-mode><option value="auto">Otomatik hesaba dön</option>
        <option value="manual"${detail.manual ? " selected" : ""}>Manuel karar</option></select></td>
      <td><input type="number" min="0" max="24" step="0.01" value="${hours(detail.overtime)}"
        aria-label="${day} manuel mesai" data-overtime-hours${detail.manual ? "" : " disabled"}></td>
    </tr>`).join("")}</tbody></table></div>
    <label class="dialog-field">Bu haftanın toplamını elle belirle (saat)
      <input type="number" min="0" max="${days.length * 24}" step="0.01" data-week-overtime placeholder="Örn. 0">
    </label>
    <p class="dialog-help">Haftalık toplam, yukarıdaki ${days.length} kayıtlı güne eşit paylaştırılır; dağılım kaydetmeden önce görünür.</p>
    <div class="dialog-actions"><button type="button" class="button button-outline" data-week-distribute>Toplamı günlere dağıt</button>
      <button type="button" class="button button-light" data-week-zero>Bu haftanın mesaisini sıfırla</button>
      <button type="button" class="button button-light" data-week-auto>Bu haftayı otomatik hesaba döndür</button></div>
    <p data-overtime-result role="status"></p>
    <div class="dialog-actions"><button type="submit" class="button button-primary">Mesai kararını taslağa uygula</button>
      <button type="button" class="button button-light" data-overtime-cancel>Vazgeç</button></div>
  </form>`;
  const form = dialog.querySelector("form");
  const controls = [...form.querySelectorAll("[data-overtime-day]")];
  const refresh = () => {
    let total = 0;
    controls.forEach((node, index) => {
      const manual = node.querySelector("select").value === "manual";
      const input = node.querySelector("input");
      input.disabled = !manual;
      if (!manual) input.value = hours(days[index].detail.computed);
      total += Number(input.value);
    });
    form.querySelector("[data-overtime-result]").textContent = `Önerilen haftalık toplam: ${total.toFixed(2)} saat · Henüz kaydedilmedi`;
  };
  form.addEventListener("input", refresh);
  form.addEventListener("change", refresh);
  const distribute = (value) => {
    if (!Number.isFinite(value) || value < 0 || value > days.length * 24) {
      toast(`Haftalık toplam 0–${days.length * 24} saat arasında olmalıdır.`, true);
      return;
    }
    const cents = Math.round(value * 100);
    controls.forEach((node, index) => {
      node.querySelector("select").value = "manual";
      node.querySelector("input").value = (Math.floor(cents / days.length) + (index < cents % days.length ? 1 : 0)) / 100;
    });
    refresh();
  };
  form.querySelector("[data-week-distribute]").onclick = () => {
    const input = form.querySelector("[data-week-overtime]");
    if (!input.value.trim()) return toast("Dağıtılacak haftalık toplamı yazın.", true);
    distribute(Number(input.value));
  };
  form.querySelector("[data-week-zero]").onclick = () => distribute(0);
  form.querySelector("[data-week-auto]").onclick = () => {
    controls.forEach((node) => { node.querySelector("select").value = "auto"; });
    refresh();
  };
  form.querySelector("[data-overtime-cancel]").onclick = () => dialog.close();
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (state.scheduleMonth !== month || scheduleWeekKey() !== week
        || JSON.stringify(editSnapshot("schedule")) !== snapshot) return toast("Çizelge değişti; mesai ekranını yeniden açın.", true);
    if (!form.reportValidity()) return;
    const updates = controls.map((node, index) => ({
      ...days[index], manual: node.querySelector("select").value === "manual",
      value: Number(node.querySelector("input").value),
    })).filter((item) => item.manual !== item.detail.manual || monthly.includes(item.detail.accounting_month)
      || item.manual && (item.detail.review || item.value !== hours(item.detail.overtime)));
    if (!updates.length) return dialog.close();
    if (monthly.length && !confirm("Yeni günlük/haftalık mesai kararı ilgili aylık puantaj düzeltmesinin yerine geçecek. Devam edilsin mi?")) return;
    const before = editSnapshot("schedule");
    try {
      for (const { owner, day, manual, value } of updates) {
        const sources = owner.entries.filter((entry) => entry.employee_id === row.employee_id && entry.days[day]);
        if (!sources.length) {
          const target = scheduleRowForDay(row, day, true);
          if (!target) throw new Error(`${day}: mesai kararı için satır ayrılamadı; değişiklik yapılmadı.`);
          target.days[day] = { kind: "" };
          sources.push(target);
        }
        for (const entry of sources) {
          delete entry.days[day].overtime_hours;
          delete entry.days[day].overtime_basis;
          delete entry.days[day].overtime_confirmed;
        }
        if (manual) {
          sources[0].days[day].overtime_hours = value;
        }
        sources[0].days[day].overtime_confirmed = true;
        if (day.slice(0, 7) !== month) state.neighborDirty.add(day.slice(0, 7));
      }
    } catch (error) {
      applyEditSnapshot("schedule", before);
      return toast(error.message, true);
    }
    setScheduleDirty();
    dialog.close();
    renderSchedule();
    toast("Mesai kararı taslakta. Kaydettiğinizde puantaj ve Excel aynı son değeri kullanır.");
  });
  refresh();
  showExtras(dialog);
}

function tableDisplaySettings() {
  return state.uiSettings.table_display || {
    font: "Segoe UI", size: 14, weight: 600, italic: false,
    day_width: 134, name_width: 200, zoom: { schedule: 100, attendance: 100 },
  };
}

function applyTableDisplay() {
  const display = tableDisplaySettings();
  const root = document.documentElement.style;
  root.setProperty("--table-screen-font", display.font);
  root.setProperty("--table-screen-size", `${display.size}px`);
  root.setProperty("--table-screen-weight", display.weight);
  root.setProperty("--table-screen-style", display.italic ? "italic" : "normal");
}

function renderTableDisplaySettings() {
  const container = document.getElementById("quick-table-display");
  if (!container) return;
  const display = tableDisplaySettings();
  container.innerHTML = `<h3>Yalnız ekran görünümü</h3><p class="dialog-help">Bu tercihler Excel ve yazdırma biçimini değiştirmez.</p>
    <form id="table-display-form" class="forms-fields">
      <label>Yazı tipi<select name="font">${["Segoe UI", "Arial", "Calibri", "Verdana"].map((font) =>
        `<option${font === display.font ? " selected" : ""}>${font}</option>`).join("")}</select></label>
      <label>Boyut (piksel)<input name="size" type="number" min="12" max="22" value="${display.size}" required></label>
      <label>Kalınlık<select name="weight">${[[400, "Normal"], [600, "Yarı kalın"], [700, "Kalın"]].map(([value, text]) =>
        `<option value="${value}"${display.weight === value ? " selected" : ""}>${text}</option>`).join("")}</select></label>
      <label><input name="italic" type="checkbox"${display.italic ? " checked" : ""}> İtalik</label>
      <label>Gün sütunu genişliği<input name="day_width" type="number" min="120" max="240" value="${display.day_width}" required></label>
      <label>Ad sütunu genişliği<input name="name_width" type="number" min="160" max="360" value="${display.name_width}" required></label>
      <label>Vardiya yakınlaştırması (%)<input name="schedule" type="number" min="25" max="150" value="${display.zoom.schedule}" required></label>
      <label>Puantaj yakınlaştırması (%)<input name="attendance" type="number" min="25" max="150" value="${display.zoom.attendance}" required></label>
      <div class="dialog-actions"><button class="button button-primary" type="submit">Ekran tercihlerini kaydet</button></div>
    </form>`;
  const form = container.querySelector("form");
  form.dataset.baseline = tableDisplaySnapshot(form);
  form.onsubmit = async (event) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const button = event.submitter;
    button.disabled = true;
    try {
      await saveUiSettings({ table_display: {
        font: data.get("font"), size: Number(data.get("size")), weight: Number(data.get("weight")),
        italic: data.has("italic"), day_width: Number(data.get("day_width")), name_width: Number(data.get("name_width")),
        zoom: { schedule: Number(data.get("schedule")), attendance: Number(data.get("attendance")) },
      } });
      form.dataset.baseline = tableDisplaySnapshot(form);
      renderSchedule();
      if (state.attendance) renderAttendance();
      toast("Ekran tercihleri kaydedildi; Excel/yazdırma ayarları değişmedi.");
    } catch (error) {
      toast(error.message, true);
    } finally {
      button.disabled = false;
    }
  };
}

function tableDisplaySnapshot(form) {
  return JSON.stringify([...new FormData(form).entries()]);
}

function tableDisplayDirty() {
  const form = document.getElementById("table-display-form");
  return Boolean(form?.dataset.baseline) && tableDisplaySnapshot(form) !== form.dataset.baseline;
}

document.addEventListener("ui-settings-changed", () => {
  applyTableDisplay();
  renderQuickEntryPalette();
  if (document.getElementById("quick-entry-settings-dialog")?.open) renderQuickEntrySettings();
});
document.addEventListener("DOMContentLoaded", applyTableDisplay, { once: true });

function installStickyFormActions(dialog) {
  const update = () => {
    if (!dialog.open) return;
    const heading = dialog.querySelector(".dialog-heading");
    if (!heading) return;
    const sources = [...dialog.querySelectorAll("form button[type='submit'], form button:not([type])")]
      .filter((button) => /kaydet|ekle|uygula/i.test(button.textContent) && !button.closest("[hidden], [data-no-quick-save]"));
    if (sources.length === dialog._quickSaveSources?.length
        && sources.every((button, index) => button === dialog._quickSaveSources[index])) {
      dialog.querySelectorAll("[data-quick-submit]").forEach((button, index) => {
        if (button.disabled !== sources[index].disabled) button.disabled = sources[index].disabled;
      });
      return;
    }
    dialog._quickSaveSources = sources;
    heading.querySelector(".dialog-quick-save")?.remove();
    if (!sources.length) return;
    const actions = document.createElement("div");
    actions.className = "dialog-quick-save";
    sources.forEach((source) => {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.quickSubmit = "";
      button.className = "button button-primary";
      button.textContent = source.textContent;
      button.setAttribute("aria-label", `${source.textContent.trim()} (üst düğme)`);
      button.disabled = source.disabled;
      button.onclick = () => source.click();
      actions.append(button);
    });
    heading.append(actions);
  };
  if (!dialog._quickSaveObserver) {
    dialog._quickSaveObserver = new MutationObserver(update);
    dialog._quickSaveObserver.observe(dialog, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled"] });
  }
  update();
}

document.addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-overtime-auto], [data-overtime-confirm]");
  if (!button || !state.attendance || !accessCan("attendance.write")) return;
  const id = button.dataset.overtimeAuto || button.dataset.overtimeConfirm;
  if (!Number.isSafeInteger(Number(id)) || Number(id) < 1) return;
  const person = state.attendance.rows.find((row) => String(row.employee_id) === id);
  if (!person) return;
  if (button.hasAttribute("data-overtime-confirm")) {
    state.attendance.overtimeConfirmed ||= {};
    state.attendance.overtimeConfirmed[id] = true;
    setAttendanceDirty();
    renderAttendance();
    return toast("Aynı aylık mesai değeri güncel kaynakla yeniden onaylanacak. Kaydetmeyi unutmayın.");
  }
  delete state.attendance.overtime[id];
  if (state.attendance.overtimeConfirmed) delete state.attendance.overtimeConfirmed[id];
  applyAttendanceOvertime(person);
  setAttendanceDirty();
  renderAttendance();
  toast("Aylık düzeltme kaldırıldı; vardiyadaki günlük manuel kararlar korunur. Kaydetmeyi unutmayın.");
});

document.addEventListener("focusin", (event) => {
  const cell = event.target.closest?.(".screen-readable td");
  if (!cell) return;
  const table = cell.closest("table");
  table.querySelectorAll(".screen-active-row, .screen-active-column").forEach((node) =>
    node.classList.remove("screen-active-row", "screen-active-column"));
  cell.closest("tr").classList.add("screen-active-row");
  const column = Number(cell.dataset.cellCol);
  table.querySelectorAll("td[data-cell-col]").forEach((node) => {
    const start = Number(node.dataset.cellCol);
    if (start <= column && column < start + node.colSpan) node.classList.add("screen-active-column");
  });
});
