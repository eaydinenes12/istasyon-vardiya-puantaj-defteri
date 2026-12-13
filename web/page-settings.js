"use strict";

(() => {
  // App-wide preferences live in Ayarlar › Genel; a page lists them only when they are that page's own subject.
  const shared = ["appearance", "menu", "ring", "shortcuts"];
  const pageTools = {
    schedule: ["quick", "shifts", "sections", "staffing", "rest", "holidays", "planning", "warnings", "schedule-print"],
    attendance: ["overtime", "compliance", "holidays", "attendance-print"],
    archive: ["backups", "mirror", "actor", "transfer"],
    templates: ["templates", "library", "forms", "print", "schedule-print", "attendance-print"],
    "hub-personel": ["planning", "sections", "forms"],
    "hub-vardiya-planlama": ["shifts", "quick", "sections", "staffing", "rest", "holidays", "planning", "warnings"],
    "hub-puantaj-ve-bordro": ["overtime", "compliance", "holidays", "attendance-print"],
    "hub-raporlar-ve-ciktilar": ["forms", "print", "schedule-print", "attendance-print"],
    "hub-tablo-ve-gorunum": ["appearance", "quick", "shifts", "workspaces", "schedule-print", "attendance-print"],
    "hub-yedekleme-ve-veri": ["backups", "mirror", "actor", "transfer"],
    "hub-yonetim-ve-kontroller": ["compliance", "planning", "warnings", "users", "permissions", "branches", "phone"],
    "hub-yardim-ve-guncelleme": ["shortcuts"],
    "hub-kisayollar": ["menu", "ring", "shortcuts"],
    "hub-diger-araclar": ["forms", "print", "transfer"],
    settings: ["appearance", "menu", "ring", "shortcuts", "widget", "workspaces", "transfer"],
  };
  const labels = { schedule: "Vardiya", attendance: "Puantaj", archive: "Arşiv", templates: "Belgeler ve şablonlar", settings: "Genel" };
  const runTool = (prefix) => {
    const item = EXTRAS_MENU.find(([label]) => label.startsWith(prefix));
    if (!item) throw new Error(`${prefix} ayarı bulunamadı. Uygulamayı yenileyip tekrar deneyin.`);
    return item[1]();
  };
  const tools = {
    appearance: { title: "Renk ve görünüm", description: "Tema, vurgu rengi, yazı boyutu ve okunabilirlik. Tüm uygulama için bu bilgisayarda saklanır.", dialogs: ["appearance-dialog"], open: () => openAppearance(), immediate: true },
    menu: { title: "Menü şeridi", description: "Sayfaların sırası, görünürlüğü ve adları. Mevcut kısayollarınız korunur.", dialogs: ["easy-menu-dialog"], open: () => easyMenu.openEditor(), writes: ["/api/ui-settings"] },
    ring: { title: "Kısayol halkası", description: "Halkayı açma, boyut kaydırıcısı, sürüklenebilir yüzen düğme ve halkadaki araçlar tek yerde. Klavyeden Alt+H ile açılır; tuş Klavye kısayollarından değiştirilebilir.", dialogs: ["easy-ring-dialog"], open: () => easyMenu.openRingEditor(), writes: ["/api/ui-settings"] },
    shortcuts: { title: "Klavye ve ipuçları", description: "Kişisel kısayollar ve kullanım ipuçları.", dialogs: ["shortcuts-dialog"], open: () => ttOpenShortcuts(), writes: ["/api/ui-settings"] },
    widget: { title: "Bugünün özeti ve widget", description: "Özet kartlarını düzenleyin ve masaüstü widget’ını açın. Android ana ekran widget’ı yönetici mobil uygulamasıyla gelir.", dialogs: ["dashboard-dialog"], open: () => openDashboard() },
    workspaces: { title: "Çalışma düzenleri", description: "Mevcut çalışma düzenlerini ve başlangıç tercihlerini yönetin.", dialogs: ["easy-workspaces"], open: () => runTool("Çalışma düzenleri"), writes: ["/api/ui-settings"] },
    quick: { title: "Hızlı giriş ayarları", description: "Hızlı girişler, Vardiya tablosu tuşları, giriş renkleri ve tablonun ekran görünümü. Her bölüm kendi düğmesiyle kaydedilir; puantaj kodları ayrı kalır.", dialogs: ["quick-entry-settings-dialog"], open: () => {
      if (!accessCan("schedule.write")) throw new Error("Hızlı giriş ayarları için vardiya düzenleme yetkisi gerekir.");
      openQuickEntrySettings();
    }, writes: ["/api/quick-entries", "/api/workbook-settings", "/api/ui-settings"], dirty: () => quickEntrySettingsDirty() },
    shifts: { title: "Vardiya türleri ve renkleri", description: "Saat aralığına göre vardiya türleri, renkleri ve Vardiya tablosu tuşları.", dialogs: ["shift-types-dialog"], open: () => ttOpenShiftTypes(), writes: ["/api/ui-settings", "/api/quick-entries"], dirty: () => ttShiftTypesDirty() },
    sections: { title: "Bölümler", description: "Vardiya ve personel işlemlerinde kullanılan bölüm adları.", dialogs: ["sections-dialog"], open: () => openSectionsDialog(), writes: ["/api/sections"] },
    staffing: { title: "Saatlik personel ihtiyacı", description: "Plan kontrolünde kullanılan bölüm ve saat aralığı ihtiyaçları.", dialogs: ["staffing-windows-dialog"], open: () => openStaffingWindows(), writes: ["/api/staffing-windows"] },
    rest: { title: "Vardiya kontrolü", description: "Vardiyalar arasındaki asgari dinlenme süresi. Değiştirildiğinde kaydedilir.", nodes: ["#schedule-min-rest-hours"], open: () => mountRest(), writes: ["/api/schedule-validation-settings"] },
    holidays: { title: "Tatil takvimi", description: "Hesaplarda kullanılan resmî tatiller ve özel günler.", dialogs: ["holidays-dialog"], open: () => openHolidays(), writes: ["/api/holidays"] },
    planning: { title: "Yetkinlik ve izin kuralları", description: "Bölüm yetkinlik ihtiyaçları ve günlük izin sınırı. Personel kayıtları ayrı tutulur.", dialogs: ["planning-rules-dialog"], open: () => openPlanningRules(), writes: ["/api/planning-settings"] },
    compliance: { title: "Yasal uyum kontrolleri", description: "Mevcut dinlenme, gece ve denkleştirme uyarı sınırları.", dialogs: ["compliance-dialog"], open: () => openCompliance(), writes: ["/api/compliance-settings"] },
    warnings: { title: "Uyarı kuralları", description: "Gösterilecek uyarılar ve önem düzeyleri.", dialogs: ["warning-rules"], open: () => openWarningRules(), writes: ["/api/warning-rules"] },
    overtime: { title: "Fazla mesai ve mola", description: "Yürürlük ayı ile uygulanır; önceki aylar korunur. Kaydedilmemiş puantaj varsa önce onu tamamlayın.", nodes: [".overtime-rule"], open: () => mountOvertime(), writes: ["/api/overtime-settings/transition"] },
    forms: { title: "Belge ve form bilgileri", description: "Belge şablonlarını önizleyerek ekleyin ve güncelleyin; ortak başlıklar, imzalar ve form tercihleri.", dialogs: ["form-settings-dialog"], open: () => openFormSettings(), writes: ["/api/forms"], dirty: () => window.formSettingsDirty?.() },
    print: { title: "Yazdırma ve çıktı", description: "Kâğıt, yön, kapsam ve çıktı seçenekleri. Aynı çıktı sihirbazıdır.", dialogs: ["print-wizard"], open: () => openPrintWizard(), writes: ["/api/ui-settings"] },
    "schedule-print": { title: "Vardiya sayfa yapısı", description: "Açık dönemin vardiya çıktısı için kâğıt, kenar boşluğu ve ölçek.", dialogs: ["page-setup-dialog"], open: () => fxOpenPageSetup("schedule"), writes: ["/api/workbook-settings"] },
    "attendance-print": { title: "Puantaj sayfa yapısı", description: "Açık dönemin puantaj çıktısı için kâğıt, kenar boşluğu ve ölçek.", dialogs: ["page-setup-dialog"], open: () => fxOpenPageSetup("attendance"), writes: ["/api/workbook-settings"] },
    backups: { title: "Yedek saklama", description: "Otomatik yedeklerin sayısı. Eski yedekleri silecek değişiklik mevcut onay adımını kullanır.", nodes: ["#backup-retention-form"], open: async () => { await loadBackups(); moveNode("#backup-retention-form"); }, writes: ["/api/backup-settings"] },
    mirror: { title: "Yedeklerin ikinci kopyası", description: "Mevcut ikinci kopya konumu; bu ayar tek başına bir internet yayını açmaz.", nodes: ["#backup-mirror-form"], open: async () => { await installBackupMirror(); moveNode("#backup-mirror-form"); }, writes: ["/api/backup-mirror"] },
    actor: { title: "Kaydı yapan adı", description: "Bu bilgisayarda sonraki değişikliklerin geçmişinde kullanılan ad.", nodes: ["#user-name-form"], open: async () => { await loadHistory(); moveNode("#user-name-form"); }, writes: ["/api/user-settings"] },
    templates: { title: "Tablo şablonları", description: "Mevcut şablonları yükleyin veya aynı sayfanın üzerinde düzenleyin. Personel ve vardiya kayıtları değişmez.", nodes: [".template-cards"], open: async () => { await loadTableTemplates(); moveNode(".template-cards"); }, writes: ["/api/template", "/api/table-templates", "/api/workbook-settings", "/api/sheet-settings"] },
    library: { title: "Şablon kitaplığı", description: "Kayıtlı şablonları ve mevcut kitaplık tercihlerini yönetin.", dialogs: ["template-library-dialog"], open: () => ttOpenLibrary(), writes: ["/api/template-library", "/api/ui-settings"] },
    transfer: { title: "Ayarları aktar", description: "Mevcut ayarları dışa veya içe aktarın; personel verisi bu işlemden ayrı tutulur.", dialogs: ["settings-transfer-dialog"], open: () => openSettingsTransfer(), writes: ["/api/settings-import"] },
    users: { title: "Kullanıcılar", description: "Mevcut hesap ve rol yönetimi. Yönetici yetkisi gerekir.", dialogs: ["users-dialog"], open: () => openUsers(), admin: true, writes: ["/api/users"] },
    permissions: { title: "Özel yetkiler", description: "Mevcut kullanıcıların izinleri. Yönetici yetkisi gerekir.", dialogs: ["access-permissions"], open: () => runTool("Özel yetkiler"), admin: true, writes: ["/api/access/permissions"] },
    branches: { title: "Şubeler", description: "Kayıtlı şube konumları. Şube değiştirme ayrı bir uygulama işlemidir.", dialogs: ["branches-dialog"], open: () => openBranches(), admin: true, writes: ["/api/branches"] },
    phone: { title: "Telefon erişimi", description: "Mevcut telefon erişim ayarları. Yeni bir dış ağ yayını kendiliğinden başlatılmaz.", dialogs: ["phone-view-dialog"], open: () => openPhoneView(), admin: true, writes: ["/api/phone-view"] },
  };
  const pages = new Map();
  const homes = new Map();
  const nativeShow = HTMLDialogElement.prototype.show;
  let previousShowModal;
  let workspace, active = null, changing = false, templateContext = null;
  let centralPage = "settings";

  function button(text, action, className = "button button-light") {
    const node = document.createElement("button");
    node.type = "button";
    node.className = className;
    node.textContent = text;
    node.addEventListener("click", () => Promise.resolve().then(action).catch(report));
    return node;
  }

  function report(error) {
    const text = error.message || "Ayar açılamadı. Yeniden deneyin.";
    if (workspace) {
      workspace.querySelector(".settings-status").textContent = text;
      workspace.querySelector(".settings-status").classList.add("is-error");
    }
    toast(text, true);
  }

  function slot() { return workspace.querySelector(".settings-tool-slot"); }

  function remember(node) {
    if (!homes.has(node)) {
      const anchor = document.createComment("page-settings-home");
      node.before(anchor);
      homes.set(node, anchor);
    }
    slot().append(node);
  }

  function moveNode(selector) {
    const node = document.querySelector(selector);
    if (!node) throw new Error("Ayar formu yüklenemedi. Uygulamayı yenileyin.");
    remember(node);
    node.querySelector("input, select, button")?.focus({ preventScroll: true });
  }

  function mountRest() {
    const input = document.getElementById("schedule-min-rest-hours");
    if (!input) throw new Error("Vardiya kontrol ayarı bulunamadı.");
    remember(input.closest("label"));
  }

  async function mountOvertime() {
    const result = await request(`/api/attendance?month=${encodeURIComponent(state.attendanceMonth)}`);
    renderOvertimeSettings(result.overtime_settings);
    moveNode(".overtime-rule");
    document.getElementById("overtime-effective-month").value = state.attendanceMonth;
  }

  function fingerprint() {
    return JSON.stringify([...slot().querySelectorAll("input:not([type=search]):not([type=file]),select,textarea,[data-menu-id],[data-ring-slot]")]
      .map((node) => [node.id, node.name, node.dataset.menuId, node.dataset.ringSlot, node.value, node.checked]));
  }

  function dirty() {
    if (!active || active.tool.immediate) return false;
    if (active.tool.dirty) return Boolean(active.tool.dirty());
    return active.version !== active.savedVersion && fingerprint() !== active.baseline;
  }

  function pending() {
    return active && active.pending > 0;
  }

  function mayDiscard() {
    if (changing || pending()) {
      toast("Ayar işlemi tamamlanınca devam edin.", true);
      return false;
    }
    return !dirty() || window.confirm("Kaydedilmemiş ayar değişikliklerinden vazgeçilsin mi?");
  }

  function restoreNodes() {
    for (const [node, anchor] of homes) {
      node.classList.remove("settings-embedded");
      if (anchor.isConnected) anchor.replaceWith(node);
      else document.body.append(node);
    }
    homes.clear();
  }

  function closeTool() {
    const dialog = active?.dialog;
    if (dialog?.open && !dialog.dispatchEvent(new Event("cancel", { cancelable: true }))) return false;
    active = null;
    if (dialog?.open) dialog.close();
    restoreNodes();
    slot().replaceChildren();
    slot().inert = false;
    return true;
  }

  function closeWorkspace({ force = false } = {}) {
    if (!workspace || workspace.hidden) return true;
    if (!force && !mayDiscard()) return false;
    const page = workspace.closest(".view");
    if (!closeTool()) return false;
    workspace.hidden = true;
    page?.classList.remove("page-settings-open");
    document.querySelectorAll("[data-page-settings]").forEach((node) => node.setAttribute("aria-expanded", "false"));
    return true;
  }

  function renderChoices(view) {
    const page = pages.get(view);
    workspace.querySelector("h2").textContent = `${page.label} ayarları`;
    workspace.dataset.settingsPage = view;
    const nav = workspace.querySelector(".settings-tool-list");
    nav.replaceChildren();
    const group = document.createElement("div");
    group.className = "settings-tool-group";
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", view === "settings" ? "Tüm uygulama ayarları" : `${page.label} sayfasının ayarları`);
    for (const key of page.tools) {
      const node = button(tools[key].title, () => selectTool(key));
      node.dataset.settingsTool = key;
      node.setAttribute("aria-pressed", "false");
      group.append(node);
    }
    nav.append(group);
    const missing = shared.filter((key) => !page.tools.includes(key));
    if (view !== "settings" && missing.length) {
      const hint = document.createElement("p");
      hint.className = "settings-general-hint";
      hint.append(`Tüm uygulamayı etkileyen ayarlar (${missing.map((key) => tools[key].title).join(" · ")}) Ayarlar › Genel bölümündedir.`);
      const general = button("Genel ayarlar", openGeneral, "button button-light");
      general.dataset.settingsGeneral = "";
      hint.append(general);
      nav.append(hint);
    }
  }

  async function openGeneral() {
    if (workspace.dataset.central === "true") return openPage("settings", true);
    if (!mayDiscard()) return false;
    centralPage = "settings";
    closeWorkspace({ force: true });
    return switchView("settings");
  }

  async function selectTool(key) {
    if (changing || (active?.key === key && active.ready)) return;
    if (!mayDiscard() || !closeTool()) return;
    const tool = tools[key];
    if (!tool) throw new Error("Ayar bölümü bulunamadı.");
    active = { key, tool, version: 0, savedVersion: 0, pending: 0, baseline: "", ready: false };
    const current = active;
    changing = true;
    workspace.querySelector(".settings-description").textContent = tool.description;
    const status = workspace.querySelector(".settings-status");
    status.classList.remove("is-error");
    status.textContent = "Yükleniyor…";
    workspace.querySelectorAll("[data-settings-tool]").forEach((node) => node.setAttribute("aria-pressed", String(node.dataset.settingsTool === key)));
    try {
      if (tool.admin && !accessCanAdmin()) throw new Error("Bu ayarı değiştirmek için yönetici yetkisi gerekir.");
      for (const id of tool.dialogs || []) {
        if (document.getElementById(id)?.open) throw new Error("Bu ayar başka bir araçta açık. Taslağınızı korumak için önce açık aracı tamamlayın.");
      }
      await tool.open();
      if (!slot().childElementCount) throw new Error("Ayar formu bu sayfada açılamadı. Yeniden deneyin.");
      current.baseline = fingerprint();
      current.ready = true;
      status.textContent = tool.immediate ? "Seçimler anında uygulanır." : "Mevcut formun Kaydet / Uygula düğmesini kullanın.";
    } catch (error) {
      report(error);
    } finally {
      changing = false;
    }
  }

  async function openPage(view, central = false, key = null) {
    if (!pages.has(view)) throw new Error("Sayfa ayarları bulunamadı.");
    if (view === "settings") central = true;
    if (!mayDiscard() || !closeTool()) return false;
    workspace.closest(".view")?.classList.remove("page-settings-open");
    const page = pages.get(view);
    const host = central ? document.getElementById("settings-center-content") : page.host;
    host.append(workspace);
    workspace.hidden = false;
    workspace.dataset.central = String(central);
    workspace.querySelector("[data-settings-close]").hidden = central;
    page.node.classList.toggle("page-settings-open", !central);
    renderChoices(view);
    if (central) {
      centralPage = view;
      document.getElementById("settings-page-select").value = view;
      document.querySelectorAll("[data-settings-page-choice]").forEach((node) =>
        node.setAttribute("aria-current", String(node.dataset.settingsPageChoice === view)));
    } else {
      page.trigger.setAttribute("aria-expanded", "true");
    }
    if (!page.tools.length) {
      workspace.querySelector(".settings-description").textContent = "Bu sayfanın kendine ait bir ayarı yok.";
      workspace.querySelector(".settings-status").textContent = "";
    } else await selectTool(key && page.tools.includes(key) ? key : page.tools[0]);
    workspace.querySelector("h2").focus({ preventScroll: true });
    const top = workspace.getBoundingClientRect().top;
    if (top < 0 || top > innerHeight - 160) workspace.scrollIntoView({ block: "start" });
    return true;
  }

  function settingsAwareShowModal(...args) {
    if (!active?.tool.dialogs?.includes(this.id) || workspace.hidden || templateContext) {
      return previousShowModal.apply(this, args);
    }
    if (this.open) return undefined;
    remember(this);
    this.classList.add("settings-embedded");
    active.dialog = this;
    const current = active;
    this.addEventListener("close", () => {
      if (active !== current || this.open) return;
      active = null;
      restoreNodes();
      slot().replaceChildren();
      workspace.querySelector(".settings-status").textContent = "Bölüm kapatıldı. Başka bir ayar seçebilirsiniz.";
      workspace.querySelector(`[data-settings-tool="${current.key}"]`)?.focus({ preventScroll: true });
    }, { once: true });
    nativeShow.call(this);
    return undefined;
  }

  function initialize() {
    previousShowModal = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = settingsAwareShowModal;
    workspace = document.createElement("section");
    workspace.id = "page-settings-workspace";
    workspace.className = "page-settings-workspace";
    workspace.hidden = true;
    workspace.setAttribute("aria-labelledby", "page-settings-title");
    workspace.innerHTML = `<header class="settings-workspace-heading"><h2 id="page-settings-title" tabindex="-1"></h2></header>
      <nav class="settings-tool-list" aria-label="Ayar bölümleri"></nav>
      <p class="settings-description"></p><p class="settings-status" role="status" aria-live="polite"></p>
      <div class="settings-tool-slot"></div>`;
    const close = button("Sayfaya dön", () => {
      const trigger = pages.get(workspace.dataset.settingsPage)?.trigger;
      if (closeWorkspace()) trigger?.focus({ preventScroll: true });
    });
    close.dataset.settingsClose = "";
    workspace.querySelector("header").append(close);
    document.body.append(workspace);
    const pageList = document.querySelector(".settings-page-list");
    const select = document.getElementById("settings-page-select");
    for (const node of document.querySelectorAll("main > .view")) {
      const view = node.id.replace(/-view$/, "");
      const label = labels[view] || node.querySelector("h1")?.textContent.trim() || view;
      const specific = pageTools[view] || [];
      const page = { view, node, label, tools: [...specific] };
      pages.set(view, page);
      const choice = button(label, async () => { await openPage(view, true); });
      choice.dataset.settingsPageChoice = view;
      pageList.append(choice);
      select.add(new Option(label, view));
      if (view === "settings") continue;
      const host = document.createElement("div");
      host.className = "page-settings-host";
      const header = node.querySelector(".easy-hub-header");
      const strip = node.querySelector(".control-strip");
      if (header) header.after(host);
      else (strip || node.firstElementChild).after(host);
      const trigger = button("Sayfa ayarları", () => {
        if (workspace.parentElement === host && !workspace.hidden) return closeWorkspace();
        return openPage(view);
      }, "button button-light page-settings-trigger");
      trigger.dataset.pageSettings = view;
      trigger.setAttribute("aria-label", `${label} sayfa ayarları`);
      trigger.setAttribute("aria-expanded", "false");
      trigger.setAttribute("aria-controls", workspace.id);
      const actions = node.querySelector(".easy-hub-header-actions");
      if (actions) actions.prepend(trigger);
      else if (strip && (view === "schedule" || view === "attendance")) {
        // The table pages keep their existing layout: the trigger lives in the ribbon, beside its hide toggle.
        strip.insertBefore(trigger, strip.querySelector(":scope > .easy-ribbon-toggle"));
      } else {
        const bar = document.createElement("div");
        bar.className = "page-settings-access";
        bar.append(trigger);
        host.before(bar);
      }
      Object.assign(page, { host, trigger });
    }
    select.addEventListener("change", async () => {
      if (!await openPage(select.value, true)) select.value = centralPage;
    });
    const track = (event) => {
      if (!active || !slot().contains(event.target)) return;
      if (event.target.matches?.("[type=search]")) return;
      ++active.version;
    };
    workspace.addEventListener("input", track, true);
    workspace.addEventListener("change", track, true);
    workspace.addEventListener("drop", track, true);
    workspace.addEventListener("click", (event) => {
      const close = event.target.closest("[data-extras-close], [data-close-dialog]");
      if (close && slot().contains(close)) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (mayDiscard()) closeTool();
        return;
      }
      track(event);
    }, true);
    workspace.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("dialog:modal")) return;
      event.preventDefault();
      event.stopPropagation();
      if (workspace.dataset.central === "true") {
        if (mayDiscard()) closeTool();
      } else closeWorkspace();
    });
    new MutationObserver(() => {
      if (active && active.version === active.savedVersion) active.baseline = fingerprint();
    }).observe(slot(), { childList: true, subtree: true });
    window.addEventListener("beforeunload", (event) => {
      if (dirty() || pending()) { event.preventDefault(); event.returnValue = ""; }
    });
    const originalRequest = request;
    request = async function settingsTrackedRequest(url, options = {}) {
      const current = active;
      const method = (options.method || "GET").toUpperCase();
      const route = String(url).split("?")[0];
      const tracked = current && !options.vpPreview && ["PUT", "POST", "DELETE"].includes(method)
        && !(route === "/api/overtime-settings/transition" && method === "POST")
        && current.tool.writes?.some((prefix) => route === prefix || route.startsWith(`${prefix}/`));
      const version = current?.version;
      if (tracked) {
        current.pending += 1;
        slot().inert = true;
      }
      try {
        const result = await originalRequest(url, options);
        if (tracked && current === active) {
          if (current.version === version) {
            current.savedVersion = version;
            current.baseline = fingerprint();
          }
          const status = workspace.querySelector(".settings-status");
          if (current.tool.dirty) {
            // The caller resets its own form after the request; read the remaining drafts once it has.
            setTimeout(() => {
              if (current !== active) return;
              status.textContent = dirty()
                ? "Kaydedildi. Bu bölümde kaydedilmemiş başka değişiklik var; onu kendi düğmesiyle kaydedin."
                : "Kaydedildi. Sayfa içi ve merkezi ayarlar aynı kaydı kullanır.";
            });
          } else if (current.version === version) {
            status.textContent = "Kaydedildi. Sayfa içi ve merkezi ayarlar aynı kaydı kullanır.";
          }
        }
        return result;
      } finally {
        if (tracked) {
          current.pending -= 1;
          if (current === active && !current.pending) slot().inert = false;
        }
      }
    };
    const originalSwitch = switchView;
    switchView = async function settingsAwareSwitch(view) {
      if (view !== state.view && !templateContext && !mayDiscard()) return false;
      const changed = await originalSwitch(view);
      if (!changed) return changed;
      if (!templateContext) {
        if (view === "settings") {
          await openPage(centralPage, true);
        } else if (!workspace.hidden && workspace.closest(".view")?.id !== `${view}-view`) {
          closeWorkspace({ force: true });
        }
        document.dispatchEvent(new CustomEvent("vp-active-view-changed", { detail: { view } }));
      }
      return changed;
    };
    window.pageSettings = {
      hasDraft: () => Boolean(active && (dirty() || pending())),
      pages: () => [...pages.values()].map(({ view, label, tools: keys }) => ({ view, label, tools: [...keys] })),
      open: openPage,
      close: closeWorkspace,
      mayRebuildDialog(dialog) {
        return active?.dialog !== dialog || (!dirty() && !pending());
      },
      openTool(dialog, key) {
        if (!workspace || workspace.hidden || active?.dialog !== dialog || !tools[key]) return false;
        selectTool(key).catch(report);
        return true;
      },
      // Table pages open their own settings panel instead of a separate window, so a setting has one editor there.
      route(key) {
        const page = pages.get(state.view);
        if (!workspace || !tools[key] || !page?.trigger || state.view.startsWith("hub-") || !page.tools.includes(key)) return false;
        if (!workspace.hidden && workspace.parentElement === page.host) selectTool(key).catch(report);
        else openPage(state.view, false, key).catch(report);
        return true;
      },
      beginTemplateEditor() {
        if (active?.key !== "templates" || workspace.hidden) return null;
        templateContext = { view: state.view, node: document.getElementById(`${state.view}-view`) };
        const context = templateContext;
        return {
          showBackground() { context.node.classList.add("active"); },
          finish() { if (templateContext === context) templateContext = null; },
        };
      },
    };
    installBackToTop();
  }

  function installBackToTop() {
    const top = button("↑", () => {
      const target = top._scrollTarget;
      if (!target?.isConnected) return;
      const root = target === document.scrollingElement;
      const context = root ? document.querySelector(".view.active") : target;
      const heading = [...(context?.querySelectorAll("h1,h2,h3,[data-page-settings]") || [])]
        .find((node) => node.getClientRects().length) || context;
      if (heading) {
        const temporary = !heading.hasAttribute("tabindex");
        if (temporary) heading.tabIndex = -1;
        heading.focus({ preventScroll: true });
        if (temporary) heading.addEventListener("blur", () => heading.removeAttribute("tabindex"), { once: true });
      }
      target.scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
    }, "page-back-top");
    top.id = "page-back-top";
    const label = document.createElement("span");
    label.textContent = "Yukarı çık";
    top.append(label);
    top.hidden = true;
    document.body.append(top);
    let lastScrolled = null, frame = 0;
    const shown = (node) => Boolean(node?.isConnected && node.getClientRects().length && !node.closest("[hidden]"));
    const scrollable = (node) => node === document.scrollingElement ||
      (shown(node) && !node.matches("textarea,select,input") && node.scrollHeight > node.clientHeight + 1
        && /auto|scroll/.test(getComputedStyle(node).overflowY));
    const update = () => {
      frame = 0;
      const modal = [...document.querySelectorAll("dialog:modal")].at(-1);
      const view = document.querySelector("main > .view.active");
      const context = modal || view;
      const root = document.scrollingElement;
      let target = lastScrolled;
      if (!scrollable(target) || (modal ? !modal.contains(target) : target !== root && !view?.contains(target))) target = null;
      if (!target) {
        for (let node = document.activeElement; node && node !== document.body; node = node.parentElement) {
          if ((modal ? modal.contains(node) : view?.contains(node)) && scrollable(node) && node.scrollTop > 0) {
            target = node;
            break;
          }
        }
      }
      if (!target && scrollable(context) && context.scrollTop > 0) target = context;
      if (!target && !modal) target = root;
      if (!target && modal) target = [...modal.querySelectorAll(".extras-body,.controls-table-wrap,.easy-menu-order")]
        .find((node) => scrollable(node) && node.scrollTop > 0);
      const host = modal || document.body;
      if (top.parentElement !== host) host.append(top);
      top._scrollTarget = target;
      top.hidden = !target || target.scrollTop < Math.min(240, Math.max(120, target.clientHeight * .35));
      if (top.hidden) return;
      top.setAttribute("aria-label", modal ? "Yukarı çık — açık pencerenin başına dön" :
        target === root ? "Yukarı çık — sayfanın başına dön" : "Yukarı çık — kaydırılan bölümün başına dön");
      let right = 16, bottom = 18;
      if (modal) {
        const rect = modal.getBoundingClientRect();
        right = Math.max(right, innerWidth - rect.right + 14);
        bottom = Math.max(bottom, innerHeight - rect.bottom + 14);
      }
      const width = top.offsetWidth, height = top.offsetHeight;
      const obstacles = [...document.querySelectorAll("#toast.visible, #ws-saved.visible, .dialog-quick-save, dialog[open] .extras-actions, dialog[open] .doc-prep-footer, dialog[open] .tpl-footer")];
      for (const obstacle of obstacles) {
        if (!shown(obstacle) || (modal && !modal.contains(obstacle))) continue;
        const rect = obstacle.getBoundingClientRect();
        if (rect.bottom <= 0 || rect.top >= innerHeight || getComputedStyle(obstacle).opacity === "0") continue;
        const left = innerWidth - right - width;
        const y = innerHeight - bottom - height;
        if (rect.left < left + width && rect.right > left && rect.top < y + height && rect.bottom > y) {
          bottom = Math.max(bottom, innerHeight - rect.top + 10);
        }
      }
      top.style.right = `${right}px`;
      top.style.bottom = `${bottom}px`;
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    document.addEventListener("scroll", (event) => {
      const target = event.target === document ? document.scrollingElement : event.target;
      if (scrollable(target)) lastScrolled = target;
      schedule();
    }, true);
    document.addEventListener("focusin", schedule);
    window.addEventListener("resize", schedule);
    document.addEventListener("vp-active-view-changed", () => {
      lastScrolled = null;
      top.hidden = true;
      schedule();
    });
    new MutationObserver(schedule).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["open"] });
    schedule();
  }
  if (document.readyState === "complete") initialize();
  else document.addEventListener("DOMContentLoaded", initialize, { once: true });
})();
