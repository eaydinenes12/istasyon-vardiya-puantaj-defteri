/* Yeni özellik modülü: veri sağlığı, sürüm/yenilikler, taslak kurtarma.
   app.js'teki küresel işlevleri sarmalayarak çalışır; app.js'e dokunmadan genişletilir. */

const features = { draftTimers: {}, health: null, loading: {} };

/* ---------- Çalışan uygulama ve veri konumu ---------- */

async function openAppInfo() {
  const info = await request("/api/app-info");
  const dialog = extrasDialog("app-info-dialog", "Uygulama bilgisi", "Çalışan uygulama ve etkin veri konumu");
  const body = dialog.querySelector(".extras-body");
  const applicationLabel = info.runtime === "exe" ? "Çalışan EXE" : "Kaynak klasörü";
  const applicationPath = info.runtime === "exe" ? info.executable_path : info.application_path;
  const rows = [
    ["Sürüm", info.version, ""],
    ["Çalışma biçimi", info.runtime === "exe" ? "Kurulu EXE" : "Kaynak kod", ""],
    [applicationLabel, applicationPath, applicationLabel],
    ["Çalışan şube", info.branch.name, ""],
    ["Etkin veritabanı", info.data_path, "Etkin veritabanı"],
  ];
  body.innerHTML = `
    <p class="dialog-help">Bu ekran yalnız kullanılan yolları gösterir; kayıtlarınızı veya ayarlarınızı değiştirmez.</p>
    <dl class="app-info-list">${rows.map(([label, value, copyLabel]) => `
      <div class="app-info-row"><dt>${escapeHtml(label)}</dt><dd>
        <code class="app-info-path">${escapeHtml(value || "—")}</code>
        ${copyLabel ? `<button class="button button-light app-info-copy" type="button"
          data-app-info-copy="${escapeHtml(value)}" aria-label="Kopyala: ${escapeHtml(copyLabel)}">Kopyala</button>` : ""}
      </dd></div>`).join("")}
    </dl>`;
  body.querySelectorAll("[data-app-info-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      try {
        if (!navigator.clipboard?.writeText) throw new Error("Bu pencerede panoya erişilemiyor.");
        await navigator.clipboard.writeText(button.dataset.appInfoCopy);
        toast("Yol panoya kopyalandı.");
      } catch (error) {
        toast(`Yol panoya kopyalanamadı: ${error.message}`, true);
      }
    });
  });
  showExtras(dialog);
}

/* ---------- Veri sağlığı (56, 103, 104) ---------- */

function healthLevelLabel(level) {
  return { ok: "Sorun yok", warning: "Uyarı", error: "Hata", info: "Bilgi", unknown: "Doğrulanmadı" }[level] || level;
}

async function openHealth() {
  const dialog = extrasDialog("health-dialog", "Veri sağlığı", "Veritabanı bütünlüğü, sahipsiz kayıtlar ve yedek durumu");
  const body = dialog.querySelector(".extras-body");
  const paint = (health, note = "") => {
    features.health = health;
    const repairable = health.issues.some((item) => item.repairable);
    const rollbackCompatible = health.rollback_available && health.rollback_compatibility?.compatible;
    const lastBackup = health.last_backup?.created_at
      ? new Date(health.last_backup.created_at).toLocaleString("tr-TR") : "Henüz yok";
    const dateLabel = (value) => {
      if (!value) return "Kayıt yok";
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? "Geçersiz zaman kaydı" : date.toLocaleString("tr-TR");
    };
    body.innerHTML = `
      <p class="health-status health-${health.status}"><strong>${healthLevelLabel(health.status)}</strong>
        · ${health.people} personel · ${(health.size_bytes / 1024).toFixed(0)} KB · sürüm ${escapeHtml(health.version || "")}</p>
      <p class="muted">Son listelenen yerel yedek: <strong>${escapeHtml(lastBackup)}</strong>. Bu liste yedeğin sağlamlığını doğrulamaz; Yedekler'den ayrıca doğrulayın.</p>
      ${note ? `<p class="health-note">${escapeHtml(note)}</p>` : ""}
      <h3>Aktarım ve entegrasyon kayıtları</h3>
      <p class="muted">Kayıtlı deneme, aktarım ve başlangıç tanısı özetidir; canlı sağlayıcı bağlantısını veya alıcıya teslimi sınamaz. Gecikme ölçümü tutulmuyorsa gösterilmez.</p>
      <ul class="extras-list health-list">${(health.integrations || []).map((item) => {
        const lastAttempt = dateLabel(item.last_attempt_at);
        const lastSuccess = dateLabel(item.last_success_at);
        const countLabel = (value) => Number.isInteger(value) && value >= 0 ? value : "Bilinmiyor";
        const detail = item.id === "email-delivery"
          ? `Son deneme: ${lastAttempt} · Son başarılı kayıt: ${lastSuccess} · Başarısız/sonuçlanmamış: ${item.non_successful_attempts_in_last_200} / son ${item.history_limit}`
          : item.id === "pdks-file-import"
            ? `Dönem: ${item.month || "—"} · Kayıt: ${countLabel(item.record_count)} · Eksik: ${countLabel(item.findings?.missing)} · Yinelenen: ${countLabel(item.findings?.duplicate)} · Gece yarısı: ${countLabel(item.findings?.midnight)} · Aktarım: ${lastAttempt} · Bu kaydın uyarısız zamanı: ${item.last_success_at ? lastSuccess : "Bilinmiyor"}`
            : item.id === "pdks-late-review"
              ? `Bekleyen: ${item.pending_count} · Son kayıt: ${lastAttempt}`
              : "";
        return `<li class="health-${item.status}"><span><strong>${escapeHtml(item.name)}</strong> · ${escapeHtml(healthLevelLabel(item.status))}<br>${escapeHtml(item.message)}<br><small>${escapeHtml(detail)}</small></span></li>`;
      }).join("")}</ul>
      ${health.issues.length ? `<ul class="extras-list health-list">${health.issues.map((item) =>
        `<li class="health-${item.level}"><span>${escapeHtml(item.message)}</span><small>${item.level === "info" ? "Bilgi" : (item.repairable ? "Onarılabilir" : "Elle düzeltin")}</small></li>`).join("")}</ul>`
        : '<p class="muted">Yapılan kontrollerde sorun saptanmadı; yedek dosyasını ayrıca doğrulayın.</p>'}
      <div class="dialog-footer health-actions">
        <button class="button button-light" type="button" id="health-recheck">Yeniden denetle</button>
        <button class="button button-primary" type="button" id="health-repair" ${repairable ? "" : "disabled"}>Önce yedekle, sonra onar</button>
        ${health.rollback_available ? `<button class="button button-outline" type="button" id="health-rollback"${rollbackCompatible ? "" : " disabled"}>Önceki sürüme dön</button>` : ""}
      </div>
      ${health.rollback_available && !rollbackCompatible
        ? `<p class="health-note">Geri dönüş engellendi: ${escapeHtml(health.rollback_compatibility?.reason || "Şema uyumluluğu doğrulanamadı.")} EXE değiştirilmez.</p>` : ""}`;
    body.querySelector("#health-recheck").addEventListener("click", (event) => extrasRun(event.currentTarget, async () => paint(await request("/api/health"))));
    body.querySelector("#health-repair").addEventListener("click", (event) => extrasRun(event.currentTarget, async () => {
      const result = await request("/api/health/repair", { method: "POST", body: "{}" });
      const fresh = await request("/api/health");
      paint(fresh, result.repaired.length ? `Yapılanlar: ${result.repaired.join(" · ")}` : "Onarılacak bir şey bulunmadı.");
      updateHealthBadge(fresh);
      toast("Veri onarımı tamamlandı.");
    }));
    body.querySelector("#health-rollback")?.addEventListener("click", (event) => extrasRun(event.currentTarget, async () => {
      if (blockUpdateWithUnsavedChanges()) return;
      if (!confirm("Uygulama kapanıp bir önceki sürümle yeniden açılacak. Veriler önce yedeklenir. Devam edilsin mi?")) return;
      await request("/api/update/rollback", { method: "POST", body: "{}" });
      toast("Önceki sürüme dönülüyor…");
    }));
  };
  body.innerHTML = '<p class="muted">Denetleniyor…</p>';
  showExtras(dialog);
  paint(await request("/api/health"));
}

function updateHealthBadge(health) {
  const button = el("#tools-menu-button");
  if (!button) return;
  button.classList.toggle("has-health-issue", health.status === "error");
  button.title = health.status === "error" ? "Veri sağlığı sorunu var — Araçlar › Veri sağlığı" : "";
}

async function startupHealth() {
  try {
    const health = await request("/api/health");
    updateHealthBadge(health);
    if (health.status === "error") toast("Veri sağlığı denetiminde sorun bulundu. Araçlar › Veri sağlığı.", true);
  } catch (error) { /* açılışı engelleme */ }
}

async function openTechnicalErrors() {
  const dialog = extrasDialog("technical-errors-dialog", "Teknik hata kayıtları",
    "Son 50 hata; uygulama sürümü, hata kodu ve sıralı teknik adımlar tutulur. Kişi adı ve hata metni kaydedilmez.");
  const body = dialog.querySelector(".extras-body");
  body.innerHTML = '<p role="status">Kayıtlar okunuyor…</p>';
  showExtras(dialog);
  const result = await request("/api/diagnostics/errors");
  const stages = { modules: "Uygulama modülleri", server: "Sunucu ve veri", interface_import: "Arayüz bağımlılığı",
    mobile: "Mobil servis", window: "Pencere oluşturma", page_loaded: "Sayfa yükleme" };
  const startup = Array.isArray(result.startup) ? result.startup : [];
  const initializationLabel = (item) => {
    const value = item.initialization;
    if (!value || !Number.isInteger(value.total_ms) || value.total_ms < 0 ||
        !["complete", "partial"].includes(value.outcome)) return "Ölçüm yok";
    return `${value.total_ms} ms · ${value.outcome === "complete" ? "Ana akış tamamlandı" : "Ana akış eksik"}`;
  };
  body.innerHTML = `<h3>Son açılış ölçümleri</h3>
    <p class="muted">Sayfa yükleme süresi ve ana arayüz başlangıç akışının bildirim süresi ayrı ölçülür. Modül aşaması varsa süreye dahildir; Python başlatıcısı dahil değildir. Arayüz akışı ölçümü köprü bildirimini de içerir ve tüm araçların hazır olduğunu garanti etmez. Kişisel veri kaydedilmez.</p>
    ${result.startup_status === "failed" ? '<p role="alert">Bu açılışın ölçümü kaydedilemedi. Veri kaynağının erişimini kontrol edin.</p>' : ""}
    ${startup.length ? `<div class="mail-history-scroll"><table class="mail-history-table">
      <thead><tr><th scope="col">Zaman (UTC)</th><th scope="col">Sürüm</th><th scope="col">Sayfa</th><th scope="col">Arayüz akışı</th><th scope="col">Aşamalar</th></tr></thead>
      <tbody>${[...startup].reverse().map((item) => `<tr><td>${escapeHtml(item.at)}</td><td>${escapeHtml(item.version)}</td>
        <td>${escapeHtml(item.total_ms)} ms</td><td>${escapeHtml(initializationLabel(item))}</td><td>${Object.entries(item.stages_ms || {}).map(([key, value]) =>
          `${escapeHtml(stages[key] || key)}: ${escapeHtml(value)} ms`).join(" · ")}</td></tr>`).join("")}</tbody></table></div>`
      : '<p class="muted">Henüz açılış ölçümü yok.</p>'}
    <h3>Teknik hatalar</h3>${result.events.length ? `<div class="mail-history-scroll"><table class="mail-history-table">
    <thead><tr><th scope="col">Zaman (UTC)</th><th scope="col">Sürüm / aşama</th>
    <th scope="col">Hata</th><th scope="col">İşlem adımları</th><th scope="col">İşlem kimliği</th></tr></thead><tbody>
    ${result.events.map((event) => `<tr><td>${escapeHtml(event.occurred_at)}</td>
      <td>${escapeHtml(event.app_version)} · ${escapeHtml(event.stage)}</td>
      <td>${escapeHtml(event.error_code)} · ${escapeHtml(event.error_type)}</td>
      <td>${(event.steps || []).map((step) => escapeHtml(step)).join(" → ")}</td>
      <td>${escapeHtml(event.operation_id)}</td></tr>`).join("")}</tbody></table></div>`
    : '<p class="muted">Henüz teknik hata kaydı yok.</p>'}`;
}

/* ---------- Yenilikler (105) ---------- */

async function startWhatsNewTour(tour, newsDialog) {
  newsDialog.close();
  const menu = document.getElementById("tools-menu");
  const menuButton = document.getElementById("tools-menu-button");
  const panel = document.createElement("aside");
  panel.id = "whats-new-tour-panel";
  panel.className = "whats-new-tour-panel";
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Yeni araçların kısa tanıtımı");
  document.body.append(panel);
  let stepIndex = 0;
  let highlighted = null;
  const clearHighlight = () => {
    highlighted?.classList.remove("easy-guide-target");
    highlighted = null;
  };
  const closeMenu = () => {
    if (menu && !menu.hidden) {
      menu.hidden = true;
      menuButton?.setAttribute("aria-expanded", "false");
    }
    const flyout = document.querySelector(".easy-tool-flyout");
    if (flyout) flyout.hidden = true;
  };
  const closeTour = () => {
    clearHighlight();
    panel.remove();
    document.removeEventListener("keydown", handleEscape, true);
  };
  const handleEscape = (event) => {
    if (event.key === "Escape") closeTour();
  };
  document.addEventListener("keydown", handleEscape, true);

  const render = async () => {
    clearHighlight();
    const step = tour[stepIndex];
    let target = null;
    let note = "";
    if (step.action === "tool-search") {
      if (menu?.hidden) menuButton?.click();
      const search = document.getElementById("easy-tools-search");
      if (!search) throw new Error("Araç araması açılamadı.");
      search.value = step.query;
      search.dispatchEvent(new Event("input", { bubbles: true }));
      target = [...menu.querySelectorAll(".easy-search-result .easy-search-pin")]
        .find((button) => button.textContent.trim() === "Yerini göster");
      if (!target) throw new Error("Arama sonucu için “Yerini göster” bulunamadı.");
    } else if (step.action === "view-control" && step.view === "attendance"
        && step.target === "undo-attendance") {
      closeMenu();
      if (state.scheduleDirty || state.attendanceDirty || state.neighborDirty?.size) {
        note = "Kaydedilmemiş taslak açık. Bu adım taslağı değiştirmez; puantaj ekranına geçmek için önce taslağı kaydedin.";
      } else {
        if (state.view !== "attendance") await switchView("attendance");
        target = document.getElementById("undo-attendance");
      }
    } else {
      throw new Error("Bu yenilik turu adımı desteklenmiyor.");
    }
    if (target) {
      highlighted = target;
      target.scrollIntoView({ block: "center", inline: "nearest" });
      target.classList.add("easy-guide-target");
      target.focus({ preventScroll: true });
    }
    panel.replaceChildren();
    const heading = document.createElement("h3");
    heading.textContent = step.title;
    const description = document.createElement("p");
    description.textContent = note || step.description;
    const progress = document.createElement("small");
    progress.textContent = `${stepIndex + 1}/${tour.length} · Yalnız bu sürümde değişen araçlar`;
    const actions = document.createElement("div");
    actions.className = "whats-new-tour-actions";
    if (stepIndex < tour.length - 1) {
      const next = document.createElement("button");
      next.type = "button";
      next.className = "button button-primary";
      next.textContent = "Sonraki yenilik";
      next.addEventListener("click", () => {
        stepIndex += 1;
        render().catch((error) => { closeTour(); toast(error.message, true); });
      });
      actions.append(next);
    }
    const close = document.createElement("button");
    close.type = "button";
    close.className = "button button-light";
    close.dataset.whatsNewTourClose = "true";
    close.textContent = stepIndex === tour.length - 1 ? "Turu bitir" : "Turu kapat";
    close.addEventListener("click", closeTour);
    actions.append(close);
    panel.append(heading, description, progress, actions);
  };
  await render();
}

/* ---------- 3.10 özelliklerinin yeri: Yenilikler ve rehberdeki “Aç” bağlantıları ---------- */

function featureRingCombo() {
  try {
    const action = TT_ACTIONS.find((item) => item.id === "open-ring");
    return (action && ttEffectiveCombo(action)) || "Alt+H";
  } catch {
    return "Alt+H";
  }
}

function featureSpotlight(selector, message) {
  const target = document.querySelector(selector);
  if (!target || !target.getClientRects().length) throw new Error("Bu alan şu anda ekranda değil.");
  target.scrollIntoView({ block: "nearest", inline: "nearest" });
  target.classList.add("easy-guide-target");
  setTimeout(() => target.classList.remove("easy-guide-target"), 5000);
  (target.matches("button, a, input, select, textarea") ? target : target.querySelector("button"))?.focus({ preventScroll: true });
  if (message) toast(message);
}

// Each new feature points to the place where it is used; one list serves Yenilikler, the guide and tests.
const FEATURE_SPOTS = [
  { key: "widget", match: /widget/i, title: "Masaüstü widget’ı", label: "Bugünün özetini aç",
    help: "Bugünün özeti › Masaüstü widget’ını aç günün sayılarını küçük, üstte kalan bir pencerede gösterir. Ayarlar › Genel › Bugünün özeti ve widget’tan da açılır.",
    open: () => openDashboard() },
  { key: "cards", match: /kart(lar|ı) düzenle|özet kart|bugünün özeti/i, title: "Bugünün özeti kartları", label: "Bugünün özetini aç",
    help: "Kartları düzenle ile özet kartlarını gösterin, gizleyin ve sıralayın.", open: () => openDashboard() },
  { key: "ring", match: /halka/i, title: "Kısayol halkası", label: "Halka ayarlarını aç",
    help: "Açma, boyut kaydırıcısı, yüzen düğme ve halkadaki araçlar tek pencerede: Kısayol halkasını düzenle.",
    open: () => window.easyMenu?.openRingEditor() },
  { key: "ring-key", match: /Alt\+H/, title: "Halkayı klavyeden açın", label: "Klavye kısayollarını aç",
    help: () => `Halkayı ${featureRingCombo()} ile açıp kapatın. Tuşu Klavye kısayolları ve ipuçları’ndan değiştirebilirsiniz.`,
    open: () => ttOpenShortcuts() },
  { key: "ribbon", match: /sağ tık/i, title: "Şeritte sağ tık", label: "Menü şeridini göster",
    help: "Üst menü şeridine veya sayfa şeridine sağ tıklayın (dokunmatikte uzun basın, klavyede Shift+F10): gizle/göster, başlık ekle, sırala, yeniden adlandır.",
    open: () => featureSpotlight(".main-nav", "Menü şeridine sağ tıklayarak düzenleyin.") },
  { key: "hover", match: /tüm araçlar/i, title: "Tüm araçlar", label: "Tüm araçları aç",
    help: "Fareyi bir başlığın üzerinde tutunca alt menü tıklamadan açılır; Ctrl+K araç arar.",
    open: () => {
      const button = document.getElementById("tools-menu-button");
      if (button && document.getElementById("tools-menu")?.hidden) button.click();
      button?.focus();
    } },
  { key: "theme", match: /tema|kurum|logo|filigran|görünüm/i, title: "Temalar ve çalışma alanı kimliği", label: "Renk ve görünümü aç",
    help: "Tema, vurgu rengi, logo, filigran ve kişisel arka plan Renk ve görünüm’de bu cihazda saklanır; kurum adı tüm cihazlarda ve belgelerde ortaktır.",
    open: () => (window.easyHubs?.openAppearance ? window.easyHubs.openAppearance() : openAppearance()) },
  { key: "docs", match: /belgeler ve şablonlar|tutanak|şablon/i, title: "Belgeler ve şablonlar", label: "Belgeler ve şablonları aç",
    help: "Tutanak ve belgeler, belge ve form bilgileri, çıktı izleri ve tablo şablonları tek sayfada.",
    open: () => (window.easyHubs?.openDocuments ? window.easyHubs.openDocuments() : switchView("templates")) },
  { key: "android", match: /android|apk|telefon/i, title: "Telefon ve Android", label: "Telefondan görüntülemeyi aç",
    help: "Yönetici mobil uygulaması ve Android ana ekran widget’ı bu bilgisayardaki sunucuya bağlanır. Bağlantıyı Telefondan görüntüleme aracından yönetin; Android uygulamasını GitHub sürüm sayfasındaki VardiyaPuantaj-Android.apk dosyasından kurun.",
    open: () => openPhoneView() },
];

function featureSpotHelp(spot) {
  return typeof spot.help === "function" ? spot.help() : spot.help;
}

function featureSpotsFor(text, limit = 2) {
  const found = [];
  for (const spot of FEATURE_SPOTS) {
    if (spot.match.test(text) && !found.some((item) => item.label === spot.label)) found.push(spot);
    if (found.length >= limit) break;
  }
  return found;
}

function featureSpotButton(spot, dialog) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "button button-light feature-spot-open";
  button.dataset.featureSpot = spot.key;
  button.textContent = spot.label;
  button.title = featureSpotHelp(spot);
  button.addEventListener("click", async () => {
    if (dialog?.open) dialog.close();
    try {
      await spot.open();
    } catch (error) {
      toast(error?.message || String(error), true);
    }
  });
  return button;
}

function releaseAtLeast(version, minimum) {
  const parts = (value) => String(value).split(".").map((part) => Number.parseInt(part, 10) || 0);
  const [a, b] = [parts(version), parts(minimum)];
  for (let index = 0; index < Math.max(a.length, b.length); index += 1) {
    if ((a[index] || 0) !== (b[index] || 0)) return (a[index] || 0) > (b[index] || 0);
  }
  return true;
}

async function openWhatsNew(markSeen = true) {
  const data = await request("/api/whats-new");
  const dialog = extrasDialog("whats-new-dialog", "Yenilikler", `Sürüm ${data.version}`);
  const body = dialog.querySelector(".extras-body");
  body.innerHTML = data.items.map((release) =>
    `<h3 class="extras-subtitle">Sürüm ${escapeHtml(release.version)}</h3><ul class="whats-new-list" data-release="${escapeHtml(release.version)}">${release.items.map((item) => `<li><span>${escapeHtml(item)}</span></li>`).join("")}</ul>`).join("");
  body.querySelectorAll(".whats-new-list").forEach((list, index) => {
    const release = data.items[index];
    if (!releaseAtLeast(release.version, "3.10.0")) return;
    list.querySelectorAll(":scope > li").forEach((node, itemIndex) => {
      const spots = featureSpotsFor(release.items[itemIndex]);
      if (!spots.length) return;
      const actions = document.createElement("span");
      actions.className = "whats-new-spots";
      actions.append(...spots.map((spot) => featureSpotButton(spot, dialog)));
      node.append(actions);
    });
  });
  const currentRelease = data.items.find((release) => release.version === data.version);
  if (Array.isArray(currentRelease?.tour) && currentRelease.tour.length) {
    const start = document.createElement("button");
    start.type = "button";
    start.className = "button button-primary";
    start.dataset.whatsNewTourStart = "true";
    start.textContent = "Değişen araçları yerinde göster";
    start.addEventListener("click", () => startWhatsNewTour(currentRelease.tour, dialog)
      .catch((error) => toast(error.message, true)));
    body.append(start);
  }
  showExtras(dialog);
  if (markSeen && data.unseen) request("/api/whats-new/seen", { method: "POST", body: "{}" }).catch(() => {});
}

async function startupWhatsNew() {
  try {
    const data = await request("/api/whats-new");
    if (data.unseen && !document.querySelector("dialog[open]")) await openWhatsNew(true);
  } catch (error) { /* sessizce geç */ }
}

/* ---------- Taslak kurtarma (24) ---------- */

function draftKey(kind) {
  const month = kind === "schedule" ? state.scheduleMonth : state.attendanceMonth;
  return `vp-draft:${kind}:${month}`;
}

function writeDraft(kind) {
  clearTimeout(features.draftTimers[kind]);
  features.draftTimers[kind] = setTimeout(() => {
    try {
      const data = kind === "schedule" ? state.schedule : state.attendance;
      if (!data) return;
      localStorage.setItem(draftKey(kind), JSON.stringify({
        at: new Date().toISOString(), revision: data.revision || "", snapshot: editSnapshot(kind),
      }));
    } catch (error) { /* depolama dolu olabilir */ }
  }, 600);
}

function clearDraft(kind) {
  clearTimeout(features.draftTimers[kind]);
  try { localStorage.removeItem(draftKey(kind)); } catch (error) { /* yok say */ }
}

function offerDraft(kind) {
  let draft;
  try { draft = JSON.parse(localStorage.getItem(draftKey(kind)) || "null"); } catch (error) { draft = null; }
  if (!draft?.snapshot) return;
  const current = editSnapshot(kind);
  if (JSON.stringify(current) === JSON.stringify(draft.snapshot)) { clearDraft(kind); return; }
  const data = kind === "schedule" ? state.schedule : state.attendance;
  const stale = draft.revision && data?.revision && draft.revision !== data.revision;
  const label = kind === "schedule" ? "vardiya listesi" : "puantaj";
  const when = new Date(draft.at).toLocaleString("tr-TR");
  const dialog = extrasDialog(`draft-${kind}-dialog`, "Kaydedilmemiş taslak bulundu",
    `${label} · ${when}`);
  dialog.querySelector(".extras-body").innerHTML = `
    <p>Bu ay için kaydedilmeden kalmış değişiklikler var (uygulama beklenmedik kapanmış olabilir).</p>
    ${stale ? '<p class="health-warning">Dikkat: taslaktan sonra bu ay başka bir yerden kaydedilmiş. Geri yüklerseniz o değişikliklerin üzerine yazılabilir.</p>' : ""}
    <div class="dialog-footer"><button class="button button-light" type="button" data-draft="discard">Taslağı sil</button>
    <button class="button button-primary" type="button" data-draft="restore">Taslağı geri yükle</button></div>`;
  dialog.querySelector('[data-draft="discard"]').addEventListener("click", () => { clearDraft(kind); dialog.close(); });
  dialog.querySelector('[data-draft="restore"]').addEventListener("click", () => {
    const history = state.editHistory[kind];
    history.undo.push(editSnapshot(kind));
    applyEditSnapshot(kind, draft.snapshot);
    history.lastSnapshot = editSnapshot(kind);
    updateEditHistoryControls(kind);
    dialog.close();
    toast("Taslak geri yüklendi. Kalıcı olması için Kaydet'e basın.");
  });
  showExtras(dialog);
}

function installDrafts() {
  const wrapDirty = (name, kind) => {
    const original = window[name];
    if (typeof original !== "function") return;
    window[name] = function wrappedDirty(dirty = true, ...rest) {
      const result = original.call(this, dirty, ...rest);
      if (dirty) writeDraft(kind); else if (!features.loading[kind]) clearDraft(kind);
      return result;
    };
  };
  const wrapLoad = (name, kind) => {
    const original = window[name];
    if (typeof original !== "function") return;
    window[name] = async function wrappedLoad(...args) {
      features.loading[kind] = true;
      try {
        const result = await original.apply(this, args);
        setTimeout(() => offerDraft(kind), 0);
        return result;
      } finally {
        features.loading[kind] = false;
      }
    };
  };
  wrapDirty("setScheduleDirty", "schedule");
  wrapDirty("setAttendanceDirty", "attendance");
  wrapLoad("loadSchedule", "schedule");
  wrapLoad("loadAttendance", "attendance");
}

function startFeatures() {
  installDrafts();
  setTimeout(() => { startupHealth(); startupWhatsNew(); }, 1500);
}

EXTRAS_MENU.push(
  ["-"],
  ["Uygulama bilgisi", openAppInfo],
  ["Veri sağlığı ve onarım", openHealth],
  ["Teknik hata kayıtları", openTechnicalErrors],
  ["Yenilikler", () => openWhatsNew(true)],
);

startFeatures();
