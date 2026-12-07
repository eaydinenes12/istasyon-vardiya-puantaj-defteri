"use strict";

(() => {
  const API = "/api/continuity";
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const labels = {
    employees: "Personel", schedule_months: "Vardiya ayları", attendance_months: "Puantaj ayları",
    attendance_events: "Rapor/izin kayıtları", employee_balance_openings: "Açılış bakiyeleri",
    app_settings: "Ayarlar", form_templates: "Belge şablonları", archive_revisions: "Arşiv sürümleri",
    linked_leave_requests: "Bağlı izinler", linked_leave_applications: "İzin uygulama izleri",
    workflow_documents: "Belgeler", workflow_attachments: "Belge ekleri",
    workflow_exports: "Çıktı sürüm izleri",
  };
  let dialog, body, busy = false, viewVersion = 0;
  const month = () => typeof state !== "undefined" ? state.scheduleMonth : new Date().toISOString().slice(0, 7);
  const dirty = () => typeof state !== "undefined" && (state.scheduleDirty || state.attendanceDirty || state.neighborDirty?.size);
  const uncertainty = " İşlem gerçekleşmiş olabilir; yeniden denemeden önce ilgili kaydı kontrol edin.";
  const previewUncertainty = (path) => path === "/pdks/selection-preview"
    ? " Önizleme seçimi değişmiş olabilir; dosyayı yeniden okuyup karşılaştırın."
    : ["/migration/preview", "/backup/preview", "/package/preview", "/pdks/preview", "/database-backup/preview"].includes(path)
      ? " Geçici bir önizleme kaydı oluşmuş olabilir; bu kayıt 30 dakika boyunca açık önizleme sınırını kullanabilir."
      : "";
  async function fetchResponse(path, options, changesData, previewNotice = "") {
    try {
      return await fetch(path, options);
    } catch (error) {
      if (changesData) throw new Error(`Sunucu yanıtı alınamadı.${uncertainty}`, { cause: error });
      if (previewNotice) throw new Error(`Sunucu yanıtı alınamadı.${previewNotice}`, { cause: error });
      throw error;
    }
  }
  async function readJsonResponse(response, changesData, previewNotice = "") {
    let result;
    try {
      result = await response.json();
      if (!result || typeof result !== "object" || Array.isArray(result)) throw new Error("Geçersiz yanıt.");
    } catch (error) {
      if (changesData && (response.ok || response.status >= 500))
        throw new Error(`Sunucu yanıtı okunamadı.${uncertainty}`, { cause: error });
      if (previewNotice && (response.ok || response.status >= 500))
        throw new Error(`Sunucu yanıtı okunamadı.${previewNotice}`, { cause: error });
      if (!response.ok) throw new Error(`İşlem tamamlanamadı (${response.status}).`, { cause: error });
      throw new Error("Sunucu yanıtı okunamadı.", { cause: error });
    }
    if (!response.ok) throw new Error(`${result.error || `İşlem tamamlanamadı (${response.status}).`}${response.status >= 500 ? (changesData ? uncertainty : previewNotice) : ""}`);
    response.vpShowSaved?.();
    return result;
  }
  async function api(path, payload, preview = false) {
    const changesData = payload !== undefined && !preview;
    const previewNotice = preview ? previewUncertainty(path) : "";
    const response = await fetchResponse(API + path, payload === undefined ? {} : {
      method: "POST", vpSuppressSaved: preview, vpAwaitResponseBody: true, vpPreview: preview,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    }, changesData, previewNotice);
    return readJsonResponse(response, changesData, previewNotice);
  }
  async function databaseBackupRequest(path, file, passphrase, previewId = "", confirmRestore = false) {
    const encodedPassphrase = btoa(String.fromCharCode(...new TextEncoder().encode(passphrase)));
    const changesData = path !== "/database-backup/preview";
    const response = await fetchResponse(API + path, {
      method: "POST",
      vpSuppressSaved: path === "/database-backup/preview",
      vpAwaitResponseBody: true,
      vpPreview: !changesData,
      headers: {
        "Content-Type": "application/octet-stream",
        "X-VP-Backup-Passphrase": encodedPassphrase,
        ...(previewId ? { "X-VP-Backup-Preview": previewId } : {}),
        ...(confirmRestore ? { "X-VP-Confirm-Restore": "yes" } : {}),
      },
      body: file,
    }, changesData, changesData ? "" : previewUncertainty(path));
    return readJsonResponse(response, changesData, changesData ? "" : previewUncertainty(path));
  }
  function show(title, html) {
    viewVersion += 1;
    if (!dialog) {
      dialog = document.createElement("dialog");
      dialog.id = "data-continuity-dialog";
      dialog.className = "quick-entry-dialog forms-dialog";
      dialog.setAttribute("aria-labelledby", "data-continuity-title");
      dialog.innerHTML = `<div class="dialog-heading"><h2 id="data-continuity-title"></h2>
        <button type="button" class="icon-button" aria-label="Kapat">×</button></div>
        <p role="status" class="continuity-status"></p><div class="continuity-body"></div>`;
      dialog.querySelector("button").onclick = () => { if (!busy) dialog.close(); };
      dialog.addEventListener("cancel", (event) => { if (busy) event.preventDefault(); });
      document.body.append(dialog);
      body = dialog.querySelector(".continuity-body");
      const style = document.createElement("style");
      style.textContent = `#data-continuity-dialog{width:min(860px,calc(100vw - 24px));}
        #data-continuity-dialog .continuity-body{display:grid;gap:12px;min-width:0}
        #data-continuity-dialog label{display:grid;gap:6px}
        #data-continuity-dialog input,#data-continuity-dialog select,#data-continuity-dialog button{min-height:44px}
        #data-continuity-dialog input:not([type=checkbox]),#data-continuity-dialog select{width:100%;min-width:0}
        #data-continuity-dialog .continuity-scroll{overflow:auto;max-height:350px}
        #data-continuity-dialog table{width:100%;border-collapse:collapse;font-size:13px}
        #data-continuity-dialog td,#data-continuity-dialog th{text-align:left;padding:9px;border-bottom:1px solid #d5dee7}
        #data-continuity-dialog p{line-height:1.55;overflow-wrap:anywhere;margin:4px 0}
        #data-continuity-dialog .continuity-error{color:#982b28}
        #data-continuity-dialog .continuity-actions{display:flex;flex-wrap:wrap;gap:8px}
        #data-continuity-dialog :focus-visible{outline:3px solid #1864ab;outline-offset:2px}`;
      document.head.append(style);
    }
    dialog.querySelector("h2").textContent = title;
    body.innerHTML = html;
    status("");
    if (!dialog.open) dialog.showModal();
  }
  function status(text, error = false) {
    const node = dialog.querySelector(".continuity-status");
    node.textContent = text;
    node.classList.toggle("continuity-error", error);
    node.setAttribute("role", error ? "alert" : "status");
  }
  function action(selector, callback) {
    body.querySelector(selector).onclick = async () => {
      if (busy) return;
      busy = true;
      status("İşlem sürüyor…");
      dialog.setAttribute("aria-busy", "true");
      for (const button of body.querySelectorAll("button")) button.disabled = true;
      try { await callback(); }
      catch (error) { status(error.message, true); }
      finally {
        busy = false;
        dialog.removeAttribute("aria-busy");
        for (const button of body.querySelectorAll("button")) button.disabled = false;
      }
    };
  }
  function guard() {
    if (!dirty()) return true;
    throw new Error("Önce açık vardiya ve puantaj değişikliklerini kaydedin veya geri alın. Ekrandaki taslaklar değiştirilmedi.");
  }
  function done(message) {
    show("İşlem tamamlandı", `<p>${esc(message)}</p><p>Yeni verileri görmek için uygulamayı yenileyin.
      Kaynak dosya ve başka bilgisayardaki kayıtlar değiştirilmedi.</p><button class="button" id="continuity-reload">Uygulamayı yenile</button>`);
    action("#continuity-reload", () => { guard(); window.location.reload(); });
  }
  const button = (id, label) => `<button type="button" class="button button-outline" id="${id}">${label}</button>`;

  async function withInputsLocked(inputs, callback) {
    const disabled = inputs.map((input) => input.disabled);
    inputs.forEach((input) => { input.disabled = true; });
    try { return await callback(); }
    finally { inputs.forEach((input, index) => { input.disabled = disabled[index]; }); }
  }

  async function applyPreview(path, payload, resultArea, inputs) {
    return withInputsLocked(inputs, async () => {
      try { return await api(path, payload); }
      catch (error) {
        resultArea.replaceChildren();
        throw new Error(`${error.message} Önizleme kaldırıldı; yeniden denemeden önce ilgili kaydı kontrol edin.`, { cause: error });
      }
    });
  }

  function trackPreviewInputs(inputs, resultArea) {
    let revision = 0;
    const message = "Seçim değişti; önizlemeyi yeniden oluşturun.";
    const invalidate = () => {
      revision += 1;
      resultArea.replaceChildren();
      if (!busy) status(message);
    };
    inputs.forEach((input) => {
      input.addEventListener("input", invalidate);
      input.addEventListener("change", invalidate);
    });
    return () => {
      const current = revision;
      return () => {
        if (current !== revision) throw new Error(message);
      };
    };
  }

  async function openMigration() {
    show("Güvenli veri aktarımı", `<p>Eski uygulamadaki kayıtları yalnız boş Kolay Kullanım kayıt alanına taşır.
      Mevcut verilerin üzerine yazmaz. Önizleme kaynağı salt okunur açar; aktarım öncesi güvenlik yedeği alınır.
      Kullanıcı hesapları ve paylaşım anahtarları taşınmaz.</p>
      <label>Kaynak SQLite dosyasının tam yolu<input id="continuity-source" type="text"
        placeholder="C:\\…\\vardiya_puantaj.sqlite3" autocomplete="off"></label>
      ${button("continuity-preview", "Kaynağı salt okunur önizle")}<div id="continuity-preview-result"></div>
      <details><summary>Önceki veri aktarımları</summary><div id="continuity-migration-history">Yükleniyor…</div></details>`);
    const sourceInput = body.querySelector("#continuity-source");
    const resultArea = body.querySelector("#continuity-preview-result");
    const captureInputs = trackPreviewInputs([sourceInput], resultArea);
    api("/status").then((result) => {
      const history = body.querySelector("#continuity-migration-history");
      if (!history) return;
      history.innerHTML = result.actions.length ? result.actions.map((item, index) =>
        `<p>${esc(item.created_at.slice(0, 16))} · ${item.undone ? "Geri alındı" : "Aktarıldı"}
        ${item.undone ? "" : button(`continuity-previous-undo-${index}`, "Bu aktarımı geri al")}</p>`).join("")
        : "<p>Henüz veri aktarımı yapılmadı.</p>";
      result.actions.forEach((item, index) => {
        if (item.undone) return;
        action(`#continuity-previous-undo-${index}`, async () => {
          guard();
          if (!window.confirm("Aktarım geri alınsın mı? Sonradan kayıt değiştiyse işlem güvenlik için engellenir.")) return;
          await api("/migration/undo", { action_id: item.id, confirmed: true });
          done("Veri aktarımı geri alındı.");
        });
      });
    }).catch((error) => status(error.message, true));
    action("#continuity-preview", async () => {
      guard();
      const ensureInputs = captureInputs();
      resultArea.replaceChildren();
      const result = await api("/migration/preview", { source: sourceInput.value.trim() }, true);
      ensureInputs();
      resultArea.innerHTML = `<p><strong>Kaynak:</strong> ${esc(result.source)}</p>
        <p><strong>Hedef:</strong> ${esc(result.target)}</p><p>${esc(result.notice)}</p>
        <div class="continuity-scroll"><table><thead><tr><th>Kayıt</th><th>Adet</th></tr></thead><tbody>
        ${Object.entries(result.counts).map(([key, count]) => `<tr><td>${esc(labels[key] || key)}</td><td>${count}</td></tr>`).join("")}
        </tbody></table></div><p>Aktarılmayanlar: ${result.excluded.map(esc).join(", ")}.</p>
        <p>Özel tablo şablonları: ${result.template_files.length}</p>
        <p>Kaynakta bırakılan teknik tablolar: ${Object.entries(result.omitted_tables)
          .filter(([, count]) => count).map(([name, count]) => `${esc(name)} (${count})`).join(", ") || "Yok"}</p>
        ${result.can_apply ? button("continuity-migrate", "Yedek al ve boş alana aktar") : "<p>Hedefte kayıt var. Seçili yedek kurtarma veya çalışma paketi kullanın.</p>"}`;
      status("Önizleme hazır. Henüz veri aktarılmadı.");
      if (result.can_apply) action("#continuity-migrate", async () => {
        guard();
        ensureInputs();
        if (!window.confirm("Gösterilen kaynaktaki kayıtlar boş hedefe aktarılsın mı? Hedefin işlem öncesi yedeği alınacak.")) return;
        const applied = await applyPreview("/migration/apply", { preview_id: result.preview_id, confirmed: true },
          resultArea, [sourceInput]);
        show("Aktarım tamamlandı", `<p>${esc(applied.notice)}</p><p>Güvenlik yedeği: ${esc(applied.backup_id)}</p>
          <p>Aktarım sonrası yeni veri girilmediyse güvenle geri alınabilir.</p>
          <div class="continuity-actions">${button("continuity-undo", "Bu aktarımı geri al")}
          ${button("continuity-reload", "Uygulamayı yenile")}</div>`);
        action("#continuity-undo", async () => {
          if (!window.confirm("Bu aktarım geri alınsın mı? Sonradan kayıt değiştiyse işlem engellenir.")) return;
          await api("/migration/undo", { action_id: applied.action_id, confirmed: true });
          done("Veri aktarımı geri alındı.");
        });
        action("#continuity-reload", () => { guard(); window.location.reload(); });
      });
    });
  }

  async function openRecovery() {
    show("Seçili dönem kurtarma", "<p>Yedek listesi yükleniyor…</p>");
    const version = viewVersion;
    try {
      let response;
      try {
        response = await fetch("/api/backups");
      } catch (error) {
        throw new Error("Sunucuya bağlanılamadı.", { cause: error });
      }
      const result = await readJsonResponse(response, false);
      if (version !== viewVersion || !dialog.open) return;
      if (!Array.isArray(result.backups) || result.backups.some((item) =>
        !item || typeof item !== "object" || typeof item.id !== "string" || !item.id)) {
        throw new Error("Yedek listesi geçersiz.");
      }
      if (!result.backups.length) { body.innerHTML = "<p>Henüz yedek yok. Önce Yedekleme aracından yedek oluşturun.</p>"; return; }
      body.innerHTML = `<p>Yedekteki yalnız seçtiğiniz dönem kaydı kurtarılır. Diğer aylar, personel kimlikleri ve hesaplar değiştirilmez.
        Kilitli veya önizleme sonrası değişmiş kayıtların üzerine yazılmaz.</p>
        <label>Yedek<select id="continuity-backup">${result.backups.map((item) =>
          `<option value="${esc(item.id)}">${esc(item.id)}</option>`).join("")}</select></label>
        <label>Dönem<input type="month" id="continuity-month" value="${esc(month())}"></label>
        <label>Kurtarılacak kayıt<select id="continuity-kind"><option value="schedule">Vardiya</option>
          <option value="attendance">Puantaj</option><option value="both">Vardiya ve puantaj</option></select></label>
        ${button("continuity-recovery-preview", "Seçili kayıtları karşılaştır")}<div id="continuity-recovery-result"></div>`;
      const backupInput = body.querySelector("#continuity-backup");
      const monthInput = body.querySelector("#continuity-month");
      const kindInput = body.querySelector("#continuity-kind");
      const resultArea = body.querySelector("#continuity-recovery-result");
      const captureInputs = trackPreviewInputs([backupInput, monthInput, kindInput], resultArea);
      action("#continuity-recovery-preview", async () => {
        guard();
        const ensureInputs = captureInputs();
        resultArea.replaceChildren();
        const selected = kindInput.value;
        const kinds = selected === "both" ? ["schedule", "attendance"] : [selected];
        const preview = await api("/backup/preview", {
          backup_id: backupInput.value,
          selections: kinds.map((kind) => ({ kind, month: monthInput.value })),
        }, true);
        ensureInputs();
        resultArea.innerHTML = preview.selections.map((item) =>
          `<p>${esc(item.month)} ${item.kind === "schedule" ? "vardiya" : "puantaj"}: ${item.changed ? `${item.differences.length} fark` : "aynı"}</p>
          <div class="continuity-scroll"><table><thead><tr><th>Hücre</th><th>Güncel</th><th>Yedek</th></tr></thead><tbody>
          ${item.differences.map((difference) => `<tr><td>${esc(difference.cell.join(" · "))}</td>
          <td>${esc(JSON.stringify(difference.before))}</td><td>${esc(JSON.stringify(difference.after))}</td></tr>`).join("")}
          </tbody></table></div>`).join("")
          + `<p>Güncel kayıt arşivlenir, işlem öncesi tam güvenlik yedeği alınır.</p>${button("continuity-recover", "Seçili dönemleri kurtar")}`;
        action("#continuity-recover", async () => {
          guard();
          ensureInputs();
          if (!window.confirm("Seçili dönemler yedekteki sürümle değiştirilsin mi?")) return;
          const result = await applyPreview("/backup/apply", { preview_id: preview.preview_id, confirmed: true },
            resultArea, [backupInput, monthInput, kindInput]);
          done(`${result.restored} dönem kaydı kurtarıldı. Güvenlik yedeği: ${result.safety_backup}`);
        });
        status("Karşılaştırma hazır; henüz kurtarma yapılmadı.");
      });
      status("");
    } catch (error) {
      if (version === viewVersion && dialog.open) {
        body.innerHTML = "<p>Yedek listesi yüklenemedi.</p>";
        status(`Yedek listesi alınamadı: ${error.message} Bu ekrandan kurtarma başlatılmadı. Uygulama bağlantısını kontrol edip aracı yeniden açın.`, true);
      }
    }
  }

  function download(value, filename) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url; link.download = filename; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function downloadBinary(value, filename) {
    const url = URL.createObjectURL(new Blob([value], { type: "application/octet-stream" }));
    const link = document.createElement("a");
    link.href = url; link.download = filename; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function mappingRows(items, people, getName) {
    return `<div class="continuity-scroll"><table><thead><tr><th>Kaynak kişi</th><th>Doğrulanmış hedef kişi</th></tr></thead><tbody>
      ${items.map((item, index) => `<tr><td>${esc(getName(item))}<br><small>${(item.candidates || [])
        .map((candidate) => esc(candidate.name) + " (#" + esc(candidate.id) + ", öneri)").join(", ") || "Otomatik eşleştirme yok"}</small></td>
        <td><select data-mapping="${index}" aria-label="${esc(getName(item))} için hedef kişi"><option value="">Açıkça seçin</option>
        ${people.map((person) => `<option value="${person.id}">${esc(person.name)} (#${esc(person.id)})</option>`).join("")}</select></td></tr>`).join("")}
      </tbody></table></div><p>Ad benzerliği otomatik birleştirme değildir. Eksik personeli önce Personel aracından ekleyin.</p>`;
  }
  function collectMapping(items, getKey) {
    const mapping = Object.create(null);
    for (let index = 0; index < items.length; index += 1) {
      const value = body.querySelector(`[data-mapping="${index}"]`).value;
      if (!value) throw new Error("Her kaynak kişi için hedef personeli açıkça seçin.");
      const personId = Number(value);
      if (!Number.isSafeInteger(personId) || personId < 1) {
        throw new Error("Personel kimliği bu ekranda güvenle işlenemiyor; eşleştirme yapılmadı.");
      }
      mapping[getKey(items[index])] = personId;
    }
    return mapping;
  }
  function requireSafePackagePeople(packageData) {
    if (packageData?.format !== "vardiya-work-package" || packageData.version !== 1
        || !Array.isArray(packageData.people)
        || !["base", "current"].every((key) => Array.isArray(packageData[key]?.schedule))) {
      throw new Error("Çalışma paketi biçimi geçersiz; paket aktarılmadı.");
    }
    const people = packageData.people;
    const rows = ["base", "current"].flatMap((key) => packageData[key].schedule);
    if (people.some((person) => !Number.isSafeInteger(person?.id) || person.id < 1)
        || rows.some((row) => !Number.isSafeInteger(row?.employee_id) || row.employee_id < 1)) {
      throw new Error("Çalışma paketindeki personel kimliği bu ekranda güvenle işlenemiyor; paket aktarılmadı.");
    }
  }
  async function openPackages() {
    show("Çevrimdışı çalışma paketi", `<p>İki bilgisayar arasında dosyayla çalışın. Paket personel adı, vardiya ve puantaj içerir;
      yalnız yetkili kişiye güvenli biçimde iletin. Aynı paket ikinci kez uygulanmaz. Çakışmalar tek tek seçilir.</p>
      <label>Dönem<input id="continuity-package-month" type="month" value="${esc(month())}"></label>
      <label>Dönüş paketi için alınan paket (isteğe bağlı)<select id="continuity-lineage"><option value="">Yeni paket</option></select></label>
      <label>İndirme biçimi<select id="continuity-package-encryption"><option value="plain">Şifresiz JSON</option>
        <option value="encrypted">Parola korumalı</option></select></label>
      <div id="continuity-package-encryption-fields" hidden>
        <label>Şifreleme parolası<input id="continuity-package-passphrase" type="password" minlength="12"
          maxlength="1024" autocomplete="new-password"></label>
        <label>Parolayı doğrula<input id="continuity-package-passphrase-confirm" type="password" minlength="12"
          maxlength="1024" autocomplete="new-password"></label>
        <p>Parola yalnız bu dosyayı açmak için kullanılır ve kaydedilmez. Unutulursa dosya kurtarılamaz.</p>
      </div>
      ${button("continuity-export", "Dönem paketini indir")}
      <label>Alınacak çalışma paketi<input id="continuity-package-file" type="file" accept=".json,.vpe,application/json"></label>
      <label>Şifreli dosya parolası<input id="continuity-package-import-passphrase" type="password"
        maxlength="1024" autocomplete="current-password"></label>
      <p>Şifreli paketin parolası unutulursa içeriği geri getirilemez. Şifresiz JSON dosyaları da desteklenir.</p>
      ${button("continuity-package-load", "Dosyayı oku ve personeli eşleştir")}<div id="continuity-package-result"></div>`);
    const fileInput = body.querySelector("#continuity-package-file");
    const passphraseInput = body.querySelector("#continuity-package-import-passphrase");
    const resultArea = body.querySelector("#continuity-package-result");
    const captureInputs = trackPreviewInputs([fileInput, passphraseInput], resultArea);
    body.querySelector("#continuity-package-encryption").onchange = (event) => {
      body.querySelector("#continuity-package-encryption-fields").hidden = event.target.value !== "encrypted";
    };
    api("/status").then((result) => {
      const select = body.querySelector("#continuity-lineage");
      if (select) select.insertAdjacentHTML("beforeend", result.receipts.map((item) =>
        `<option value="${esc(item.id)}">${esc(item.id)} · ${esc(item.received_at.slice(0, 10))}</option>`).join(""));
    }).catch((error) => status(error.message, true));
    action("#continuity-export", async () => {
      guard();
      const inputs = ["#continuity-package-month", "#continuity-lineage", "#continuity-package-encryption",
        "#continuity-package-passphrase", "#continuity-package-passphrase-confirm"]
        .map((selector) => body.querySelector(selector));
      await withInputsLocked(inputs, async () => {
        const selectedMonth = body.querySelector("#continuity-package-month").value;
        const lineage = body.querySelector("#continuity-lineage").value;
        const result = await api(`/package?month=${encodeURIComponent(selectedMonth)}${lineage ? `&lineage=${encodeURIComponent(lineage)}` : ""}`);
        requireSafePackagePeople(result.package);
        const encrypted = body.querySelector("#continuity-package-encryption").value === "encrypted";
        if (encrypted) {
          const passphrase = body.querySelector("#continuity-package-passphrase").value;
          if (passphrase !== body.querySelector("#continuity-package-passphrase-confirm").value) {
            throw new Error("Şifreleme parolası doğrulaması eşleşmiyor.");
          }
          const protectedPackage = await api("/package/encrypt", { package: result.package, passphrase }, true);
          const envelope = protectedPackage.envelope;
          if (envelope?.format !== "vardiya-encrypted-work-package" || envelope.version !== 1
              || envelope.kdf !== "scrypt-32768-8-1" || envelope.cipher !== "AES-256-GCM"
              || !["salt", "nonce", "ciphertext"].every((key) => typeof envelope[key] === "string" && envelope[key])) {
            throw new Error("Şifreli çalışma paketi yanıtının biçimi geçersiz; dosya indirilmedi.");
          }
          download(envelope, `vardiya-calisma-paketi-${selectedMonth}.vpe`);
          body.querySelector("#continuity-package-passphrase").value = "";
          body.querySelector("#continuity-package-passphrase-confirm").value = "";
          status("Şifreli paket indirmesi başlatıldı; dosyanın kaydedildiğini kontrol edin. Dosya açılmadan önce parola istenir. Uygulama verileri değiştirilmedi.");
        } else {
          download(result.package, `vardiya-calisma-paketi-${selectedMonth}.json`);
          status("Şifresiz JSON paket indirmesi başlatıldı; dosyanın kaydedildiğini kontrol edin. Yalnız parola korumalı seçenek dosyayı şifreler. Veriler değiştirilmedi.");
        }
      });
    });
    action("#continuity-package-load", async () => {
      guard();
      const ensureInputs = captureInputs();
      resultArea.replaceChildren();
      const file = fileInput.files[0];
      if (!file || file.size > 12_000_000) throw new Error("En fazla 12 MB büyüklüğünde çalışma paketi seçin.");
      let packageData;
      try { packageData = JSON.parse(await file.text()); } catch (_) { throw new Error("Dosya geçerli bir JSON çalışma paketi değil."); }
      ensureInputs();
      if (packageData?.format === "vardiya-encrypted-work-package") {
        const passphrase = passphraseInput.value;
        if (!passphrase) throw new Error("Şifreli dosyanın açma parolasını girin.");
        const opened = await api("/package/decrypt", { envelope: packageData, passphrase }, true);
        ensureInputs();
        packageData = opened.package;
        passphraseInput.value = "";
      }
      requireSafePackagePeople(packageData);
      const result = await api("/package/matching", { package: packageData }, true);
      ensureInputs();
      resultArea.innerHTML =
        `<p>Paket dönemi: ${esc(result.month)}</p>` + mappingRows(result.matching, result.people, (item) => item.source.name)
        + button("continuity-package-compare", "Hücre farklarını karşılaştır");
      action("#continuity-package-compare", async () => {
        ensureInputs();
        const mapping = collectMapping(result.matching, (item) => String(item.source.id));
        const selects = [...body.querySelectorAll("[data-mapping]")];
        selects.forEach((select) => { select.disabled = true; });
        let preview;
        try {
          preview = await api("/package/preview", { package: packageData, mapping }, true);
        } finally {
          selects.forEach((select) => { select.disabled = false; });
        }
        ensureInputs();
        resultArea.innerHTML =
          `<p>${preview.changes.length} fark, ${preview.conflicts} çakışma. Seçim yapılmadan çakışma uygulanmaz.</p>
          <div class="continuity-scroll"><table><thead><tr><th>Hücre</th><th>Mevcut</th><th>Gelen</th><th>Karar</th></tr></thead><tbody>
          ${preview.changes.map((item, index) => `<tr><td>${esc(item.cell.join(" · "))}</td>
          <td>${esc(JSON.stringify(item.before))}</td><td>${esc(JSON.stringify(item.after))}</td>
          <td>${item.conflict ? `<select data-conflict="${index}" aria-label="Çakışma kararı"><option value="">Seçin</option>
          <option value="local">Mevcut kalsın</option><option value="incoming">Gelen kullanılsın</option></select>` : "Gelen uygulanacak"}</td></tr>`).join("")}
          </tbody></table></div>${button("continuity-package-apply", "Kararları onayla ve paketi al")}`;
        action("#continuity-package-apply", async () => {
          guard();
          ensureInputs();
          const choices = {};
          preview.changes.forEach((item, index) => {
            if (!item.conflict) return;
            const value = body.querySelector(`[data-conflict="${index}"]`).value;
            if (!value) throw new Error("Her çakışma için açık karar seçin.");
            choices[item.key] = value;
          });
          if (!window.confirm("Gösterilen hücre farkları seçtiğiniz kararlara göre uygulansın mı? Önce güvenlik yedeği alınacak.")) return;
          const applied = await applyPreview("/package/apply", { preview_id: preview.preview_id, choices, confirmed: true },
            resultArea, [fileInput, passphraseInput, ...resultArea.querySelectorAll("[data-conflict]")]);
          done(`Çalışma paketi alındı. Güvenlik yedeği: ${applied.backup_id}`);
        });
        status("Hücre karşılaştırması hazır.");
      });
      status("Personel eşleştirmesini doğrulayın.");
    });
  }

  async function openFullDatabaseBackup() {
    let previewId = "";
    let selectedEnvelope = null;
    show("Şifreli tam veritabanı yedeği", `<p>Bu işlem mevcut SQLite veritabanının tutarlı tam kopyasını üretir; dosya güçlü parola tabanlı anahtarla şifrelenir.
      Parola uygulamada saklanmaz. Parola unutulursa yedek geri getirilemez. Yalnız sentetik veya açıkça yetkili dosyaları seçin.</p>
      <label>Yeni yedek parolası<input id="continuity-db-export-passphrase" type="password" minlength="12" maxlength="1024" autocomplete="new-password"></label>
      <label>Parolayı doğrula<input id="continuity-db-export-confirm" type="password" minlength="12" maxlength="1024" autocomplete="new-password"></label>
      ${button("continuity-db-export", "Şifreli tam yedeği indir")}
      <hr><label>Geri yüklenecek şifreli tam yedek<input id="continuity-db-file" type="file" accept=".vpsql,application/octet-stream"></label>
      <label>Yedek parolası<input id="continuity-db-passphrase" type="password" maxlength="1024" autocomplete="current-password"></label>
      ${button("continuity-db-preview", "Dosyayı doğrula ve önizle")}<div id="continuity-db-preview-result"></div>`);
    const backupFile = body.querySelector("#continuity-db-file");
    let fileRevision = 0;
    backupFile.addEventListener("change", () => {
      fileRevision += 1;
      previewId = "";
      selectedEnvelope = null;
      body.querySelector("#continuity-db-preview-result").replaceChildren();
      if (!busy) status("Dosya değişti; geri yüklemeden önce yeniden doğrulayın.");
    });
    action("#continuity-db-export", async () => {
      guard();
      const inputs = [body.querySelector("#continuity-db-export-passphrase"),
        body.querySelector("#continuity-db-export-confirm")];
      await withInputsLocked(inputs, async () => {
        const passphrase = body.querySelector("#continuity-db-export-passphrase").value;
        if (passphrase.length < 12 || passphrase !== body.querySelector("#continuity-db-export-confirm").value) {
          throw new Error("En az 12 karakterli bir parola girin ve doğrulayın.");
        }
        let response;
        try {
          response = await fetch(API + "/database-backup/export", {
            method: "POST", vpSuppressSaved: true, vpPreview: true,
            headers: { "Content-Type": "application/json" }, body: JSON.stringify({ passphrase }),
          });
        } catch (error) {
          if (error instanceof TypeError || error?.cause instanceof TypeError) {
            throw new Error("Şifreli tam yedek sunucudan alınamadı; indirme tamamlanmadı. Veritabanı değiştirilmedi. Bağlantıyı kontrol edip indirmeyi yeniden başlatın.", { cause: error });
          }
          throw error;
        }
        if (!response.ok) {
          let result = {};
          try { result = await response.json(); } catch (_) {}
          throw new Error(result.error || `İşlem tamamlanamadı (${response.status}).`);
        }
        let envelope;
        try {
          envelope = await response.arrayBuffer();
        } catch (error) {
          if (error instanceof TypeError) {
            throw new Error("Şifreli tam yedek aktarımı yarıda kaldı; dosya indirilmedi. Veritabanı değiştirilmedi. Bağlantıyı kontrol edip indirmeyi yeniden başlatın.", { cause: error });
          }
          throw error;
        }
        const signature = new Uint8Array(envelope, 0, Math.min(envelope.byteLength, 8));
        if (envelope.byteLength < 52 || envelope.byteLength > 500_000_052
            || String.fromCharCode(...signature) !== "VPSQLDB1") {
          throw new Error("Şifreli tam yedek yanıtının biçimi veya boyutu geçersiz; dosya indirilmedi. Veritabanı değiştirilmedi.");
        }
        downloadBinary(envelope, "vardiya-tam-veritabani.vpsql");
        body.querySelector("#continuity-db-export-passphrase").value = "";
        body.querySelector("#continuity-db-export-confirm").value = "";
        status("Şifreli tam veritabanı indirmesi başlatıldı. Dosyanın kaydedildiğini kontrol edin ve geri yükleme önizlemesiyle doğrulayın; yalnız biçim kontrol edildi. Veritabanı değiştirilmedi. Parolayı uygulama dışında güvenli yerde saklayın.");
      });
    });
    action("#continuity-db-preview", async () => {
      guard();
      previewId = "";
      body.querySelector("#continuity-db-preview-result").replaceChildren();
      const currentFileRevision = fileRevision;
      selectedEnvelope = backupFile.files[0];
      if (!selectedEnvelope || selectedEnvelope.size < 52 || selectedEnvelope.size > 500_000_052) {
        throw new Error("500 MB sınırını aşmayan şifreli tam veritabanı dosyası seçin.");
      }
      const passphrase = body.querySelector("#continuity-db-passphrase").value;
      if (!passphrase) throw new Error("Yedek parolasını girin.");
      const result = await withInputsLocked([body.querySelector("#continuity-db-passphrase")],
        () => databaseBackupRequest("/database-backup/preview", selectedEnvelope, passphrase));
      if (currentFileRevision !== fileRevision) {
        throw new Error("Dosya doğrulama sırasında değişti; yeni dosyayı tekrar doğrulayın.");
      }
      previewId = result.preview_id;
      body.querySelector("#continuity-db-preview-result").innerHTML =
        `<p>Doğrulandı: ${esc(result.metadata.size_bytes)} bayt SQLite veritabanı, ${esc(result.metadata.schema_version)}. şema sürümü,
        ${esc(result.encrypted_size_bytes)} bayt şifreli dosya. SQLite bütünlük ve dış anahtar kontrolleri geçti.</p>
        <p>Geri yükleme mevcut verilerin tamamını değiştirecek; önce güvenlik yedeği alınır ve tüm oturumlar kapatılır.</p>
        ${button("continuity-db-restore", "Doğrulanmış yedeği geri yükle")}`;
      action("#continuity-db-restore", async () => {
        guard();
        if (!previewId || !selectedEnvelope || !window.confirm("Doğrulanmış tam veritabanı yedeği mevcut kayıtların tamamının yerini alsın mı? Önce güvenlik yedeği alınacak.")) return;
        const passwordInput = body.querySelector("#continuity-db-passphrase");
        let restored;
        try {
          restored = await withInputsLocked([backupFile, passwordInput], () => databaseBackupRequest(
            "/database-backup/restore", selectedEnvelope, passwordInput.value, previewId, true,
          ));
        } catch (error) {
          previewId = "";
          selectedEnvelope = null;
          body.querySelector("#continuity-db-preview-result").replaceChildren();
          throw new Error(`${error.message} Yeniden denemeden önce mevcut veritabanını ve işlem geçmişini kontrol edin; dosyayı tekrar doğrulayın.`, { cause: error });
        }
        body.querySelector("#continuity-db-passphrase").value = "";
        done(`${restored.message} Güvenlik yedeği: ${restored.safety_backup}`);
      });
      body.querySelector("#continuity-db-passphrase").value = "";
      status("Dosya doğrulandı; geri yükleme için parola yeniden istenir.");
    });
  }

  async function openPdks() {
    show("PDKS dosyası aktar ve kişileri eşleştir", `<p>Cihaz dosyasındaki adları kayıtlı personele açıkça eşleştirin.
      Aynı kaynak adı veya yalnız büyük/küçük harfi farklı adlar birden fazla kişiye aitse dosya tek başına güvenli ayrım sağlamaz; önce kaynağı doğrulayın.
      Aktarım çalışma/ücret hesabını otomatik değiştirmez. Farkları inceleyip gerekli düzeltmeyi ilgili tabloda yapın.</p>
      <label>Dönem<input id="continuity-pdks-month" type="month" value="${esc(month())}"></label>
      <label>PDKS dosyası<input id="continuity-pdks-file" type="file" accept=".csv,.xlsx"></label>
      ${button("continuity-pdks-read", "Dosyayı oku")}<div id="continuity-pdks-result"></div>`);
    const fileInput = body.querySelector("#continuity-pdks-file");
    const monthInput = body.querySelector("#continuity-pdks-month");
    const resultArea = body.querySelector("#continuity-pdks-result");
    let sourceRevision = 0;
    const invalidate = () => {
      sourceRevision += 1;
      resultArea.replaceChildren();
      if (!busy) status("Dosya veya dönem değişti; dosyayı yeniden okuyup karşılaştırın.");
    };
    fileInput.addEventListener("change", invalidate);
    monthInput.addEventListener("input", invalidate);
    monthInput.addEventListener("change", invalidate);
    action("#continuity-pdks-read", async () => {
      guard();
      const revision = sourceRevision;
      const ensureSource = () => {
        if (revision !== sourceRevision) throw new Error("Dosya veya dönem değişti; dosyayı yeniden okuyup karşılaştırın.");
      };
      resultArea.replaceChildren();
      const file = fileInput.files[0];
      const selectedMonth = monthInput.value;
      if (!file || file.size > 5_000_000) throw new Error("En fazla 5 MB CSV veya Excel dosyası seçin.");
      const bytes = new Uint8Array(await file.arrayBuffer());
      ensureSource();
      let binary = "";
      for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
      const source = { month: selectedMonth, filename: file.name,
        content: btoa(binary), mapping: {} };
      const result = await api("/pdks/preview", source, true);
      ensureSource();
      body.querySelector("#continuity-pdks-result").innerHTML =
        pdksSourceHealthMarkup(result.source_health) +
        mappingRows(result.matching, result.people, (item) => item.name) + button("continuity-pdks-compare", "Kayıtları karşılaştır");
      action("#continuity-pdks-compare", async () => {
        ensureSource();
        const mapping = collectMapping(result.matching, (item) => item.name);
        const selects = [...body.querySelectorAll("[data-mapping]")];
        selects.forEach((select) => { select.disabled = true; });
        let preview;
        try {
          preview = await api("/pdks/preview", { ...source, mapping }, true);
        } finally {
          selects.forEach((select) => { select.disabled = false; });
        }
        ensureSource();
        const renderPreview = (current) => {
          const selectable = current.records.map((item, index) => ({ item, index }))
            .filter(({ item }) => item.pairings?.length > 1);
          const options = selectable.map(({ item, index }) => {
            const summary = item.source_summary || item;
            return `<label>${esc(item.name)}${Number.isInteger(item.employee_id) ? ` (#${esc(item.employee_id)})` : " (kimlik kaydedilmemiş)"} · ${esc(item.date)}<select data-pdks-pair="${index}">
              <option value="summary">Kaynak özeti: ${esc(summary.in || "giriş yok")} → ${esc(summary.out || "çıkış yok")}</option>
              ${item.pairings.map((pair, pairIndex) => `<option value="${pairIndex}"${item.selected_pairing === pairIndex ? " selected" : ""}>
                ${esc(pair.in || "giriş yok")} → ${esc(pair.out || "çıkış yok")} · kaynak satırı ${esc(pair.rows.join(", "))}
              </option>`).join("")}</select></label>`;
          }).join("");
          const counts = current.comparison.counts;
          body.querySelector("#continuity-pdks-result").innerHTML = `<p>${esc(current.notice)}</p>${pdksSourceHealthMarkup(current.source_health)}
            <p>${current.records.length} kişi/gün kaydı. Plan karşılaştırması: ${counts.late} geç giriş, ${counts.early} erken çıkış,
              ${counts.missing_punch} eksik okutma, ${counts.no_show} kayıtsız plan.</p>
            <div class="continuity-scroll"><table><thead><tr><th>Kaynak adı</th><th>Personel</th><th>Tarih</th><th>Giriş</th><th>Çıkış</th></tr></thead><tbody>
            ${current.records.map((item) => `<tr><td>${esc(item.source_name || "Kaynak adı kaydedilmemiş")}</td><td>${esc(item.name)}${Number.isInteger(item.employee_id) ? ` (#${esc(item.employee_id)})` : " (kimlik kaydedilmemiş)"}</td><td>${esc(item.date)}</td><td>${esc(item.in || "yok")}</td><td>${esc(item.out || "yok")}</td></tr>`).join("")}
            </tbody></table></div>
            ${selectable.length ? `<h3>Birden fazla kaynak eşleşmesi</h3>
              <p>Kaynak özeti veya tek bir giriş–çıkış çifti seçin. Tek çift seçimi diğer okutmaları silmez,
              fakat mutabakatta yalnız seçilen çift kullanılır. Kaynak özeti farklı satırlardan oluşabilir.
              Tek saat sütununda eşleşmeler satır sırasına göre önerilir; giriş/çıkış yönünü doğrulamaz.
              Bu karşılaştırma çalışma süresi veya mola hesabı değildir.</p>
              ${options}${button("continuity-pdks-recalculate", "Seçimleri karşılaştır")}` : ""}
            ${button("continuity-pdks-save", "Eşleştirilmiş PDKS kaynağını sakla")}`;
          if (selectable.length) {
            body.querySelectorAll("[data-pdks-pair]").forEach((select) => select.addEventListener("change", () => {
              body.querySelector("#continuity-pdks-save")?.remove();
              status("Seçimleri kaydetmeden önce karşılaştırın.");
            }));
            action("#continuity-pdks-recalculate", async () => {
              const selects = [...body.querySelectorAll("[data-pdks-pair]")];
              const choices = Object.fromEntries(selects.map((select) =>
                [select.dataset.pdksPair, select.value === "summary" ? "summary" : Number(select.value)]));
              selects.forEach((select) => { select.disabled = true; });
              try {
                const next = await api("/pdks/selection-preview", { preview_id: current.preview_id, choices }, true);
                ensureSource();
                renderPreview(next);
                status("Seçimler karşılaştırıldı; henüz kaynak kaydedilmedi.");
              } catch (error) {
                body.querySelector("#continuity-pdks-result").innerHTML = "";
                throw new Error(error.message.includes("dosyayı yeniden okuyup")
                  ? error.message : `${error.message} Dosyayı yeniden okuyup karşılaştırın.`, { cause: error });
              } finally {
                selects.forEach((select) => { select.disabled = false; });
              }
            });
          }
          action("#continuity-pdks-save", async () => {
            guard();
            ensureSource();
            if (!window.confirm("Eşleştirilmiş PDKS kaynağı saklansın mı? Vardiya ve puantaj değiştirilmeyecek.")) return;
            const saved = await applyPreview("/pdks/apply", { preview_id: current.preview_id, confirmed: true },
              resultArea, [fileInput, monthInput, ...resultArea.querySelectorAll("[data-pdks-pair]")]);
            done(saved.queued
              ? `${saved.records} kayıt kilitli dönem için yönetici inceleme kuyruğuna alındı. Aktif PDKS kaynağı ve puantaj değiştirilmedi.`
              : "PDKS kaynağı kaydedildi. Mutabakat farkları mevcut PDKS aracında incelenebilir.");
          });
        };
        renderPreview(preview);
        status("Mutabakat hazır; henüz kaynak kaydedilmedi.");
      });
      status("Her cihaz adını doğru kişiyle eşleştirin.");
    });
  }
  async function openDuplicates() {
    if (!dialog?.open || dialog.querySelector("h2").textContent !== "Personel kimlik incelemesi")
      show("Personel kimlik incelemesi", "<p>Benzer adlar ve yinelenen sicil/bordro kodları inceleniyor…</p>");
    try {
      const result = await api("/duplicates");
      const groupsMarkup = result.groups.map((group, groupIndex) => {
        const pairs = [];
        for (let personIndex = 0; personIndex < group.people.length; personIndex += 1) {
          const person = group.people[personIndex];
          for (let candidateIndex = personIndex + 1; candidateIndex < group.people.length; candidateIndex += 1) {
            const candidate = group.people[candidateIndex];
            const id = `${groupIndex}-${personIndex}-${candidateIndex}`;
            pairs.push(`<div class="continuity-scroll"><p>${esc(person.name)} (#${person.id}, ${person.active ? "aktif" : "pasif"}) ·
              sicil ${esc(person.registry_no || "yok")} · bölüm ${esc(person.section || "belirtilmemiş")} · görevler ${esc(person.skills.join(", ") || "belirtilmemiş")}<br>
              ${esc(candidate.name)} (#${candidate.id}, ${candidate.active ? "aktif" : "pasif"}) ·
              sicil ${esc(candidate.registry_no || "yok")} · bölüm ${esc(candidate.section || "belirtilmemiş")} · görevler ${esc(candidate.skills.join(", ") || "belirtilmemiş")}</p>
              <label>Karar<select id="continuity-match-decision-${id}"><option value="">Seçin</option>
                <option value="same">Aynı kişi</option><option value="different">Farklı kişiler</option></select></label>
              <label>Gerekçe<input id="continuity-match-reason-${id}" maxlength="250" minlength="5"></label>
              ${button(`continuity-match-save-${id}`, "Kararı kaydet")}</div>`);
          }
        }
        return `<h3>${group.kind === "registry" ? "Aynı sicil/bordro kodu" : "Benzer ad"}: ${esc(group.value)}</h3>${pairs.join("")}`;
      }).join("");
      const historyMarkup = result.history.map((item) =>
        "<tr><td>" + esc(item.decided_at.slice(0, 16)) + "</td><td>" +
        esc(item.employee_name) + " (#" + item.employee_id + ") ↔ " + esc(item.candidate_name) +
        " (#" + item.candidate_id + ")</td><td>" +
        (item.decision === "same" ? "Aynı kişi" : "Farklı kişiler") + "</td><td>" +
        esc(item.reason) + "</td><td>" + esc(item.actor) + "</td></tr>"
      ).join("");
      body.innerHTML = `<p>Benzer adlar aynı kişi demek değildir. Hiçbir kayıt otomatik birleştirilmez veya silinmez.
        Sicil, bölüm ve görev bilgilerini karşılaştırıp her aday çifti için gerekçeli karar kaydedin.
        Bu kararlar eşleştirme tarihçesidir; personel kayıtlarını birleştirmez.</p>
        ${groupsMarkup || "<p>Yinelenen sicil/bordro kodu veya benzer adlı mükerrer aday bulunmadı.</p>"}
        <h3>Sicil/bordro kodu eksik</h3><p>${result.missing_registry.map((person) => `${esc(person.name)} (#${person.id})`).join(", ") || "Yok"}</p>
        <h3>Eşleştirme tarihçesi</h3>
        ${historyMarkup ? '<div class="continuity-scroll"><table><thead><tr><th>Tarih</th><th>Kayıtlar</th><th>Karar</th><th>Gerekçe</th><th>Kim</th></tr></thead><tbody>' +
          historyMarkup + "</tbody></table></div>" : "<p>Henüz kimlik kararı kaydedilmedi.</p>"}`;
      result.groups.forEach((group, groupIndex) => group.people.forEach((person, personIndex) => {
        group.people.slice(personIndex + 1).forEach((candidate, candidateIndex) => {
         const id = `${groupIndex}-${personIndex}-${personIndex + candidateIndex + 1}`;
         let decisionSaved = false;
         action(`#continuity-match-save-${id}`, async () => {
           if (decisionSaved) throw new Error("Bu karar kaydedildi; yeniden kaydetmeden önce incelemeyi yeniden açın.");
           const decision = body.querySelector(`#continuity-match-decision-${id}`).value;
           const reason = body.querySelector(`#continuity-match-reason-${id}`).value;
           if (!decision) throw new Error("Önce aynı kişi veya farklı kişiler kararını seçin.");
           const controls = [...body.querySelectorAll('select[id^="continuity-match-decision-"], input[id^="continuity-match-reason-"]')];
           const otherDraft = controls.some((control) =>
             ![ `continuity-match-decision-${id}`, `continuity-match-reason-${id}` ].includes(control.id) && control.value.trim());
           if (otherDraft && !window.confirm("Diğer çiftlerdeki kaydedilmemiş karar ve gerekçeler liste yenilenince silinecek. Devam edilsin mi?")) {
             status("");
             return;
           }
           const disabled = controls.map((control) => control.disabled);
           controls.forEach((control) => { control.disabled = true; });
           try {
             try {
               await api("/duplicates/decision", {
                 employee_id: person.id, candidate_id: candidate.id, decision, reason,
               });
             } catch (error) {
               throw new Error(`${error.message} Kayıt sonucu belirsizse yeniden göndermeden önce eşleştirme tarihçesini kontrol edin.`);
             }
             decisionSaved = true;
             const refreshed = await openDuplicates();
             if (refreshed !== true) status(`Karar kaydedildi ancak liste yenilenemedi: ${refreshed}. Tekrar kaydetmeden önce incelemeyi yeniden açın.`, true);
           } finally {
             controls.forEach((control, index) => { control.disabled = disabled[index]; });
           }
         });
        });
      }));
      status("");
      return true;
    } catch (error) { status(error.message, true); return error.message; }
  }
  window.dataContinuity = { openMigration, openRecovery, openPackages, openFullDatabaseBackup, openPdks, openDuplicates };
  if (typeof EXTRAS_MENU !== "undefined") EXTRAS_MENU.push(
    ["Güvenli veri aktarımı", openMigration], ["Seçili yedek kurtarma", openRecovery],
    ["Çevrimdışı çalışma paketi", openPackages], ["PDKS dosyası aktar ve kişileri eşleştir", openPdks],
    ["Şifreli tam veritabanı yedeği", openFullDatabaseBackup], ["Personel kimlik incelemesi", openDuplicates],
  );
})();
