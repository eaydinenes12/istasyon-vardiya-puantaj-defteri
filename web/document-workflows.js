"use strict";

(() => {
  const API = "/api/document-workflows";
  const supportedCodes = new Set(["G", "S", "Ü"]);
  const codeLabels = { G: "İşe gelmedi", S: "Yıllık izin", "Ü": "Ücretsiz izin", R: "Rapor", "": "Kod yok" };
  const statusLabels = { draft: "Taslak", printed: "Yazdırıldı", signed: "İmzalandı" };
  let busy = false;
  let dialog;
  let body;
  let closeGuard = null;

  function escape(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[character]));
  }

  async function api(path, options = {}) {
    const writes = ["POST", "PUT", "PATCH", "DELETE"].includes(String(options.method || "GET").toUpperCase());
    const uncertain = (error) => new Error(
      "Belge işleminin sonucu doğrulanamadı; işlem gerçekleşmiş olabilir. Yeniden denemeden önce ilgili kaydı kontrol edin.",
      { cause: error },
    );
    let response, result;
    try {
      response = await fetch(path, {
        headers: { "Content-Type": "application/json" },
        ...options,
        vpAwaitResponseBody: writes,
      });
      const type = response.headers.get("content-type") || "";
      if (writes && response.ok && !type.includes("application/json")) throw new Error("Geçersiz yanıt türü.");
      result = type.includes("application/json") ? await response.json() : await response.blob();
      if (writes && response.ok && (!result || typeof result !== "object" || Array.isArray(result)))
        throw new Error("Geçersiz yanıt.");
    } catch (error) {
      if (writes && (!response || response.ok || response.status >= 500)) throw uncertain(error);
      if (!response || response.ok) throw error;
      throw new Error(`İstek başarısız (${response.status}).`, { cause: error });
    }
    if (!response.ok) {
      let message = result && result.error;
      if (!message && result instanceof Blob) message = `İstek başarısız (${response.status}).`;
      if (writes && response.status >= 500) throw uncertain(new Error(message || `İstek başarısız (${response.status}).`));
      throw new Error(message || `İstek başarısız (${response.status}).`);
    }
    if (writes) response.vpShowSaved?.();
    return result;
  }

  async function apiProgress(path, payload, onProgress) {
    const uncertain = (error) => {
      const detail = error?.message ? ` Ayrıntı: ${error.message}` : "";
      const wrapped = new Error(`Belge işleminin sonucu doğrulanamadı; bazı taslaklar oluşmuş olabilir. Yeniden denemeden önce belge kayıtlarını kontrol edin.${detail}`, { cause: error });
      wrapped.resultUncertain = true;
      return wrapped;
    };
    let response;
    try {
      response = await fetch(path, {
        method: "POST",
        vpAwaitResponseBody: true,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch (error) {
      throw uncertain(error);
    }
    const contentType = response.headers.get("content-type") || "";
    if (!response.ok) {
      let error;
      try {
        error = contentType.includes("application/json") ? await response.json() : null;
      } catch (cause) {
        if (response.status >= 500) throw uncertain(cause);
        throw new Error(`İstek başarısız (${response.status}).`, { cause });
      }
      const failure = new Error(error?.error || `İstek başarısız (${response.status}).`);
      if (response.status >= 500) throw uncertain(failure);
      throw failure;
    }
    try {
      if (!contentType.includes("application/x-ndjson") || !response.body?.getReader) {
        throw new Error("Belge ilerleme yanıtı okunamadı.");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffered = "";
      let result;
      const handleLine = (line) => {
        if (!line.trim()) return;
        const event = JSON.parse(line);
        if (event.type === "progress" && Number.isInteger(event.completed) && Number.isInteger(event.total)) {
          onProgress(event.completed, event.total);
        } else if (event.type === "result" && !result) {
          result = event.result;
        } else if (event.type === "error") {
          throw new Error(event.error || "Belge grubu tamamlanamadı.");
        } else {
          throw new Error("Belge ilerleme yanıtı geçersiz.");
        }
      };
      while (true) {
        const { value, done } = await reader.read();
        buffered += decoder.decode(value || new Uint8Array(), { stream: !done });
        const lines = buffered.split("\n");
        buffered = lines.pop() || "";
        lines.forEach(handleLine);
        if (done) break;
      }
      if (buffered.trim()) handleLine(buffered);
      if (!result || !Array.isArray(result.documents) || !Array.isArray(result.failures) ||
          !result.documents.every((item) => item && typeof item.id === "string" &&
            typeof item.person_name === "string" && Array.isArray(item.dates) && item.dates.length > 0 &&
            typeof item.filename === "string" && typeof item.visibility_scope === "string") ||
          !result.failures.every((item) => item && Number.isInteger(item.employee_id) &&
            typeof item.person_name === "string" && typeof item.date === "string" &&
            typeof item.code === "string" && typeof item.reason === "string")) {
        throw new Error("Belge işlemi sonucu geçersiz.");
      }
      if (result.documents.length) response.vpShowSaved?.();
      return result;
    } catch (error) {
      throw uncertain(error);
    }
  }

  function json(method, value) {
    return { method, body: JSON.stringify(value) };
  }

  function showError(error) {
    if (window.easyAssistant && typeof window.easyAssistant.reportError === "function") {
      window.easyAssistant.reportError(error.message || "İşlem tamamlanamadı.");
      return;
    }
    if (typeof toast === "function") toast(error.message || "İşlem tamamlanamadı.", true);
    else window.alert(error.message || "İşlem tamamlanamadı.");
  }

  function ensureDialog() {
    if (dialog) return;
    dialog = document.createElement("dialog");
    dialog.id = "easy-document-workflows";
    dialog.className = "quick-entry-dialog forms-dialog";
    dialog.setAttribute("aria-labelledby", "easy-document-workflows-title");
    dialog.setAttribute("aria-describedby", "easy-document-workflows-hint");
    dialog.innerHTML = `<div class="dialog-heading">
        <div><h2 id="easy-document-workflows-title">Belgeler ve kayıtlar</h2>
        <p id="easy-document-workflows-hint"></p></div>
        <button class="icon-button dialog-close" type="button" aria-label="Kapat">×</button>
      </div><div class="easy-document-workflows-content"></div>`;
    document.body.append(dialog);
    const style = document.createElement("style");
    style.textContent = `
      #easy-document-workflows .easy-document-workflows-content { display: grid; gap: 12px; }
      #easy-document-workflows .easy-document-list { display: grid; gap: 0; }
      #easy-document-workflows .easy-document-row { padding: 14px 0; border-top: 1px solid #dce5de; }
      #easy-document-workflows .easy-document-row h3,
      #easy-document-workflows .easy-document-workflows-content h3 { margin: 8px 0; color: var(--heading-green, #214b31); font-size: 14px; }
      #easy-document-workflows .easy-document-row p { margin: 5px 0; line-height: 1.5; overflow-wrap: anywhere; }
      #easy-document-workflows .easy-document-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
      #easy-document-workflows .easy-document-preview-actions { display: flex; flex-wrap: wrap; gap: 8px; }
      #easy-document-workflows .easy-document-status { font-weight: 700; }
      #easy-document-workflows .easy-document-selection { max-height: 180px; overflow: auto; padding-left: 22px; }
      #easy-document-workflows .dialog-field { margin: 4px 0; }
      #easy-document-workflows select, #easy-document-workflows textarea { width: 100%; }
      #easy-document-workflows .easy-document-editor,
      #easy-document-workflows .easy-document-presets { display: grid; gap: 6px; margin: 0; padding: 8px 12px 12px; border: 1px solid #dce5de; }
      #easy-document-workflows .easy-document-editor legend,
      #easy-document-workflows .easy-document-presets legend { padding: 0 4px; color: var(--heading-green, #214b31); font-weight: 700; }
      #easy-document-workflows .easy-document-presets select,
      #easy-document-workflows .easy-document-presets input { flex: 1 1 200px; width: auto; min-width: 0; }
      #easy-document-workflows .easy-document-presets small { color: #5d6b63; }
      #easy-document-workflows pre { max-width: 100%; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
      #easy-document-workflows li { margin: 7px 0; overflow-wrap: anywhere; }
      #easy-document-workflows.doc-prep-mode { width: min(1220px, calc(100vw - 28px)); }
      #easy-document-workflows .doc-prep { display: grid; grid-template-columns: minmax(0, 1fr) minmax(330px, .95fr); gap: 20px; align-items: start; }
      #easy-document-workflows .doc-prep-form { display: grid; gap: 14px; min-width: 0; }
      #easy-document-workflows .doc-step { display: grid; gap: 10px; padding: 16px 18px; border: 1px solid var(--line, #dce5de); border-radius: 14px; background: var(--paper, #fff); box-shadow: 0 1px 2px #0f2a1c14; }
      #easy-document-workflows .doc-step > h3 { display: flex; align-items: center; gap: 10px; margin: 0; color: var(--ink, #1d3445); font-size: 15px; }
      #easy-document-workflows .doc-step-no { display: inline-grid; place-items: center; width: 26px; height: 26px; border-radius: 50%; background: var(--teal, #007d78); color: var(--paper, #fff); font-size: 13px; font-weight: 700; flex: none; }
      #easy-document-workflows .doc-step-hint { margin: 0; color: var(--muted, #526977); font-size: 13px; line-height: 1.45; }
      #easy-document-workflows .doc-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px 14px; }
      #easy-document-workflows .doc-grid .doc-wide { grid-column: 1 / -1; }
      #easy-document-workflows .doc-step label.dialog-field { display: grid; gap: 5px; margin: 0; font-weight: 600; font-size: 13px; }
      #easy-document-workflows .doc-step input:not([type=checkbox]):not([type=radio]), #easy-document-workflows .doc-step select,
      #easy-document-workflows .doc-step textarea { min-height: 38px; padding: 7px 10px; border: 1px solid var(--line-strong, #c6d3ca); border-radius: 8px; background: var(--paper, #fff); color: var(--ink, #1d3445); font: inherit; font-weight: 400; }
      #easy-document-workflows .doc-template { display: grid; gap: 8px; padding: 12px; border-radius: 10px; background: var(--surface-soft, color-mix(in srgb, var(--teal, #007d78) 6%, transparent)); }
      #easy-document-workflows .doc-template-actions { display: flex; flex-wrap: wrap; gap: 6px; }
      #easy-document-workflows .doc-template-actions .button { min-height: 34px; }
      #easy-document-workflows .easy-document-selection { display: flex; flex-wrap: wrap; gap: 6px; max-height: 150px; margin: 0; padding: 0; list-style: none; }
      #easy-document-workflows .easy-document-selection li { margin: 0; padding: 5px 10px; border-radius: 999px; background: var(--teal-soft, #e9f4ed); color: var(--ink, #1d3445); font-size: 12.5px; }
      #easy-document-workflows details.easy-document-presets { padding: 0; border: 0; }
      #easy-document-workflows details.easy-document-presets > summary { cursor: pointer; color: var(--ink, #1d3445); font-weight: 600; font-size: 13px; }
      #easy-document-workflows details.easy-document-presets[open] > summary { margin-bottom: 8px; }
      #easy-document-workflows details.easy-document-presets small { color: var(--muted, #526977); }
      #easy-document-workflows .doc-prep-preview { position: sticky; top: 0; display: grid; gap: 8px; min-width: 0; padding: 16px; border-radius: 14px; border: 1px solid var(--line, #dce5de); background: var(--paper, #fff); }
      #easy-document-workflows .doc-prep-preview-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
      #easy-document-workflows .doc-prep-preview-head h3 { display: flex; align-items: center; gap: 10px; margin: 0; color: var(--ink, #1d3445); font-size: 15px; }
      #easy-document-workflows .doc-prep-preview select { max-width: 100%; min-height: 34px; border-radius: 8px; }
      #easy-document-workflows #easy-document-live-status { margin: 0; color: var(--muted, #526977); font-size: 13px; overflow-wrap: anywhere; }
      #easy-document-workflows #easy-document-live-status.is-error { color: var(--danger, #a4352e); font-weight: 600; }
      #easy-document-workflows #easy-document-live-frame { width: 100%; height: min(60vh, 620px); border: 1px solid var(--line, #dce5de); border-radius: 10px; background: #e8eeea; }
      #easy-document-workflows .doc-prep-footer { position: sticky; bottom: -18px; z-index: 2; display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 4px 0 -18px; padding: 12px 0 20px; background: var(--paper, #fff); border-top: 1px solid var(--line, #dce5de); }
      #easy-document-workflows .doc-prep-footer p { flex: 1 1 260px; margin: 0; color: var(--muted, #526977); font-size: 13px; }
      #easy-document-workflows .doc-prep-footer .button-primary { min-height: 42px; padding-inline: 22px; }
      #easy-document-workflows.doc-prep-mode #easy-document-generation-result:not(:empty) { display: grid; gap: 8px; margin-top: 26px; padding: 16px; border-radius: 14px; border: 1px solid var(--line, #dce5de); background: var(--surface-soft, #f6f9f7); }
      #easy-document-workflows.doc-prep-mode #easy-document-generation-result :is(p, h3, ul) { margin: 0; }
      #easy-document-workflows.doc-prep-mode #easy-document-generation-result h3 { font-size: 14px; color: var(--ink, #1d3445); }
      #easy-document-workflows.doc-prep-mode #easy-document-generation-result > .button { justify-self: start; }
      @media (max-width: 980px) {
        #easy-document-workflows .doc-prep { grid-template-columns: 1fr; }
        #easy-document-workflows .doc-prep-preview { position: static; }
        #easy-document-workflows #easy-document-live-frame { height: 55vh; }
      }
      @media (max-width: 600px) {
        #easy-document-workflows .easy-document-actions > button { flex: 1 1 100%; }
        #easy-document-workflows .doc-step { padding: 12px; }
        #easy-document-workflows .doc-prep-footer .button { flex: 1 1 100%; }
      }`;
    document.head.append(style);
    body = dialog.querySelector(".easy-document-workflows-content");
    const requestClose = () => {
      if (closeGuard && !closeGuard()) return;
      dialog.close();
    };
    dialog.querySelector(".dialog-close").addEventListener("click", requestClose);
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) requestClose();
    });
    dialog.addEventListener("cancel", (event) => {
      if (closeGuard && !closeGuard()) event.preventDefault();
    });
    dialog.addEventListener("close", () => { closeGuard = null; });
  }

  function openPanel(title, hint, markup) {
    ensureDialog();
    closeGuard = null;
    dialog.classList.remove("doc-prep-mode");
    dialog.querySelector("#easy-document-workflows-title").textContent = title;
    dialog.querySelector("#easy-document-workflows-hint").textContent = hint;
    body.innerHTML = markup;
    if (!dialog.open) dialog.showModal();
  }

  async function people() {
    if (typeof state !== "undefined" && Array.isArray(state.people) && state.people.length) return state.people;
    const result = await api("/api/people");
    const items = Array.isArray(result) ? result : result.people || [];
    if (typeof state !== "undefined") state.people = items;
    return items;
  }

  async function downloadResponse(path) {
    let response;
    try {
      response = await fetch(path);
    } catch (error) {
      if (error instanceof TypeError || error?.cause instanceof TypeError) {
        throw new Error("Sunucuya bağlanılamadı; dosya indirilmedi. Bağlantıyı kontrol edip indirmeyi yeniden başlatın.", { cause: error });
      }
      throw error;
    }
    if (!response.ok) {
      let message = `Dosya indirilemedi (${response.status}).`;
      try { message = (await response.json()).error || message; } catch (_) { /* Keep the status message. */ }
      throw new Error(message);
    }
    try {
      return { response, blob: await response.blob() };
    } catch (error) {
      if (error instanceof TypeError) {
        throw new Error("Dosya aktarımı tamamlanamadı; dosya kaydedilmedi. Bağlantıyı kontrol edip indirmeyi yeniden başlatın.", { cause: error });
      }
      throw error;
    }
  }

  async function download(path, filename) {
    const { response, blob } = await downloadResponse(path);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    // Blob URLs don't inherit the versioned filename from the calendar response.
    const calendarName = /^attachment; filename="(vardiya-[A-Za-z0-9_-]+\.ics)"$/i
      .exec(response.headers.get("Content-Disposition") || "")?.[1];
    link.download = filename || calendarName || "belge";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return link.download;
  }

  function statusControls(item, attachment = false) {
    const status = item.status;
    const signaturesComplete = !item.signers?.length || item.signers.every((signer) => signer.status === "signed");
    const next = status === "draft" ? "printed"
      : status === "printed" && (attachment || signaturesComplete) ? "signed" : "";
    const endpoint = attachment
      ? `${API}/attachments/${encodeURIComponent(item.id)}/status`
      : `${API}/documents/${encodeURIComponent(item.id)}/status`;
    return `<span class="easy-document-status">${escape(statusLabels[status] || status)}</span>
      ${next ? `<button type="button" class="button button-outline" data-status-url="${escape(endpoint)}"
        data-next-status="${next}">${next === "printed" ? "Yazdırıldı olarak işaretle" : "İmzalandı olarak işaretle"}</button>` : ""}`;
  }

  function confirmStaffVisibility(scope, action) {
    return scope !== "staff" || window.confirm(
      `Bu belge personelin görebileceği kapsamda. ${action} öncesinde iç yönetici notu belgeye eklenmedi; kapsamı kontrol edip devam edin.`,
    );
  }

  function renderDocuments(items) {
    if (!items.length) return `<p>Henüz belge kaydı yok.</p>`;
    return `<div class="easy-document-list">${items.map((item) => `
      <article class="easy-document-row" data-document-id="${escape(item.id)}">
        <h3>${escape(item.person_name)} · ${escape(item.dates.join(", "))}</h3>
        <p>${escape(item.filename)} · ${escape(item.status_label)}
          ${item.current ? " · Güncel" : " · Kaynak plan/puantaj sonradan değişti"}
        </p>
        <p>Görünürlük: ${escape(item.visibility_label)}</p>
        ${item.internal_note ? `<p><strong>Yalnız yönetici iç notu:</strong> ${escape(item.internal_note)}</p>` : ""}
        <p>Sürüm ${escape(item.app_version)} · Kod ${escape(item.code_revision)}</p>
        ${item.signers?.length ? `<h4>İmzacı takibi</h4><ul>${item.signers.map((signer) => `<li>
          ${escape(signer.name)} · ${signer.status === "signed" ? "Tamamlandı" : "Bekliyor"}
          ${signer.status === "pending" && item.status === "printed" ? `<button type="button" class="button button-outline"
            data-document-signer="${escape(item.id)}" data-signer-id="${escape(signer.id)}">İmzayı tamamlandı olarak işaretle</button>` : ""}
        </li>`).join("")}</ul>` : "<p>İmzacı listesi tanımlanmamış.</p>"}
        ${item.status === "printed" && item.signers?.some((signer) => signer.status !== "signed")
          ? "<p role=\"status\">Belgenin genel durumu, tüm imzalar tamamlanana kadar imzalandı olmaz.</p>" : ""}
        <div class="easy-document-actions">
          <button type="button" class="button button-outline" data-preview-document="${escape(item.id)}"
            data-visibility-scope="${escape(item.visibility_scope)}">Önizle / yazdır</button>
          <button type="button" class="button button-outline" data-save-document="${escape(item.id)}"
            data-save-name="${escape(item.filename)}" data-visibility-scope="${escape(item.visibility_scope)}">Dosyayı kaydet…</button>
          ${statusControls(item)}
        </div>
        <label class="dialog-field">PDF, PNG veya JPEG ekle (en fazla 8 MB)
          <input type="file" accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg"
            data-attachment-for="${escape(item.id)}">
        </label>
        ${item.attachments.length ? `<ul>${item.attachments.map((file) => `<li>
          <button type="button" class="button button-light" data-download-attachment="${escape(file.id)}"
            data-download-name="${escape(file.filename)}">${escape(file.filename)}</button>
          ${file.same_name_changed ? `<p>Bu adla farklı içerikli ekler de kaydedilmiş.</p>` : ""}
          <p>SHA-256: <code>${escape(file.sha256)}</code></p>
          ${statusControls(file, true)}
        </li>`).join("")}</ul><p>SHA-256 yalnız dosya içeriğinin bütünlük karşılaştırması içindir; hukuki gerçekliğini kanıtlamaz.</p>` : ""}
      </article>`).join("")}</div>`;
  }

  function formatDateTime(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString("tr-TR");
  }

  function renderRetention(result) {
    const policy = result.policy;
    const reviewDocuments = result.review_documents || [];
    const policyStatus = policy
      ? `Belge oluşturulma tarihinden ${escape(policy.retention_days)} gün sonra inceleme listesine alınır.`
      : "Saklama süresi belirlenmedi; uygulama süre varsaymaz ve otomatik inceleme başlatmaz.";
    const reviewList = reviewDocuments.length
      ? `<div class="easy-document-list">${reviewDocuments.map((item) => `
          <article class="easy-document-row">
            <h4>${escape(item.person_name)} · ${escape(item.filename)}</h4>
            <p>Oluşturulma: ${escape(formatDateTime(item.created_at))} · İnceleme tarihi: ${escape(formatDateTime(item.review_due_at))}</p>
            <p>${escape(statusLabels[item.status] || item.status)} · Kayıt inceleme için listelenmiştir; silinmemiştir.</p>
            <p>Görünürlük: ${escape(item.visibility_label)}
              ${item.internal_note ? `· Yalnız yönetici iç notu: ${escape(item.internal_note)}` : ""}</p>
            <div class="easy-document-actions">
              <button type="button" class="button button-outline" data-preview-document="${escape(item.id)}"
                data-visibility-scope="${escape(item.visibility_scope)}">Önizle / incele</button>
              <button type="button" class="button button-outline" data-save-document="${escape(item.id)}"
                data-save-name="${escape(item.filename)}" data-visibility-scope="${escape(item.visibility_scope)}">Dosyayı kaydet…</button>
            </div>
          </article>`).join("")}</div>`
      : "<p>İnceleme bekleyen belge yok.</p>";
    return `<section aria-labelledby="easy-retention-title">
      <h3 id="easy-retention-title">Belge saklama ve inceleme</h3>
      <p>Kurumunuzun belirlediği süreyi girin. Süre belge oluşturulma tarihinden hesaplanır.
        Yasal süre tahmin edilmez; süresi gelen belgeler listelenir, hiçbir belge otomatik silinmez.</p>
      <label class="dialog-field" for="easy-retention-days">Kurumsal saklama süresi (gün)
        <input id="easy-retention-days" type="number" min="1" max="365000" step="1"
          value="${policy ? escape(policy.retention_days) : ""}" placeholder="Kurumun belirlediği gün sayısı">
      </label>
      <div class="easy-document-actions">
        <button type="button" class="button button-primary" data-save-retention>Süreyi kaydet</button>
        <button type="button" class="button button-outline" data-clear-retention${policy ? "" : " disabled"}>Süreyi kaldır</button>
      </div>
      <p role="status">${policyStatus}</p>
      <h4>İnceleme listesi (${reviewDocuments.length})</h4>
      ${reviewList}
    </section>`;
  }

  async function openCenter() {
    openPanel("Belge ve tutanak dosyası", "Belge oluşturma, indirme, yazdırma ve imza ayrı adımlardır.", "<p>Yükleniyor…</p>");
    try {
      const [{ documents }, retention] = await Promise.all([
        api(`${API}/documents?limit=200`),
        api(`${API}/retention`),
      ]);
      body.innerHTML = `${renderRetention(retention)}<h3>Belge kayıtları</h3>${renderDocuments(documents)}`;
    } catch (error) { showError(error); }
  }

  async function openDocumentPreview(documentId, visibilityScope = "internal") {
    openPanel("Belge önizlemesi", "Görsel düzen yaklaşık olarak gösterilir. Yazdırma bittikten sonra durumu ayrıca işaretleyebilirsiniz.", `
      <div class="easy-document-preview-actions">
        <button type="button" class="button button-light" data-back-document-center>Kayıtlara dön</button>
        <button type="button" class="button button-primary" data-print-document
          data-visibility-scope="${escape(visibilityScope)}" disabled>Yazdır</button>
      </div>
      <p role="status" id="easy-document-preview-status">Önizleme hazırlanıyor…</p>
      <iframe class="easy-document-preview-frame" title="Tutanak önizlemesi"
        sandbox="allow-same-origin allow-modals"></iframe>
      <details><summary>Metin dökümünü göster</summary><pre id="easy-document-preview-text"></pre></details>`);
    try {
      const result = await api(`${API}/documents/${encodeURIComponent(documentId)}/preview`);
      const frame = body.querySelector(".easy-document-preview-frame");
      frame.srcdoc = result.html;
      body.querySelector("#easy-document-preview-text").textContent = result.text;
      body.querySelector("#easy-document-preview-status").textContent = "Belge içeriğini kontrol edin; yazdırma ayrı bir adımdır.";
      body.querySelector("[data-print-document]").disabled = false;
    } catch (error) {
      body.querySelector("#easy-document-preview-status").textContent = error.message || "Önizleme hazırlanamadı.";
    }
  }

  async function saveDocument(documentId, suggestedName, visibilityScope = "internal") {
    if (!confirmStaffVisibility(visibilityScope, "dosyayı kaydetme")) return;
    const environment = await api("/api/environment");
    if (environment.desktop) {
      const result = await api(`${API}/documents/${encodeURIComponent(documentId)}/save`, json("POST", {}));
      if (!result.cancelled && typeof toast === "function") toast(`Belge kaydedildi: ${result.path}`);
      return;
    }
    const { blob } = await downloadResponse(`${API}/documents/${encodeURIComponent(documentId)}/file`);
    const filename = suggestedName || "TUTANAK.docx";
    const extension = filename.split(".").pop().toLowerCase();
    if (typeof saveFormBlob !== "function") throw new Error("Dosya kaydetme penceresi kullanılamıyor.");
    try {
      const savedName = await saveFormBlob(blob, extension, filename);
      if (typeof toast === "function") toast(`Belge kaydedildi: ${savedName}`);
    } catch (error) {
      if (error.name !== "AbortError") throw error;
    }
  }

  function exactCells(cells) {
    if (!Array.isArray(cells) || !cells.length || cells.length > 250) {
      throw new Error("Seçim 1-250 hücre arasında olmalıdır.");
    }
    const seen = new Set();
    return cells.map((cell) => {
      if (!cell || !Number.isSafeInteger(Number(cell.employee_id)) || Number(cell.employee_id) < 1
          || !/^\d{4}-\d{2}-\d{2}$/.test(String(cell.date))) {
        throw new Error("Seçili hücrede personel veya tarih bilgisi eksik.");
      }
      const employeeId = Number(cell.employee_id);
      const date = String(cell.date);
      const code = String(cell.code || "").trim().toLocaleUpperCase("tr-TR");
      const key = `${employeeId}|${date}`;
      if (seen.has(key)) return null;
      seen.add(key);
      return { employee_id: employeeId, date, code };
    }).filter(Boolean);
  }

  const documentCodeChoices = [
    ["G", "İşe gelmeme tutanağı"], ["S", "Yıllık izin formu"], ["Ü", "Ücretsiz izin formu"],
    ["R", "Rapor kaydı"], ["", "Genel durum / olay tutanağı"],
  ];

  function documentPresets() {
    const presets = typeof state !== "undefined" && state.uiSettings && state.uiSettings.document_presets;
    return Array.isArray(presets) ? presets : [];
  }

  async function storeDocumentPresets(presets) {
    if (typeof saveUiSettings === "function") return saveUiSettings({ document_presets: presets });
    const result = await api("/api/ui-settings", json("PUT", { document_presets: presets }));
    if (typeof state !== "undefined") state.uiSettings = result.settings;
    return result.settings;
  }

  async function openSelection(cells, options = {}) {
    let selection;
    try { selection = exactCells(cells); } catch (error) { showError(error); return; }
    let peopleList;
    let forms;
    try {
      [peopleList, { forms }] = await Promise.all([people(), api(`${API}/templates`)]);
    } catch (error) { showError(error); return; }
    const nameById = new Map(peopleList.map((person) => [Number(person.id), person.name]));
    const editable = Boolean(options.editable) && selection.length === 1;
    const draft = {
      title: "", section: "", description: "", preset: "", signers: "", eventTime: "",
      visibilityScope: "internal", internalNote: "", templates: {},
    };
    let batchUncertain = false, batchPending = false;
    let previewIndex = 0, previewTimer = 0, previewSequence = 0, baseline = "";
    const field = (selector) => body.querySelector(selector);
    const remember = () => {
      if (!field("#easy-document-description")) return;
      draft.title = field("#easy-document-title").value;
      draft.section = field("#easy-document-section").value;
      draft.description = field("#easy-document-description").value;
      draft.preset = field("#easy-document-preset").value;
      draft.signers = field("#easy-document-signers").value;
      draft.eventTime = field("#easy-document-event-time").value;
      draft.visibilityScope = field("#easy-document-visibility").value;
      draft.internalNote = field("#easy-document-internal-note").value;
      body.querySelectorAll("[data-template-code]").forEach((select) => {
        draft.templates[select.dataset.templateCode] = select.value;
      });
      if (editable) {
        const date = field("#easy-document-date").value;
        if (/^\d{4}-\d{2}-\d{2}$/.test(date)) selection[0].date = date;
        selection[0].code = field("#easy-document-code").value;
      }
    };
    const snapshot = () => JSON.stringify([draft.title, draft.section, draft.description, draft.signers,
      draft.eventTime, draft.visibilityScope, draft.internalNote, selection.map((cell) => [cell.date, cell.code])]);
    const isDirty = () => { remember(); return snapshot() !== baseline; };
    const presetCode = () => {
      const codes = [...new Set(selection.map((cell) => cell.code))];
      return codes.length === 1 && documentCodeChoices.some(([code]) => code === codes[0]) ? codes[0] : "";
    };
    const officeName = (form) => (form?.extension === "xlsx" ? "Excel" : "Word");
    const refreshPreview = async () => {
      const frame = field("#easy-document-live-frame");
      const status = field("#easy-document-live-status");
      if (!frame) return;
      remember();
      const cell = selection[Math.min(previewIndex, selection.length - 1)];
      const template = draft.templates[cell.code] || "neutral";
      const sequence = ++previewSequence;
      status.classList.remove("is-error");
      status.textContent = "Önizleme hazırlanıyor…";
      try {
        const result = await api(`${API}/documents/preview`, json("POST", {
          cell, template, section: draft.section, description: draft.description,
          title: draft.title, event_time: draft.eventTime,
        }));
        if (sequence !== previewSequence) return;
        frame.srcdoc = result.html;
        status.textContent = `${result.person} · ${result.date} · ${result.name} (.${result.extension}) · oluşturulacak belgenin aynısı`;
      } catch (error) {
        if (sequence !== previewSequence) return;
        frame.srcdoc = "";
        status.classList.add("is-error");
        status.textContent = error.message;
      }
    };
    const schedulePreview = () => {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(refreshPreview, 300);
    };
    const reloadTemplates = async () => {
      try { ({ forms } = await api(`${API}/templates`)); } catch (error) { showError(error); return; }
      if (!dialog.open) return;
      remember();
      render();
    };
    const editTemplate = async (templateId, office) => {
      const editor = window.formTemplateEditor;
      if (!editor?.openTemplate) { showError(new Error("Şablon düzenleyici bu ekranda kullanılamıyor.")); return; }
      const settings = document.querySelector("#form-settings-dialog");
      settings?.addEventListener("close", reloadTemplates, { once: true });
      try { await editor.openTemplate(templateId, { tab: "content", office }); } catch (error) { showError(error); }
    };
    const render = () => {
      const codes = [...new Set(selection.map((cell) => cell.code))];
      const templateFields = codes.map((code) => {
        const available = supportedCodes.has(code)
          ? forms.filter((item) => item.status === "active"
            && (item.category === code || item.category === "GENEL"))
            .sort((a, b) => (a.category === code ? 0 : 1) - (b.category === code ? 0 : 1))
          : [];
        const remembered = draft.templates[code];
        const chosen = remembered === "neutral" || available.some((item) => item.id === remembered)
          ? remembered : (available[0]?.id || "neutral");
        draft.templates[code] = chosen;
        const choices = [`<option value="neutral"${chosen === "neutral" ? " selected" : ""}>Durum kayıt formu (nötr)</option>`,
          ...available.map((item) =>
            `<option value="${escape(item.id)}"${item.id === chosen ? " selected" : ""}>${escape(item.name)} (.${escape(item.extension)})</option>`)]
          .join("");
        const form = available.find((item) => item.id === chosen);
        return `<div class="doc-template">
          <label class="dialog-field">${escape(codeLabels[code] || `Kod ${code || "yok"}`)} için belge
            <select data-template-code="${escape(code)}">${choices}</select>
          </label>
          <div class="doc-template-actions">${form ? `
            <button type="button" class="button button-light" data-edit-template="${escape(form.id)}">Şablonu düzenle</button>
            <button type="button" class="button button-light" data-office-template="${escape(form.id)}">${officeName(form)}'de düzenle</button>`
            : '<span class="doc-step-hint">Nötr form: personel, tarih, durum ve açıklama tablosu.</span>'}
          </div>
        </div>`;
      }).join("");
      const rows = selection.map((cell) => `<li>${escape(nameById.get(cell.employee_id) || `Personel ${cell.employee_id}`)} ·
          ${escape(cell.date)} · ${escape(codeLabels[cell.code] || cell.code || "kod yok")}</li>`).join("");
      const current = selection[0];
      const codeChoices = documentCodeChoices.some(([code]) => code === current.code)
        ? documentCodeChoices : [[current.code, `Kod ${current.code}`], ...documentCodeChoices];
      const editor = editable ? `<div class="doc-grid easy-document-editor">
          <label class="dialog-field">Tarih <input type="date" id="easy-document-date" value="${escape(current.date)}"></label>
          <label class="dialog-field">Tutanak türü <select id="easy-document-code">${codeChoices.map(([code, label]) =>
            `<option value="${escape(code)}"${code === current.code ? " selected" : ""}>${escape(label)}</option>`).join("")}</select></label>
        </div>` : "";
      const presets = documentPresets();
      const presetFields = `<details class="easy-document-presets"${draft.preset ? " open" : ""}>
          <summary>Kayıtlı metin şablonları (${presets.length})</summary>
          <div class="easy-document-actions">
            <select id="easy-document-preset" aria-label="Kayıtlı tutanak şablonu">
              <option value="">${presets.length ? "Kayıtlı şablon seçin…" : "Henüz kayıtlı şablon yok"}</option>
              ${presets.map((preset) => `<option value="${escape(preset.name)}"${preset.name === draft.preset ? " selected" : ""}>${escape(preset.name)}</option>`).join("")}
            </select>
            <button type="button" class="button button-light" id="easy-document-preset-apply"${presets.length ? "" : " disabled"}>Uygula</button>
            <button type="button" class="button button-light" id="easy-document-preset-delete"${presets.length ? "" : " disabled"}>Sil</button>
          </div>
          <div class="easy-document-actions">
            <input id="easy-document-preset-name" maxlength="60" placeholder="Yeni şablon adı" aria-label="Yeni tutanak şablonu adı">
            <button type="button" class="button button-outline" id="easy-document-preset-save">Şablon olarak kaydet</button>
          </div>
          <small>Başlık, tür, bölüm ve açıklama birlikte saklanır; sonraki tutanaklarda tek tıkla uygulanır.</small>
        </details>`;
      const previewChoices = selection.length > 1
        ? `<select id="easy-document-preview-cell" aria-label="Önizlenen kayıt">${selection.map((cell, index) =>
          `<option value="${index}"${index === previewIndex ? " selected" : ""}>${escape(nameById.get(cell.employee_id) || `Personel ${cell.employee_id}`)} · ${escape(cell.date)}</option>`).join("")}</select>`
        : "";
      openPanel(
        editable ? "Tutanak / belge hazırla" : "Seçili günler için belge",
        editable
          ? "Belge türünü seçin, bilgileri doldurun; sağdaki önizleme oluşturulacak belgenin aynısıdır."
          : "Her seçili personel/tarih için ayrı bir günlük belge hazırlanır. Aradaki günler eklenmez; kişiler birleştirilmez.",
        `<div class="doc-prep">
          <div class="doc-prep-form">
            <section class="doc-step" aria-labelledby="easy-doc-step-type">
              <h3 id="easy-doc-step-type"><span class="doc-step-no" aria-hidden="true">1</span>Belge türü</h3>
              <p class="doc-step-hint">Belgeler ve şablonlar sayfasındaki şablonlar kullanılır; düzenlediğiniz son hali geçerlidir.</p>
              ${templateFields}
              ${presetFields}
            </section>
            <section class="doc-step" aria-labelledby="easy-doc-step-people">
              <h3 id="easy-doc-step-people"><span class="doc-step-no" aria-hidden="true">2</span>Personel ve tarih</h3>
              <p class="doc-step-hint"><strong>${selection.length} kayıt</strong> · her biri ayrı belge olur.</p>
              <ul class="easy-document-selection">${rows}</ul>
              ${editor}
            </section>
            <section class="doc-step" aria-labelledby="easy-doc-step-fields">
              <h3 id="easy-doc-step-fields"><span class="doc-step-no" aria-hidden="true">3</span>Belge bilgileri</h3>
              <div class="doc-grid">
                <label class="dialog-field doc-wide">Tutanak başlığı <input id="easy-document-title" maxlength="120"
                  placeholder="Örn. İşe gelmeme tutanağı" value="${escape(draft.title)}"></label>
                <label class="dialog-field">Bölüm <input id="easy-document-section" maxlength="80" value="${escape(draft.section)}"></label>
                <label class="dialog-field">Olay saati (isteğe bağlı)
                  <input id="easy-document-event-time" type="time" value="${escape(draft.eventTime)}">
                </label>
                <label class="dialog-field doc-wide">Açıklama <textarea id="easy-document-description" maxlength="500" rows="3">${escape(draft.description)}</textarea></label>
              </div>
              <div id="easy-document-field-preview" role="status" aria-live="polite"></div>
            </section>
            <section class="doc-step" aria-labelledby="easy-doc-step-sign">
              <h3 id="easy-doc-step-sign"><span class="doc-step-no" aria-hidden="true">4</span>Görünürlük ve imza</h3>
              <div class="doc-grid">
                <label class="dialog-field">Belge görünürlük kapsamı
                  <select id="easy-document-visibility">
                    <option value="internal"${draft.visibilityScope === "internal" ? " selected" : ""}>Yalnız yönetici / iç kullanım</option>
                    <option value="staff"${draft.visibilityScope === "staff" ? " selected" : ""}>Personele gösterilebilir</option>
                  </select>
                </label>
                <label class="dialog-field">İmzacı adları (her satıra bir kişi)
                  <textarea id="easy-document-signers" maxlength="800" rows="2" placeholder="İmzacı adını yazın">${escape(draft.signers)}</textarea>
                </label>
                <label class="dialog-field doc-wide">Yalnız yönetici iç notu
                  <textarea id="easy-document-internal-note" maxlength="500" rows="2">${escape(draft.internalNote)}</textarea>
                </label>
              </div>
            </section>
          </div>
          <aside class="doc-prep-preview" aria-labelledby="easy-doc-step-preview">
            <div class="doc-prep-preview-head">
              <h3 id="easy-doc-step-preview"><span class="doc-step-no" aria-hidden="true">5</span>Önizleme</h3>
              ${previewChoices}
            </div>
            <p id="easy-document-live-status" role="status" aria-live="polite">Önizleme hazırlanıyor…</p>
            <iframe id="easy-document-live-frame" title="Oluşturulacak belgenin önizlemesi" sandbox="allow-same-origin"></iframe>
          </aside>
        </div>
        <div class="doc-prep-footer dialog-actions">
          <p>Kayıtlar <strong>Taslak</strong> olarak Belge kayıtlarına düşer; ardından önizleyip yazdırabilir veya dosyaya kaydedebilirsiniz.</p>
          ${typeof options.onBack === "function" ? `<button type="button" class="button button-light" id="easy-document-back">${escape(options.backLabel || "← Geri dön")}</button>` : ""}
          <button type="button" class="button button-primary" id="easy-document-generate"${batchUncertain || batchPending ? " disabled" : ""}>${selection.length === 1 ? "Belgeyi oluştur" : `${selection.length} ayrı belge oluştur`}</button>
        </div>
        <div id="easy-document-generation-result" role="status" aria-live="polite">${batchUncertain ? `<p>İşlem sonucu belirsiz. Yeniden denemeden önce belge kayıtlarını kontrol edin.</p><button type="button" class="button button-light" id="easy-documents-uncertain-review">Belge kayıtlarını aç</button>` : ""}</div>`,
      );
      dialog.classList.add("doc-prep-mode");
      closeGuard = () => !isDirty() || window.confirm("Hazırlanan belge bilgileri kullanılmadı. Pencere kapatılsın mı?");
      body.querySelector(".doc-prep").addEventListener("input", schedulePreview);
      body.querySelector(".doc-prep").addEventListener("change", (event) => {
        if (event.target.id === "easy-document-preview-cell") previewIndex = Number(event.target.value);
        if (event.target.matches("[data-template-code]")) { remember(); render(); return; }
        schedulePreview();
      });
      body.querySelector(".doc-prep").addEventListener("click", (event) => {
        const edit = event.target.closest("[data-edit-template]");
        const office = event.target.closest("[data-office-template]");
        if (edit) editTemplate(edit.dataset.editTemplate, false);
        if (office) editTemplate(office.dataset.officeTemplate, true);
      });
      refreshPreview();
      field("#easy-documents-uncertain-review")?.addEventListener("click", openCenter);
      if (editable) {
        field("#easy-document-date").addEventListener("change", () => { remember(); render(); });
        field("#easy-document-code").addEventListener("change", () => { remember(); render(); });
      }
      const renderFieldPreview = () => {
        const time = field("#easy-document-event-time").value;
        field("#easy-document-field-preview").innerHTML = time
          ? `<p>Belge önizlemesi · Olay saati: <strong>${escape(time)}</strong></p>`
          : '<p>Belge önizlemesi · Olay saati: <button type="button" class="button button-light" data-document-field="event_time">[Olay saati]</button></p>';
      };
      renderFieldPreview();
      field("#easy-document-event-time").addEventListener("input", () => { remember(); renderFieldPreview(); });
      field("#easy-document-field-preview").addEventListener("click", (event) => {
        if (event.target.closest('[data-document-field="event_time"]')) {
          const sourceField = field("#easy-document-event-time");
          sourceField.scrollIntoView({ block: "center", inline: "nearest" });
          sourceField.focus({ preventScroll: true });
        }
      });
      field("#easy-document-back")?.addEventListener("click", () => {
        dialog.close();
        options.onBack();
      });
      field("#easy-document-preset-apply").addEventListener("click", () => {
        remember();
        const preset = documentPresets().find((item) => item.name === draft.preset);
        if (!preset) { showError(new Error("Uygulanacak şablonu seçin.")); return; }
        Object.assign(draft, {
          title: preset.title || "", section: preset.section || "", description: preset.description || "",
          eventTime: preset.event_time || "",
        });
        if (editable && documentCodeChoices.some(([code]) => code === preset.code)) selection[0].code = preset.code;
        render();
        if (typeof toast === "function") toast(`“${preset.name}” şablonu uygulandı.`);
      });
      field("#easy-document-preset-delete").addEventListener("click", async (event) => {
        remember();
        if (!draft.preset) { showError(new Error("Silinecek şablonu seçin.")); return; }
        if (!window.confirm(`“${draft.preset}” tutanak şablonu silinsin mi?`)) return;
        event.currentTarget.disabled = true;
        try {
          await storeDocumentPresets(documentPresets().filter((item) => item.name !== draft.preset));
          draft.preset = "";
          render();
          if (typeof toast === "function") toast("Tutanak şablonu silindi.");
        } catch (error) { showError(error); event.currentTarget.disabled = false; }
      });
      field("#easy-document-preset-save").addEventListener("click", async (event) => {
        const button = event.currentTarget;
        const name = field("#easy-document-preset-name").value.trim().replace(/\s+/g, " ");
        remember();
        if (!name) { showError(new Error("Şablon için bir ad yazın.")); field("#easy-document-preset-name").focus(); return; }
        const existing = documentPresets();
        const replaced = existing.some((item) => item.name.toLowerCase() === name.toLowerCase());
        if (replaced && !window.confirm(`“${name}” adlı şablon güncellensin mi?`)) return;
        const preset = {
          name, title: draft.title.trim(), code: presetCode(), section: draft.section.trim(),
          description: draft.description.trim(), event_time: draft.eventTime,
        };
        button.disabled = true;
        try {
          await storeDocumentPresets([...existing.filter((item) => item.name.toLowerCase() !== name.toLowerCase()), preset]);
          draft.preset = name;
          render();
          if (typeof toast === "function") toast(replaced ? "Tutanak şablonu güncellendi." : "Tutanak şablonu kaydedildi.");
        } catch (error) { showError(error); button.disabled = false; }
      });
      let generatedDocuments = [];
      let failedCells = [];
      let batchProgressStatus = "";
      const markBatchUncertain = () => {
        batchUncertain = true;
        const generate = field("#easy-document-generate");
        if (generate) generate.disabled = true;
        const node = field("#easy-document-generation-result");
        if (!node) return;
        const progress = node.querySelector("[data-batch-progress]");
        if (progress) progress.textContent = "İşlem sonucu belirsiz; belge kayıtlarını kontrol edin.";
        node.querySelector("#easy-documents-retry")?.setAttribute("disabled", "");
        if (!node.querySelector("#easy-documents-uncertain-review")) {
          node.insertAdjacentHTML("beforeend", `<p>Yeniden denemeden önce belge kayıtlarını kontrol edin.</p>
            <button type="button" class="button button-light" id="easy-documents-uncertain-review">Belge kayıtlarını aç</button>`);
          node.querySelector("#easy-documents-uncertain-review").addEventListener("click", openCenter);
        }
      };
      const updateBatchProgress = (completed, total) => {
        batchProgressStatus = `${completed}/${total} belge işlendi; ${Math.max(0, total - completed)} kaldı. Taslaklar grup bitince kaydedilir.`;
        const node = field("#easy-document-generation-result");
        let progress = node.querySelector("[data-batch-progress]");
        if (!progress) {
          progress = document.createElement("p");
          progress.dataset.batchProgress = "";
          progress.setAttribute("role", "status");
          progress.setAttribute("aria-live", "polite");
          node.prepend(progress);
        }
        progress.textContent = batchProgressStatus;
      };
      const renderBatchResult = () => {
        const resultNode = field("#easy-document-generation-result");
        const documentRows = generatedDocuments.map((item) => `<li>${escape(item.person_name)} · ${escape(item.dates[0])} ·
          <button type="button" class="button button-outline" data-preview-document="${escape(item.id)}"
            data-visibility-scope="${escape(item.visibility_scope)}">Önizle / yazdır</button>
          <button type="button" class="button button-outline" data-save-document="${escape(item.id)}"
            data-save-name="${escape(item.filename)}" data-visibility-scope="${escape(item.visibility_scope)}">Dosyayı kaydet</button></li>`).join("");
        const failures = failedCells.map((item) => `<li>${escape(item.person_name)} · ${escape(item.date)} ·
          ${escape(codeLabels[item.code] || item.code || "kod yok")}: ${escape(item.reason)}</li>`).join("");
        resultNode.innerHTML = `${batchProgressStatus ? `<p data-batch-progress role="status" aria-live="polite">${escape(batchProgressStatus)}</p>` : ""}
          <p>${generatedDocuments.length} başarılı, ${failedCells.length} başarısız belge.
            Oluşturulan taslaklar yazdırılmış veya imzalanmış sayılmaz.</p>
          <h3>Başarılı belgeler</h3>${documentRows ? `<p>Görünürlük kapsamı: ${escape(generatedDocuments[0].visibility_label)}.</p><ul>${documentRows}</ul>` : "<p>Henüz başarılı belge yok.</p>"}
          <h3>Başarısız belgeler ve nedenleri</h3>${failures ? `<ul>${failures}</ul>` : "<p>Başarısız belge yok.</p>"}
          ${failedCells.length ? `<button type="button" class="button button-light" id="easy-documents-retry">
            Yalnız başarısızları yeniden dene (${failedCells.length})</button>` : ""}
          <button type="button" class="button button-light" id="easy-documents-refresh">Belge kayıtlarını aç</button>`;
        resultNode.querySelector("#easy-documents-refresh").addEventListener("click", openCenter);
        resultNode.scrollIntoView?.({ block: "end", behavior: "smooth" });
        resultNode.querySelector("#easy-documents-retry")?.addEventListener("click", async (event) => {
          const button = event.currentTarget;
          if (batchPending || batchUncertain) return;
          if (!confirmStaffVisibility(draft.visibilityScope, "başarısız belgeleri yeniden oluşturma")) return;
          batchPending = true;
          button.disabled = true;
          button.textContent = "Başarısız belgeler yeniden deneniyor…";
          try {
            const retryCells = failedCells.map(({ employee_id, date, code }) => ({ employee_id, date, code }));
            updateBatchProgress(0, retryCells.length);
            const result = await sendBatch(retryCells, updateBatchProgress);
            generatedDocuments = generatedDocuments.concat(result.documents);
            failedCells = result.failures;
            batchProgressStatus = `${retryCells.length}/${retryCells.length} belge işlendi; 0 kaldı. İşlem tamamlandı.`;
            renderBatchResult();
          } catch (error) {
            showError(error);
            if (error.resultUncertain) markBatchUncertain();
            else {
              button.disabled = false;
              button.textContent = `Yalnız başarısızları yeniden dene (${failedCells.length})`;
            }
          } finally {
            batchPending = false;
          }
        });
      };
      const sendBatch = (cells, onProgress) => {
        const templates = {};
        body.querySelectorAll("[data-template-code]").forEach((select) => {
          templates[select.dataset.templateCode] = select.value;
        });
        return apiProgress(`${API}/documents/batch-progress`, {
          cells,
          templates,
          section: draft.section.trim(),
          description: draft.description.trim(),
          title: draft.title.trim(),
          signers: draft.signers.split(/\r?\n/).map((name) => name.trim()).filter(Boolean),
          event_time: draft.eventTime,
          visibility_scope: draft.visibilityScope,
          internal_note: draft.internalNote.trim(),
        }, onProgress);
      };
      field("#easy-document-generate").addEventListener("click", async (event) => {
        const button = event.currentTarget;
        if (batchPending || batchUncertain) return;
        remember();
        if (!confirmStaffVisibility(draft.visibilityScope, "belge oluşturma")) return;
        if (editable && !/^\d{4}-\d{2}-\d{2}$/.test(field("#easy-document-date").value)) {
          showError(new Error("Tutanak için geçerli bir tarih seçin."));
          return;
        }
        batchPending = true;
        button.disabled = true;
        updateBatchProgress(0, selection.length);
        try {
          const result = await sendBatch(selection, updateBatchProgress);
          generatedDocuments = result.documents;
          failedCells = result.failures;
          baseline = snapshot();
          batchProgressStatus = `${selection.length}/${selection.length} belge işlendi; 0 kaldı. İşlem tamamlandı.`;
          renderBatchResult();
        } catch (error) {
          showError(error);
          if (error.resultUncertain) markBatchUncertain();
          else {
            const currentButton = field("#easy-document-generate");
            if (currentButton) currentButton.disabled = false;
          }
        } finally {
          batchPending = false;
        }
      });
    };
    render();
    remember();
    baseline = snapshot();
  }

  async function openRelated() {
    const initialMonth = typeof state !== "undefined" && state.attendanceMonth || new Date().toISOString().slice(0, 7);
    openPanel("İlişkili kayıtlar", "Plan veya puantaj sürümü değiştiğinde eski onayları ve belgeleri bulun.", `
      <label class="dialog-field">Ay <input id="easy-related-month" type="month" value="${escape(initialMonth)}"></label>
      <button type="button" class="button button-primary" id="easy-related-load">Güncelliği denetle</button>
      <div id="easy-related-results" role="status"></div>`);
    body.querySelector("#easy-related-load").addEventListener("click", async () => {
      try {
        const month = body.querySelector("#easy-related-month").value;
        const result = await api(`${API}/related?month=${encodeURIComponent(month)}`);
        const approvals = result.stale_approvals.map((item) =>
          `<li>${escape(item.step)} · ${escape(item.name)} · Onay kaynağı değişti</li>`).join("");
        const documents = result.stale_documents.map((item) =>
          `<li>${escape(item.person_name)} · ${escape(item.dates.join(", "))} · ${escape(item.filename)}</li>`).join("");
        body.querySelector("#easy-related-results").innerHTML =
          `<h3>${escape(month)} · mevcut kaynak sürümleri</h3>
          <pre>${escape(JSON.stringify(result.revisions, null, 2))}</pre>
          <h3>Eski onaylar</h3><ul>${approvals || "<li>Eski onay yok.</li>"}</ul>
          <h3>Eski belgeler</h3><ul>${documents || "<li>Eski belge yok.</li>"}</ul>`;
      } catch (error) { showError(error); }
    });
  }

  async function openCalculation(employeeId = null) {
    const [peopleList] = await Promise.all([people()]);
    const month = typeof state !== "undefined" && state.attendanceMonth || new Date().toISOString().slice(0, 7);
    const options = peopleList.map((person) =>
      `<option value="${person.id}">${escape(person.name)}${person.active ? "" : " (pasif)"}</option>`).join("");
    openPanel("Hesap açıklaması", "Var olan puantaj/bakiye hesabını açar; yeni hesap kuralı uygulanmaz.", `
      <label class="dialog-field">Ay <input id="easy-calculation-month" type="month" value="${escape(month)}"></label>
      <label class="dialog-field">Personel <select id="easy-calculation-person">${options}</select></label>
      <button type="button" class="button button-primary" id="easy-calculation-load">Açıklamayı göster</button>
      <div id="easy-calculation-result" role="status"></div>`);
    if (employeeId != null) {
      const select = body.querySelector("#easy-calculation-person");
      if ([...select.options].some((option) => option.value === String(employeeId))) {
        select.value = String(employeeId);
      }
    }
    for (const selector of ["#easy-calculation-month", "#easy-calculation-person"]) {
      body.querySelector(selector).addEventListener("change", () => {
        body.querySelector("#easy-calculation-result").textContent = "";
      });
    }
    body.querySelector("#easy-calculation-load").addEventListener("click", async () => {
      try {
        const selectedMonth = body.querySelector("#easy-calculation-month").value;
        const employee = body.querySelector("#easy-calculation-person").value;
        const result = await api(`${API}/calculation?month=${encodeURIComponent(selectedMonth)}&employee_id=${encodeURIComponent(employee)}`);
        const labels = {
          name: "Personel", active: "Aktif personel", has_opening: "Kayıtlı açılış bakiyesi",
          annual_leave_opening_days: "Yıllık izin açılışı (gün)",
          annual_leave_used_days: "Kullanılan yıllık izin (gün)",
          annual_leave_remaining_days: "Kalan yıllık izin (gün)",
          overtime_opening_hours: "Devreden fazla mesai (saat)",
          overtime_reported_hours: "Dönem fazla mesaisi (saat)",
          overtime_tracked_hours: "Toplam takip edilen fazla mesai (saat)",
          sick_days: "Raporlu gün", unpaid_leave_days: "Ücretsiz izin günü", absence_days: "İşe gelinmeyen gün",
        };
        const entries = Object.entries(labels).filter(([key]) => key in result.result).map(([key, label]) => {
          const value = result.result[key];
          return `<tr><th scope="row">${escape(label)}</th><td>${escape(typeof value === "boolean" ? value ? "Evet" : "Hayır" : value)}</td></tr>`;
        }).join("");
        const manual = result.manual_overrides.map((item) =>
          `<li>${escape(item.date)} · ${escape(item.code)} · Elle girildi</li>`).join("");
        const daily = result.daily_rows.map((item) => `<tr>
          <th scope="row">${escape(item.date)}</th><td>${escape(item.code || "—")}</td>
          <td>${escape(({ manual: "Elle girildi", schedule: "Vardiya planı" })[item.source] || "Kaynak yok")}</td><td>${escape(item.worked_hours)}</td>
          <td>${escape(item.worked_minutes ?? "—")}</td>
          <td>${escape(item.break_hours)} sa (${escape(item.break_minutes ?? "—")} dk)</td>
          <td>${escape(item.holiday_hours)} sa (${escape(item.holiday_minutes ?? "—")} dk)</td>
          <td>${escape(item.daily_limit_hours)} sa (${escape(item.daily_limit_minutes ?? "—")} dk)</td>
          <td>${escape(item.overtime_hours)} sa (${escape(item.overtime_minutes ?? "—")} dk)</td></tr>`).join("");
        const leave = result.annual_leave_equation;
        const totals = result.monthly_totals;
        const target = body.querySelector("#easy-calculation-result");
        if (!target || body.querySelector("#easy-calculation-month").value !== selectedMonth
            || body.querySelector("#easy-calculation-person").value !== employee) return;
        const settings = result.overtime_settings;
        const breaks = (settings.break_rules || []).map(([hours, minutes]) =>
          `Çalışma eşiği ${hours} saat / ${minutes} dakika mola`).join("; ") || "Mola kuralı yok";
        target.innerHTML =
          `<p>${escape(result.notice)}</p><table><tbody>${entries}</tbody></table>
          <h3>Yıllık izin hesabı</h3>
          <p>${escape(leave.opening_days)} açılış − ${escape(leave.used_days)} kullanılan =
            <strong>${escape(leave.remaining_days)} gün</strong> kalan</p>
          <h3>${escape(selectedMonth)} çalışma kaynağı ve günlük döküm</h3>
          <div class="table-scroll"><table><thead><tr><th>Tarih</th><th>Kod</th><th>Kaynak</th>
            <th>Çalışma (sa)</th><th>Çalışma (dk)</th><th>Mola</th><th>Tatil</th><th>Günlük sınır</th><th>FM</th></tr></thead><tbody>${daily}</tbody></table></div>
          <h3>Var olan aylık toplamlar</h3>
          <p>Hesaplanan FM: ${escape(totals.overtime_computed_hours)} sa · Puantaja yazılan:
            ${escape(totals.overtime_hours)} sa${totals.overtime_manual ? " (elle girilen FM kullanılıyor)" : ""}</p>
          <p>Uygulanan kural: ${escape(result.overtime_rule_effective_date || "Yürürlük tarihi kayıtlı değil")} ·
            ${escape(result.overtime_rule_date_note)} Günlük sınır ${escape(settings.daily_limit_hours)} saat;
            ${escape(breaks)}. Limit kaynağı: ${escape(result.overtime_rule_source.daily_limit)};
            mola kaynağı: ${escape(result.overtime_rule_source.break)}.</p>
          <p>${escape(result.rounding.display)} Hesap dakika hassasiyetindedir; saat yuvarlaması yalnız gösterim içindir.</p>
          <h3>Dakika yuvarlama denemesi</h3>
          <p>Yalnız bu açıklamadaki günlük çalışma süreleri üzerinde örnek hesaplama yapar. Seçim kaydedilmez;
            puantajı, fazla mesaiyi, bordroyu veya Excel çıktılarını değiştirmez. Süreler vardiya hesabından gelir, fiili giriş-çıkış değildir.</p>
          <label class="dialog-field">Dakika aralığı
            <select id="easy-rounding-unit"><option value="1">1 dakika (değişiklik yok)</option>
              <option value="5">5 dakika</option><option value="10">10 dakika</option><option value="15">15 dakika</option>
              <option value="30">30 dakika</option><option value="60">60 dakika</option></select></label>
          <label class="dialog-field">Yuvarlama yönü
            <select id="easy-rounding-mode"><option value="nearest">En yakın (tam orta yukarı)</option>
              <option value="down">Aşağı</option><option value="up">Yukarı</option></select></label>
          <div id="easy-rounding-preview" aria-live="polite"></div>
          <h3>Bu ay elle girilen puantaj düzeltmeleri</h3><ul>${manual || "<li>Elle girilen düzeltme yok.</li>"}</ul>`;
        const preview = target.querySelector("#easy-rounding-preview");
        const renderRounding = () => {
          const unit = Number(target.querySelector("#easy-rounding-unit").value);
          const mode = target.querySelector("#easy-rounding-mode").value;
          const valid = result.daily_rows.filter((row) => Number.isSafeInteger(row.worked_minutes) && row.worked_minutes >= 0);
          if (!valid.length) {
            preview.innerHTML = "<p>Önizlenecek dakika verisi yok.</p>";
            return;
          }
          let original = 0, rounded = 0;
          const rows = valid.map((row) => {
            const value = row.worked_minutes;
            const quotient = value / unit;
            const adjusted = (mode === "down" ? Math.floor(quotient) :
              mode === "up" ? Math.ceil(quotient) : Math.floor(quotient + 0.5)) * unit;
            original += value;
            rounded += adjusted;
            return `<tr><th scope="row">${escape(row.date)}</th><td>${value}</td><td>${adjusted}</td><td>${adjusted - value}</td></tr>`;
          }).join("");
          const omitted = result.daily_rows.length - valid.length;
          preview.innerHTML = `<p>Günlük sonuçların toplamı: ${original} dk → <strong>${rounded} dk</strong>
            (fark ${rounded - original} dk). Aylık toplam ayrıca yuvarlanmaz.
            ${omitted ? `${omitted} gün için dakika verisi bulunmadığından toplam dışında bırakıldı.` : ""}</p>
            <div class="table-scroll"><table><thead><tr><th>Tarih</th><th>Önce (dk)</th><th>Deneme (dk)</th>
              <th>Fark (dk)</th></tr></thead><tbody>${rows}</tbody></table></div>`;
        };
        target.querySelector("#easy-rounding-unit").addEventListener("change", renderRounding);
        target.querySelector("#easy-rounding-mode").addEventListener("change", renderRounding);
        renderRounding();
      } catch (error) { showError(error); }
    });
    if (employeeId != null) body.querySelector("#easy-calculation-load").click();
  }

  async function openShares() {
    const [peopleList, { shares }] = await Promise.all([people(), api(`${API}/shares`)]);
    const month = typeof state !== "undefined" && state.scheduleMonth || new Date().toISOString().slice(0, 7);
    const options = peopleList.filter((person) => Number.isSafeInteger(person.id) && person.id > 0)
      .map((person) => `<option value="${person.id}">${escape(person.name)}</option>`).join("")
      || '<option value="">Güvenle seçilebilen personel yok</option>';
    const renderShares = (items) => items.length ? items.map((share) => `<li>${escape(share.person_name)} · ${escape(share.month)} ·
        ${share.active ? `sona erer ${escape(share.expires_at)}` : "süresi dolmuş / iptal edilmiş"}
        ${share.active ? `<button type="button" class="button button-outline" data-revoke-share="${escape(share.id)}">İptal et</button>` : ""}
      </li>`).join("") : "<li>Paylaşım yok.</li>";
    openPanel("Yayımlanmış vardiya paylaşımı", "Telefon bağlantısı yalnızca yerel ağ görünümü açıkken üretilebilir. Kişiye özel bağlantı sadece yayımlanmış vardiya planını gösterir; puantaj ve diğer kayıtlar paylaşılmaz.", `
      <form id="easy-share-form">
        <label class="dialog-field">Personel <select name="employee_id" required>${options}</select></label>
        <label class="dialog-field">Yayımlanmış ay <input name="month" type="month" value="${escape(month)}" required></label>
        <label class="dialog-field">Bağlantı geçerliliği
          <select name="days"><option value="1">1 gün</option><option value="7" selected>7 gün</option>
            <option value="14">14 gün</option><option value="30">30 gün</option></select>
        </label>
        <button class="button button-primary" type="submit">Güvenli bağlantı oluştur</button>
        <button class="button button-outline" id="easy-share-calendar" type="button" aria-describedby="easy-calendar-help">Takvim dosyasını indir (.ics)</button>
        <p id="easy-calendar-help">Bu dosya yalnızca seçili kişinin yayımlanmış vardiyalarını ve plan sürümünü içerir. Takviminiz otomatik güncellenmez. Plan değişirse yeni dosyayı indirip takviminize yeniden aktarın.</p>
      </form><div id="easy-share-result" role="status"></div>
      <h3>Mevcut bağlantılar</h3>
      <ul data-share-list>${renderShares(shares)}</ul>`);
    const shareList = body.querySelector("[data-share-list]");
    const shareResult = body.querySelector("#easy-share-result");
    body.querySelector("#easy-share-calendar").addEventListener("click", async (event) => {
      const form = event.currentTarget.form;
      const { employee_id, month } = form.elements;
      if (!employee_id.reportValidity() || !month.reportValidity()) return;
      const payload = { employee_id: Number(employee_id.value), month: month.value };
      const status = body.querySelector("#easy-share-result");
      try {
        const environment = await api("/api/environment");
        if (environment.desktop) {
          const result = await api(`${API}/calendar/save`, json("POST", payload));
          if (result.cancelled) {
            status.textContent = "Kaydetme iptal edildi; dosya oluşturulmadı.";
          } else if (result.verified) {
            status.innerHTML = `<p>${escape(result.person_name)} · ${escape(result.month)} takvimi kaydedildi ve doğrulandı.</p>
              <p>Plan sürümü: ${escape(result.plan_version)} · Dosya: ${escape(result.path)}</p>
              <p>SHA-256: ${escape(result.sha256)}</p>`;
          } else {
            throw new Error("Takvim dosyasının erişimi doğrulanamadı.");
          }
        } else {
          const filename = await download(`${API}/calendar?${new URLSearchParams(payload)}`);
          status.textContent = `İndirme başlatıldı: ${filename}. Dosyanın kaydedildiği tarayıcıdan doğrulanamaz.`;
        }
      }
      catch (error) { showError(error); }
    });
    body.querySelector("#easy-share-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const submit = form.querySelector('button[type="submit"]');
      if (submit.disabled) return;
      submit.disabled = true;
      const payload = {
        employee_id: Number(form.elements.employee_id.value),
        month: form.elements.month.value,
        days: Number(form.elements.days.value),
      };
      try {
        const phone = await api("/api/workspace/phone");
        const origins = phone.running ? [...new Set((phone.urls || []).flatMap((raw) => {
          try {
            const url = new URL(raw);
            if (!["http:", "https:"].includes(url.protocol)
                || !url.hostname || /^(localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[?::1\]?)$/i.test(url.hostname)) return [];
            return [url.origin];
          } catch (_) { return []; }
        }))] : [];
        if (!origins.length) {
          throw new Error("Telefon bağlantısını oluşturmak için önce yerel ağ telefon görünümünü açın.");
        }
        const { share } = await api(`${API}/shares`, json("POST", payload));
        const urls = origins.map((origin) => `${origin}/document-share/${encodeURIComponent(share.token)}`);
        const url = urls[0];
        shareResult.innerHTML = `<p>Bağlantı yalnızca bir kez gösterilir. Son kullanma: ${escape(share.expires_at)}</p>
          <ul>${urls.map((item) => `<li><a href="${escape(item)}" target="_blank" rel="noopener noreferrer">${escape(item)}</a></li>`).join("")}</ul>
          <button type="button" class="button button-outline" id="easy-share-copy">Bağlantıyı kopyala</button>`;
        shareResult.querySelector("#easy-share-copy").addEventListener("click", async () => {
          try { await navigator.clipboard.writeText(url); toast("Bağlantı kopyalandı."); }
          catch (_) { showError(new Error("Panoya kopyalanamadı; bağlantıyı seçip kopyalayın.")); }
        });
        try {
          const updated = await api(`${API}/shares`);
          shareList.innerHTML = renderShares(updated.shares);
        } catch (error) {
          const warning = document.createElement("p");
          warning.className = "reports-warning";
          warning.textContent = `Bağlantı oluşturuldu ancak liste yenilenemedi: ${error.message}. Bağlantıyı kaydettikten sonra listeyi yeniden açın.`;
          shareResult.append(warning);
        }
      } catch (error) { showError(error); }
      finally { submit.disabled = false; }
    });
  }

  async function openBackups() {
    openPanel("Yedeği incele", "Yedek salt okunur açılır; geri yükleme, şema geçişi ve yönetici hesabı/parolası gösterimi yapılmaz.", "<p>Yedekler yükleniyor…</p>");
    try {
      const [{ backups }, historyResult] = await Promise.all([
        api("/api/backups"), api(`${API}/backup-rehearsal-history`).then(
          (result) => ({ history: result.history }), (error) => ({ error }),
        ),
      ]);
      body.innerHTML = (backups.length ? `<ul>${backups.map((item) => `<li>
        ${escape(item.id)} · ${escape(item.created_at)} · ${escape(item.size_bytes)} bayt
        <button type="button" class="button button-outline" data-inspect-backup="${escape(item.id)}">Özetini incele</button>
        </li>`).join("")}</ul><div id="easy-backup-result" role="status"></div>` : "<p>İncelenecek yedek yok.</p>")
        + `<div id="easy-backup-history"></div>`;
      if (historyResult.error) {
        body.querySelector("#easy-backup-history").textContent =
          `Prova geçmişi okunamadı: ${historyResult.error.message}`;
      } else renderBackupHistory(historyResult.history);
    } catch (error) { showError(error); }
  }

  function renderBackupHistory(history) {
    const target = body.querySelector("#easy-backup-history");
    const rows = [...history].reverse().map((item) => {
      const periods = [["schedule", "Vardiya"], ["attendance", "Puantaj"]].map(([kind, label]) => {
        const check = item.checks?.[kind];
        return check ? `${label}: ${check.month} (${check.sheets} sayfa)` : `${label}: kayıtlı ay yok`;
      }).join(" · ");
      const backupAge = item.backup_age_seconds == null ? "Hesaplanamadı (dosya zamanı gelecekte)"
        : `${item.backup_age_seconds} sn`;
      return `<li>${escape(item.completed_at)} · ${escape(item.backup_id)} · ${escape(periods)}
        · Prova: ${escape(item.recovery_time_seconds)} sn · Dosya zamanı yaşı: ${escape(backupAge)}</li>`;
    }).join("");
    target.innerHTML = `<h3>Kaydedilen başarılı prova ölçümleri</h3>
      <p>En fazla son 20 kayıt gösterilir. Dosya zamanı yaşı, değiştirilebilen dosya zamanından hesaplanır; gerçek veri kaybını veya çalışır ortama dönüşü kanıtlamaz. Bu ölçümler hedeflerle karşılaştırma değildir.</p>
      ${rows ? `<ul>${rows}</ul>` : "<p>Henüz kaydedilmiş ölçüm yok.</p>"}`;
  }

  async function openExports() {
    openPanel("Çıktı sürüm izleri", "Belgedeki kodla kaynağı, sürümü ve güncelliği arayın.", "<p>İzler yükleniyor…</p>");
    try {
      const { exports } = await api(`${API}/exports`);
      body.innerHTML = `<form id="easy-export-lookup-form" class="easy-document-actions">
          <label class="dialog-field">Belgedeki çıktı kodu <input id="easy-export-code" maxlength="19"
            placeholder="EX-1A2B3C4D5E6F7788" autocomplete="off"></label>
          <button type="submit" class="button button-primary">Kodla ara</button>
        </form><div id="easy-export-lookup-result" role="status"></div>
        <h3>Son kayıtlı çıktılar</h3>
        ${exports.length ? `<div class="easy-document-list">${exports.map((item) => `
        <article class="easy-document-row"><h3>${escape(item.code)} · ${escape(item.filename)} · ${escape(item.month)}</h3>
          <p>${escape(item.type)} · ${item.current ? "Kaynak güncel" : "Kaynak sonradan değişmiş"}</p>
          ${item.template_revision ? `<p>Şablon sürümü <code>${escape(item.template_revision)}</code></p>` : ""}
          <p>Sürüm ${escape(item.app_version)} · Kod ${escape(item.code_revision)}</p>
          <p>SHA-256 <code>${escape(item.sha256)}</code></p>
          <pre>${escape(JSON.stringify(item.source_revisions, null, 2))}</pre>
        </article>`).join("")}</div>` : "<p>Henüz izlenebilir bir çıktı yok.</p>"}`;
    } catch (error) { showError(error); }
  }

  function renderExport(item) {
    return `<article class="easy-document-row"><h3>${escape(item.code)} · ${escape(item.filename)} · ${escape(item.month)}</h3>
      <p>${escape(item.type)} · ${item.current ? "Kaynak güncel" : "Kaynak sonradan değişmiş"}</p>
      ${item.template_revision ? `<p>Şablon sürümü <code>${escape(item.template_revision)}</code></p>` : ""}
      <p>Sürüm ${escape(item.app_version)} · Kod ${escape(item.code_revision)}</p>
      <p>SHA-256 <code>${escape(item.sha256)}</code></p>
      <pre>${escape(JSON.stringify(item.source_revisions, null, 2))}</pre></article>`;
  }

  function bindDelegates() {
    body.addEventListener("click", async (event) => {
      const button = event.target.closest("button");
      if (!button || busy) return;
      try {
        if (button.dataset.downloadDocument) {
          if (!confirmStaffVisibility(button.dataset.visibilityScope, "dosyayı indirme")) return;
          await download(`${API}/documents/${encodeURIComponent(button.dataset.downloadDocument)}/file`, button.dataset.downloadName);
        } else if (button.dataset.previewDocument) {
          if (!confirmStaffVisibility(button.dataset.visibilityScope, "önizleme")) return;
          await openDocumentPreview(button.dataset.previewDocument, button.dataset.visibilityScope);
        } else if (button.hasAttribute("data-print-document")) {
          if (!confirmStaffVisibility(button.dataset.visibilityScope, "yazdırma")) return;
          const frame = body.querySelector(".easy-document-preview-frame");
          if (!frame?.contentWindow) throw new Error("Önizleme penceresi hazır değil.");
          frame.contentWindow.focus();
          frame.contentWindow.print();
        } else if (button.hasAttribute("data-back-document-center")) {
          await openCenter();
        } else if (button.dataset.saveDocument) {
          await saveDocument(button.dataset.saveDocument, button.dataset.saveName, button.dataset.visibilityScope);
        } else if (button.hasAttribute("data-save-retention")) {
          const input = body.querySelector("#easy-retention-days");
          if (!input.reportValidity()) return;
          busy = true;
          button.disabled = true;
          await api(`${API}/retention`, json("PUT", { retention_days: input.valueAsNumber }));
          await openCenter();
        } else if (button.hasAttribute("data-clear-retention")) {
          if (!window.confirm("Saklama süresi kaldırılır; inceleme listesi kapanır ancak belgeler silinmez. Devam edilsin mi?")) return;
          busy = true;
          button.disabled = true;
          await api(`${API}/retention`, json("PUT", { retention_days: null }));
          await openCenter();
        } else if (button.dataset.downloadAttachment) {
          await download(`${API}/attachments/${encodeURIComponent(button.dataset.downloadAttachment)}/file`, button.dataset.downloadName);
        } else if (button.dataset.statusUrl) {
          busy = true;
          await api(button.dataset.statusUrl, json("PUT", { status: button.dataset.nextStatus }));
          await openCenter();
        } else if (button.dataset.documentSigner) {
          busy = true;
          await api(`${API}/documents/${encodeURIComponent(button.dataset.documentSigner)}/signers`, json("PUT", {
            signer_id: button.dataset.signerId,
            status: "signed",
          }));
          await openCenter();
        } else if (button.dataset.revokeShare) {
          if (!window.confirm("Bu kişisel vardiya bağlantısını iptal edilsin mi?")) return;
          await api(`${API}/shares/${encodeURIComponent(button.dataset.revokeShare)}/revoke`, json("POST", {}));
          await openShares();
        } else if (button.dataset.inspectBackup) {
          const { inspection } = await api(`${API}/backup-inspection?id=${encodeURIComponent(button.dataset.inspectBackup)}`);
          const result = body.querySelector("#easy-backup-result");
          const choices = Object.entries({ schedule: "schedule_months", attendance: "attendance_months" })
            .flatMap(([kind, key]) => (inspection.months[key] || []).map((month) =>
              `<button type="button" class="button button-light" data-backup-month="${escape(month)}"
                data-backup-kind="${kind}" data-backup-id="${escape(inspection.id)}">${kind === "schedule" ? "Vardiya" : "Puantaj"} ${escape(month)}</button>`));
          const periodFields = [["schedule", "Vardiya"], ["attendance", "Puantaj"]].map(([kind, label]) => {
            const latest = inspection.months[`${kind}_months`]?.[0];
            return latest ? `<label>${label} ayı <input type="month" required data-rehearsal-period="${kind}"
              value="${escape(latest)}"></label>` : `<span>${label}: yedekte kayıtlı ay yok.</span>`;
          }).join(" ");
          result.innerHTML = `<p>${escape(inspection.valid ? "Bütünlük denetimi başarılı." : inspection.integrity)}
            · ${escape(inspection.size_bytes)} bayt · ${escape(JSON.stringify(inspection.counts))}</p>
            <p>Ay içeriğini salt okunur aç:</p><div class="easy-document-actions">${choices.join("") || "İncelenecek ay kaydı yok."}</div>
            ${inspection.valid ? `<fieldset><legend>Geri dönüş provası</legend>${periodFields}
              <p>Yalnız seçilen aylardaki örnek Excel dosyaları açılır. Diğer aylar, belge eklerinin içeriği
              ve basılı sayfa düzeni bu denemeyle doğrulanmaz.</p>
              <label>Prova süresi için karşılaştırma değeri (saniye, isteğe bağlı)
                <input type="number" min="0" step="any" data-rehearsal-target="duration"></label>
              <label>Dosya zamanı yaşı için karşılaştırma değeri (saniye, isteğe bağlı)
                <input type="number" min="0" step="any" data-rehearsal-target="age"></label>
              <p>Değerler yalnız bu ekranda kullanılır ve kaydedilmez; gerçek RTO veya RPO doğrulaması değildir.</p>
              <label><input type="checkbox" data-rehearsal-record> Başarılı ölçümü geçmişe kaydet (son 20)</label>
              <button type="button" class="button button-outline" data-rehearse-backup="${escape(inspection.id)}">Geçici alanda geri dönüş provası</button></fieldset>` : ""}
            <p id="easy-backup-rehearsal" role="status"></p><pre id="easy-backup-detail"></pre>`;
        } else if (button.dataset.rehearseBackup) {
          busy = true;
          button.disabled = true;
          const output = body.querySelector("#easy-backup-rehearsal");
          output.textContent = "Yedek geçici alanda geri yükleniyor…";
          try {
            const periods = {};
            for (const input of button.closest("fieldset").querySelectorAll("[data-rehearsal-period]")) {
              if (!input.reportValidity()) { output.textContent = "Prova başlatılmadı. Geçerli bir ay seçin."; return; }
              periods[input.dataset.rehearsalPeriod] = input.value;
            }
            const targets = {};
            for (const input of button.closest("fieldset").querySelectorAll("[data-rehearsal-target]")) {
              if (!input.reportValidity() || (input.value && !Number.isFinite(input.valueAsNumber))) {
                output.textContent = "Prova başlatılmadı. Karşılaştırma değerleri sıfır veya pozitif sayı olmalıdır.";
                return;
              }
              if (input.value) targets[input.dataset.rehearsalTarget] = input.valueAsNumber;
            }
            const record_history = button.closest("fieldset").querySelector("[data-rehearsal-record]").checked;
            const { rehearsal } = await api(`${API}/backup-rehearsal`, json("POST", {
              id: button.dataset.rehearseBackup, periods, record_history,
            }));
            const checks = Object.entries({ schedule: "Vardiya", attendance: "Puantaj" }).map(([kind, label]) => {
              const check = rehearsal.checks[kind];
              return check ? `${label} ${check.month}: ${check.sheets} Excel sayfası açıldı` : `${label}: yedekte kayıtlı ay yok`;
            });
            const recoveryTime = rehearsal.recovery_time_seconds.toLocaleString("tr-TR", { maximumFractionDigits: 1 });
            const backupAge = rehearsal.backup_age_seconds == null ? "Hesaplanamadı (dosya zamanı gelecekte)"
              : `${rehearsal.backup_age_seconds.toLocaleString("tr-TR", { maximumFractionDigits: 1 })} sn`;
            output.textContent = `Canlı vardiya ve puantaj kayıtları değiştirilmedi. ${checks.join(" · ")}. Prova süresi: ${recoveryTime} sn. `
              + `Dosya zamanı yaşı: ${backupAge}. Dosya zamanı değişmiş olabilir; gerçek veri kaybı ve çalışır ortama dönüş bu provayla doğrulanmaz. `
              + (rehearsal.history_error || (rehearsal.history_saved ? "Ölçüm geçmişe kaydedildi." : "Ölçüm geçmişe kaydedilmedi."));
            for (const [key, label, actual] of [["duration", "Prova süresi", rehearsal.recovery_time_seconds],
              ["age", "Dosya zamanı yaşı", rehearsal.backup_age_seconds]]) {
              if (targets[key] === undefined) continue;
              const target = targets[key].toLocaleString("tr-TR", { maximumFractionDigits: 3 });
              const comparison = actual == null ? "karşılaştırılamadı" : actual <= targets[key] ? "değer içinde" : "değer aşıldı";
              output.textContent += ` ${label} karşılaştırması (${target} sn): ${comparison}.`;
            }
            if (rehearsal.history_saved) {
              try {
                const { history } = await api(`${API}/backup-rehearsal-history`);
                renderBackupHistory(history);
              } catch (error) {
                output.textContent += ` Geçmiş listesi yenilenemedi: ${error.message}`;
              }
            }
          } catch (error) {
            output.textContent = "Prova tamamlanmadı.";
            throw error;
          } finally {
            button.disabled = false;
          }
        } else if (button.dataset.backupMonth) {
          const params = new URLSearchParams({
            id: button.dataset.backupId,
            month: button.dataset.backupMonth,
            kind: button.dataset.backupKind,
          });
          const { inspection } = await api(`${API}/backup-inspection?${params}`);
          body.querySelector("#easy-backup-detail").textContent =
            JSON.stringify(inspection.detail, null, 2);
        }
      } catch (error) { showError(error); }
      finally { busy = false; }
    });
    body.addEventListener("change", async (event) => {
      const input = event.target;
      const documentId = input.dataset.attachmentFor;
      if (!documentId || !input.files?.[0]) return;
      const file = input.files[0];
      if (file.size > 8_000_000) {
        showError(new Error("Ek dosyası 8 MB sınırından büyük."));
        input.value = "";
        return;
      }
      try {
        const encoded = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onerror = () => reject(new Error("Dosya okunamadı."));
          reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
          reader.readAsDataURL(file);
        });
        await api(`${API}/documents/${encodeURIComponent(documentId)}/attachments`,
          json("POST", { filename: file.name, content: encoded }));
        await openCenter();
      } catch (error) { showError(error); }
      finally { input.value = ""; }
    });
    body.addEventListener("submit", async (event) => {
      if (event.target.id !== "easy-export-lookup-form") return;
      event.preventDefault();
      const code = body.querySelector("#easy-export-code").value.trim().toUpperCase();
      try {
        const { export: item } = await api(`${API}/exports/lookup?code=${encodeURIComponent(code)}`);
        body.querySelector("#easy-export-lookup-result").innerHTML = renderExport(item);
      } catch (error) {
        body.querySelector("#easy-export-lookup-result").textContent = error.message || "Kod bulunamadı.";
      }
    });
  }

  ensureDialog();
  bindDelegates();
  document.getElementById("open-document-center")?.addEventListener("click", openCenter);
  window.documentWorkflows = { openSelection, openCenter, openRelated, openShares, openBackups, openCalculation, openExports };

  if (typeof EXTRAS_MENU !== "undefined") {
    const entries = [
      ["Belge ve tutanak dosyası", openCenter],
      ...(typeof openFormSettings === "function"
        ? [["Belge ve form bilgileri", () => openFormSettings().catch(showError)]] : []),
      ["İlişkili kayıtlar", openRelated],
      ["Yayımlanmış vardiya paylaşımı", () => openShares().catch(showError)],
      ["Yedeği incele", openBackups],
      ["Hesap açıklaması", () => openCalculation().catch(showError)],
      ["Çıktı sürüm izleri", openExports],
    ];
    for (const entry of entries) {
      if (!EXTRAS_MENU.some(([label]) => label === entry[0])) EXTRAS_MENU.push(entry);
    }
  }
})();
