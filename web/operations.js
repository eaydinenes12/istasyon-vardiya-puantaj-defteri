"use strict";

/* Release operations tools. Load after extras.js and before easy-mode.js. */
(() => {
  const tools = [
    ["quality", "Plan kalite"],
    ["rules", "Kurallar"],
    ["emergency", "Acil devamsızlık"],
    ["publish", "Yayın farkı"],
    ["closing", "Ay kapanışı"],
    ["fatigue", "Yorgunluk örüntüsü"],
    ["trends", "Dönem eğilimleri"],
    ["branch", "Şube karşılaştırma"],
    ["cost", "Maliyet simülasyonu"],
    ["lifecycle", "Personel geçişi"],
    ["assignments", "Geçici görevlendirme"],
    ["leave", "İzin çakışmaları"],
    ["corrections", "Puantaj düzeltme kutusu"],
    ["activities", "Mola ve görev devri"],
    ["taskPoints", "Görev noktaları"],
    ["mutualSwaps", "Karşılıklı vardiya takası"],
    ["openShifts", "Açık vardiyalar"],
  ];
  let dialog;
  let requestSequence = 0;
  let reportMeta = null;
  let activeTool = "quality";
  let month = "";
  let latestCost = null;
  const planScenarios = new Map();
  let activityDate = "";
  let taskPointDate = "";

  const esc = (value) => escapeHtml(value == null ? "" : String(value));
  const fmt = (value) => Number(value || 0).toLocaleString("tr-TR", { maximumFractionDigits: 2 });
  const table = (headers, rows, empty) => rows.length
    ? `<div class="controls-table-wrap"><table class="archive-table extras-table"><thead><tr>${headers.map((item) => `<th>${esc(item)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
    : `<p class="archive-empty">${esc(empty)}</p>`;
  const minutesOfDay = (value) => {
    const match = /^(\d{2}):(\d{2})$/.exec(String(value));
    if (!match) return null;
    const hours = Number(match[1]);
    const minutes = Number(match[2]);
    return minutes > 59 || hours > 24 || (hours === 24 && minutes !== 0)
      ? null : hours * 60 + minutes;
  };
  const coverageMap = (rows) => {
    if (!Array.isArray(rows) || !rows.length) return "";
    const items = rows.map((row) => {
      const start = minutesOfDay(row.start);
      const end = minutesOfDay(row.end);
      if (start === null || end === null || end <= start || end > start + 60 || !Array.isArray(row.gaps)) {
        return null;
      }
      const gaps = row.gaps.map((gap) => {
        const gapStart = minutesOfDay(gap.start);
        const gapEnd = minutesOfDay(gap.end);
        if (gapStart === null || gapEnd === null || gapEnd <= gapStart
          || gapStart < start || gapEnd > end) return null;
        return {
          left: ((gapStart - start) / (end - start)) * 100,
          width: ((gapEnd - gapStart) / (end - start)) * 100,
          label: `${gap.start}–${gap.end}: ${gap.shortfall} eksik`,
        };
      });
      if (gaps.includes(null)) return null;
      return { row, start, end, gaps };
    });
    if (items.includes(null)) {
      return '<p class="controls-warn-text" role="alert">Saat aralığı haritası oluşturulamadı; ayrıntılı kadro tablosu kullanılabilir.</p>';
    }
    const ticks = [0, 6, 12, 18, 24].map((hour, index) =>
      `<span class="staffing-map-tick staffing-map-tick-${index}" style="left:${(hour / 24) * 100}%">${String(hour).padStart(2, "0")}:00</span>`
    ).join("");
    const detailRows = items.map(({ row, start, end, gaps }) => {
      const deficient = gaps.length > 0;
      const message = deficient
        ? `Eksik kadro: ${gaps.map((gap) => gap.label).join(", ")}`
        : "Asgari kadro sağlanıyor.";
      const left = (start / 1440) * 100;
      const width = ((end - start) / 1440) * 100;
      const gapBars = gaps.map((gap) =>
        `<span class="staffing-map-gap" style="left:${gap.left.toFixed(3)}%;width:${gap.width.toFixed(3)}%" aria-hidden="true"></span>`
      ).join("");
      return `<div class="staffing-map-row">
        <div class="staffing-map-label"><strong>${esc(row.section)}</strong>
          <span>${esc(row.start)}–${esc(row.end)} · gereken ${esc(row.required)}, en düşük ${esc(row.lowest)}</span>
          <span class="staffing-map-state${deficient ? " is-deficient" : ""}">${deficient ? "Eksik" : "Uygun"}</span></div>
        <div class="staffing-map-track" role="img" aria-label="${esc(`${row.section}, ${row.start}–${row.end}; gereken ${row.required}, en düşük ${row.lowest}. ${message}`)}">
          <span class="staffing-map-window${deficient ? " is-deficient" : ""}" style="left:${left.toFixed(3)}%;width:${width.toFixed(3)}%" aria-hidden="true">${gapBars}</span>
        </div></div>`;
    }).join("");
    return `<section class="staffing-map" aria-label="İstasyon geneli saatlik kadro haritası">
      <h4>İstasyon geneli · 24 saatlik kadro haritası</h4>
      <p class="staffing-map-note">Yalnızca asgari kadro kuralı tanımlı bölüm ve saat aralıkları gösterilir.</p>
      <div class="staffing-map-legend"><span><i class="is-covered"></i>Asgari kadro sağlanıyor</span><span><i class="is-deficient"></i>Kadro açığı</span></div>
      <div class="staffing-map-scroll"><div class="staffing-map-plot">
        <div class="staffing-map-axis"><span></span><div>${ticks}</div></div>
        ${detailRows}
      </div></div>
    </section>`;
  };
  const request = async (path, options) => {
    const writes = ["POST", "PUT", "PATCH", "DELETE"].includes(String(options?.method || "GET").toUpperCase())
      && !options?.vpSuppressSaved;
    const uncertain = " İşlem gerçekleşmiş olabilir; yeniden denemeden önce ilgili kaydı kontrol edin.";
    let response, data;
    try {
      response = await fetch(path, {
        headers: { "Content-Type": "application/json" },
        ...options,
        vpAwaitResponseBody: true,
        vpPreview: !writes,
      });
      data = await response.json();
      if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("Geçersiz yanıt.");
    } catch (error) {
      if (writes && (!response || response.ok || response.status >= 500))
        throw new Error(`Sunucu yanıtı okunamadı.${uncertain}`, { cause: error });
      if (response && !response.ok) throw new Error(`İstek tamamlanamadı (${response.status}).`, { cause: error });
      if (response) throw new Error("Sunucu yanıtı okunamadı.", { cause: error });
      throw error;
    }
    if (!response.ok) throw new Error(`${data.error || data.message || "İstek tamamlanamadı."}${writes && response.status >= 500 ? uncertain : ""}`);
    if (data.report_meta) reportMeta = data.report_meta;
    response.vpShowSaved?.();
    return data;
  };
  const field = (label, html, wide = false) => `<label${wide ? ' class="forms-wide"' : ""}>${label}${html}</label>`;
  const errorBlock = (error, retry) => `<div class="controls-warn-text" role="alert">${esc(error.message || error)}
    <button class="button button-light" type="button" data-ops-retry>Yeniden dene</button></div>`;

  function openMenuTool(prefix) {
    const item = EXTRAS_MENU.find(([label, action]) => label.startsWith(prefix) && typeof action === "function");
    if (item) item[1]();
    else toast(`“${prefix}” aracı bu görünümde bulunamadı.`, true);
  }

  function hasDirtyDraft() {
    return Boolean(dialog?.querySelector('form[data-dirty="true"]'));
  }

  function clearDirtyDraft() {
    dialog?.querySelectorAll('form[data-dirty="true"]').forEach((form) => { form.dataset.dirty = "false"; });
  }

  function shell() {
    if (!dialog) {
      dialog = extrasDialog("operations-center", "Operasyon merkezi",
        "Planı inceleyin, kararları açıkça onaylayın ve dönem kaynaklarını izleyin.");
      dialog.classList.add("operations-dialog");
      dialog.addEventListener("change", (event) => {
        const form = event.target.closest("form");
        if (form) form.dataset.dirty = "true";
        if (event.target.matches("[data-ops-month]")) {
          if (hasDirtyDraft() && !window.confirm("Kaydedilmemiş operasyon girdisi var. Ayı değiştirmekten vazgeçilsin mi?")) {
            event.target.value = month;
            return;
          }
          clearDirtyDraft();
          month = event.target.value;
          renderTool(activeTool);
        }
      });
      dialog.addEventListener("input", (event) => {
        const form = event.target.closest("form");
        if (form) form.dataset.dirty = "true";
      }, true);
      dialog.addEventListener("click", (event) => {
        const leavesTool = event.target.closest("[data-ops-tool], [data-extras-close]");
        if (!leavesTool || !hasDirtyDraft()) return;
        if (!window.confirm("Kaydedilmemiş operasyon girdisi var. Kapatmadan veya başka araca geçmeden vazgeçilsin mi?")) {
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        clearDirtyDraft();
        if (event.target.closest("[data-extras-close]")) {
          event.preventDefault();
          event.stopPropagation();
          dialog.close();
        }
      }, true);
      dialog.addEventListener("cancel", (event) => {
        if (hasDirtyDraft() && !window.confirm("Kaydedilmemiş operasyon girdisi var. Kapatmadan vazgeçilsin mi?")) {
          event.preventDefault();
        } else {
          clearDirtyDraft();
        }
      });
      dialog.addEventListener("click", (event) => {
        const nav = event.target.closest("[data-ops-tool]");
        if (nav) {
          activeTool = nav.dataset.opsTool;
          renderTool(activeTool);
          return;
        }
        if (event.target.closest("[data-ops-retry]")) renderTool(activeTool);
      });
    }
    if (!month) month = state.attendanceMonth || state.scheduleMonth || new Date().toISOString().slice(0, 7);
    const body = dialog.querySelector(".extras-body");
    body.innerHTML = `<div class="forms-fields">
      ${field("Ay", `<input data-ops-month type="month" value="${esc(month)}">`)}
      <nav class="dialog-footer operations-nav" aria-label="Operasyon araçları">
        ${tools.map(([key, label]) => `<button class="button ${key === activeTool ? "button-primary" : "button-light"}" type="button" data-ops-tool="${key}" aria-pressed="${key === activeTool}">${label}</button>`).join("")}
      </nav>
      <div class="forms-wide" data-ops-content aria-live="polite"></div></div>`;
    return body.querySelector("[data-ops-content]");
  }

  async function loadData(content, sequence, path) {
    content.innerHTML = '<div class="forms-fields" aria-label="Yükleniyor"><div class="forms-wide"><p class="controls-hint">Veriler alınıyor…</p></div></div>';
    try {
      const result = await request(path);
      if (sequence !== requestSequence || !dialog.open) return null;
      return result;
    } catch (error) {
      if (sequence === requestSequence && dialog.open) content.innerHTML = errorBlock(error);
      return null;
    }
  }

  function findingsTable(items) {
    return table(["Önem", "Tarih", "Personel / bölüm", "Bulgu"],
      items.map((item) => [
        `<span class="controls-${item.severity === "error" ? "warn-text" : "hint"}">${esc({ error: "Hata", warning: "Uyarı", info: "Bilgi" }[item.severity] || item.severity)}</span>`,
        esc(Array.isArray(item.date) ? item.date.map(opsDate).join(" → ") : opsDate(item.date)),
        esc(item.name || item.section || "—"), esc(item.message),
      ]), "Bu kapsamda bulgu yok.");
  }

  function opsDate(value) {
    if (!value) return "—";
    const [day, time] = String(value).split("T");
    const [year, monthNum, dateNum] = day.split("-");
    return `${dateNum}.${monthNum}.${year}${time ? ` ${time.slice(0, 5)}` : ""}`;
  }

  async function renderQuality(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/quality?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    content.innerHTML = `<p class="controls-status">${data.counts.error} hata · ${data.counts.warning} uyarı · ${data.counts.info} bilgi</p>
      <p class="controls-hint">${esc(data.next_action)} · Bulgular inceleme içindir; kayıtlı planı otomatik değiştirmez.</p>
      <h3>Yarım işler ve veri kalitesi</h3>
      ${table(["İş", "Adet", ""], (data.pending_work || []).map((item) => [
        esc(item.label), esc(item.count),
        `<button class="button button-light" type="button" data-pending-tool="${esc(item.tool)}">İlgili aracı aç</button>`,
      ]), "Bekleyen iş yok.")}
      <h3>A/B vardiya karşılaştırması</h3>
      <p class="controls-hint">A varsayılan olarak kayıtlı planı kullanır. Vardiyada taslağı düzenleyip A veya B olarak alın; bu işlem planı kaydetmez. Taslak kopyaları yalnız bu oturumda tutulur.</p>
      <div class="dialog-actions">
        <button class="button button-outline" type="button" data-plan-snapshot="a">A olarak al</button>
        <button class="button button-outline" type="button" data-plan-snapshot="b">B olarak al</button>
        <button class="button button-light" type="button" data-plan-reset>A için kayıtlı planı kullan</button>
        <button class="button button-primary" type="button" data-plan-compare>Karşılaştır</button>
      </div>
      <p data-plan-status aria-live="polite"></p>
      <div data-plan-results aria-live="polite"></div>
      ${accessCanAdmin() ? `<h3>Kadro hedefleri çakışma kontrolü</h3>
      <p class="controls-hint">Aynı anda geçerli bölüm hedefleri kontrol anındaki aktif kadro ve personel kartlarındaki yetkinliklerle karşılaştırılır. Aynı yetkinlik ve bölüm için en yüksek hedef alınır; bir kişi aynı anda tek bölümde çalışabilir varsayılır. Üç veya daha fazla farklı yetkinlik için her bölümden yalnız en yüksek yetkinlikli hedef seçilerek sınırlı bir ortak kişi kontrolü yapılır; tüm hedef birleşimleri incelenmez. Kartlar güncel veya eksiksiz olmayabilir; geçmiş personel durumları, müsaitlik ve diğer kurallar değerlendirilmez. Uyarı ve istisnalar zorunlu kural değildir; sonuç bulunmaması planın çözülebileceğini göstermez. Değişikliklerden sonra yeniden kontrol edin.</p>
      <button class="button button-outline" type="button" data-rule-conflicts>Kadro hedeflerini kontrol et</button>
      <div data-rule-conflict-results aria-live="polite"></div>` : ""}
      <h3>Saatlik kadro kontrolü</h3>
      <form id="hourly-staffing-form" class="forms-fields">
        <label>Gün <input name="day" type="date" min="${esc(month)}-01" value="${esc(month)}-01" required></label>
        <button class="button button-outline" type="submit">Saatleri göster</button>
      </form>
      <div id="hourly-staffing-result" aria-live="polite"></div>
      <h3>Plan bulguları</h3>
      ${findingsTable(data.findings)}`;
    const period = month;
    const conflictButton = content.querySelector("[data-rule-conflicts]");
    if (conflictButton) conflictButton.addEventListener("click", async () => {
      const output = content.querySelector("[data-rule-conflict-results]");
      conflictButton.disabled = true;
      output.textContent = "Kadro hedefleri karşılaştırılıyor…";
      try {
        const result = await request(`/api/operations/rule-conflicts?month=${encodeURIComponent(period)}`);
        if (sequence !== requestSequence || !dialog.open) return;
        const rulesText = (rule) => `${esc(rule.section)} · ${esc(rule.id)} · en az ${esc(rule.minimum)}`
          + `${rule.skill ? ` (${esc(rule.skill)})` : ""} · ${esc(rule.severity)}`
          + `${rule.has_exception ? " · istisna gerekçesi var" : ""}`;
        output.innerHTML = `<p>Güncel aktif personel: ${esc(result.active_people)} · Eşleşen kural çifti: ${esc(result.total)}${result.truncated ? " (ilk 100 gösteriliyor)" : ""}.</p>`
          + table(["Hedefler", "Tarihler", "Ortak saat", "Toplam hedef"], result.conflicts.map((item) => [
            item.rules.map(rulesText).join("<br>"), item.dates.map(esc).join(", "),
            `${esc(item.start)}–${esc(item.end)}`, esc(item.required),
          ]), "Bu sınırlı kontrolde çakışan hedef çifti bulunmadı.")
          + `<p>Birlikte aşılan çoklu hedef grubu: ${esc(result.group_total)}${result.group_truncated ? " (ilk 100 gösteriliyor)" : ""}. Bazı gruplar yukarıdaki kural çiftleriyle aynı saatleri kapsayabilir; ayrı sorun sayılmamalıdır.</p>`
          + table(["Hedefler", "Tarihler", "Ortak saat", "Toplam hedef"], result.group_conflicts.map((item) => [
            item.rules.map(rulesText).join("<br>"), item.dates.map(esc).join(", "),
            `${esc(item.start)}–${esc(item.end)}`, esc(item.required),
          ]), "Bu sınırlı kontrolde çakışan çoklu hedef grubu bulunmadı.")
          + `<p>Güncel kartlarda yetkin kişi sayısını aşan hedefler: ${esc(result.skill_total)}${result.skill_truncated ? " (ilk 100 gösteriliyor)" : ""}.</p>`
          + table(["Yetkinlik ve hedefler", "Tarihler", "Ortak saat", "Gerekli / kartta kayıtlı aktif"], result.skill_conflicts.map((item) => [
            `${esc(item.skill)}<br>${item.rules.map(rulesText).join("<br>")}`, item.dates.map(esc).join(", "),
            `${esc(item.start)}–${esc(item.end)}`, `${esc(item.required)} / ${esc(item.available)}`,
          ]), "Bu sınırlı yetkinlik kontrolünde eksik bulunmadı.")
          + `<p>Ortak yetkinlikli personeli yetersiz olan farklı bölüm hedef çiftleri: ${esc(result.shared_skill_total)}${result.shared_skill_truncated ? " (ilk 100 gösteriliyor)" : ""}. Diğer bulgularla örtüşebilir; ayrı sorun sayılmamalıdır.</p>`
          + table(["Hedefler", "Tarihler", "Ortak saat", "Gerekli / farklı yetkin kişiler"], result.shared_skill_conflicts.map((item) => [
            item.rules.map(rulesText).join("<br>"), item.dates.map(esc).join(", "),
            `${esc(item.start)}–${esc(item.end)}`, `${esc(item.required)} / ${esc(item.available)}`,
          ]), "Bu sınırlı ikili kontrolde eksik bulunmadı.")
          + `<p>Üç veya daha fazla farklı yetkinlik içeren sınırlı ortak kişi grupları: ${esc(result.shared_multi_skill_total)}${result.shared_multi_skill_truncated ? " (ilk 100 gösteriliyor)" : ""}. Diğer bulgularla örtüşebilir; ayrı sorun sayılmamalıdır.</p>`
          + table(["Hedefler", "Tarihler", "Ortak saat", "Gerekli / farklı yetkin kişiler"], result.shared_multi_skill_conflicts.map((item) => [
            item.rules.map(rulesText).join("<br>"), item.dates.map(esc).join(", "),
            `${esc(item.start)}–${esc(item.end)}`, `${esc(item.required)} / ${esc(item.available)}`,
          ]), "Bu sınırlı çoklu kontrolde eksik bulunmadı.");
      } catch (error) {
        if (sequence === requestSequence && dialog.open) output.textContent = error.message;
      } finally {
        conflictButton.disabled = false;
      }
    });
    const snapshots = planScenarios.get(period) || { a: null, b: null };
    const status = content.querySelector("[data-plan-status]");
    const outputPlans = content.querySelector("[data-plan-results]");
    const compare = content.querySelector("[data-plan-compare]");
    const refreshPlans = () => {
      status.textContent = `A: ${snapshots.a === null ? "Kayıtlı plan" : "Alınan taslak"} · B: ${snapshots.b === null ? "Henüz alınmadı" : "Alınan taslak"}`;
      compare.disabled = snapshots.b === null;
      outputPlans.replaceChildren();
    };
    content.querySelectorAll("[data-plan-snapshot]").forEach((button) => button.addEventListener("click", () => {
      if (state.view !== "schedule" || state.scheduleMonth !== period || state.schedule?.month !== period) {
        toast("Taslağı almak için önce Vardiya sayfasında karşılaştırılan ayı açın.", true);
        return;
      }
      snapshots[button.dataset.planSnapshot] = structuredClone(state.schedule.entries);
      planScenarios.set(period, snapshots);
      refreshPlans();
    }));
    content.querySelector("[data-plan-reset]").addEventListener("click", () => {
      snapshots.a = null;
      refreshPlans();
    });
    let comparing = false;
    compare.addEventListener("click", async () => {
      if (comparing || snapshots.b === null) return;
      const { a, b } = snapshots;
      comparing = true;
      compare.disabled = true;
      outputPlans.textContent = "Planlar karşılaştırılıyor…";
      try {
        const result = await request("/api/schedule/compare-plans", {
          method: "POST", vpSuppressSaved: true, body: JSON.stringify({ month: period, a, b }),
        });
        if (sequence !== requestSequence || !dialog.open || snapshots.a !== a || snapshots.b !== b) return;
        const weekend = new Map();
        for (const key of ["a", "b"]) {
          for (const person of result[key].weekend) {
            if (!weekend.has(person.employee_id)) weekend.set(person.employee_id, { name: person.name, a: 0, b: 0 });
            weekend.get(person.employee_id)[key] = person.shifts;
          }
        }
        outputPlans.innerHTML = table(["Ölçüt", "A", "B"], [
          ["Kadro açığı bulgusu", fmt(result.a.staffing_findings), fmt(result.b.staffing_findings)],
          ["Hesaplanan fazla mesai (saat)", fmt(result.a.overtime_hours), fmt(result.b.overtime_hours)],
          ["Yayımlanmış vardiyası değişecek kişi", fmt(result.a.published_affected_people), fmt(result.b.published_affected_people)],
          ["Yayımlanmış vardiyada hücre farkı", fmt(result.a.published_change_count), fmt(result.b.published_change_count)],
          ["En yakın değişiklik tarihi", result.a.earliest_change_date || "Yayın yok / fark yok",
            result.b.earliest_change_date || "Yayın yok / fark yok"],
          ["En yakın değişikliğe kalan / geçen gün", result.a.days_until_earliest_change === null ? "—" : fmt(result.a.days_until_earliest_change),
            result.b.days_until_earliest_change === null ? "—" : fmt(result.b.days_until_earliest_change)],
        ], "") + '<h4>Personel bazında hafta sonu başlayan vardiyalar</h4>'
          + table(["Personel", "A", "B"], [...weekend.values()].filter((row) => row.a || row.b)
            .map((row) => [esc(row.name), fmt(row.a), fmt(row.b)]), "Hafta sonu başlayan vardiya yok.")
          + '<h4>Yayımlanmış plan farkları</h4>'
          + table(["Senaryo", "Tarih", "Personel", "Önce", "Sonra"], ["a", "b"].flatMap((key) =>
            result[key].published_changes.map((change) => [
              key.toUpperCase(), esc(change.date), esc(change.name),
              esc(change.before || "Boş"), esc(change.after || "Boş"),
            ])), result.a.published_plan_available || result.b.published_plan_available
              ? "Yayımlanmış vardiya değişikliği yok."
              : "Bu ay yayımlanmış plan bulunmadığından ilanlı vardiya etkisi hesaplanamadı.");
      } catch (error) {
        if (sequence === requestSequence && snapshots.a === a && snapshots.b === b) outputPlans.textContent = error.message;
      } finally {
        comparing = false;
        compare.disabled = snapshots.b === null;
      }
    });
    refreshPlans();
    const form = content.querySelector("#hourly-staffing-form");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const output = content.querySelector("#hourly-staffing-result");
      const button = form.querySelector("button");
      button.disabled = true;
      output.textContent = "Saatlik kadro hesaplanıyor…";
      try {
       const query = new URLSearchParams({ month, date: form.elements.day.value });
       const report = await request(`/api/operations/hourly-staffing?${query}`);
       if (sequence !== requestSequence || !dialog.open) return;
       output.innerHTML = coverageMap(report.rows) + table(["Bölüm", "Saat", "Gerekli", "En düşük", "Eksik aralık"],
         report.rows.map((row) => [esc(row.section), `${esc(row.start)}–${esc(row.end)}`,
           esc(row.required), esc(row.lowest),
           row.gaps.map((gap) => `${esc(gap.start)}–${esc(gap.end)}: ${esc(gap.shortfall)} eksik`).join("<br>") || "Yok"]),
         "Saat aralıklı asgari kadro kuralı tanımlı değil.");
      } catch (error) {
       output.textContent = error.message;
      } finally {
       button.disabled = false;
      }
    });
    content.querySelectorAll("[data-pending-tool]").forEach((button) => {
      button.addEventListener("click", () => { dialog.close(); openMenuTool(button.dataset.pendingTool); });
    });
  }

  async function renderRules(content, sequence) {
    const data = await loadData(content, sequence, "/api/operations/rules");
    if (!data || sequence !== requestSequence) return;
    const [availability, roster] = await Promise.all([
      request("/api/operations/availability"),
      request("/api/people"),
    ]);
    if (sequence !== requestSequence || !dialog.open) return;
    const sections = (state.scheduleSections || []).map((item) => item.name || item).filter(Boolean);
    const safePersonId = (id) => Number.isSafeInteger(id) && id > 0;
    const safeRoster = roster.people.filter((person) => safePersonId(person.id));
    const unsafeAvailability = availability.items.some((item) => !safePersonId(item.employee_id));
    content.innerHTML = `<h3 class="extras-subtitle">Yapılandırılmış kural ekle</h3>
      <p class="controls-hint">Kural seçilen tarih, gün ve saat aralığında değerlendirilir. Hata seviyesi kuralları çizelge kaydı sırasında doğrulanır.</p>
      <form class="forms-fields" data-ops-rule-form>
        ${field("Kural türü", `<select name="type"><option value="staffing">Asgari kadro</option><option value="leave_limit">Eşzamanlı izin üst sınırı</option></select>`)}
        ${field("Özel gün adı (isteğe bağlı)", '<input name="special_day" maxlength="80" placeholder="Örn. Sayım">')}
        <p class="forms-wide controls-hint">Özel gün adı girilirse başlangıç tarihi esas alınır; kadro eksiği yalnızca Plan kalitesinde uyarı olarak gösterilir.</p>
        ${field("Bölüm", `<input name="section" list="ops-sections" required maxlength="60">${sections.length ? `<datalist id="ops-sections">${sections.map((s) => `<option value="${esc(s)}">`).join("")}</datalist>` : ""}`)}
        ${field("Başlangıç", `<input name="start_date" type="date" value="${month}-01" required>`)}
        ${field("Bitiş", `<input name="end_date" type="date" value="${month}-${String(new Date(Number(month.slice(0, 4)), Number(month.slice(5), 0)).getDate()).padStart(2, "0")}" required>`)}
        ${field("Başlangıç saati", '<input name="start" type="time" value="00:00" required>')}
        ${field("Bitiş saati", '<input name="end" type="time" value="23:59" required>')}
        ${field("En az / en çok", '<input name="number" type="number" min="0" max="99" value="1" required>')}
        ${field("Yetkinlik (isteğe bağlı)", '<input name="skill" maxlength="60">')}
        ${field("Önem", '<select name="severity"><option value="warning">Uyarı</option><option value="error">Hata</option><option value="info">Bilgi</option></select>')}
        <div class="forms-wide">${["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"].map((label, index) =>
          `<label class="forms-check"><input type="checkbox" name="rule_weekdays" value="${index}" checked>${label}</label>`).join("")}</div>
        ${field("İstisna gerekçesi (varsa)", '<input name="exception_reason" maxlength="300">', true)}
        <div class="forms-wide"><button class="button button-primary" type="submit">Kuralı kaydet</button></div>
      </form>
      <h3 class="extras-subtitle">Etkin kurallar</h3>
      ${table(["Tür", "Bölüm", "Tarih aralığı", "Saat", "Eşik", "Önem", "İstisna", ""],
        data.rules.map((rule) => [rule.special_day ? `Özel gün: ${esc(rule.special_day)}` : rule.type === "staffing" ? "Asgari kadro" : "Eşzamanlı izin", esc(rule.section),
          `${opsDate(rule.start_date)} – ${opsDate(rule.end_date)}`, `${esc(rule.start)}–${esc(rule.end)}`,
          rule.type === "staffing" ? `${rule.minimum}${rule.skill ? ` · ${esc(rule.skill)}` : ""}` : rule.maximum,
          esc(rule.severity), esc(rule.exception_reason || "—"),
          `<button class="button button-light" type="button" data-rule-remove="${esc(rule.id)}">Sil</button>`]), "Henüz kural yok.")}
      <h3 class="extras-subtitle">Personel uygunluğu</h3>
      <p class="controls-hint">Geçerlilik tarihleri zorunludur. Tercih kaydı bilgi verir; uygunluk engeli hata olarak görünür ve çizelge kaydı sırasında uygulanır.</p>
      ${safeRoster.length !== roster.people.length || unsafeAvailability ? '<p class="reports-warning">Kimliği güvenle okunamayan personelin uygunluk kaydı bu ekranda değiştirilemez veya silinemez.</p>' : ""}
      <form class="forms-fields" data-ops-availability>
        ${field("Personel", `<select name="employee_id" required><option value="">Seçin</option>${safeRoster.map((person) => `<option value="${person.id}">${esc(person.name)}</option>`).join("")}</select>`)}
        ${field("Geçerlilik başlangıcı", `<input name="start_date" type="date" value="${month}-01" required>`)}
        ${field("Geçerlilik bitişi", `<input name="end_date" type="date" value="${month}-${String(new Date(Number(month.slice(0, 4)), Number(month.slice(5), 0)).getDate()).padStart(2, "0")}" required>`)}
        ${field("Kayıt türü", '<select name="preference"><option value="true">Tercih (bilgi)</option><option value="false">Uygunluk engeli</option></select>')}
        <div class="forms-wide forms-check">${["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"].map((label, index) =>
          `<label><input type="checkbox" name="unavailable_weekdays" value="${index}">${label}</label>`).join("")}</div>
        <label class="forms-check"><input type="checkbox" name="no_night">Gece vardiyası uygun değil</label>
        <label class="forms-check"><input type="checkbox" name="no_weekend">Hafta sonu uygun değil</label>
        <div><button class="button button-primary" type="submit">Uygunluğu kaydet</button></div>
      </form>
      ${table(["Personel", "Geçerlilik", "Hafta günleri", "Kısıt", "Tür", ""],
        availability.items.map((item) => {
          const safe = safePersonId(item.employee_id);
          const person = safe && safeRoster.find((candidate) => candidate.id === item.employee_id);
          return [safe ? esc(person?.name || item.employee_id) : "Kimlik güvenle okunamıyor", `${opsDate(item.start_date)} – ${opsDate(item.end_date)}`,
            esc(item.unavailable_weekdays.map((day) => ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"][day]).join(", ") || "—"),
            [item.no_night && "Gece", item.no_weekend && "Hafta sonu"].filter(Boolean).join(", ") || "—",
            item.preference ? "Tercih" : "Uygunluk engeli",
            safe ? `<button class="button button-light" type="button" data-availability-delete="${item.employee_id}">Sil</button>` : "Silinemiyor"];
        }), "Uygunluk kaydı yok.")}`;
    content.querySelector("[data-ops-rule-form]").addEventListener("submit", (event) => {
      event.preventDefault();
      const form = Object.fromEntries(new FormData(event.currentTarget).entries());
      const number = Number(form.number);
      const weekdays = [...event.currentTarget.querySelectorAll('[name="rule_weekdays"]:checked')]
        .map((item) => Number(item.value));
      const rule = {
        id: `rule-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        type: form.type, section: form.section, start_date: form.start_date, end_date: form.end_date,
        start: form.start, end: form.end, weekdays, severity: form.severity,
        exception_reason: form.exception_reason,
        ...(form.type === "staffing" ? { minimum: number, skill: form.skill } : { maximum: number }),
      };
      if (form.special_day.trim()) {
        if (form.type !== "staffing") {
          toast("Özel gün için asgari kadro kuralı seçin.", true);
          return;
        }
        rule.special_day = form.special_day.trim();
        rule.end_date = rule.start_date;
        rule.weekdays = [0, 1, 2, 3, 4, 5, 6];
      }
      operationsRun(event.submitter, async () => {
        await request("/api/operations/rules", { method: "PUT", body: JSON.stringify({ rules: [...data.rules, rule], revision: data.revision }) });
        renderTool("rules");
      });
    });
    content.querySelectorAll("[data-rule-remove]").forEach((button) => button.addEventListener("click", (event) => operationsRun(event.currentTarget, async () => {
      if (!window.confirm("Seçilen yapılandırılmış kural silinsin mi?")) return;
      await request("/api/operations/rules", {
        method: "PUT",
        body: JSON.stringify({ rules: data.rules.filter((rule) => rule.id !== button.dataset.ruleRemove), revision: data.revision }),
      });
      renderTool("rules");
    })));
    content.querySelector("[data-ops-availability]").addEventListener("submit", (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const values = Object.fromEntries(new FormData(form).entries());
      const weekdays = [...form.querySelectorAll('[name="unavailable_weekdays"]:checked')].map((item) => Number(item.value));
      operationsRun(event.submitter, async () => {
        const employeeId = Number(values.employee_id);
        if (!safePersonId(employeeId)) throw new Error("Personel kimliği güvenle okunamadı; kayıt yapılmadı.");
        const existing = availability.items.some((item) => item.employee_id === employeeId);
        if (existing && !window.confirm("Bu personelin mevcut uygunluk kaydı yeni bilgilerle değiştirilecek. Devam edilsin mi?")) return;
        await request("/api/operations/availability", {
          method: "PUT",
          body: JSON.stringify({
            employee_id: employeeId, start_date: values.start_date, end_date: values.end_date,
            unavailable_weekdays: weekdays, no_night: form.elements.no_night.checked,
            no_weekend: form.elements.no_weekend.checked, preference: values.preference === "true",
            revision: availability.revisions[String(employeeId)] || availability.empty_revision,
          }),
        });
        renderTool("rules");
      });
    });
    content.querySelectorAll("[data-availability-delete]").forEach((button) => button.addEventListener("click", (event) => operationsRun(event.currentTarget, async () => {
      if (!safePersonId(Number(button.dataset.availabilityDelete))) throw new Error("Personel kimliği güvenle okunamadı; kayıt silinmedi.");
      if (!window.confirm("Seçilen personelin uygunluk kaydı silinsin mi?")) return;
      await request("/api/operations/availability", {
        method: "PUT", body: JSON.stringify({ employee_id: Number(button.dataset.availabilityDelete), delete: true,
          revision: availability.revisions[button.dataset.availabilityDelete] }),
      });
      renderTool("rules");
    })));
  }

  async function renderEmergency(content, sequence) {
    const people = await loadData(content, sequence, "/api/people");
    if (!people || sequence !== requestSequence) return;
    const activePeople = (people.people || []).filter((item) => item.active);
    const safePeople = activePeople.filter((item) => Number.isSafeInteger(item.id) && item.id > 0);
    const options = safePeople.map((person) =>
      `<option value="${person.id}">${esc(person.name)}</option>`).join("");
    content.innerHTML = `<p class="controls-hint">Vardiya hücresi silinmez: seçilen durum kaydedilir, özgün vardiya denetim kaydında korunur. Uygulamadan önce uygun yedeği seçmeniz gerekir.</p>
      ${safePeople.length !== activePeople.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel acil işlem veya senaryo için seçilemez.</p>' : ""}
      <form class="forms-fields" data-ops-emergency>
        ${field("Personel", `<select name="employee_id" required><option value="">Seçin</option>${options}</select>`)}
        ${field("Tarih", `<input name="date" type="date" value="${month}-01" required>`)}
        ${field("Durum", '<select name="status"><option value="absent">Devamsız</option><option value="sick_leave">Raporlu</option><option value="annual_leave">Yıllık izin</option><option value="unpaid_leave">Ücretsiz izin</option></select>')}
        ${field("Gerekçe", '<input name="reason" minlength="3" maxlength="240" required>', true)}
        <div class="forms-wide"><button class="button button-primary" type="submit">Önizle ve yedek ara</button></div>
      </form><div data-ops-emergency-result></div>
      ${accessCanAdmin() ? `<h3 class="extras-subtitle">Birden fazla devamsızlık senaryosu</h3>
      <p class="controls-hint">1–25 kişinin en fazla 31 gün içindeki vardiyaları çıkarıldığında kapsamı karşılaştırın; aralık ay değiştirebilir. Önceki günden devam eden gece vardiyaları da hesaba katılır; kayıtlı plan değişmez. Bitiş boşsa yalnız başlangıç günü kullanılır. Birden fazla kişi için Ctrl veya Shift kullanın.</p>
      <form class="forms-fields" data-absence-simulation>
        ${field("Personel", `<select name="employee_ids" multiple size="5" required>${options}</select>`)}
        ${field("Başlangıç tarihi", `<input name="date" type="date" value="${month}-01" required>`)}
        ${field("Bitiş tarihi (isteğe bağlı)", '<input name="end_date" type="date">')}
        <div class="forms-wide"><button class="button button-outline" type="submit">Senaryoyu karşılaştır</button>
          <button class="button button-light" type="button" data-absence-cancel disabled>Hesaplamayı durdur</button></div>
      </form><p data-absence-status role="status"></p><div data-absence-simulation-result aria-live="polite"></div>` : ""}`;
    const simulationForm = content.querySelector("[data-absence-simulation]");
    const cancelButton = simulationForm?.querySelector("[data-absence-cancel]");
    const simulationStatus = content.querySelector("[data-absence-status]");
    let simulationSequence = 0;
    let activeSimulation = null;
    cancelButton?.addEventListener("click", () => {
      const job = activeSimulation;
      if (!job || job.cancelPromise) return;
      cancelButton.disabled = true;
      job.cancelError = null;
      simulationStatus.textContent = "Durdurma isteği gönderiliyor…";
      job.cancelPromise = request("/api/operations/absence-simulation/cancel", {
        method: "POST", vpSuppressSaved: true, body: JSON.stringify({ job_id: job.id }),
      }).then(() => {
        if (activeSimulation === job) simulationStatus.textContent = "Durdurma istendi; hesaplamanın bitmesi bekleniyor.";
        return true;
      }).catch((error) => {
        if (activeSimulation === job) {
          job.cancelError = error.message;
          simulationStatus.textContent = `Durdurma isteği tamamlanamadı: ${error.message}`;
          cancelButton.disabled = false;
          job.cancelPromise = null;
        }
        return false;
      });
    });
    simulationForm?.addEventListener("input", () => {
      simulationSequence++;
      content.querySelector("[data-absence-simulation-result]").textContent = "";
    });
    simulationForm?.addEventListener("change", () => {
      simulationSequence++;
      content.querySelector("[data-absence-simulation-result]").textContent = "";
    });
    simulationForm?.addEventListener("submit", (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const currentSimulation = ++simulationSequence;
      const payload = {
        date: form.elements.date.value,
        employee_ids: [...form.elements.employee_ids.selectedOptions].map((item) => Number(item.value)),
      };
      if (form.elements.end_date.value) payload.end_date = form.elements.end_date.value;
      content.querySelector("[data-absence-simulation-result]").textContent = "";
      operationsRun(event.submitter, async () => {
        if (payload.employee_ids.some((id) => !Number.isSafeInteger(id) || id < 1)) {
          throw new Error("Personel kimliği güvenle okunamadı; senaryo başlatılmadı.");
        }
        simulationStatus.textContent = "Senaryo hazırlanıyor…";
        let started;
        try {
          started = await request("/api/operations/absence-simulation/start", {
            method: "POST", vpSuppressSaved: true, body: "{}",
          });
        } catch (error) {
          simulationStatus.textContent = "Senaryo başlatılamadı; kayıtlı plan değiştirilmedi.";
          throw error;
        }
        const job = { id: started.job_id, cancelPromise: null, cancelError: null };
        activeSimulation = job;
        cancelButton.disabled = false;
        simulationStatus.textContent = "Senaryo hesaplanıyor; kayıtlı plan değiştirilmez.";
        let result;
        try {
          result = await request("/api/operations/absence-simulation", {
            method: "POST", vpSuppressSaved: true, body: JSON.stringify({ job_id: job.id, scenario: payload }),
          });
          if (job.cancelPromise) await job.cancelPromise;
        } catch (error) {
          const cancelled = job.cancelPromise && await job.cancelPromise;
          if (cancelled && error.message === "Senaryo durduruldu; kayıtlı plan değiştirilmedi.") {
            simulationStatus.textContent = error.message;
            return false;
          }
          simulationStatus.textContent = "Senaryo tamamlanamadı; kayıtlı plan değiştirilmedi.";
          throw error;
        } finally {
          if (activeSimulation === job) activeSimulation = null;
          cancelButton.disabled = true;
        }
        if (sequence !== requestSequence || currentSimulation !== simulationSequence || !dialog.open) return;
        if (!job.cancelPromise && !job.cancelError) simulationStatus.textContent = "";
        const describe = (items) => items.length
          ? `<ul>${items.map((item) => `<li>${esc(item.date)} · ${esc(item.message)}</li>`).join("")}</ul>`
          : "<p>Bu kapsamda bulgu yok.</p>";
        content.querySelector("[data-absence-simulation-result]").innerHTML =
          `<p class="controls-hint">${esc(result.notice)}</p><h4>Mevcut plan · ${result.before.length} bulgu</h4>
           ${describe(result.before)}<h4>Seçilenler yokken · ${result.after.length} bulgu</h4>${describe(result.after)}`;
      });
    });
    const form = content.querySelector("[data-ops-emergency]");
    const emergencyResult = content.querySelector("[data-ops-emergency-result]");
    let emergencySequence = 0;
    const clearEmergency = () => {
      emergencySequence++;
      emergencyResult.textContent = "";
    };
    form.addEventListener("input", clearEmergency);
    form.addEventListener("change", clearEmergency);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      clearEmergency();
      const currentEmergency = emergencySequence;
      operationsRun(event.submitter, async () => {
        const values = Object.fromEntries(new FormData(form).entries());
        if (!Number.isSafeInteger(Number(values.employee_id)) || Number(values.employee_id) < 1) {
          throw new Error("Personel kimliği güvenle okunamadı; önizleme yapılmadı.");
        }
        const preview = await request("/api/operations/emergency/preview", {
          method: "POST", vpSuppressSaved: true, body: JSON.stringify({ ...values, employee_id: Number(values.employee_id) }),
        });
        if (sequence !== requestSequence || currentEmergency !== emergencySequence || !dialog.open) return false;
        const result = emergencyResult;
        const eligible = preview.alternatives.filter((item) =>
          item.eligible && Number.isSafeInteger(item.employee_id) && item.employee_id > 0);
        result.innerHTML = `<p class="controls-hint">${esc(preview.warning)} ${preview.coverage_gaps.length
          ? `Kayıtlı planda bölümde vardiyalı personel bulunmayan süre: ${preview.coverage_gaps.map((gap) => `${esc(gap.start)}–${esc(gap.end)}`).join(", ")}`
          : "Kayıtlı planda bu aralığın tamamında bölümde en az bir vardiyalı personel görünüyor."}
          Kayıtlı plan fiili personel varlığını veya asgari kadro yeterliliğini doğrulamaz.</p>
          <p>Öneri sırası: engeli olmayan adaylar önce; diğerleri kayıtlı engel sayısına göre. Her grupta yapılandırılmış normal çalışma eşiğini aştığı bilinenler sonra, eşitliklerde ada göre sıralanır. Bu eşik fazla mesai hesabı içindir; tek başına yasal çalışma sınırı değildir. Eksik kayıtlar ve mola düşümü ayrıca değerlendirilmelidir.</p>
          ${table(["Yedek", "Kayıtlı kontroller", "Gerekçe ve hafta saatleri"], preview.alternatives.map((item) => [
            esc(item.name), item.eligible ? (Number.isSafeInteger(item.employee_id) && item.employee_id > 0 ? "Engel yok" : "Kimlik güvenli değil") : "Kontrol engeli", `${esc(item.reasons.join(" ") || "Engel yok")}${item.advisories?.length ? `<br>Tercih uyarısı: ${esc(item.advisories.join(" "))}` : ""}${item.hour_projection ? `<br>${item.hour_projection.weeks.map((week) =>
              `${esc(week.start)}–${esc(week.end)}: ${esc(week.scheduled_hours_before)} → ${esc(week.projected_hours)} saat` +
              (week.configured_limit_hours ? ` · normal çalışma eşiği ${esc(week.configured_limit_hours)} saat (${week.limit_assessment === "exceeds_configured_limit" ? "aşılır" : "içinde"})` : " · eşik yapılandırılmamış")
            ).join("<br>")}<br><small>${item.hour_projection.unknowns.map(esc).join(" ")}</small>` : ""}`,
          ]), "Yedek aday bulunamadı.")}
          ${eligible.length ? `<div class="forms-fields">${field("Seçilen yedek", `<select data-emergency-replacement><option value="">Yedek seçin</option>${eligible.map((item) => `<option value="${item.employee_id}">${esc(item.name)}</option>`).join("")}</select>`)}
            <div class="forms-wide"><button class="button button-primary" type="button" data-emergency-apply>Değişikliği uygula</button></div></div>` : ""}`;
        let pendingImpact = null;
        const replacementSelect = result.querySelector("[data-emergency-replacement]");
        const applyButton = result.querySelector("[data-emergency-apply]");
        replacementSelect?.addEventListener("change", () => {
          pendingImpact = null;
          result.querySelector("[data-emergency-impact]")?.remove();
          applyButton.textContent = "Değişikliği uygula";
        });
        applyButton?.addEventListener("click", (buttonEvent) => operationsRun(buttonEvent.currentTarget, async () => {
          if (currentEmergency !== emergencySequence || sequence !== requestSequence || !dialog.open) {
            throw new Error("Önizleme değişti; tekrar önizleyin.");
          }
          const replacement_id = Number(replacementSelect.value);
          const chosen = eligible.find((item) => item.employee_id === replacement_id);
          if (!chosen) throw new Error("Önce bir yedek personel seçin.");
          const payload = {
            ...values, employee_id: Number(values.employee_id), replacement_id,
            revision: preview.revision, confirm: false, expected_advisories: chosen.advisories || [],
          };
          if (!pendingImpact) {
            const impact = await request("/api/operations/emergency/impact", {
              method: "POST", vpSuppressSaved: true, body: JSON.stringify(payload),
            });
            if (currentEmergency !== emergencySequence || sequence !== requestSequence || !dialog.open
                || Number(replacementSelect.value) !== replacement_id) {
              throw new Error("Önizleme veya seçilen yedek değişti; tekrar önizleyin.");
            }
            result.querySelector("[data-emergency-impact]")?.remove();
            pendingImpact = impact;
            if (impact.applications.length) {
              const labels = {
                annual_leave: "Yıllık izin", sick_leave: "Raporlu", unpaid_leave: "Ücretsiz izin",
                marriage_leave: "Evlilik izni", quarantine: "Karantina",
              };
              result.insertAdjacentHTML("beforeend", `<section data-emergency-impact aria-live="polite">
                <h3>Birlikte işlenecek onaylı izinler</h3>
                <p>Bu acil değişiklikle birlikte aşağıdaki ${impact.applications.length} izin de çizelgeye işlenecek. Listeyi inceleyip uygulamayı yeniden seçin.</p>
                ${table(["Personel", "Tarih", "Bölüm", "İzin"], impact.applications.map((item) => [
                  esc(item.employee_name), esc(item.date), esc(item.section), esc(labels[item.kind] || item.kind),
                ]), "")}</section>`);
              applyButton.textContent = "Gösterilen değişiklikleri onayla ve uygula";
              return false;
            }
          }
          const preferenceNotice = chosen.advisories?.length ? `\nTercih uyarısı: ${chosen.advisories.join(" ")}` : "";
          const leaveNotice = pendingImpact.applications.length
            ? `\nGösterilen ${pendingImpact.applications.length} onaylı izin de çizelgeye işlenecek.` : "";
          if (!window.confirm(`Seçilen durumu kaydedip vardiyayı ${chosen.name} adlı yedeğe aktarmak istiyor musunuz?${leaveNotice}${preferenceNotice}`)) return false;
          const leave_impact_hash = pendingImpact.leave_impact_hash;
          pendingImpact = null;
          applyButton.textContent = "Değişikliği uygula";
          await request("/api/operations/emergency/apply", {
            method: "POST", body: JSON.stringify({ ...payload, confirm: true, leave_impact_hash }),
          });
          toast("Acil vardiya değişikliği kaydedildi; özgün vardiya denetim kaydında korundu.");
          renderTool("quality");
        }));
      });
    });
  }

  async function renderPublish(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/publish-diff?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    content.innerHTML = `<p class="controls-hint">${data.published_at ? `Son yayın: ${opsDate(data.published_at)}` : "Bu ay için önceki yayın yok."}
      · Yayın onayı kaynak revision ile yeniden doğrulanır. Farklar gün ve bölüm bazında gruplanır; yalnız kayıtlı acil değişiklik açıklamaları gösterilir, gerekçe yoksa neden tahmin edilmez.</p>
      ${data.retention?.discard_month ? `<p role="status">Yayın sınırı dolu: devam ederseniz ${esc(data.retention.discard_month)} döneminin yayın kaydı kalıcı olarak silinir; kayıtlı çizelge silinmez.</p>` : ""}
      ${table(["Tarih", "Bölüm", "Değişiklikler", "Kayıtlı gerekçe"],
        data.change_groups.map((group) => [
          opsDate(group.date), esc(group.section),
          esc(group.changes.map((item) => `${item.name}: ${item.before || "—"} → ${item.after || "—"}`).join("; ")),
          esc(group.recorded_reasons.map((item) => item.reason).join("; ") || "Kayıtlı gerekçe yok."),
        ]), "Yayın ile taslak aynı.")}
      <button class="button button-primary" type="button" data-publish>Bu revizyonu yayınla</button>`;
    content.querySelector("[data-publish]").addEventListener("click", (event) => operationsRun(event.currentTarget, async () => {
      const retention = data.retention?.discard_month ? data.retention : null;
      const warning = retention
        ? `\n\nYayın sınırı dolu. Devam ederseniz ${retention.discard_month} döneminin yayın kaydı kalıcı olarak silinir; kayıtlı çizelge silinmez.`
        : "";
      if (!window.confirm(`Gösterilen kaynak revizyonunu yayınlamak istiyor musunuz?${warning}`)) return;
      await request("/api/operations/publish", {
        method: "POST", body: JSON.stringify({ month, revision: data.revision, ...(retention ? {retention} : {}) }),
      });
      toast("Vardiya revizyonu yayınlandı.");
      renderTool("publish");
    }));
  }

  async function renderClosing(content, sequence) {
    const period = month;
    const [data, delivery] = await Promise.all([
      loadData(content, sequence, `/api/operations/closing?month=${encodeURIComponent(period)}`),
      accessCanAdmin() ? request(`/api/operations/payroll-delivery?month=${encodeURIComponent(period)}`) : null,
    ]);
    if (!data || sequence !== requestSequence) return;
    const next = data.steps.find((item) => item.step === data.next);
    content.innerHTML = `<p class="controls-hint">${data.complete ? "Dönem kapanış adımları tamamlandı." : `Sıradaki: ${esc(next.label)}`}</p>
      ${table(["Kontrol", "Sorumlu", "Zaman", "Durum", "Bağlantı"],
        data.steps.map((item) => [esc(item.label), esc(item.name || "—"), opsDate(item.checked_at),
          item.done ? "Tamamlandı" : item.stale ? "Kaynak değişti" : "Bekliyor",
          `<a href="${esc(item.next_action)}" data-ops-action-link="${item.step}">Aç</a>`]), "")}
      ${next ? `<form class="forms-fields" data-ops-close>
        ${field("Kontrolü yapan", '<input name="name" minlength="2" maxlength="60" required>')}
        <div class="forms-wide"><button class="button button-primary" type="submit">“${esc(next.label)}” adımını tamamla</button></div></form>` : ""}
      ${delivery ? `<h3>Bordro teslimi ve mutabakat</h3>
        <p class="controls-hint">Standart bordro aktarımının saha dışında yapılan teslimini kaydedin. Bu işlem dosyayı göndermez. Her sürüm yalnız bir kez kaydedilebilir.</p>
        <p>${delivery.person_count} personel · ${delivery.duplicate ? "Bu sürüm zaten teslim edilmiş." : "Bu sürüm teslim edilmemiş."}</p>
        ${table(["Sürüm", "Teslim zamanı", "Teslim açıklaması"], delivery.versions.map((row) =>
         [esc(row.id), opsDate(row.delivered_at), esc(row.reference)]), "Teslim kaydı yok.")}
        ${delivery.versions.length ? `<h4>Son teslimden sonra değişen alanlar</h4>
         ${table(["Personel", "Alan", "Teslim edilen", "Güncel"], delivery.changes.flatMap((person) =>
           person.fields.map((field) => [esc(person.name), esc(field.name), esc(field.before ?? "—"), esc(field.after ?? "—")])),
         "Bordroya yansıyan fark yok.")}` : ""}
        ${delivery.changes.length && delivery.locked ? `<h4>Kilitli dönem düzeltme fişi</h4>
          <p class="controls-hint">İlk teslim (#${delivery.versions[0]?.id}) korunur. Fark ayrı fiş olarak kaydedilir; kaydetmek onay değildir.</p>
          <form data-payroll-adjustment class="forms-fields">
            ${field("Düzeltme gerekçesi", '<textarea name="reason" minlength="3" maxlength="500" required></textarea>', true)}
            <div class="forms-wide"><button class="button button-outline" type="submit">Düzeltme fişini oluştur</button></div>
          </form>` : delivery.changes.length ? `<p class="controls-hint">Düzeltme fişi için dönem kilidi gerekir. Dönem açıkken rapor farkı yalnız önizlenir.</p>` : ""}
        ${delivery.adjustments.length ? `<h4>Eski teslimden sonraki düzeltme fişleri</h4>
          ${table(["İlk teslim", "Durum", "Gerekçe", "İsteyen / zaman", "Onaylayan / zaman", "Kişi farkı", "İşlem"],
            delivery.adjustments.map((item) => [
              `#${item.delivery_id}`, item.status === "pending" ? "Onay bekliyor" : item.status === "approved" ? "Onaylandı" : "Reddedildi",
              esc(item.reason), `${esc(item.requested_by)} · ${opsDate(item.requested_at)}`,
              `${esc(item.decided_by || "—")} · ${opsDate(item.decided_at)}`, item.changes.length,
              item.status === "pending" ? `<button type="button" class="button button-outline" data-payroll-adjustment-review="${esc(item.id)}" data-approve="true">Onayla</button>
                <button type="button" class="button button-light" data-payroll-adjustment-review="${esc(item.id)}" data-approve="false">Reddet</button>` : "—",
            ]), "Henüz düzeltme fişi yok.")}` : ""}
        ${delivery.recorded && delivery.person_count && !delivery.duplicate ? `<form data-payroll-delivery class="forms-fields">
         ${field("Teslim açıklaması", '<input name="reference" maxlength="120" required>')}
         <label class="forms-check forms-wide"><input name="confirmed" type="checkbox" required> Bu sürümü bordro sorumlusuna teslim ettiğimi doğruluyorum.</label>
         <div class="forms-wide"><button class="button button-outline" type="submit">Teslimi kaydet</button></div>
        </form>` : ""}
        <h4>Harici muhasebe dosyasıyla kişi-gün mutabakatı</h4>
        <p class="controls-hint">Yalnız yerel önizleme yapılır; dosya saklanmaz veya gönderilmez. CSV başlıkları: employee_id (veya tekil payroll_code), date, code, hours. Ücret karşılaştırması yapılmaz.</p>
        <form data-payroll-reconcile class="forms-fields">
          ${field("CSV dosyası", '<input name="file" type="file" accept=".csv,text/csv" required>', true)}
          <div class="forms-wide"><button class="button button-outline" type="submit">Mutabakatı önizle</button></div>
        </form><div data-payroll-reconcile-result aria-live="polite"></div>` : ""}`;
    content.querySelector("[data-payroll-delivery]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      const { reference, confirmed } = event.currentTarget.elements;
      operationsRun(event.submitter, async () => {
        await request("/api/operations/payroll-delivery", { method: "POST", body: JSON.stringify({
         month: period, fingerprint: delivery.fingerprint, reference: reference.value, confirmed: confirmed.checked,
        }) });
        if (sequence === requestSequence && dialog.open) await renderTool("closing");
      });
    });
    content.querySelector("[data-payroll-adjustment]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      const reason = new FormData(event.currentTarget).get("reason");
      operationsRun(event.submitter, async () => {
        await request("/api/operations/payroll-adjustments/request", {
          method: "POST",
          body: JSON.stringify({
            month: period, fingerprint: delivery.fingerprint,
            delivery_id: delivery.versions[0].id, reason,
          }),
        });
        if (sequence === requestSequence && dialog.open) await renderTool("closing");
      });
    });
    content.querySelectorAll("[data-payroll-adjustment-review]").forEach((button) => {
      button.addEventListener("click", () => operationsRun(button, async () => {
        await request("/api/operations/payroll-adjustments/review", {
          method: "POST",
          body: JSON.stringify({
            month: period, id: button.dataset.payrollAdjustmentReview,
            approve: button.dataset.approve === "true",
          }),
        });
        if (sequence === requestSequence && dialog.open) await renderTool("closing");
      }));
    });
    content.querySelector("[data-payroll-reconcile]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      const file = event.currentTarget.elements.file.files[0];
      if (!file) return;
      operationsRun(event.submitter, async () => {
        const result = await request("/api/operations/payroll-reconcile/preview", {
          method: "POST", vpSuppressSaved: true,
          body: JSON.stringify({ month: period, filename: file.name, content: await file.text() }),
        });
        if (sequence !== requestSequence || !dialog.open) return;
        const labels = { code: "Puantaj kodu", hours: "Çalışma saati" };
        content.querySelector("[data-payroll-reconcile-result]").innerHTML = `<p class="controls-hint">
          ${esc(result.file)} · ${esc(result.generated_at)} · plan ${esc(result.schedule_revision || "kayıt yok")} · puantaj ${esc(result.attendance_revision || "kayıt yok")}
          <br>Uygulama ${result.expected_rows} kişi-gün / ${esc(result.expected_hours)} saat; dosya ${result.external_rows} satır / ${esc(result.external_hours)} saat.
          Toplam saat ${result.hours_total_equal ? "eşit" : "farklı"}, kod adetleri ${result.code_totals_equal ? "eşit" : "farklı"}; ${result.difference_count} kişi-gün farkı.</p>
          ${table(["Personel", "Gün", "Farklar"], result.differences.map((item) => [
            esc(item.name), opsDate(item.date),
            esc(item.fields.map((field) => `${labels[field.field]}: ${field.expected || "—"} → ${field.external || "—"}`).join("; ")),
          ]), "Kişi-gün kod ve saatleri eşleşiyor.")}
          <p class="controls-hint">${esc(result.scope)}</p>`;
      });
    });
    content.querySelectorAll("[data-ops-action-link]").forEach((link) => link.addEventListener("click", (event) => {
      event.preventDefault();
      const step = data.steps.find((item) => item.step === link.dataset.opsActionLink);
      if (step.step === "quality") renderTool("quality");
      else if (step.step === "attendance") renderTool("trends");
      else if (step.step === "reports") openMenuTool("Yönetici özeti");
      else if (step.step === "approval") openMenuTool("Puantaj onayı");
      else openMenuTool("Yedekler");
    }));
    content.querySelector("[data-ops-close]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      const name = new FormData(event.currentTarget).get("name");
      const fingerprint = next.fingerprint;
      operationsRun(event.submitter, async () => {
        await request("/api/operations/closing", {
          method: "POST", body: JSON.stringify({ month, step: next.step, name, fingerprint }),
        });
        renderTool("closing");
      });
    });
  }

  async function renderCorrections(content, sequence) {
    const period = month;
    const route = "/api/attendance/corrections";
    const canWrite = accessCan("attendance.write");
    const [data, attendance] = await Promise.all([
      request(`${route}?month=${period}`), request(`/api/attendance?month=${period}`),
    ]);
    if (sequence !== requestSequence || !dialog.open) return;
    const allPeople = attendance.attendance?.rows ?? attendance.rows ?? [];
    const safeId = (id) => Number.isSafeInteger(id) && id > 0;
    const people = allPeople.filter((person) => safeId(person.employee_id));
    const names = new Map(state.people.filter((person) => safeId(person.id)).map((person) => [person.id, person.name]));
    const personName = (id) => safeId(id) ? (names.get(id) || `#${id}`) : "Kimlik güvenle okunamıyor";
    const statuses = { pending: "Bekliyor", approved: "Onaylandı", rejected: "Reddedildi" };
    const evidence = (employee, day, code = "") => {
      const query = new URLSearchParams({ month: period, employee_id: employee, date: day });
      if (code.trim()) query.set("code", code.trim());
      return request(`${route}?${query}`);
    };
    const monthlyTotals = (totals) => {
      const before = totals?.before || {};
      const after = totals?.after;
      const codes = [...new Set([...Object.keys(before), ...Object.keys(after || {})])].sort();
      return `<div data-monthly-totals><h5>Ay içi puantaj kod toplamı (bu personel)</h5>
        ${table(["Kod", "Mevcut", "Öneri sonrası", "Fark"], codes.map((code) => [
          esc(code), before[code] || 0, after ? after[code] || 0 : "—",
          after ? (after[code] || 0) - (before[code] || 0) : "—",
        ]), "Bu ay için puantaj kodu yok.")}
        <p class="controls-hint">Yalnız kod adetlerini karşılaştırır; ücret veya mesai hesabı değildir.`
          + (after ? "" : " Önerilen kodu girip alandan çıkınca sonrası hesaplanır.") + "</p></div>";
    };
    const show = (item) => `<p class="controls-hint">Plan revision: ${esc(item.schedule_revision || "kayıt yok")} · Puantaj revision: ${esc(item.attendance_revision || "kayıt yok")}</p>
        ${table(["Vardiya planı", "PDKS", "Puantaj kodu"], [[
          item.plan.map((row) => `${esc(row.section)}: ${esc(row.value)}`).join("<br>") || "Kayıt yok",
          `${item.ambiguous ? "İsim eşleşmesi belirsiz" : item.punches.map((row) => `${esc(row.in || "—")} – ${esc(row.out || "—")}`).join("<br>") || "Bu gün için eşleşen kayıt yok"}<br>`
            + (item.pdks_source.file
              ? `Dosya ${esc(item.pdks_source.file)} · ${esc(item.pdks_source.imported_at || "zaman kaydı yok")} · ${esc(item.pdks_source.actor || "aktarımı yapan bilinmiyor")}`
              : "Bu dönem için kayıtlı PDKS aktarımı yok"),
          `${esc(item.code || "—")} · ${item.manual == null ? "Otomatik" : "Manuel"}`,
        ]], "")}
        ${monthlyTotals(item.monthly_code_totals)}
        <h5>Kayıtlı Excel aktarımları (dönem düzeyi; hücre eşleşmesi ayrıca kaydedilmemiş olabilir)</h5>
        ${table(["Dosya", "Zaman", "İşlemi yapan", "Kod sayısı"], item.imports.map((row) => [
          esc(row.file || "Dosya adı kayıtlı değil"), esc(row.occurred_at), esc(row.actor || "Bilinmiyor"),
          row.codes == null ? "Bilinmiyor" : row.codes,
        ]), "Bu dönem için kayıtlı Excel aktarımı yok.")}
        <h5>Bu hücre için düzeltme geçmişi</h5>
        ${table(["Durum", "Kod", "Gerekçe", "Talep eden", "Zaman", "Karar veren"],
          item.corrections.map((row) => [esc(statuses[row.status] || row.status), esc(row.code), esc(row.reason),
            esc(row.requested_by || "Bilinmiyor"), esc(row.created_at),
            `${esc(row.decided_by || "—")} · ${esc(row.decided_at || "—")}`]),
          "Kayıtlı düzeltme yok.")}
        <p class="controls-hint">Önceki puantaj revision kayıtları: ${item.attendance_revisions.length
          ? item.attendance_revisions.map((row) => `${esc(row.revision)} (${esc(row.recorded_at)})`).join(" · ")
          : "yok"}. Geçmiş Excel aktarımına ait hücre bağlantısı kaydedilmemişse bu ilişki varsayılmaz.</p>`;
    const lastDay = new Date(Number(period.slice(0, 4)), Number(period.slice(5, 7)), 0).getDate();
    content.innerHTML = `<p class="controls-hint">Planı, PDKS kaydını ve puantajı karşılaştırın. Onay yalnız seçilen günün manuel kodunu değiştirir.</p>
      ${people.length !== allPeople.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel için yeni düzeltme oluşturulamaz veya onaylanamaz.</p>' : ""}
      ${people.length ? `<form class="forms-fields" data-correction>
          ${field("Personel", `<select name="employee" required>${people.map((person) => `<option value="${person.employee_id}">${esc(person.name)}</option>`).join("")}</select>`)}
          ${field("Tarih", `<input name="day" type="date" min="${period}-01" max="${period}-${String(lastDay).padStart(2, "0")}" value="${period}-01" required>`)}
          <button type="button" class="button button-outline" data-correction-check ${canWrite ? "" : "disabled"}>Kaynakları karşılaştır</button>
          <div class="forms-wide" data-correction-evidence aria-live="polite"></div>
          ${field("Önerilen kod", '<input name="code" maxlength="8" required>')}
          ${field("Gerekçe", '<input name="reason" minlength="3" maxlength="500" required>')}
          <button class="button button-primary" type="submit" disabled>Talebi oluştur</button>
        </form>${canWrite ? "" : `<p class="controls-hint" role="note">Kaynakları karşılaştırmak ve düzeltme talebi oluşturmak için Puantaj düzenleme yetkisi gerekir.</p>`}`
        : `<p class="archive-empty">Bu ay puantaj tablosunda düzeltme yapılabilecek personel yok.</p>`}
      ${table(["Personel", "Tarih", "Öneri ve gerekçe", "Durum", ""], data.requests.map((item, index) => [
        esc(personName(item.employee_id)), esc(item.day), `${esc(item.code)} · ${esc(item.reason)}`,
        esc(statuses[item.status]), item.status === "pending" && accessCanAdmin()
          ? `<button type="button" class="button button-outline" data-review-correction="${index}">İncele</button>` : "",
      ]), "Henüz düzeltme talebi yok.")}
      <div data-correction-review aria-live="polite"></div>`;
    const form = content.querySelector("[data-correction]");
    if (form) {
      const output = form.querySelector("[data-correction-evidence]");
      const submit = form.querySelector("[type=submit]");
      const check = form.querySelector("[data-correction-check]");
      let preview;
      let evidenceSequence = 0;
      const reset = () => {
        evidenceSequence += 1;
        preview = null;
        submit.disabled = true;
        output.replaceChildren();
        output.removeAttribute("role");
      };
      for (const control of [form.elements.employee, form.elements.day]) control.addEventListener("change", reset);
      check.addEventListener("click", async () => {
        reset();
        const { employee, day } = form.elements;
        if (!employee.reportValidity() || !day.reportValidity()) return;
        const who = employee.value, when = day.value, currentSequence = evidenceSequence;
        check.disabled = true;
        check.setAttribute("aria-busy", "true");
        output.textContent = "Kaynaklar karşılaştırılıyor…";
        try {
          const result = await evidence(who, when, form.elements.code.value);
          if (currentSequence !== evidenceSequence || sequence !== requestSequence
              || employee.value !== who || day.value !== when) return;
          preview = result;
          output.innerHTML = show(result);
          submit.disabled = !canWrite;
        } catch (error) {
          if (currentSequence === evidenceSequence) {
            output.textContent = error.message;
            output.setAttribute("role", "alert");
          }
        } finally {
          check.disabled = !canWrite;
          check.removeAttribute("aria-busy");
        }
      });
      form.elements.code.addEventListener("change", async () => {
        if (!preview) return;
        const { employee, day, code } = form.elements;
        const who = employee.value, when = day.value, proposedCode = code.value;
        const currentSequence = ++evidenceSequence;
        output.setAttribute("aria-busy", "true");
        try {
          const result = await evidence(who, when, proposedCode);
          if (currentSequence !== evidenceSequence || sequence !== requestSequence
              || employee.value !== who || day.value !== when || code.value !== proposedCode) return;
          preview = result;
          output.innerHTML = show(result);
        } catch (error) {
          if (currentSequence === evidenceSequence) {
            output.insertAdjacentHTML("beforeend", `<p role="alert">${esc(error.message)}</p>`);
          }
        } finally {
          if (currentSequence === evidenceSequence) output.removeAttribute("aria-busy");
        }
      });
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (!preview) return;
        const { employee, day, code, reason } = form.elements;
        const currentPreview = preview;
        operationsRun(submit, async () => {
          try {
            await request(route, { method: "POST", body: JSON.stringify({
              month: period, employee_id: Number(employee.value), date: day.value, code: code.value,
              reason: reason.value, fingerprint: currentPreview.fingerprint,
            }) });
          } catch (error) {
            if (error.message.includes("Kaynak değişti")) {
              reset();
              output.innerHTML = `<p class="controls-warn-text" role="alert">Kaynak değişti. Güncel bilgileri yeniden karşılaştırın.</p>`;
            }
            throw error;
          }
          if (sequence === requestSequence) await renderTool("corrections");
        });
      });
    }
    content.querySelectorAll("[data-review-correction]").forEach((button) => button.addEventListener("click", async () => {
      const item = data.requests[Number(button.dataset.reviewCorrection)];
      const review = content.querySelector("[data-correction-review]");
      review.textContent = "Kaynaklar kontrol ediliyor…";
      let fresh;
      let detail;
      try {
        if (!safeId(item.employee_id)) throw new Error("Kimlik güvenle okunamıyor; yalnız reddedebilirsiniz.");
        const current = await evidence(item.employee_id, item.day);
        fresh = current.fingerprint === item.evidence;
        detail = show(current);
      } catch (error) { detail = `<p>${esc(error.message)}</p>`; }
      if (sequence !== requestSequence || !dialog.open) return;
      review.innerHTML = `<h4>${esc(personName(item.employee_id))} · ${esc(item.day)}</h4>${detail}
        ${fresh ? "" : "<p>Talebin kaynağı artık aynı değil; yalnız reddedebilirsiniz.</p>"}
        <button type="button" class="button button-primary" data-decision="approve" ${fresh ? "" : "disabled"}>Onayla</button>
        <button type="button" class="button button-outline" data-decision="reject">Reddet</button>`;
      review.querySelectorAll("[data-decision]").forEach((choice) => choice.addEventListener("click", () => {
        const approve = choice.dataset.decision === "approve";
        if (!window.confirm(`${item.day} · ${item.code}\n${approve ? "Bu günün kodu değiştirilsin mi?" : "Talep reddedilsin mi?"}`)) return;
        operationsRun(choice, async () => {
          await request(route, { method: "PUT", body: JSON.stringify({ month: period, id: item.id, approve }) });
          if (state.view === "attendance" && state.attendanceMonth === period) await loadAttendance();
          if (sequence === requestSequence) await renderTool("corrections");
        });
      }));
    }));
  }

  async function renderFatigue(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/fatigue?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    content.innerHTML = `<p class="controls-hint">Bu göstergeler çizelge örüntüleridir; tıbbi değerlendirme değildir. Tarihler vardiyanın başladığı güne göre listelenir.</p>
      ${findingsTable(data.findings)}`;
  }

  async function renderTrends(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/trends?month=${encodeURIComponent(month)}&months=6`);
    if (!data || sequence !== requestSequence) return;
    content.innerHTML = `<p class="controls-hint">En fazla 12 ay. Plan saati vardiya aralıklarından, puantaj saati mevcut hesaplamadan gelir; ayrı PDKS fiili saat kaydı değildir. Gece ve mesai saatleri kayıtlı kurallara göre hesaplanır. Bir ayı seçerek kişi-gün dökümünü açın.</p>
      ${table(["Ay", "Plan (sa)", "Puantaj (sa)", "Gece (sa)", "Mesai (sa)", "UBGT (sa)", "Rapor", "Devamsız", "Kişi"],
        data.months.map((item) => [`<button class="button button-light" type="button" data-trend-month="${item.month}">${esc(item.month)}</button>`,
          fmt(item.metrics.planned_hours), fmt(item.metrics.worked_hours), fmt(item.metrics.night_hours),
          fmt(item.metrics.overtime_hours), fmt(item.metrics.ubgt_hours),
          item.metrics.sick_days, item.metrics.absence_days, item.metrics.people]), "")}
      <h3 class="extras-subtitle">PDKS ile eşleşen vardiya süreleri</h3>
      <p class="controls-hint">Yalnız planla eşleşen ve giriş/çıkışı bulunan kayıtlar karşılaştırılır; diğer kayıtlar ve eksik okutmalar toplama girmez. Her kayıt vardiyanın başladığı aya yazılır. Plan süresi ilk başlangıç ile son bitiş arasıdır; aradaki boşluklar ve molalar düşülmez. PDKS aralığı fiili çalışma, bordro veya yasal mesai kanıtı değildir.</p>
      ${table(["Ay", "Kaynak kayıt / eşleşen", "Plan aralığı (sa)", "PDKS aralığı (sa)", "Fark (sa)", "Durum"],
        data.pdks_comparisons.map((item) => [esc(item.month),
          item.source_records == null ? "—" : `${esc(item.source_records)} / ${esc(item.matched)}`,
          item.status === "ok" ? fmt(item.planned_hours) : "—",
          item.status === "ok" ? fmt(item.observed_hours) : "—",
          item.status === "ok" ? fmt(item.difference_hours) : "—",
          item.status === "ok" ? "Eşleşen kayıtlarla sınırlı" : esc(item.message)]), "")}
      <h3 class="extras-subtitle">Haftalık plan yükü</h3>
      <p class="controls-hint">${esc(data.weekly_planned_basis)}</p>
      ${data.weekly_planned_hours.length
        ? table(["Hafta başlangıcı (Pazartesi)", "Plan (sa)"],
          data.weekly_planned_hours.map((item) => [esc(opsDate(item.week)), fmt(item.planned_hours)]), "")
        : '<p class="archive-empty">Seçilen dönemde çalışması kayıtlı hafta yok.</p>'}
      <h3 class="extras-subtitle">Haftalık kayıtlı mesai</h3>
      <p class="controls-hint">${esc(data.weekly_overtime_basis)}</p>
      ${data.weekly_overtime.length
        ? table(["Hafta başlangıcı (Pazartesi)", "Mesai (sa)"],
          data.weekly_overtime.map((item) => [esc(opsDate(item.week)), fmt(item.overtime_hours)]), "")
        : '<p class="archive-empty">Seçilen dönemde kayıtlı mesai saati yok.</p>'}
      <h3 class="extras-subtitle">Tekrarlayan kadro açıkları</h3>
      <p class="controls-hint">${esc(data.staffing_patterns.source_basis)} · Aynı hafta günü, bölüm ve zaman aralığındaki açıklar gruplanır. İki veya daha fazla farklı haftada görülenler tekrarlayan örüntüdür; bu sonuç kadro ihtiyacı önerisi değil, mevcut hedeflere göre gözlenen eksikliktir.</p>
      ${data.staffing_patterns.has_thresholds
        ? table(["Örüntü", "Gün", "Bölüm", "Zaman", "Açık sayısı", "Hafta", "En düşük", "Tarihler", "Kaynak"],
          data.staffing_patterns.patterns.map((item) => [
            item.pattern === "repeated" ? "Tekrarlayan" : "Tek hafta",
            esc(item.weekday), esc(item.section), item.kind === "hourly" ? `${esc(item.start)}–${esc(item.end)}` : "Gün boyu",
            `${item.occurrence_count} (${item.required} gerekli)`, item.week_count, item.lowest_observed,
            esc(item.dates.join(", ")),
            esc(item.source_revisions.map((source) => `${source.month}: ${source.revision || "boş"}`).join(" · ")),
          ]), "Seçilen dönemde kayıtlı hedeflere göre açık yok.")
        : `<p class="controls-hint">Asgari kadro hedefi kayıtlı değil; tekrar analizi yapılamadı.</p>`}
      <div data-trend-detail></div>`;
    content.querySelectorAll("[data-trend-month]").forEach((button) => button.addEventListener("click", () => {
      const row = data.months.find((item) => item.month === button.dataset.trendMonth);
      content.querySelector("[data-trend-detail]").innerHTML = `<h3 class="extras-subtitle">${esc(row.month)} · kaynak ${esc(row.source.revisions.schedule || "—")}</h3>
        ${table(["Personel", "Plan (sa)", "Puantaj (sa)", "Gece (sa)", "Mesai (sa)", "UBGT (sa)", "Kod dağılımı"],
          row.drilldown.map((person) => [esc(person.name), fmt(person.planned_hours), fmt(person.worked_hours),
            fmt(person.night_hours), fmt(person.overtime_hours), fmt(person.ubgt_hours),
            esc(Object.entries(person.codes || {}).filter(([, code]) => code).map(([day, code]) => `${opsDate(day)} ${code}`).join(", "))]),
          "Puantajda kişi yok.")}`;
    }));
  }

  async function renderBranch(content, sequence) {
    const branches = await loadData(content, sequence, "/api/workspace/branches");
    if (!branches || sequence !== requestSequence) return;
    content.innerHTML = `<p class="controls-hint">Yalnızca yapılandırılmış şube verisi salt okunur biçimde karşılaştırılır. Karşılaştırma sırasında başka veri dosyası açılmaz veya şeması değiştirilmez.</p>
      <div class="forms-fields">${field("Şube", `<select data-branch-id>${branches.branches.filter((item) => item.exists).map((item) => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join("")}</select>`)}
      <div><button class="button button-primary" type="button" data-branch-compare>Karşılaştır</button></div></div><div data-branch-result></div>`;
    content.querySelector("[data-branch-compare]").addEventListener("click", (event) => operationsRun(event.currentTarget, async () => {
      const branch_id = content.querySelector("[data-branch-id]").value;
      const data = await request(`/api/operations/branch-compare?branch_id=${encodeURIComponent(branch_id)}&month=${encodeURIComponent(month)}`);
      if (sequence !== requestSequence || !dialog.open) return;
      content.querySelector("[data-branch-result]").innerHTML = `<h3 class="extras-subtitle">${esc(data.branch_name)} · ${esc(data.month)}</h3>
        ${table(["Vardiya", "Çalışma saati", "Personel", "Revision"], [[data.work_shifts, fmt(data.work_hours), data.people, esc(data.revision || "—")]], "")}
        <p class="controls-hint">Salt okunur sonuç · revizyon ${esc(data.revision || "boş dönem")}.</p>`;
    }));
  }

  async function renderCost(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/cost?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    const period = month;
    const [people, budget] = await Promise.all([
      loadData(content, sequence, "/api/people"),
      loadData(content, sequence, `/api/operations/overtime-budget?month=${encodeURIComponent(period)}`),
    ]);
    if (!people || !budget || sequence !== requestSequence) return;
    const staff = (people.people || []).filter((item) => item.active);
    content.innerHTML = `<h3>Bölüm fazla mesai bütçesi</h3>
      <p class="controls-hint">Saatler önce personelin ana bölümüne, ana bölüm yoksa ayda çalıştığı tek bölüme yazılır. Diğerleri bölüm belirtilmeden gösterilir. Puantaj sütunu kayıtlı aya yansıyan değerdir; kart okutma teyidi değildir. Hedef, ücret veya mesai hesabını değiştirmez.</p>
      ${table(["Bölüm", "Hedef (sa.)", "Plan tahmini (sa.)", "Puantaja yansıyan (sa.)"], budget.rows.map((row) => [
        esc(row.section || "Bölümü belirsiz"), row.target === null ? "—" : fmt(row.target),
        fmt(row.forecast), row.actual === null ? "Kayıt yok" : fmt(row.actual),
      ]), "Tanımlı bölüm yok.")}
      <form class="forms-fields" data-overtime-budget>
        ${field("Bölüm", `<select name="section">${budget.rows.filter((row) => row.section).map((row) =>
          `<option value="${esc(row.section)}">${esc(row.section)}</option>`).join("")}</select>`)}
        ${field("Hedef saat (kaldırmak için boş bırakın)", '<input name="target" type="number" min="0" max="10000" step="0.01">')}
        <div class="forms-wide"><button class="button button-outline" type="submit">Hedefi kaydet</button></div>
      </form>
      <h3>Maliyet senaryosu</h3>
      <p class="controls-hint">Varsayılan ücret yok. Her oranı siz girmelisiniz. Saatler kayıtlı vardiya ve varsa sabit çalışma düzeninden hesaplanır; puantaj kodları ve varsa elle girilen fazla mesai de kullanılır. Puantaj kodu vardiya saatini değiştirmez. Sonuç tahmindir; fiili çalışma, bordro, vergi veya hukuk hesabı değildir.</p>
      <form class="forms-fields" data-ops-cost>
        ${field("Aylık karşılık saat", '<input name="hours_per_month" type="number" min="150" max="240" step="1" placeholder="Siz girin" required>')}
        ${field("Fazla mesai çarpanı", '<input name="overtime_multiplier" type="number" min="0.01" max="5" step="any" placeholder="Siz girin" required>')}
        ${field("Tatil çarpanı", '<input name="holiday_multiplier" type="number" min="0.01" max="5" step="any" placeholder="Siz girin" required>')}
        ${field("Senaryo adı (isteğe bağlı)", '<input name="scenario_name" maxlength="60">', true)}
        <div class="forms-wide">${table(["Personel", "Ücret türü", "Tutar (₺)"], staff.map((person) => [
          esc(person.name), `<select data-cost-basis="${person.id}"><option value="monthly">Aylık</option><option value="hourly">Saatlik</option></select>`,
          `<input data-cost-rate="${person.id}" type="number" min="0" step="0.01" inputmode="decimal" placeholder="Siz girin">`,
        ]), "Etkin personel yok.")}</div>
        <div class="forms-wide"><button class="button button-primary" type="submit">Tahmini karşılaştır</button></div>
        ${field("Varsayımsal ücret değişimi (%)", '<input name="change_percent" type="number" min="-99.99" max="1000" step="any" placeholder="Örn. 10 veya -5">')}
        <p class="controls-hint forms-wide">Girilen tüm ücretlere aynı değişim uygulanır; boş bırakılan personel hesaba katılmaz. Karşılaştırma kaydedilmez.</p>
        <div class="forms-wide"><button class="button button-outline" type="button" data-wage-compare>Ücret değişimini karşılaştır</button></div>
      </form><div class="forms-fields" data-budget-preview>
        ${field("Karşılaştırma bütçesi (₺; kaydedilmez)", '<input name="comparison_budget" type="number" min="0" max="10000000" step="any" inputmode="decimal" placeholder="Siz girin">')}
        <p class="controls-hint forms-wide">Bu bütçe yalnız bu önizleme içindir; onaylanmış bütçe veya fiili maliyet değildir.</p>
        <div class="forms-wide"><button class="button button-outline" type="button" data-budget-compare>Tahmini bütçeyle karşılaştır</button></div>
      </div><div data-cost-result></div>
      <details>
        <summary>Fazla mesai ve ek personel maliyetini karşılaştır</summary>
        <p class="controls-hint">İki seçeneğin saatlerini ve işveren için saat başına toplam varsayımsal tutarlarını kendiniz girin. Ek personelin tek seferlik gideri yoksa 0 girin. Yalnız girilen giderler hesaplanır; fazla mesaiye ait tek seferlik veya diğer giderler eklenmez. Sonuç kayıt yapmaz; bordro, vergi, mevzuat veya personelin uygunluğu hesaplanmaz. Aynı kapsamı sağladıklarını ayrıca kontrol edin.</p>
        <form class="forms-fields" data-staffing-cost>
          ${field("Fazla mesai süresi (saat)", '<input name="overtime_hours" type="number" min="0.01" max="10000" step="0.01" required>')}
          ${field("Fazla mesai toplam tutarı / saat (₺)", '<input name="overtime_rate" type="number" min="0" max="10000000" step="0.01" required>')}
          ${field("Ek personel süresi (saat)", '<input name="extra_hours" type="number" min="0.01" max="10000" step="0.01" required>')}
          ${field("Ek personel toplam tutarı / saat (₺)", '<input name="extra_rate" type="number" min="0" max="10000000" step="0.01" required>')}
          ${field("Ek personel tek seferlik gideri (₺)", '<input name="extra_fixed" type="number" min="0" max="10000000" step="0.01" required>')}
          <div class="forms-wide"><button class="button button-outline" type="submit">İki seçeneği karşılaştır</button></div>
        </form>
        <div data-staffing-cost-result aria-live="polite"></div>
      </details><h3 class="extras-subtitle">Kaydedilmiş senaryolar</h3>
      <div data-cost-scenarios aria-live="polite"></div>`;
    const staffingCost = content.querySelector("[data-staffing-cost]");
    const staffingResult = content.querySelector("[data-staffing-cost-result]");
    staffingCost.addEventListener("input", () => { staffingResult.textContent = ""; });
    staffingCost.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!staffingCost.reportValidity()) return;
      try {
        const hundredths = (name) => {
          const value = staffingCost.elements[name].value;
          if (!/^\d+(?:\.\d{1,2})?$/.test(value)) throw new Error("Tutar ve saatleri normal ondalık biçimde, en fazla iki basamakla girin.");
          const [whole, fraction = ""] = value.split(".");
          return Number(whole) * 100 + Number(fraction.padEnd(2, "0"));
        };
        const overtimeHours = hundredths("overtime_hours"), extraHours = hundredths("extra_hours");
        const overtime = Math.round(overtimeHours * hundredths("overtime_rate") / 100);
        const extra = Math.round(extraHours * hundredths("extra_rate") / 100) + hundredths("extra_fixed");
        staffingResult.innerHTML = `<p>Fazla mesai tahmini: <strong>${esc(fmt(overtime / 100))} ₺</strong> · Ek personel tahmini: <strong>${esc(fmt(extra / 100))} ₺</strong></p>
          <p>Ek personel eksi fazla mesai: ${extra > overtime ? "+" : ""}${esc(fmt((extra - overtime) / 100))} ₺</p>
          ${overtimeHours !== extraHours ? '<p class="controls-warn-text" role="status">Girilen süreler farklı; toplamlar aynı kapsama karşılık gelmeyebilir.</p>' : ""}`;
      } catch (error) {
        staffingResult.innerHTML = `<p class="controls-warn-text" role="alert">${esc(error.message)}</p>`;
      }
    });
    const scenarioList = content.querySelector("[data-cost-scenarios]");
    const cursors = [""];
    let pageIndex = 0;
    const renderScenarios = (page, focusAction = "") => {
      scenarioList.innerHTML = `${table(["Ad", "Ay", "Kaydedilme", ""],
        page.scenarios.map((item) => [esc(item.name), esc(item.month), opsDate(item.created_at),
          `<button class="button button-light" type="button" data-cost-compare="${esc(item.id)}" ${item.month !== period ? "disabled" : ""}>${item.month === period ? "Mevcutla karşılaştır" : "Farklı ay"}</button>`]), "Henüz senaryo yok.")}
        <div><button class="button button-light" type="button" data-cost-page="previous" ${pageIndex === 0 ? "disabled" : ""}>Önceki</button>
        <span>Sayfa ${pageIndex + 1}</span>
        <button class="button button-light" type="button" data-cost-page="next" ${page.next_before ? "" : "disabled"}>Sonraki</button></div>`;
      scenarioList.querySelectorAll("[data-cost-compare]").forEach((button) => button.addEventListener("click", (event) => operationsRun(event.currentTarget, async () => {
        if (!latestCost || latestCost.month !== period) throw new Error("Önce bu ay için oranları girip mevcut senaryoyu hesaplayın.");
        const saved = await request(`/api/operations/cost?month=${encodeURIComponent(period)}&scenario_id=${encodeURIComponent(button.dataset.costCompare)}`);
        const previous = saved.result;
        const delta = Number(latestCost.result.totals.total) - Number(previous.totals.total);
        content.querySelector("[data-cost-result]").innerHTML = `<p class="controls-hint">${esc(previous.notice)}</p>
          <strong>Mevcut: ${fmt(latestCost.result.totals.total)} ₺ · ${esc(saved.scenario)}: ${fmt(previous.totals.total)} ₺ · fark: ${delta > 0 ? "+" : ""}${fmt(delta)} ₺</strong>
          <p class="controls-hint">İki tutar da kullanıcı girdisiyle üretilen tahmindir.</p>`;
      })));
      scenarioList.querySelectorAll("[data-cost-page]").forEach((button) => button.addEventListener("click", async () => {
        const next = button.dataset.costPage === "next";
        const cursor = next ? page.next_before : cursors[pageIndex - 1];
        const controls = [...scenarioList.querySelectorAll("[data-cost-page]")];
        const disabled = controls.map((control) => control.disabled);
        controls.forEach((control) => { control.disabled = true; });
        try {
          const result = await request(`/api/operations/cost?month=${encodeURIComponent(period)}&before=${encodeURIComponent(cursor)}`);
          if (sequence !== requestSequence || !dialog.open) return;
          if (next) {
            cursors.splice(pageIndex + 1, cursors.length, cursor);
            pageIndex += 1;
          } else pageIndex -= 1;
          renderScenarios(result, next ? "next" : "previous");
        } catch (error) {
          toast(error.message, true);
        } finally {
          controls.forEach((control, index) => { control.disabled = disabled[index]; });
        }
      }));
      const focused = scenarioList.querySelector(`[data-cost-page="${focusAction}"]:not(:disabled)`)
        || scenarioList.querySelector("[data-cost-page]:not(:disabled)");
      if (focusAction && focused) focused.focus();
    };
    renderScenarios(data);
    const budgetForm = content.querySelector("[data-overtime-budget]");
    const updateTarget = () => {
      budgetForm.elements.target.value = budget.rows.find((row) => row.section === budgetForm.elements.section.value)?.target ?? "";
    };
    budgetForm.elements.section.addEventListener("change", updateTarget);
    updateTarget();
    budgetForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const { section, target } = budgetForm.elements;
      operationsRun(event.submitter, async () => {
        await request("/api/operations/overtime-budget", { method: "PUT", body: JSON.stringify({
          month: period, section: section.value, target: target.value === "" ? null : Number(target.value),
        }) });
        if (sequence === requestSequence && dialog.open) await renderTool("cost");
      });
    });
    const costForm = content.querySelector("[data-ops-cost]");
    const budgetInput = content.querySelector('[data-budget-preview] [name="comparison_budget"]');
    let wageRevision = 0, showingTemporaryComparison = false;
    const invalidateComparison = () => {
      wageRevision++;
      if (showingTemporaryComparison) {
        content.querySelector("[data-cost-result]").textContent = "";
        showingTemporaryComparison = false;
      }
    };
    costForm.addEventListener("input", invalidateComparison);
    budgetInput.addEventListener("input", invalidateComparison);
    const costParameters = (form) => {
      const values = Object.fromEntries(new FormData(form).entries());
      const rates = {};
      for (const person of staff) {
        const amount = form.querySelector(`[data-cost-rate="${person.id}"]`).value;
        if (amount !== "") rates[person.id] = {
          basis: form.querySelector(`[data-cost-basis="${person.id}"]`).value, amount: Number(amount),
        };
      }
      return { values, parameters: {
        rates, hours_per_month: Number(values.hours_per_month),
        overtime_multiplier: Number(values.overtime_multiplier),
        holiday_multiplier: Number(values.holiday_multiplier),
      } };
    };
    costForm.querySelector("[data-wage-compare]").addEventListener("click", (event) => {
      if (!costForm.reportValidity()) return;
      const input = costForm.elements.change_percent;
      if (input.value === "") {
        input.focus();
        toast("Varsayımsal ücret değişimi yüzdesini girin.", true);
        return;
      }
      const current = ++wageRevision;
      const { parameters } = costParameters(costForm);
      content.querySelector("[data-cost-result]").textContent = "";
      operationsRun(event.currentTarget, async () => {
        const result = await request("/api/operations/cost", { method: "POST", vpSuppressSaved: true,
          body: JSON.stringify({ month: period, action: "wage-comparison",
            ...parameters, change_percent: Number(input.value) }) });
        if (sequence !== requestSequence || current !== wageRevision || !dialog.open) return false;
        showingTemporaryComparison = true;
        content.querySelector("[data-cost-result]").innerHTML = `<p class="controls-hint">${esc(result.notice)}</p>
          <strong>Mevcut tahmin: ${fmt(result.baseline.totals.total)} ₺ · Değişen tahmin: ${fmt(result.changed.totals.total)} ₺ · Fark: ${result.difference > 0 ? "+" : ""}${fmt(result.difference)} ₺</strong>
          ${result.baseline.missing_rates.length ? `<p class="controls-warn-text">Ücret girilmedi: ${result.baseline.missing_rates.map(esc).join(", ")}</p>` : ""}`;
      });
    });
    content.querySelector("[data-budget-compare]").addEventListener("click", (event) => {
      const input = budgetInput;
      if (!costForm.reportValidity() || !input.reportValidity()) return;
      if (input.value === "") {
        input.focus();
        toast("Karşılaştırma bütçesini girin.", true);
        return;
      }
      const current = ++wageRevision;
      const { parameters } = costParameters(costForm);
      content.querySelector("[data-cost-result]").textContent = "";
      operationsRun(event.currentTarget, async () => {
        const result = await request("/api/operations/cost", { method: "POST", vpSuppressSaved: true,
          body: JSON.stringify({ month: period, action: "budget-comparison",
            ...parameters, budget: Number(input.value) }) });
        if (sequence !== requestSequence || current !== wageRevision || !dialog.open) return false;
        showingTemporaryComparison = true;
        const status = result.comparable
          ? `${result.difference > 0 ? "Tahmin bütçeyi aşıyor" : result.difference < 0 ? "Tahmin bütçenin altında" : "Tahmin bütçeye eşit"}; tahmin − bütçe: ${result.difference > 0 ? "+" : ""}${fmt(result.difference)} ₺`
          : "Eksik veri nedeniyle bütçe farkı hesaplanmadı.";
        content.querySelector("[data-cost-result]").innerHTML = `<p class="controls-hint">${esc(result.notice)}</p>
          <strong>Hesaplanan tahmin: ${fmt(result.estimate.totals.total)} ₺ · Girilen bütçe: ${fmt(result.budget)} ₺ · ${status}</strong>
          ${result.estimate.missing_rates.length ? `<p class="controls-warn-text">Ücret girilmedi: ${result.estimate.missing_rates.map(esc).join(", ")}</p>` : ""}
          ${result.missing_attendance.length ? `<p class="controls-warn-text">Puantaj kaydı boş: ${result.missing_attendance.map(esc).join(", ")}</p>` : ""}`;
      });
    });
    costForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const current = ++wageRevision;
      showingTemporaryComparison = false;
      const form = event.currentTarget;
      operationsRun(event.submitter, async () => {
        const { values, parameters } = costParameters(form);
        const response = await request("/api/operations/cost", {
          method: "POST", vpSuppressSaved: !values.scenario_name.trim(), body: JSON.stringify(values.scenario_name.trim()
            ? { month, scenario: { ...parameters, name: values.scenario_name.trim() } }
            : { month, ...parameters }),
        });
        if (!response.scenario && (sequence !== requestSequence || current !== wageRevision || !dialog.open)) return false;
        if (response.scenario) toast(`“${response.scenario}” senaryosu kaydedildi.`);
        const result = response.result || response;
        latestCost = { month, result };
        if (response.scenario) {
          await renderTool("cost");
          return;
        }
        if (sequence !== requestSequence || !dialog.open) return;
        content.querySelector("[data-cost-result]").innerHTML = `<p class="controls-hint">${esc(result.notice)}</p>
          <strong>Toplam: ${fmt(result.totals.total)} ₺</strong>
          ${result.missing_rates.length ? `<p class="controls-warn-text">Oran girilmedi: ${result.missing_rates.map(esc).join(", ")}</p>` : ""}
          ${table(["Personel", "Baz", "Mesai", "Tatil", "Tahmin"],
            result.people.map((item) => [esc(item.name), `${fmt(item.base)} ₺`, `${fmt(item.overtime)} ₺`,
              `${fmt(item.holiday)} ₺`, `<b>${fmt(item.total)} ₺</b>`]), "Girilen oranla hesaplanabilen kişi yok.")}`;
      });
    });
  }

  async function renderLifecycle(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/lifecycle?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    const safePeople = data.people.filter((person) => Number.isSafeInteger(person.id) && person.id > 0);
    const sectionOptions = (data.sections || []).map((section) => `<option value="${esc(section)}">${esc(section)}</option>`).join("");
    const weekdays = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"];
    const patternOptions = '<option value="X">Çalışma (X)</option><option value="H">Sabit izin (H)</option><option value="">Tanımsız</option>';
    content.innerHTML = `<p class="controls-hint">Ayrılışta tarih, çalışılan son gündür ve dahildir. O gün başlayan gece vardiyası da korunur. Personel ve erişim bağlantıları ertesi gün pasife alınır; geçmiş kayıtlar silinmez.</p>
      ${safePeople.length !== data.people.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel için bu ekranda işlem başlatılamaz.</p>' : ""}
      <form class="forms-fields" data-ops-lifecycle>
        ${field("Personel", `<select name="employee_id"><option value="">Seçin</option>${safePeople.map((person) => `<option value="${person.id}">${esc(person.name)}</option>`).join("")}</select>`)}
        ${field("İşlem", '<select name="action"><option value="hire">İşe giriş</option><option value="exit">İşten ayrılış</option><option value="transfer">Bölüm değişikliği</option><option value="fixed_pattern">Sabit izin düzeni değişikliği</option></select>')}
        ${field("İşlem tarihi · ayrılışta son çalışma günü (dahil)", `<input name="effective_date" type="date" value="${new Date().toISOString().slice(0, 10)}" required>`)}
        ${field("Yeni bölüm", `<select name="section" data-lifecycle-section disabled>${sectionOptions}</select>`)}
        <div class="forms-wide" data-lifecycle-fixed-pattern hidden><strong>Yeni haftalık sabit düzen</strong>
          <div class="forms-fields">${weekdays.map((day, index) => field(day,
            `<select data-lifecycle-fixed-day="${index}">${patternOptions}</select>`)).join("")}</div>
        </div>
        <div><button class="button button-primary" type="submit">Önizle</button></div>
      </form>
      <h3 class="extras-subtitle">Yürürlük bekleyen işlemler</h3>
      ${table(["Personel", "İşlem", "Tarih", "Önceki bölüm", "Yeni bölüm", "Yeni sabit düzen"],
        data.pending_transitions.map((item) => [esc(item.name),
          item.action === "hire" ? "İşe giriş" : item.action === "exit" ? "İşten ayrılış"
            : item.action === "fixed_pattern" ? "Sabit izin düzeni değişikliği" : "Bölüm değişikliği",
          opsDate(item.effective_date), esc(item.from_section || "—"), esc(item.section || "—"),
          item.pattern?.length ? esc(item.pattern.map((code) => code || "—").join(" · ")) : "—"]),
        "Bekleyen personel işlemi yok.")}
      <div data-lifecycle-result></div>`;
    const form = content.querySelector("[data-ops-lifecycle]");
    const fixedOption = form.elements.action.querySelector('option[value="fixed_pattern"]');
    const fixedPatternField = form.querySelector("[data-lifecycle-fixed-pattern]");
    const updateLifecycleFields = () => {
      const isTransfer = form.elements.action.value === "transfer";
      const isPattern = form.elements.action.value === "fixed_pattern";
      form.elements.section.disabled = !isTransfer;
      form.elements.section.required = isTransfer;
      fixedPatternField.hidden = !isPattern;
      fixedOption.disabled = data.fixed_patterns?.[form.elements.employee_id.value]?.staff_type !== "nonshift";
      if (isPattern) {
        const base = data.fixed_patterns?.[form.elements.employee_id.value]?.pattern || ["X", "X", "X", "X", "X", "X", "H"];
        form.querySelectorAll("[data-lifecycle-fixed-day]").forEach((select) => {
          select.value = base[Number(select.dataset.lifecycleFixedDay)] || "";
        });
      }
    };
    form.elements.action.addEventListener("change", updateLifecycleFields);
    form.elements.employee_id.addEventListener("change", updateLifecycleFields);
    form.addEventListener("input", () => {
      content.querySelector("[data-lifecycle-result]").replaceChildren();
    });
    form.addEventListener("change", () => {
      content.querySelector("[data-lifecycle-result]").replaceChildren();
    });
    updateLifecycleFields();
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      operationsRun(event.submitter, async () => {
        const values = Object.fromEntries(new FormData(form).entries());
        const requestPayload = { ...values, employee_id: Number(values.employee_id) };
        if (!Number.isSafeInteger(requestPayload.employee_id) || requestPayload.employee_id < 1) {
          throw new Error("Personel kimliği güvenle okunamadı; önizleme yapılmadı.");
        }
        if (values.action !== "transfer") delete requestPayload.section;
        if (values.action === "fixed_pattern") {
          requestPayload.pattern = [...form.querySelectorAll("[data-lifecycle-fixed-day]")]
            .map((select) => select.value);
        } else {
          delete requestPayload.pattern;
        }
        const preview = await request("/api/operations/lifecycle/preview", {
          method: "POST", vpSuppressSaved: true, body: JSON.stringify(requestPayload),
        });
        if (sequence !== requestSequence || !dialog.open) return;
        const target = content.querySelector("[data-lifecycle-result]");
        const affected = preview.action === "fixed_pattern"
          ? table(["Tarih", "Mevcut puantaj", "Önerilen puantaj"], preview.future_work.map((item) => [
            opsDate(item.date), esc(item.old_code || "—"), esc(item.new_code || "—"),
          ]), "Kaydedilmiş ileri dönem planlarında değişiklik yok.")
          : table(["Tarih", "Atanmış bölüm", "Etkin ana bölüm", "Önerilen ana bölüm", "Vardiya"],
            preview.future_work.map((item) => [
              opsDate(item.date), esc(item.section), esc(item.home_section || "—"),
              esc(item.proposed_home_section || "—"), `${esc(item.start)}–${esc(item.end)}`,
            ]), "Etkilenecek gelecek vardiya yok.");
        target.innerHTML = `<p class="controls-hint"><strong>${esc(preview.name)} · ${opsDate(preview.effective_date)}</strong><br>
          ${esc(preview.warning)} ${preview.action === "transfer"
          ? `${esc(preview.changes.from_section || "Bölüm belirtilmemiş")} → ${esc(preview.changes.section)}`
          : preview.action === "fixed_pattern"
            ? `Mevcut düzen: ${esc(preview.changes.old_pattern.map((code) => code || "—").join(" · "))} → yeni düzen: ${esc(preview.changes.pattern.map((code) => code || "—").join(" · "))}`
          : ""}</p>
          ${affected}
          ${preview.offboarding_checklist ? `<h3 class="extras-subtitle">Ayrılış kontrolü</h3>
            <p class="controls-hint">Açık kayıtlar önizlemede listelenir; teslim/iade, belge tamamlama ve erişim kapatma yürürlük tarihinde ayrıca kontrol edilmelidir.</p>
            ${table(["Açık zimmet", "Tür", "Teslim tarihi"], preview.offboarding_checklist.open_assets.map((item) => [
              esc(item.item), esc(item.category), opsDate(item.issued_at.slice(0, 10))]), "Açık zimmet yok.")}
            ${table(["Bekleyen belge", "Durum", "Oluşturulma"], preview.offboarding_checklist.pending_documents.map((item) => [
              esc(item.filename), item.status === "draft" ? "Taslak" : "Yazdırıldı", opsDate(item.created_at.slice(0, 10))]), "Bekleyen belge yok.")}
            ${table(["Erişim türü", "Ayrıntı"], [
              ...preview.offboarding_checklist.active_portal_tokens.map((item) => ["Personel portalı", `Bitiş: ${opsDate(new Date(item.expires_at * 1000).toISOString().slice(0, 10))}`]),
              ...preview.offboarding_checklist.active_workflow_shares.map((item) => ["Paylaşım bağlantısı", `${esc(item.month)} · Bitiş: ${opsDate(item.expires_at.slice(0, 10))}`]),
            ].map((row) => row.map(esc)), "Etkin erişim kaydı yok.")}` : ""}
          <button class="button button-primary" type="button" data-lifecycle-apply>Önizlenen işlemi uygula</button>`;
        target.querySelector("[data-lifecycle-apply]").addEventListener("click", (applyEvent) => operationsRun(applyEvent.currentTarget, async () => {
          if (!window.confirm("Önizlenen personel kartı değişikliğini uygulamak istiyor musunuz?")) return;
          await request("/api/operations/lifecycle/apply", {
            method: "POST", body: JSON.stringify({ ...requestPayload,
              revision: preview.revision, confirm: true }),
          });
          toast("Personel yaşam döngüsü güncellendi.");
          renderTool("lifecycle");
        }));
      });
    });
  }

  async function renderTemporaryAssignments(content, sequence) {
    const data = await loadData(content, sequence,
      `/api/operations/temporary-assignments?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    const activePeople = data.people.filter((person) => person.active);
    const safePeople = activePeople.filter((person) => Number.isSafeInteger(person.id) && person.id > 0);
    const people = safePeople
      .map((person) => `<option value="${person.id}">${esc(person.name)}</option>`).join("");
    const sections = data.sections.map((section) => `<option value="${esc(section)}">`).join("");
    content.innerHTML = `<p class="controls-hint">Geçici bölüm veya şube görevlendirmesini tarih ve saatle kaydedin. Kaydetmeden önce mevcut ve komşu gün vardiyalarıyla aynı saat çakışması denetlenir.</p>
      ${safePeople.length !== activePeople.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel için geçici görevlendirme başlatılamaz.</p>' : ""}
      <form class="forms-fields" data-temporary-assignment-form>
        ${field("Personel", `<select name="employee_id" required>${people}</select>`)}
        ${field("Hedef türü", `<select name="location_type"><option value="section">Bölüm</option><option value="branch">Şube</option></select>`)}
        ${field("Hedef bölüm veya şube", `<input name="location" list="temporary-assignment-sections" maxlength="80" required><datalist id="temporary-assignment-sections">${sections}</datalist>`)}
        ${field("Başlangıç", `<input name="start_date" type="date" value="${esc(`${month}-01`)}" required>`)}
        ${field("Bitiş", `<input name="end_date" type="date" value="${esc(`${month}-01`)}" required>`)}
        ${field("Günlük başlangıç", `<input name="start_time" type="time" value="09:00" required>`)}
        ${field("Günlük bitiş", `<input name="end_time" type="time" value="17:00" required>`)}
        ${field("Not (isteğe bağlı)", `<input name="note" maxlength="300">`, true)}
        <button class="button button-outline" type="submit" data-assignment-preview>Çakışmaları önizle</button>
      </form>
      <div data-assignment-preview-result aria-live="polite"></div>
      <h3>Kaydedilmiş geçici görevlendirmeler</h3>
      ${table(["Personel", "Hedef", "Tarih aralığı", "Saat", "Not", "Kaydeden"], data.items.map((item) => [
        esc(item.employee_name), `${item.location_type === "branch" ? "Şube" : "Bölüm"} · ${esc(item.location)}`,
        `${esc(opsDate(item.start_date))}–${esc(opsDate(item.end_date))}`,
        `${esc(item.start_time)}–${esc(item.end_time)}`, esc(item.note || "—"), esc(item.actor || "—"),
      ]), "Bu ay için geçici görevlendirme yok.")}`;
    const form = content.querySelector("[data-temporary-assignment-form]");
    const output = content.querySelector("[data-assignment-preview-result]");
    let preview = null;
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const button = form.querySelector("[data-assignment-preview]");
      operationsRun(button, async () => {
        const assignment = Object.fromEntries(new FormData(form));
        assignment.employee_id = Number(assignment.employee_id);
        preview = await request("/api/operations/temporary-assignments/preview", {
          method: "POST", vpSuppressSaved: true, body: JSON.stringify({ action: "preview", assignment }),
        });
        const conflicts = preview.conflicts || [];
        output.innerHTML = `<h3>Görevlendirme etkisi · ${preview.days} gün</h3>
          <p>${conflicts.length ? "Aynı saatte başka konumda vardiya bulundu; kaydedilemez." : "Çakışma bulunmadı. Kaydetmek için onaylayın."}</p>
          ${table(["Tarih", "Mevcut bölüm/şube", "Yeni konum", "Çakışan saat"], conflicts.map((item) => [
            esc(opsDate(item.date)), esc(item.scheduled_section || "Diğer görevlendirme"),
            esc(preview.location), `${esc(item.start)}–${esc(item.end)}`,
          ]), "Mevcut vardiya veya görevlendirmeyle saat çakışması yok.")}
          ${conflicts.length ? "" : '<button class="button button-primary" type="button" data-assignment-save>Önizlenen görevlendirmeyi kaydet</button>'}`;
        form.dataset.dirty = "true";
        const save = output.querySelector("[data-assignment-save]");
        if (save) save.addEventListener("click", () => operationsRun(save, async () => {
          await request("/api/operations/temporary-assignments/preview", {
            method: "POST", body: JSON.stringify({
              action: "save", assignment, preview: preview.preview,
            }),
          });
          form.dataset.dirty = "false";
          toast("Geçici görevlendirme kaydedildi.");
          await renderTool("assignments");
        }));
      });
    });
  }

  async function renderLeave(content, sequence) {
    const data = await loadData(content, sequence, `/api/operations/leave-conflicts?month=${encodeURIComponent(month)}`);
    if (!data || sequence !== requestSequence) return;
    content.innerHTML = `<p class="controls-hint">Bağlı izin ve mevcut talep doğrulamaları, planlama modülünün aynı kural sonuçlarını kullanır.</p>
      ${findingsTable(data.findings)}`;
  }

  async function renderActivities(content, sequence) {
    const period = month;
    if (!activityDate.startsWith(`${period}-`)) activityDate = `${period}-01`;
    const date = activityDate;
    const path = "/api/operations/shift-activities";
    const data = await loadData(content, sequence, `${path}?${new URLSearchParams({ month: period, date })}`);
    if (!data) return;
    const admin = data.can_edit && !data.locked;
    const safePeople = data.people.filter(({ id }) => Number.isSafeInteger(id) && id > 0);
    const names = new Map(safePeople.map(({ id, name }) => [id, name]));
    const peopleOptions = `<option value="">Personel seçin</option>${safePeople.map(({ id, name }) =>
      `<option value="${id}">${esc(name)}</option>`).join("")}`;
    content.innerHTML = `<p class="controls-hint">Yalnız kayıtlı vardiya saatleri kullanılır. Bu plan, puantajı ve ücret hesabını değiştirmez.</p>
      ${safePeople.length !== data.people.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel bu ekrandaki yeni işlemler için seçilemez.</p>' : ""}
      ${field("Plan günü", `<input data-activity-day type="date" value="${esc(date)}" min="${esc(period)}-01" max="${esc(period)}-31">`)}
      ${admin ? `<form data-activity-form class="forms-fields">
      ${field("Bölüm", `<select name="section" required>${data.sections.map((item) => `<option>${esc(item)}</option>`).join("")}</select>`)}
      ${field("Tür", '<select name="kind"><option value="break">Mola</option><option value="handover">Görev devri</option></select>')}
      ${field("Personel / devreden", `<select name="employee_id" required>${peopleOptions}</select>`)}
      ${field("Devralan", `<select name="recipient_id" disabled>${peopleOptions}</select>`)}
      ${field("Başlangıç", '<input name="start" type="time" required>')}
      ${field("Bitiş (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
      <label class="forms-check forms-wide"><input name="protect_task_coverage" type="checkbox"> Bu molada görev noktalarında yeni boşluğu engelle</label>
      <p class="controls-hint forms-wide">Yalnız bu kayıt sırasında mevcut geçerli görev atamaları kontrol edilir; sonraki değişiklikler otomatik engellenmez.</p>
      <div><button class="button button-primary" type="submit">Plana ekle</button></div></form>` : data.locked
      ? '<p class="controls-status">Dönem kilitli. Plan salt okunur.</p>' : ''}
      <h3>Günün mola ve devir planı</h3>
      ${table(["Saat", "Bölüm", "Tür", "Personel", ...(admin ? ["İşlem"] : [])],
        data.items.map((item) => [
          `${esc(item.start)}–${esc(item.end)}`, esc(item.section), item.kind === "break" ? "Mola" : "Görev devri",
          esc([item.employee_id, item.recipient_id].filter(Boolean).map((id) =>
            Number.isSafeInteger(id) && id > 0 ? (names.get(id) || `#${id}`) : "Kimlik güvenle okunamıyor").join(" → ")),
          ...(admin ? [`<button type="button" class="button button-light" data-activity-remove="${esc(item.id)}">Sil</button>`] : []),
        ]), "Bu gün için mola veya görev devri planlanmadı.")}
      <h3>Çakışma ve vardiya kontrolü</h3>
      ${table(["Saat", "Bulgu"], data.findings.map((item) => [
        esc(item.ids.map((id) => data.items.find((row) => row.id === id)).map((row) => `${row.start}–${row.end}`).join(" / ")),
        esc(item.message),
      ]), "Çakışma veya vardiya dışı kayıt yok.")}
      <h3>Mola sırasında bölüm kadrosu</h3>
      <p class="controls-hint">Yalnız kayıtlı vardiyalar ve molalar değerlendirilir. Aşağıdaki görev noktası uyarısı,
      kayıtlı atamanın molayla tamamen çakıştığı aralıkları gösterir; diğer boşlukları veya fiili çalışmayı kanıtlamaz.</p>
      ${table(["Saat", "Bölüm", "Vardiyada", "Molada", "Kalan / asgari", "Durum"],
        data.break_coverage.map((item) => [
          `${esc(item.start)}–${esc(item.end)}`, esc(item.section), esc(item.scheduled), esc(item.on_break),
          `${esc(item.available)} / ${esc(item.minimum)}`,
          esc({covered: "Ayarlı sınıra uygun", existing_gap: "Mola öncesinde de eksik",
            break_gap: "Mola sırasında eksik"}[item.status]),
        ]), data.coverage_window_count
          ? "Ayarlı kadro aralığında kayıtlı mola yok."
          : "Saat aralıklı asgari bölüm kadrosu ayarlanmamış; kapsam değerlendirilemedi.")}
      <h3>Görev noktasında moladan kaynaklı boşluklar</h3>
      ${table(["Saat", "Bölüm", "Görev noktası"], (data.task_point_break_gaps || []).map((item) => [
        `${esc(item.start)}–${esc(item.end)}`, esc(item.section), esc(item.point_name),
      ]), "Mevcut mola ve geçerli görev ataması kesişimlerinde tam boşluk görünmüyor.")}
      ${data.can_edit ? `<h3>Mola dağılımı denemesi</h3>
      <p class="controls-hint">En fazla üç kişiyi seçin. Önce listedeki sıra denenir; bazı kişilere saat bulunamazsa ilk bulunamayanın öne alındığı bir sıra daha denenebilir. Her sırada kişi başına en fazla 16 başlangıç saati, 15 dakikalık adımlarla incelenir; tüm olasılıklar aranmaz. Deneme kayıt yapmaz.</p>
      <form data-break-distribution class="forms-fields">
      ${field("Bölüm", `<select name="section" required>${data.sections.map((item) => `<option>${esc(item)}</option>`).join("")}</select>`)}
      ${field("Personel (en fazla 3)", `<select name="employee_ids" multiple size="4" required>${safePeople.map(({ id, name }) =>
        `<option value="${id}">${esc(name)} · #${id}</option>`).join("")}</select>`)}
      ${field("İlk başlangıç", '<input name="start" type="time" required>')}
      ${field("Son bitiş (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
      ${field("Seçtiğiniz mola süresi (dakika)", '<input name="duration" type="number" min="1" max="120" step="1" required>')}
      <div><button class="button button-outline" type="submit">Mola saatlerini dene</button></div>
      </form><div data-break-distribution-result aria-live="polite"></div>
      <h3>Eğitim saati denemesi</h3>
      <p class="controls-hint">Seçilen kişinin eğitim sırasında bölüm görevinden ayrıldığını varsayarak kayıtlı vardiya, mola, görev, izin ve bölüm kadrosunu inceleyin. Önizleme kayıt yapmaz; yöneticinin ayrıca kaydettiği plan vardiya veya puantajı değiştirmez.</p>
      <form data-training-preview class="forms-fields">
      ${field("Eğitim adı", '<input name="title" maxlength="100" required>')}
      ${field("Bölüm", `<select name="section" required>${data.sections.map((item) => `<option>${esc(item)}</option>`).join("")}</select>`)}
      ${field("Personel", `<select name="employee_id" required>${peopleOptions}</select>`)}
      ${field("Eğitim başlangıcı", '<input name="start" type="time" required>')}
      ${field("Eğitim bitişi (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
      <div><button class="button button-outline" type="submit">Eğitim saatini karşılaştır</button></div>
      </form><div data-training-result aria-live="polite"></div>` : ""}
      ${data.can_edit ? '<h3>Kaydedilmiş eğitim planları</h3><div data-training-plans aria-live="polite"></div>' : ""}
      ${data.can_edit && !admin ? '<p class="controls-status">Dönem kilitli. Eğitim planları salt okunur.</p>' : ""}`;
    const renderTrainingPlans = (plans) => {
      const target = content.querySelector("[data-training-plans]");
      if (!target) return;
      target.innerHTML = table(["Eğitim", "Personel", "Saat", "Durum", "Önizleme", ...(admin ? ["İşlem"] : [])],
        plans.map((item) => [
          esc(item.title), Number.isSafeInteger(item.employee_id) && item.employee_id > 0
            ? `${esc(item.employee_name)} · #${esc(item.employee_id)}` : `${esc(item.employee_name)} · Kimlik güvenle okunamıyor`,
          `${esc(item.start)}–${esc(item.end)}`, item.status === "planned" ? "Planlandı" : "İptal edildi",
          `Uyarı: ${esc(item.finding_count)} · Kaydeden: ${esc(item.created_by)} · ${esc(item.created_at)}`,
          ...(admin && item.status === "planned" ? [
            `<button type="button" class="button button-light" data-training-plan-cancel="${esc(item.id)}">İptal et</button>`,
          ] : []),
        ]), "Bu gün için kaydedilmiş eğitim planı yok.");
      target.querySelectorAll("[data-training-plan-cancel]").forEach((button) => {
        button.addEventListener("click", () => operationsRun(button, async () => {
          if (!window.confirm("Eğitim planı iptal edilsin mi? Vardiya ve puantaj kayıtları değiştirilmez; iptal geçmişi korunur.")) return false;
          const result = await request(path, { method: "POST", body: JSON.stringify({
            action: "training-plan-cancel", id: button.dataset.trainingPlanCancel,
          }) });
          renderTrainingPlans(result.training_plans);
          toast("Eğitim planı iptal edildi; iptal geçmişi korundu.");
        }));
      });
    };
    renderTrainingPlans(data.training_plans || []);
    const dayInput = content.querySelector("[data-activity-day]");
    dayInput.addEventListener("change", () => {
      if (!dayInput.value.startsWith(`${period}-`)) {
        dayInput.value = date;
        toast("Seçilen ay içinde bir gün seçin.", true);
        return;
      }
      if (hasDirtyDraft() && !window.confirm("Kaydedilmemiş mola, devir veya eğitim denemesi girdisinden vazgeçilsin mi?")) {
        dayInput.value = date;
        return;
      }
      activityDate = dayInput.value;
      renderTool("activities");
    });
    const save = async (payload) => {
      await request(path, { method: "POST", body: JSON.stringify({ month: period, date, ...payload }) });
      if (sequence !== requestSequence || !dialog.open) return;
      toast("Mola ve görev devri planı güncellendi.");
      renderTool("activities");
    };
    const form = content.querySelector("[data-activity-form]");
    form?.elements.kind.addEventListener("change", () => {
      const handover = form.elements.kind.value === "handover";
      form.elements.recipient_id.disabled = !handover;
      form.elements.recipient_id.required = handover;
      form.elements.protect_task_coverage.disabled = handover;
    });
    form?.addEventListener("submit", (event) => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(form));
      operationsRun(event.submitter, () => save({ ...fields, employee_id: Number(fields.employee_id),
        recipient_id: fields.kind === "handover" ? Number(fields.recipient_id) : null,
        protect_task_coverage: fields.kind === "break" && form.elements.protect_task_coverage.checked }));
    });
    const distribution = content.querySelector("[data-break-distribution]");
    let distributionSequence = 0;
    distribution?.addEventListener("input", () => {
      distributionSequence++;
      content.querySelector("[data-break-distribution-result]").textContent = "";
    });
    distribution?.addEventListener("submit", (event) => {
      event.preventDefault();
      const current = ++distributionSequence;
      const fields = new FormData(distribution);
      content.querySelector("[data-break-distribution-result]").textContent = "";
      operationsRun(event.submitter, async () => {
        const result = await request(path, { method: "POST", vpSuppressSaved: true,
          body: JSON.stringify({ month: period, date, action: "break-distribution-preview",
            section: fields.get("section"), employee_ids: fields.getAll("employee_ids").map(Number),
            start: fields.get("start"), end: fields.get("end"), duration: Number(fields.get("duration")) }) });
        if (sequence !== requestSequence || current !== distributionSequence || !dialog.open) return false;
        content.querySelector("[data-break-distribution-result]").innerHTML =
          `<p class="controls-hint">${esc(result.notice)}</p>
          ${table(["Personel", "Önerilen saat"], result.proposals.map((item) =>
            [`${esc(item.name)} · #${esc(item.employee_id)}`, `${esc(item.start)}–${esc(item.end)}`]), "Denenen saatlerde öneri bulunamadı.")}
          ${result.unavailable.length ? `<p>Öneri bulunamayanlar: ${result.unavailable.map((item) => `${esc(item.name)} · #${esc(item.employee_id)}`).join(", ")}.</p>` : ""}`;
      });
    });
    const training = content.querySelector("[data-training-preview]");
    let trainingSequence = 0;
    training?.addEventListener("input", () => {
      trainingSequence++;
      content.querySelector("[data-training-result]").textContent = "";
    });
    training?.addEventListener("submit", (event) => {
      event.preventDefault();
      const current = ++trainingSequence;
      const fields = Object.fromEntries(new FormData(training));
      const title = fields.title.trim();
      delete fields.title;
      content.querySelector("[data-training-result]").textContent = "";
      operationsRun(event.submitter, async () => {
        const result = await request(path, { method: "POST", vpSuppressSaved: true,
          body: JSON.stringify({ ...fields, month: period, date, action: "training-preview",
            employee_id: Number(fields.employee_id) }) });
        if (sequence !== requestSequence || current !== trainingSequence || !dialog.open) return false;
        content.querySelector("[data-training-result]").innerHTML = `<p class="controls-hint">${esc(result.notice)}</p>
          ${admin ? `<button type="button" class="button button-primary" data-training-plan-save>Kaydet: ${esc(title)}</button>` :
            '<p class="controls-status">Dönem kilitli; eğitim planı kaydedilemez.</p>'}
          <h4>Vardiya, izin ve uygunluk kontrolü</h4>
          ${table(["Bulgu"], result.findings.map((item) => [esc(item)]), "Kontrol edilen kayıtlarda bulgu yok.")}
          <h4>Çakışan görevler</h4>
          ${table(["Nokta", "Saat"], result.task_conflicts.map((item) => [
            esc(item.point), `${esc(item.start)}–${esc(item.end)}`]), "Kayıtlı çakışan görev yok.")}
          <h4>İlgili görev noktalarında atama durumu</h4>
          <p class="controls-hint">Yalnız bu kişinin eğitimle çakışan kayıtlı görev noktaları gösterilir; en az bir geçerli atama aranır.</p>
          ${table(["Nokta / bölüm", "Saat", "Eğitimsiz plan", "Eğitim varsayımı"], result.point_coverage.map((item) => {
            const labels = {covered: "Geçerli atama var", existing_gap: "Geçerli atama yok", break_gap: "Mola veya eğitim nedeniyle boş"};
            return [`${esc(item.point)} / ${esc(item.section)}`, `${esc(item.start)}–${esc(item.end)}`,
              esc(labels[item.before]), esc(labels[item.during])];
          }), "Bu kişinin eğitim saatleriyle çakışan görev noktası ataması yok; diğer noktalar değerlendirilmedi.")}
          <h4>Eğitim sırasında bölüm kadrosu</h4>
          ${table(["Saat", "Vardiyada", "Eğitim / molada", "Kalan / asgari", "Durum"],
            result.coverage.map((item) => [`${esc(item.start)}–${esc(item.end)}`, esc(item.scheduled),
              esc(item.on_break), `${esc(item.available)} / ${esc(item.minimum)}`,
              esc({covered: "Ayarlı sınıra uygun", existing_gap: "Önceden eksik", break_gap: "Eğitim veya mola sırasında eksik"}[item.status])]),
            "Bu saat için ayarlı bölüm kadrosu bulunamadı; kapsam doğrulanamadı.")}`;
        content.querySelector("[data-training-plan-save]")?.addEventListener("click", (saveEvent) =>
          operationsRun(saveEvent.currentTarget, async () => {
            await request(path, { method: "POST", body: JSON.stringify({
              ...fields, month: period, date, action: "training-plan-save", title,
              employee_id: Number(fields.employee_id), preview_fingerprint: result.preview_fingerprint,
            }) });
            toast("Eğitim planı kaydedildi; vardiya ve puantaj değiştirilmedi.");
            const refreshed = await request(`${path}?${new URLSearchParams({ month: period, date })}`);
            if (sequence === requestSequence && dialog.open) renderTrainingPlans(refreshed.training_plans || []);
          }));
      });
    });
    content.querySelectorAll("[data-activity-remove]").forEach((button) => button.addEventListener("click", () => {
      if (window.confirm("Bu mola veya devir kaydı silinsin mi?")) {
        operationsRun(button, () => save({ remove_id: button.dataset.activityRemove }));
      }
    }));
  }

  async function renderTaskPoints(content, sequence) {
    const period = month;
    if (!taskPointDate.startsWith(`${period}-`)) taskPointDate = `${period}-01`;
    const date = taskPointDate;
    const path = "/api/operations/task-points";
    const data = await loadData(content, sequence, `${path}?${new URLSearchParams({ month: period, date })}`);
    if (!data) return;
    const lastDay = new Date(Number(period.slice(0, 4)), Number(period.slice(5, 7)), 0).getDate();
    const pointOptions = data.points.map((point) =>
      `<option value="${esc(point.id)}">${esc(point.section)} · ${esc(point.name)}</option>`).join("");
    const activePeople = data.people.filter((person) => person.active);
    const safePeople = activePeople.filter((person) => Number.isSafeInteger(person.id) && person.id > 0);
    const personOptions = safePeople.map((person) =>
      `<option value="${person.id}">${esc(person.name)}</option>`).join("");
    content.innerHTML = `<p class="controls-hint">Noktaları tanımlayın ve kayıtlı vardiya içindeki saatlere personel atayın.
      Bu plan çizelgeyi, personel portalını veya puantajı değiştirmez. Nokta kapsamını otomatik doğrulamaz.</p>
      ${safePeople.length !== activePeople.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel görev ataması için seçilemez.</p>' : ""}
      ${field("Plan günü", `<input data-task-day type="date" value="${esc(date)}" min="${esc(period)}-01" max="${esc(period)}-${String(lastDay).padStart(2, "0")}">`)}
      <h3>Görev noktası tanımla</h3>
      <form class="forms-fields" data-task-create>
        ${field("Nokta adı", '<input name="name" maxlength="80" required>')}
        ${field("Bölüm", `<select name="section" required>${data.sections.map((name) =>
          `<option value="${esc(name)}">${esc(name)}</option>`).join("")}</select>`)}
        <button type="submit" class="button button-primary">Nokta oluştur</button>
      </form>
      ${table(["Bölüm", "Nokta", "İşlem"], data.points.map((point) => [
        esc(point.section), esc(point.name),
        `<button type="button" class="button button-light" data-task-remove="${esc(point.id)}">Boş noktayı sil</button>`,
      ]), "Henüz görev noktası tanımlanmadı.")}
      <h3>Günün görevleri</h3>
      ${data.locked ? '<p class="controls-warn-text" role="status">Bu ay kilitli; atama ve iptal yapılamaz.</p>' : ""}
      <form class="forms-fields" data-task-assign>
        ${field("Görev noktası", `<select name="point_id" required><option value="">Nokta seçin</option>${pointOptions}</select>`)}
        ${field("Personel", `<select name="employee_id" required><option value="">Personel seçin</option>${personOptions}</select>`)}
        ${field("Başlangıç", '<input name="start" type="time" required>')}
        ${field("Bitiş (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
        <button type="submit" class="button button-primary" ${data.locked ? "disabled" : ""}>Görev ata</button>
      </form>
      ${table(["Saat", "Nokta", "Personel", "Durum", "İşlem"], data.items.map((item) => [
        `${esc(item.start)}–${esc(item.end)}`, `${esc(item.section)} · ${esc(item.point_name)}`,
        esc(item.employee_name), item.status === "cancelled" ? "İptal edildi"
          : item.reasons.length ? `<span class="controls-warn-text">${item.reasons.map(esc).join("; ")}</span>` : "Planlandı",
        item.status === "assigned" && !data.locked
          ? `<button type="button" class="button button-light" data-task-cancel="${esc(item.id)}">Atamayı iptal et</button>` : "",
      ]), "Bu gün için görev ataması yok.")}
      <h3>Yönetici bildirimli ekipman kesintileri</h3>
      <p class="controls-hint">Bu kayıt seçilen görev noktasını yöneticinin bildirimiyle kullanım dışı sayar; gerçek ekipman sensörü veya nokta-ekipman eşlemesi değildir.
      Mevcut atamalar silinmez, listede uyarılır ve ayrıca iptal edilmelidir.</p>
      ${table(["Saat", "Nokta", "Gerekçe", "Durum", "İşlem"], data.outages.map((item) => [
        `${esc(item.start)}–${esc(item.end)}`, esc(item.point_name), esc(item.reason),
        item.status === "active" ? "Etkin" : "Kaldırıldı",
        item.status === "active" && !data.locked
          ? `<button type="button" class="button button-light" data-task-outage-cancel="${esc(item.id)}">Kesintiyi kaldır</button>` : "",
      ]), "Bu gün için kayıtlı kesinti yok.")}
      <form class="forms-fields" data-task-outage>
        ${field("Görev noktası", `<select name="point_id" required><option value="">Nokta seçin</option>${pointOptions}</select>`)}
        ${field("Başlangıç", '<input name="start" type="time" required>')}
        ${field("Bitiş (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
        ${field("Gerekçe", '<textarea name="reason" maxlength="160" rows="2" required></textarea>', true)}
        <button type="submit" class="button button-primary" ${data.locked ? "disabled" : ""}>Kesinti kaydet</button>
      </form>
      <h3>Nokta kapsamasını önizle</h3>
      <p class="controls-hint">Seçtiğiniz aralık için kayıtlı görevler ve molalar karşılaştırılır. Bu yalnız anlık bir önizlemedir;
      kapsam aralığı kaydedilmez ve molaları engellemez. Fiili çalışmayı doğrulamaz. Ayrı kesinti kaydı, yalnız yöneticinin
      seçilen nokta için yaptığı elle bildirimi saklar; atamaları otomatik değiştirmez.</p>
      <form class="forms-fields" data-task-preview>
        ${field("Görev noktası", `<select name="point_id" required><option value="">Nokta seçin</option>${pointOptions}</select>`)}
        ${field("Başlangıç", '<input name="start" type="time" required>')}
        ${field("Bitiş (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
        <button type="submit" class="button button-light" value="coverage">Kapsamayı karşılaştır</button>
        <button type="submit" class="button button-light" value="equipment-outage">Varsayımsal ekipman arızasını incele</button>
      </form><div data-task-coverage-result aria-live="polite"></div>
      <h3>İki nokta arasında rotasyonu önizle</h3>
      <p class="controls-hint">Her personelin ilk ve ikinci aralıktaki vardiya, mola, görev ve isteğe bağlı yetkinliği ayrı kontrol edilir.
      İki aralıkta da uygun görünenler için sıralı görev noktası önerisi gösterilir; bu öneri atama kaydetmez veya nokta kapsamasını/fiili çalışmayı garanti etmez.
      Veriler değişirse yeniden hesaplayın.</p>
      <form class="forms-fields" data-task-rotation>
        ${field("İlk nokta", `<select name="first_id" required><option value="">Nokta seçin</option>${pointOptions}</select>`)}
        ${field("İlk nokta yetkinliği (isteğe bağlı)", '<input name="first_skill" maxlength="60">')}
        ${field("İkinci nokta", `<select name="second_id" required><option value="">Nokta seçin</option>${pointOptions}</select>`)}
        ${field("İkinci nokta yetkinliği (isteğe bağlı)", '<input name="second_skill" maxlength="60">')}
        ${field("Başlangıç", '<input name="start" type="time" required>')}
        ${field("Nokta değişim saati", '<input name="switch" type="time" required>')}
        ${field("Bitiş (SS:DD)", '<input name="end" placeholder="17:00" pattern="[0-9]{2}:[0-9]{2}" maxlength="5" required>')}
        <button type="submit" class="button button-light">Adayları karşılaştır</button>
      </form><div data-task-rotation-result aria-live="polite"></div>`;
    const dayInput = content.querySelector("[data-task-day]");
    const createForm = content.querySelector("[data-task-create]");
    const assignForm = content.querySelector("[data-task-assign]");
    const outageForm = content.querySelector("[data-task-outage]");
    const previewForm = content.querySelector("[data-task-preview]");
    const rotationForm = content.querySelector("[data-task-rotation]");
    let latestRotation = null;
    rotationForm.addEventListener("input", () => {
      latestRotation = null;
      content.querySelector("[data-task-rotation-result]").textContent = "";
    });
    previewForm.addEventListener("input", () => {
      content.querySelector("[data-task-coverage-result]").textContent = "";
    });
    const canDiscard = (except = null) => ![createForm, assignForm, outageForm, previewForm, rotationForm].some((form) =>
      form !== except && form.dataset.dirty === "true")
      || window.confirm("Kaydedilmemiş diğer görev girdilerinden vazgeçilsin mi?");
    dayInput.addEventListener("change", () => {
      if (!dayInput.value.startsWith(`${period}-`) || !canDiscard()) {
        dayInput.value = date;
        return;
      }
      taskPointDate = dayInput.value;
      renderTool("taskPoints");
    });
    const send = async (payload) => {
      const inputs = [...content.querySelectorAll("input, select, button")].map((element) => [element, element.disabled]);
      inputs.forEach(([element]) => { element.disabled = true; });
      try {
        try {
          await request(path, { method: "POST", body: JSON.stringify({ month: period, ...payload }) });
        } catch (error) {
          if (error instanceof TypeError) {
            throw new Error("İşlemin sonucu doğrulanamadı; yeniden denemeden önce listeyi yenileyin.");
          }
          throw error;
        }
        if (sequence !== requestSequence || !dialog.open) return;
        toast(payload.action === "equipment-outage-create"
          ? "Kesinti kaydedildi; etkilenen mevcut görevleri ayrıca değerlendirin."
          : "Görev noktası planı güncellendi.");
        await renderTool("taskPoints");
      } finally {
        inputs.forEach(([element, disabled]) => { element.disabled = disabled; });
      }
    };
    createForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!createForm.reportValidity() || !canDiscard(createForm)) return;
      operationsRun(event.submitter, () => send({ action: "create", ...Object.fromEntries(new FormData(createForm)) }));
    });
    assignForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!assignForm.reportValidity() || !canDiscard(assignForm)) return;
      const fields = Object.fromEntries(new FormData(assignForm));
      operationsRun(event.submitter, () => send({ action: "assign", date, ...fields,
        employee_id: Number(fields.employee_id), revisions: data.revisions }));
    });
    outageForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!outageForm.reportValidity() || !canDiscard(outageForm)) return;
      if (!window.confirm("Bu manuel kesinti kaydedilsin mi? Etkilenen mevcut görevler otomatik iptal edilmez.")) return;
      operationsRun(event.submitter, () => send({
        action: "equipment-outage-create", date, ...Object.fromEntries(new FormData(outageForm)),
      }));
    });
    rotationForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!rotationForm.reportValidity()) return;
      const fields = Object.fromEntries(new FormData(rotationForm));
      content.querySelector("[data-task-rotation-result]").textContent = "";
      operationsRun(event.submitter, async () => {
        const inputs = [...rotationForm.elements].map((element) => [element, element.disabled]);
        inputs.forEach(([element]) => { element.disabled = true; });
        try {
          const result = await request(path, { method: "POST", vpSuppressSaved: true,
            body: JSON.stringify({ month: period, action: "rotation-preview", date, ...fields }) });
          if (sequence !== requestSequence || !dialog.open) return;
          latestRotation = { date, fields, revisions: result.revisions, candidates: result.candidates };
          content.querySelector("[data-task-rotation-result]").innerHTML =
            `${table(["Personel", "Önerilen sıra", "İlk aralık", "İkinci aralık", "Gerekçe", "İşlem"], result.candidates.map((item) => [
              esc(item.name),
              item.rotation ? item.rotation.map(segment =>
                `${esc(segment.point_name)} ${esc(segment.start)}–${esc(segment.end)}`
              ).join(" → ") : "Uygun tam rotasyon yok",
              `${esc(item.segments[0].point_name)}: ${item.segments[0].eligible ? "uygun" : "uygun değil"}`,
              `${esc(item.segments[1].point_name)}: ${item.segments[1].eligible ? "uygun" : "uygun değil"}`,
              item.reasons.map(esc).join("; ") || "Her iki aralık için kayıtlı uygunluk kontrolleri geçti.",
              item.eligible && Number.isSafeInteger(item.employee_id) && item.employee_id > 0
                ? `<button type="button" class="button button-primary" data-task-rotation-apply="${item.employee_id}">İki atamayı onayla</button>`
                : "—",
            ]), "Personel bulunamadı.")}
            <p class="controls-hint">“İki atamayı onayla” tek bir yönetici onayıyla iki ayrı görev kaydı oluşturur. Kayıt anında vardiya, mola, görev ve yetkinlik uygunluğu yeniden denetlenir; görev noktası kapsaması ayrıca kontrol edilmelidir.</p>`;
        } finally {
          inputs.forEach(([element, disabled]) => { element.disabled = disabled; });
        }
      });
    });
    content.addEventListener("click", (event) => {
      const button = event.target.closest("[data-task-rotation-apply]");
      if (!button || !latestRotation) return;
      const employeeId = Number(button.dataset.taskRotationApply);
      const candidate = latestRotation.candidates.find((item) => item.employee_id === employeeId);
      if (!candidate?.eligible || !Number.isSafeInteger(employeeId) || employeeId < 1) return;
      if (!window.confirm("Seçilen personel için iki ayrı görev atamasını tek işlemde kaydetmek istiyor musunuz?")) return;
      operationsRun(button, () => send({
        action: "rotation-assign", date: latestRotation.date, ...latestRotation.fields,
        employee_id: employeeId, revisions: latestRotation.revisions,
      }));
    });
    previewForm.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!previewForm.reportValidity()) return;
      const fields = Object.fromEntries(new FormData(previewForm));
      const action = event.submitter?.value === "equipment-outage" ? "equipment-outage" : "coverage";
      operationsRun(event.submitter, async () => {
        const inputs = [...previewForm.elements].map((element) => [element, element.disabled]);
        inputs.forEach(([element]) => { element.disabled = true; });
        try {
          const result = await request(path, { method: "POST", vpSuppressSaved: true,
            body: JSON.stringify({ month: period, action, date, ...fields }) });
          if (sequence !== requestSequence || !dialog.open) return;
          if (action === "equipment-outage") {
            content.querySelector("[data-task-coverage-result]").innerHTML =
              `<h4>Varsayımsal arıza · ${esc(result.point.section)} · ${esc(result.point.name)} · ${esc(result.start)}–${esc(result.end)}</h4>
              ${table(["Etkilenen saat", "Planlanan personel", "Görev uyarısı"], result.affected.map((item) => [
                `${esc(item.start)}–${esc(item.end)}`, esc(item.employee_name), item.reasons.map(esc).join("; ") || "Yok",
              ]), "Seçilen aralıkta bu noktaya atanmış görev yok.")}
              <p class="controls-hint">Nokta-ekipman ilişkisi ve arıza varsayımdır; kayıt veya atama değiştirilmedi.
              Veriler değişirse önizlemeyi yeniden hesaplayın.</p>`;
            return;
          }
          content.querySelector("[data-task-coverage-result]").innerHTML =
            `<h4>${esc(result.point.section)} · ${esc(result.point.name)} · ${esc(result.start)}–${esc(result.end)}</h4>
            ${table(["Saat", "Görevde", "Molada", "Kalan", "Durum"], result.rows.map((row) => [
              `${esc(row.start)}–${esc(row.end)}`, esc(row.scheduled), esc(row.on_break), esc(row.available),
              esc({covered: "En az bir kişi", existing_gap: "Moladan önce de boş", break_gap: "Molada boş"}[row.status]),
            ]), "Kapsama bilgisi yok.")}
            <p class="controls-hint">Veriler değişirse önizlemeyi yeniden hesaplayın.</p>`;
        } finally {
          inputs.forEach(([element, disabled]) => { element.disabled = disabled; });
        }
      });
    });
    content.querySelectorAll("[data-task-remove]").forEach((button) => button.addEventListener("click", () => {
      if (window.confirm("Yalnız görev ve kesinti geçmişi olmayan bu nokta silinsin mi?") && canDiscard()) {
        operationsRun(button, () => send({ action: "remove", id: button.dataset.taskRemove }));
      }
    }));
    content.querySelectorAll("[data-task-cancel]").forEach((button) => button.addEventListener("click", () => {
      if (window.confirm("Bu görev ataması iptal edilsin mi? Geçmiş kaydı korunur.") && canDiscard()) {
        operationsRun(button, () => send({ action: "cancel", date, id: button.dataset.taskCancel }));
      }
    }));
    content.querySelectorAll("[data-task-outage-cancel]").forEach((button) => button.addEventListener("click", () => {
      if (window.confirm("Yönetici bildirimli kesinti kaldırılsın mı? Geçmiş kaydı korunur.") && canDiscard()) {
        operationsRun(button, () => send({
          action: "equipment-outage-cancel", date, id: button.dataset.taskOutageCancel,
        }));
      }
    }));
  }

  function estimateSwapCost(impacts, rates) {
    if (!Array.isArray(impacts) || impacts.length !== 2 || !Array.isArray(rates) || rates.length !== 2) {
      throw new Error("İki personel için güncel takas önizlemesi gereklidir.");
    }
    const fields = ["worked_hours", "overtime_hours", "ubgt_hours"];
    return impacts.map((item, index) => {
      const hours = item.cost_hours;
      const rate = rates[index];
      if (!hours || typeof hours.overtime_manual !== "boolean" ||
          ![hours.before, hours.after].every((side) => side && fields.every((key) =>
            typeof side[key] === "number" && Number.isFinite(side[key]) && side[key] >= 0))) {
        throw new Error("İki personelin çalışma, mesai ve tatil saatleri eksiksiz hesaplanamadı.");
      }
      if (!Array.isArray(rate) || rate.length !== 3 ||
          !rate.every((value) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 10000000)) {
        throw new Error("Her personel için üç geçerli, sıfır veya pozitif saatlik tutar girin.");
      }
      const amount = (side) => side.worked_hours * rate[0] + side.overtime_hours * rate[1] + side.ubgt_hours * rate[2];
      const before = amount(hours.before), after = amount(hours.after);
      return { name: item.name, before, after, difference: after - before, overtimeManual: hours.overtime_manual };
    });
  }

  async function renderMutualSwaps(content, sequence) {
    const period = month;
    const path = "/api/operations/mutual-swaps";
    const data = await loadData(content, sequence, `${path}?month=${encodeURIComponent(period)}`);
    if (!data) return;
    const activePeople = data.people.filter((person) => person.active);
    const safePeople = activePeople.filter(({ id }) => Number.isSafeInteger(id) && id > 0);
    const names = new Map(data.people.filter(({ id }) => Number.isSafeInteger(id) && id > 0).map(({ id, name }) => [id, name]));
    const options = `<option value="">Personel seçin</option>${safePeople
      .map(({ id, name }) => `<option value="${id}">${esc(name)}</option>`).join("")}`;
    const statuses = { pending: "Bekliyor", approved: "Kayda uygulandı", declined: "Personel reddetti", cancelled: "İptal edildi" };
    const lastDay = new Date(Number(period.slice(0, 4)), Number(period.slice(5, 7)), 0).getDate();
    content.innerHTML = `<p class="controls-hint">İki personel kendi portal bağlantısından kabul etmelidir. Yönetici onayı kayıtlı planı değiştirir; personele yeni saatleri göstermek için planı tekrar yayımlayın.</p>
      ${safePeople.length !== activePeople.length ? '<p class="reports-warning">Kimliği güvenle okunamayan personel yeni takas için seçilemez veya mevcut takası uygulanamaz.</p>' : ""}
      <form class="forms-fields" data-mutual-create>
        ${field("Gün", `<input name="date" type="date" min="${esc(period)}-01" max="${esc(period)}-${String(lastDay).padStart(2, "0")}" value="${esc(period)}-01" required>`)}
        ${field("Birinci personel", `<select name="first_id" required>${options}</select>`)}
        ${field("İkinci personel", `<select name="second_id" required>${options}</select>`)}
        <div>
          <button class="button button-light" type="button" data-swap-preview>Önizlemeyi hesapla</button>
          <button class="button button-primary" type="submit" data-swap-create disabled>İki personel onayına gönder</button>
        </div>
      </form>
      <div data-swap-preview-output aria-live="polite"><p class="controls-hint">Önce vardiya ve puantaj etkilerini önizleyin.</p></div>
      <h3>Bu ayın takasları</h3>
      ${table(["Gün", "Personel ve mevcut saat", "Durum", "İşlem"], data.items.map((item) => [
        esc(opsDate(item.date)),
        item.employees.map((id, index) => {
          const shift = item.pair[index].shift;
          const label = Number.isSafeInteger(id) && id > 0 ? (names.get(id) || `#${id}`) : "Kimlik güvenle okunamıyor";
          return `${esc(label)}: ${esc(shift.start)}–${esc(shift.end)}`;
        }).join("<br>"),
        esc(item.status === "pending" ? `${item.accepted.length}/2 personel kabul etti` : statuses[item.status]),
        item.status === "pending" ? `<button type="button" class="button button-primary" data-swap-action="approve" data-swap-id="${esc(item.id)}" ${item.accepted.length !== 2 || item.employees.some((id) => !Number.isSafeInteger(id) || id < 1) ? "disabled" : ""}>Takası uygula</button>
        <button type="button" class="button button-light" data-swap-action="cancel" data-swap-id="${esc(item.id)}">İptal et</button>` : "—",
      ]), "Bu ay için karşılıklı vardiya takası yok.")}`;
    const form = content.querySelector("[data-mutual-create]");
    const previewButton = form.querySelector("[data-swap-preview]");
    const createButton = form.querySelector("[data-swap-create]");
    const previewOutput = content.querySelector("[data-swap-preview-output]");
    let preview = null;
    let selectionGeneration = 0;
    const selection = () => Object.fromEntries(new FormData(form));
    const clearPreview = () => {
      selectionGeneration += 1;
      preview = null;
      createButton.disabled = true;
      previewOutput.innerHTML = `<p class="controls-hint">Seçim değişti. Devam etmeden önce yeni bir önizleme hesaplayın.</p>`;
    };
    const renderPreview = (result) => {
      const findingRows = result.findings.map((item) => [
        esc(item.severity === "error" ? "Engel" : item.severity === "warning" ? "Uyarı" : "Bilgi"),
        esc(item.date || result.date),
        esc(item.employee_name || names.get(item.employee_id) || item.section || "—"),
        esc(item.message || item.kind || "—"),
      ]);
      previewOutput.innerHTML = `<section class="mutual-swap-preview">
        <h3>Vardiya takası önizlemesi</h3>
        <p class="controls-hint">${esc(result.notice)}</p>
        ${result.blockers.length
          ? `<p class="controls-warn-text" role="alert">${result.blockers.map((item) => esc(item.message)).join("<br>")}</p>`
          : `<p role="status">Bu önizlemede engel bulunmadı. Takas henüz kaydedilmedi.</p>`}
        ${table(["Personel", "Mevcut saat", "Takas sonrası"], result.swaps.map((item) => [
          esc(item.name), `${esc(item.from.start)}–${esc(item.from.end)}`, `${esc(item.to.start)}–${esc(item.to.end)}`,
        ]), "Vardiya değişikliği bulunamadı.")}
        ${table(["Personel", "Gün kodu önce → sonra", "Aylık çalışma saati önce → sonra", "Aylık fazla mesai önce → sonra"],
          result.attendance_impacts.map((item) => [
            esc(item.name), `${esc(item.code_before || "—")} → ${esc(item.code_after || "—")}`,
            `${fmt(item.worked_hours_before)} → ${fmt(item.worked_hours_after)}`,
            `${fmt(item.overtime_hours_before)} → ${fmt(item.overtime_hours_after)}`,
          ]), "Puantaj etkisi hesaplanamadı.")}
        ${table(["Seviye", "Gün", "Personel / bölüm", "Yeni bulgu"], findingRows, "Yeni kalite veya dinlenme uyarısı yok.")}
        <details data-swap-cost>
          <summary>Varsayımsal maliyet karşılaştırması</summary>
          <p class="controls-hint">Her kişi için çalışma saati başına temel tutarı ve fazla mesai ile UBGT saati başına ek tutarları girin. Ek tutarlar aynı saate denk gelirse ikisi de ayrıca eklenir; uygulanmayan ekler için 0 girin. Bu yalnız kayıtlı plan ve hesaplanan saatlere dayalı, molaları düşmeyen kaba bir varsayımdır; bordro, vergi, işveren yükü veya mevzuat hesabı değildir. Tutarlar kaydedilmez.</p>
          ${table(["Personel", "Çalışma önce / sonra", "Mesai önce / sonra", "UBGT önce / sonra"], result.attendance_impacts.map((item) => [
            esc(item.name),
            ...["worked_hours", "overtime_hours", "ubgt_hours"].map((key) => item.cost_hours
              ? `${esc(fmt(item.cost_hours.before[key]))} / ${esc(fmt(item.cost_hours.after[key]))} sa` : "Hesaplanamadı"),
          ]), "Saatler hesaplanamadı.")}
          ${result.attendance_impacts.map((item, index) => `<fieldset data-cost-person="${index}"><legend>${esc(item.name)}</legend>
            <label>Temel tutar / saat (₺) <input name="base" type="number" min="0" max="10000000" step="any" inputmode="decimal" required></label>
            <label>Fazla mesai ek tutarı / saat (₺) <input name="overtime" type="number" min="0" max="10000000" step="any" inputmode="decimal" required></label>
            <label>UBGT ek tutarı / saat (₺) <input name="holiday" type="number" min="0" max="10000000" step="any" inputmode="decimal" required></label>
          </fieldset>`).join("")}
          <button type="button" class="button button-light" data-swap-cost-calculate>Varsayımı hesapla</button>
          <div data-swap-cost-result aria-live="polite"></div>
        </details>
      </section>`;
      createButton.disabled = !result.can_create;
      const cost = previewOutput.querySelector("[data-swap-cost]");
      const costResult = cost.querySelector("[data-swap-cost-result]");
      cost.addEventListener("input", () => { costResult.textContent = ""; });
      cost.querySelector("[data-swap-cost-calculate]").addEventListener("click", () => {
        try {
          const rates = [...cost.querySelectorAll("[data-cost-person]")].map((person) =>
            ["base", "overtime", "holiday"].map((name) => {
              const input = person.querySelector(`[name="${name}"]`);
              if (!input.reportValidity() || input.value.trim() === "") throw new Error("Tüm saatlik tutarları girin; uygulanmayan ekler için 0 yazın.");
              return Number(input.value);
            }));
          const rows = estimateSwapCost(result.attendance_impacts, rates);
          const total = rows.reduce((sum, row) => sum + row.difference, 0);
          costResult.innerHTML = `${rows.some((row) => row.overtimeManual)
            ? '<p class="controls-hint">Elle girilen fazla mesai bu hesapta aynen kullanılır; takasa göre yeniden hesaplandığı varsayılmamalıdır.</p>' : ""}
            ${table(["Personel", "Önce (₺)", "Sonra (₺)", "Fark (₺)"], rows.map((row) => [
              esc(row.name), fmt(row.before), fmt(row.after), fmt(row.difference),
            ]), "Karşılaştırma yapılamadı.")}
            <p>İki personel toplam tahmini fark: <strong>${esc(fmt(total))} ₺</strong></p>`;
        } catch (error) {
          costResult.innerHTML = `<p class="controls-warn-text" role="alert">${esc(error.message)}</p>`;
        }
      });
    };
    const send = async (payload) => {
      await request(path, { method: "POST", body: JSON.stringify({ month: period, ...payload }) });
      if (payload.action === "approve" && state.scheduleMonth === period && typeof loadSchedule === "function") await loadSchedule();
      if (sequence !== requestSequence || !dialog.open) return;
      toast(payload.action === "approve" ? "Takas kayda uygulandı. Yeni saatler için planı yayımlayın."
        : payload.action === "create" ? "Takas iki personelin onayına gönderildi." : "Takas kaydı güncellendi.");
      renderTool("mutualSwaps");
    };
    form.addEventListener("input", clearPreview);
    form.addEventListener("change", clearPreview);
    previewButton.addEventListener("click", () => {
      if (!form.reportValidity()) return;
      const { date, first_id, second_id } = selection();
      if (first_id === second_id) {
        toast("İki farklı personel seçin.", true);
        return;
      }
      const generation = selectionGeneration;
      operationsRun(previewButton, async () => {
        const result = await request(path, {
          method: "POST", vpSuppressSaved: true,
          body: JSON.stringify({ month: period, action: "preview", date, first_id: Number(first_id), second_id: Number(second_id) }),
        });
        if (sequence !== requestSequence || !dialog.open) return;
        if (generation !== selectionGeneration) {
          toast("Seçim değişti; güncel önizlemeyi yeniden hesaplayın.", true);
          return;
        }
        preview = result;
        renderPreview(result);
      });
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const { date, first_id, second_id } = selection();
      const submitButton = event.submitter || createButton;
      if (!preview || preview.date !== date || preview.swaps[0]?.employee_id !== Number(first_id)
          || preview.swaps[1]?.employee_id !== Number(second_id)) {
        clearPreview();
        toast("Seçim için güncel bir önizleme hesaplayın.", true);
        return;
      }
      if (!window.confirm("Önizlemedeki etkileri kontrol ettiniz mi? Takas iki personelin kabulüne gönderilsin mi?")) return;
      operationsRun(submitButton, async () => {
        try {
          await send({
            action: "create", date, first_id: Number(first_id), second_id: Number(second_id),
            fingerprint: preview.fingerprint,
          });
        } catch (error) {
          if (error.message.includes("yeniden önizleyin")) {
            clearPreview();
            previewOutput.innerHTML = `<p class="controls-warn-text" role="alert">Önizleme artık güncel değil. Yeni etkileri yeniden hesaplayın.</p>`;
          }
          throw error;
        }
      });
    });
    content.querySelectorAll("[data-swap-action]").forEach((button) => button.addEventListener("click", () => {
      const action = button.dataset.swapAction;
      if (window.confirm(action === "approve" ? "İki kayıtlı vardiya karşılıklı değiştirilsin mi?" : "Bu takas iptal edilsin mi?")) {
        operationsRun(button, () => send({ action, id: button.dataset.swapId }));
      }
    }));
  }

  async function renderOpenShifts(content, sequence) {
    const period = month;
    const path = "/api/operations/open-shifts";
    const data = await loadData(content, sequence, `${path}?month=${encodeURIComponent(period)}`);
    if (!data) return;
    const lastDay = new Date(Number(period.slice(0, 4)), Number(period.slice(5, 7)), 0).getDate();
    const status = { open: "Başvuruya açık", approved: "Çizelgeye atandı", cancelled: "İptal edildi",
      expired: "Vardiya başladı", locked: "Dönem kilitli" };
    const offers = data.items.map((item) => {
      const applicants = item.applicants.map((person) => {
        const safeId = Number.isSafeInteger(person.employee_id) && person.employee_id > 0;
        return `<li>
        <strong>${esc(person.name)}</strong>${safeId && item.selected === person.employee_id ? " · Atandı" : ""}
        ${person.reasons.length ? `<p class="controls-warn-text">Engeller: ${person.reasons.map(esc).join("; ")}</p>` : ""}
        ${person.advisories.length ? `<p>Tercih ve saat uyarıları: ${person.advisories.map(esc).join("; ")}</p>` : ""}
        ${safeId ? "" : '<p class="controls-warn-text">Kimlik güvenle okunamadığı için bu kişi atanamaz.</p>'}
        ${item.status === "open" ? `<button type="button" class="button button-primary"
          data-open-approve="${esc(item.id)}" data-employee="${person.employee_id}"
          ${!safeId || !item.accepting || person.reasons.length ? "disabled" : ""}>Bu kişiyi ata</button>` : ""}
      </li>`;
      }).join("");
      return `<section><h4>${esc(opsDate(item.date))} · ${esc(item.section)} · ${esc(item.start)}–${esc(item.end)}</h4>
        <p>${esc(status[item.display_status])}</p>
        ${item.selected != null && (!Number.isSafeInteger(item.selected) || item.selected < 1)
          ? '<p class="controls-warn-text">Atanan kişinin kimliği güvenle okunamıyor.</p>' : ""}
        <ul>${applicants || "<li>Henüz gönüllü yok.</li>"}</ul>
        ${item.status === "open" ? `<button type="button" class="button button-light" data-open-cancel="${esc(item.id)}">Açık vardiyayı iptal et</button>` : ""}
      </section>`;
    }).join("");
    content.innerHTML = `<p class="controls-hint">Açık vardiya oluşturmak çizelgeyi değiştirmez. Kayıtlı uygunluk kontrollerini geçen personel gönüllü olabilir.
      Son kararda seçilen kişi kayıtlı çizelgeye atanır; yeni planı ayrıca yayımlayın. Eksik veri ve hukuki uygunluk yöneticinin ayrıca kontrolünü gerektirir.</p>
      ${data.locked ? '<p class="controls-warn-text" role="status">Bu ay kilitli; yeni vardiya veya atama yapılamaz.</p>' : ""}
      <form class="forms-fields" data-open-create>
        ${field("Gün", `<input name="date" type="date" min="${esc(period)}-01" max="${esc(period)}-${String(lastDay).padStart(2, "0")}" required>`)}
        ${field("Bölüm", `<select name="section" required>${data.sections.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("")}</select>`)}
        ${field("Başlangıç", '<input name="start" type="time" required>')}
        ${field("Bitiş", '<input name="end" type="time" required>')}
        <button type="button" class="button button-light" data-open-candidates ${data.locked ? "disabled" : ""}>Uygun personeli bul</button>
        <button type="submit" class="button button-primary" ${data.locked ? "disabled" : ""}>Açık vardiya oluştur</button>
      </form>
      <div data-open-candidate-result role="status"></div>
      <h3>Bu ayın açık vardiyaları</h3>
      <button type="button" class="button button-light" data-open-refresh>Listeyi yenile</button>
      ${offers || "<p>Açık vardiya yok.</p>"}`;
    const send = async (payload) => {
      const inputs = [...form.elements].map((element) => [element, element.disabled]);
      inputs.forEach(([element]) => { element.disabled = true; });
      try {
        try {
          await request(path, { method: "POST", body: JSON.stringify({ month: period, ...payload }) });
        } catch (error) {
          if (error instanceof TypeError) {
            throw new Error("İşlemin sonucu doğrulanamadı; yeniden denemeden önce listeyi ve çizelgeyi yenileyin.");
          }
          throw error;
        }
        if (payload.action === "approve" && state.scheduleMonth === period && typeof loadSchedule === "function") {
          try { await loadSchedule(); }
          catch (error) { throw new Error(`Atama kaydedildi; çizelge yenilenemedi: ${error.message}. Tekrar denemeden listeyi yenileyin.`); }
        }
        if (sequence !== requestSequence || !dialog.open) return;
        toast(payload.action === "approve" ? "Atama kaydedildi. Personelin görmesi için planı ayrıca yayımlayın."
          : payload.action === "create" ? "Açık vardiya oluşturuldu." : "Açık vardiya iptal edildi.");
        await renderTool("openShifts");
      } finally {
        inputs.forEach(([element, disabled]) => { element.disabled = disabled; });
      }
    };
    const form = content.querySelector("[data-open-create]");
    const candidateResults = content.querySelector("[data-open-candidate-result]");
    let candidateSequence = 0;
    const clearCandidates = () => {
      candidateSequence++;
      candidateResults.textContent = "Alanlar değişti; uygunluk için aday listesini yeniden hesaplayın.";
    };
    form.addEventListener("input", () => { form.dataset.dirty = "true"; clearCandidates(); });
    form.addEventListener("change", () => { form.dataset.dirty = "true"; clearCandidates(); });
    content.querySelector("[data-open-candidates]").addEventListener("click", (event) => {
      if (!form.reportValidity()) return;
      const currentCandidateSequence = ++candidateSequence;
      const fields = Object.fromEntries(new FormData(form));
      operationsRun(event.currentTarget, async () => {
        const result = await request(path, {
          method: "POST",
          body: JSON.stringify({ month: period, action: "candidates", ...fields }),
        });
        if (sequence !== requestSequence || currentCandidateSequence !== candidateSequence || !dialog.open) return;
        candidateResults.innerHTML = `<p class="controls-hint">Kontroller: ${result.checked_rules.map(esc).join(", ")}. Liste öneridir; vardiya veya çizelge oluşturmaz.</p>
          ${table(["Personel", "Durum ve gerekçe"], result.candidates.map((candidate) => [
            esc(candidate.name),
            `${candidate.eligible ? "Uygun" : "Uygun değil"}: ${esc(candidate.reasons.join("; ") || "Kayıtlı engel yok")}` +
              (candidate.advisories.length ? `<br>İncelenecek uyarılar: ${esc(candidate.advisories.join("; "))}` : ""),
          ]), "Etkin personel bulunamadı.")}`;
      });
    });
    const canDiscardDraft = () => form.dataset.dirty !== "true"
      || window.confirm("Kaydedilmemiş açık vardiya bilgileri silinsin mi?");
    content.querySelector("[data-open-refresh]").addEventListener("click", () => {
      if (!canDiscardDraft()) return;
      renderTool("openShifts");
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      operationsRun(event.submitter, () => send({ action: "create", ...Object.fromEntries(new FormData(form)) }));
    });
    content.querySelectorAll("[data-open-cancel]").forEach((button) => button.addEventListener("click", () => {
      if (window.confirm("Açık vardiya ve bekleyen başvuruları iptal edilsin mi?") && canDiscardDraft()) {
        operationsRun(button, () => send({ action: "cancel", id: button.dataset.openCancel }));
      }
    }));
    content.querySelectorAll("[data-open-approve]").forEach((button) => button.addEventListener("click", () => {
      const item = data.items.find((offer) => offer.id === button.dataset.openApprove);
      const person = item?.applicants.find((entry) => entry.employee_id === Number(button.dataset.employee));
      if (!item || !person || !Number.isSafeInteger(person.employee_id) || person.employee_id < 1 || person.reasons.length) return;
      const warnings = person.advisories.length ? `\nUyarılar: ${person.advisories.join("; ")}` : "";
      if (window.confirm(`${person.name} bu vardiyaya atansın mı?${warnings}\nKayıtlı çizelge değişir; yayın ayrıca yapılır.`)
          && canDiscardDraft()) {
        operationsRun(button, () => send({ action: "approve", id: item.id, employee_id: person.employee_id,
          revision: data.revision, advisories: person.advisories }));
      }
    }));
  }

  async function renderTool(tool) {
    activeTool = tool;
    const focused = dialog?.contains(document.activeElement) ? document.activeElement : null;
    const focusMonth = focused?.matches("[data-ops-month]");
    const focusTool = focused?.closest("[data-ops-tool]")?.dataset.opsTool;
    reportMeta = null;
    const content = shell();
    if (focused && !focused.isConnected) {
      const target = focusMonth ? dialog.querySelector("[data-ops-month]")
        : dialog.querySelector(`[data-ops-tool="${focusTool || activeTool}"]`);
      target?.focus({ preventScroll: true });
    }
    const sequence = ++requestSequence;
    const renderers = {
      quality: renderQuality, rules: renderRules, emergency: renderEmergency, publish: renderPublish,
      closing: renderClosing, fatigue: renderFatigue, trends: renderTrends, branch: renderBranch,
      cost: renderCost, lifecycle: renderLifecycle, assignments: renderTemporaryAssignments,
      leave: renderLeave, corrections: renderCorrections,
      activities: renderActivities, taskPoints: renderTaskPoints, mutualSwaps: renderMutualSwaps, openShifts: renderOpenShifts,
    };
    try {
      await renderers[tool](content, sequence);
      if (sequence === requestSequence && dialog.open && reportMeta && !content.querySelector('[role="alert"]')) {
        const meta = reportMeta;
        const missing = meta.missing_sources.length
          ? `Eksik kaynaklar: ${meta.missing_sources.join("; ")}`
          : "Eksik kayıtlı kaynak yok.";
        const label = document.createElement("p");
        label.className = "controls-hint";
        label.dataset.reportMetaLabel = "";
        label.textContent = `Son hesap: ${opsDate(meta.calculated_at)} · dönem ${meta.month} · plan sürümü ${
          meta.plan_revision || "Bilinmiyor"} · puantaj sürümü ${meta.attendance_revision || "Bilinmiyor"} · ${
          meta.pdks_file ? `PDKS ${meta.pdks_file}` : missing}`;
        if (meta.pdks_file && meta.missing_sources.length) label.textContent += ` · ${missing}`;
        content.prepend(label);
      }
    } catch (error) {
      if (sequence === requestSequence && dialog.open) content.innerHTML = errorBlock(error);
    }
  }

  function operationsRun(button, action) {
    const complete = async () => {
      if (typeof state !== "undefined" && (
        state.scheduleDirty || state.attendanceDirty || state.neighborDirty?.size
      )) {
        throw new Error("Önce vardiya, puantaj ve komşu ay taslaklarını kaydedin.");
      }
      const completed = await action();
      const form = button.closest("form");
      if (form && completed !== false) form.dataset.dirty = "false";
    };
    if (typeof extrasRun === "function") return extrasRun(button, complete);
    button.disabled = true;
    Promise.resolve().then(complete).catch((error) => toast(error.message, true))
      .finally(() => { button.disabled = false; });
  }

  function openOperations(tool = activeTool) {
    if (tools.some(([key]) => key === tool)) activeTool = tool;
    shell();
    showExtras(dialog);
    renderTool(activeTool);
  }

  if (typeof EXTRAS_MENU !== "undefined" && !EXTRAS_MENU.some(([label]) => label === "Operasyon merkezi")) {
    EXTRAS_MENU.push(["Operasyon merkezi", openOperations]);
  }
  window.operationsTools = { open: openOperations };
})();
