"use strict";

// Belge şablonlarının içeriğini kendi biçiminde (Word paragrafları/tabloları, Excel hücreleri) düzenler.
(() => {
  const $ = (selector) => document.querySelector(selector);
  const S = {
    id: "", model: null, loading: null, tab: "info", sheet: 0,
    text: new Map(), format: new Map(), deletes: new Set(), focus: null,
    previewVersion: null, officePreview: false, office: null, warnings: [], previewTimer: 0,
  };
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const appName = () => (S.model?.kind === "xlsx" ? "Excel" : "Word");
  const readRequest = (path, body) => request(path, {
    method: "POST", vpPreview: true, vpSuppressSaved: true, body: JSON.stringify(body),
  });
  const writeRequest = (path, body) => request(path, { method: "POST", body: JSON.stringify(body) });

  function insertedNodes() {
    return [...document.querySelectorAll("#tpl-canvas [data-tpl-insert]")];
  }

  function edits() {
    const list = [];
    if (!S.model) return list;
    if (S.model.kind === "docx") {
      S.text.forEach((text, key) => list.push({ op: "text", key, text }));
      S.format.forEach((value, key) => list.push({ op: "format", key, ...value }));
      const grouped = new Map();
      insertedNodes().forEach((node) => {
        const lines = grouped.get(node.dataset.tplAnchor) || [];
        lines.push(node.value);
        grouped.set(node.dataset.tplAnchor, lines);
      });
      grouped.forEach((lines, key) => list.push({ op: "insert_after", key, text: lines.join("\n") }));
      S.deletes.forEach((key) => list.push({ op: "delete", key }));
    } else {
      S.text.forEach((value, id) => {
        const [sheet, ref] = id.split("\u0001");
        list.push({ op: "cell", sheet, ref, value });
      });
      S.format.forEach((value, id) => {
        const [sheet, ref] = id.split("\u0001");
        list.push({ op: "format", sheet, ref, ...value });
      });
    }
    return list;
  }

  const dirty = () => edits().length > 0;

  function refreshDirty() {
    const count = edits().length;
    $("#tpl-dirty").textContent = count
      ? `${count} kaydedilmemiş değişiklik · önizleme anında güncellenir, Kaydet'e basana kadar şablon değişmez.`
      : "Değişiklik yok.";
    $("#tpl-save").disabled = !count;
    $("#tpl-revert").disabled = !count;
  }

  function showWarnings(list) {
    S.warnings = list || [];
    const box = $("#tpl-warnings");
    box.innerHTML = S.warnings.map((item) => `<li>${escape(item)}</li>`).join("");
    box.hidden = !S.warnings.length;
  }

  function previewExtra() {
    if (!S.id) return null;
    if (S.previewVersion !== null) {
      return { payload: { version: S.previewVersion },
        label: S.previewVersion === "factory" ? "fabrika şablonu (önizleme)" : `sürüm #${S.previewVersion} (önizleme)` };
    }
    if (S.officePreview && S.office) return { payload: { office: S.office.office }, label: `${S.office.app} çalışma kopyası (henüz alınmadı)` };
    const list = edits();
    return list.length ? { payload: { edits: list }, label: "kaydedilmemiş düzenlemelerle" } : null;
  }

  function schedulePreview(delay = 350) {
    clearTimeout(S.previewTimer);
    S.previewTimer = setTimeout(() => window.previewFormTemplate?.(), delay);
  }

  function changed() {
    S.previewVersion = null;
    S.officePreview = false;
    markVersionPreview();
    refreshDirty();
    schedulePreview();
  }

  function autosize(node) {
    if (node.tagName !== "TEXTAREA") return;
    node.style.height = "auto";
    node.style.height = `${node.scrollHeight + 2}px`;
  }

  function paragraphClasses(info, key) {
    const override = S.format.get(key) || {};
    const bold = override.bold ?? info.bold;
    const align = override.align ?? info.align;
    return `tpl-text${info.heading ? " is-heading" : ""}${bold ? " is-bold" : ""} align-${align || "left"}`;
  }

  function textarea(info, key, extra = "") {
    const value = S.text.has(key) ? S.text.get(key) : info.text;
    const locked = info.locked ? " readonly title=\"Resim veya alan kodu içerir; Word'de düzenleyin.\"" : "";
    return `<textarea class="${paragraphClasses(info, key)}" data-tpl-key="${escape(key)}" rows="1" spellcheck="true"
      aria-label="${escape(extra || "Paragraf")}"${locked}>${escape(value)}</textarea>`;
  }

  function renderDocx() {
    const blocks = S.model.blocks;
    const html = blocks.map((block) => {
      if (block.type === "table") {
        return `<table class="tpl-table"><tbody>${block.rows.map((row, rowIndex) => `<tr>${row.map((cell) =>
          `<td colspan="${cell.span}">${textarea(cell, cell.key, `Tablo satır ${rowIndex + 1} hücresi`)}</td>`).join("")}</tr>`).join("")}
          </tbody></table>`;
      }
      const area = block.area ? `<span class="tpl-area">${block.area === "header" ? "Üst bilgi" : "Alt bilgi"}</span>` : "";
      const deleted = S.deletes.has(block.key);
      return `<div class="tpl-block${deleted ? " is-deleted" : ""}" data-tpl-block="${escape(block.key)}">${area}
        ${textarea(block, block.key, block.heading ? "Başlık" : "Paragraf")}</div>`;
    }).join("");
    $("#tpl-canvas").innerHTML = `<div class="tpl-page">${html}</div>`;
    S.deletes.forEach((key) => {
      const node = document.querySelector(`#tpl-canvas textarea[data-tpl-key="${CSS.escape(key)}"]`);
      if (node) node.disabled = true;
    });
  }

  function renderXlsx() {
    const sheets = S.model.sheets;
    const sheet = sheets[S.sheet] || sheets[0];
    const tabs = $("#tpl-sheet-tabs");
    tabs.hidden = sheets.length < 2;
    tabs.innerHTML = sheets.map((item, index) => `<button type="button" role="tab" data-tpl-sheet="${index}"
      aria-selected="${index === S.sheet}">${escape(item.name)}</button>`).join("");
    const covered = new Set(sheet.covered);
    const merges = new Map(sheet.merges.map((item) => [`${item.row}:${item.col}`, item]));
    const letter = (index) => {
      let name = "";
      for (let value = index; value > 0; value = Math.floor((value - 1) / 26)) name = String.fromCharCode(65 + ((value - 1) % 26)) + name;
      return name;
    };
    let body = "";
    for (let row = 1; row <= sheet.rows; row += 1) {
      body += `<tr><th scope="row">${row}</th>`;
      for (let col = 1; col <= sheet.cols; col += 1) {
        const ref = `${letter(col)}${row}`;
        if (covered.has(ref)) continue;
        const merge = merges.get(`${row}:${col}`);
        const cell = sheet.cells[ref] || { v: "", type: "text", bold: false, align: "" };
        const id = `${sheet.name}\u0001${ref}`;
        const override = S.format.get(id) || {};
        const bold = override.bold ?? cell.bold;
        const align = override.align ?? cell.align;
        const value = S.text.has(id) ? S.text.get(id) : cell.v;
        body += `<td${merge ? ` colspan="${merge.colspan}" rowspan="${merge.rowspan}" class="is-merged"` : ""}>
          <input data-tpl-ref="${ref}" value="${escape(value)}" aria-label="${ref} hücresi${merge ? ` (birleştirilmiş ${merge.ref})` : ""}"
          class="tpl-cell${bold ? " is-bold" : ""} align-${align || "left"}${cell.type === "formula" ? " is-formula" : ""}"
          ${cell.type === "formula" ? 'title="Formül; = ile başlayan metin formül olarak kalır."' : ""}></td>`;
      }
      body += "</tr>";
    }
    const columns = sheet.widths.map((width) => `<col style="width:${width}px">`).join("");
    const heads = sheet.widths.map((_, index) => `<th scope="col">${letter(index + 1)}</th>`).join("");
    $("#tpl-canvas").innerHTML = `<div class="tpl-grid-wrap"><table class="tpl-grid">
      <colgroup><col class="tpl-row-head">${columns}</colgroup><thead><tr><th></th>${heads}</tr></thead><tbody>${body}</tbody></table></div>
      ${sheet.truncated ? `<p class="tpl-hint">Düzenleyici ilk ${sheet.rows} satır ve ${sheet.cols} sütunu gösterir; geri kalanı için Excel'de düzenleyin.</p>` : ""}`;
  }

  function render() {
    const model = S.model;
    const office = $("#tpl-office");
    $("#tpl-office-open").textContent = `${appName()}'de düzenle`;
    $("#tpl-office-open").hidden = !model.office;
    office.querySelector(".tpl-office-text").innerHTML = model.office
      ? `Şablonu kendi biçiminde düzenleyin: metni aşağıda değiştirin ya da bilgisayardaki <strong>${appName()}</strong> ile açın.`
      : "Şablonu kendi biçiminde aşağıda düzenleyin. (Word/Excel ile açma yalnız bilgisayardaki masaüstü uygulamasında var.)";
    document.querySelectorAll("[data-tpl-docx-only]").forEach((node) => { node.hidden = model.kind !== "docx"; });
    $("#tpl-hint").textContent = model.kind === "docx"
      ? "Her kutu Word belgesindeki bir paragraf veya tablo hücresidir. Biçim (yazı tipi, kalınlık, hizalama) korunur; Enter yeni paragraf açar. Alan eklemek için imleci yerleştirip 'Alan ekle'yi kullanın."
      : "Her kutu Excel'deki bir hücredir; birleştirilmiş hücreler, kenarlıklar, sütun genişlikleri ve yazdırma ayarları korunur. Satır/sütun eklemek için Excel'de düzenleyin.";
    if (model.kind === "xlsx" && model.locked) {
      $("#tpl-canvas").innerHTML = `<p class="tpl-locked">${escape(model.locked_reason)}</p>`;
      $("#tpl-sheet-tabs").hidden = true;
    } else if (model.kind === "docx") {
      $("#tpl-sheet-tabs").hidden = true;
      renderDocx();
    } else {
      renderXlsx();
    }
    document.querySelectorAll("#tpl-canvas textarea").forEach(autosize);
    refreshDirty();
  }

  async function loadModel() {
    if (!S.id) return;
    const id = S.id;
    $("#tpl-canvas").innerHTML = '<p class="tpl-hint">Şablon açılıyor…</p>';
    try {
      const model = await readRequest("/api/forms/editor", { id });
      if (id !== S.id) return;
      S.model = model;
      const field = $("#tpl-field");
      field.innerHTML = '<option value="">Alan seçin…</option>' + model.fields.map((item) =>
        `<option value="${escape(item.token)}">${escape(item.label)} · {{${escape(item.token)}}}</option>`).join("");
      render();
    } catch (error) {
      if (id === S.id) $("#tpl-canvas").innerHTML = `<p class="tpl-locked">${escape(error.message)}</p>`;
    }
  }

  function markVersionPreview() {
    document.querySelectorAll("#form-template-versions [data-tpl-version-preview]").forEach((button) => {
      const active = String(S.previewVersion) === button.dataset.tplVersionPreview;
      button.setAttribute("aria-pressed", String(active));
      button.closest("li,.tpl-factory")?.classList.toggle("is-previewing", active);
    });
  }

  async function loadVersions() {
    if (!S.id) return;
    const id = S.id;
    const list = $("#tpl-version-list");
    list.innerHTML = "<li>Sürümler yükleniyor…</li>";
    try {
      const data = await readRequest("/api/forms/versions", { id });
      if (id !== S.id) return;
      const factory = $("#tpl-factory");
      factory.hidden = !data.factory;
      $("#tpl-factory-text").textContent = data.factory_current
        ? "Şu an uygulamayla gelen fabrika şablonu kullanılıyor."
        : "Uygulamayla gelen fabrika şablonu";
      factory.querySelector("[data-tpl-version-restore]").disabled = data.factory_current;
      const when = (value) => new Date(value).toLocaleString("tr-TR", { dateStyle: "medium", timeStyle: "short" });
      list.innerHTML = `<li class="is-current"><div><strong>Şu an kullanılan</strong><span>Yeni belgeler bu hali kullanır.</span></div></li>`
        + (data.versions.length ? data.versions.map((item) => `<li>
          <div><strong>Sürüm #${item.id} · ${escape(when(item.created_at))}</strong>
          <span>${escape(item.source_label)} öncesi${item.actor ? ` · ${escape(item.actor)}` : ""} · ${Math.max(1, Math.round(item.size / 1024))} KB</span></div>
          <div class="tpl-version-actions">
            <button class="button button-light" type="button" data-tpl-version-preview="${item.id}" aria-pressed="false">Önizle</button>
            <button class="button button-light" type="button" data-tpl-version-restore="${item.id}">Bu sürüme dön</button>
          </div></li>`).join("")
          : "<li class=\"tpl-empty\">Henüz önceki sürüm yok. İlk kayıttan sonra burada görünür.</li>");
      markVersionPreview();
    } catch (error) {
      if (id === S.id) list.innerHTML = `<li>${escape(error.message)}</li>`;
    }
  }

  function clearEdits() {
    S.text.clear(); S.format.clear(); S.deletes.clear();
    S.previewVersion = null; S.officePreview = false;
    showWarnings([]);
  }

  function discardOffice() {
    const session = S.office;
    S.office = null;
    S.officePreview = false;
    $("#tpl-office-session").hidden = true;
    if (!session) return Promise.resolve();
    return readRequest("/api/forms/office-discard", { office: session.office }).catch(() => {});
  }

  function selectTab(name) {
    if (!S.id && name !== "info") name = "info";
    S.tab = name;
    document.querySelectorAll("[data-form-tab]").forEach((button) => {
      button.setAttribute("aria-selected", String(button.dataset.formTab === name));
      button.tabIndex = button.dataset.formTab === name ? 0 : -1;
    });
    $("#form-settings-form").hidden = name !== "info";
    $("#form-template-editor").hidden = name !== "content";
    $("#form-template-versions").hidden = name !== "versions";
    if (name === "content" && !S.model) return loadModel();
    if (name === "versions") return loadVersions();
    return Promise.resolve();
  }

  async function reloadAfterSave(message) {
    clearEdits();
    S.model = null;
    await window.loadForms?.();
    if (S.tab === "content") await loadModel();
    if (S.tab === "versions") await loadVersions();
    window.previewFormTemplate?.();
    toast(message);
  }

  async function saveWithWarnings(path, body) {
    let result = await writeRequest(path, { ...body, accept_warnings: false });
    if (!result.saved) {
      showWarnings(result.warnings);
      if (!window.confirm(`${result.warnings.join("\n")}\n\nYine de kaydedilsin mi?`)) return false;
      result = await writeRequest(path, { ...body, accept_warnings: true });
    }
    return result.saved;
  }

  function focusedTarget() {
    const node = S.focus;
    return node && node.isConnected && document.querySelector("#tpl-canvas")?.contains(node) ? node : null;
  }

  function insertField(token) {
    const node = focusedTarget();
    if (!node || node.readOnly || node.disabled) {
      toast("Önce alanın ekleneceği paragrafı veya hücreyi seçin.", true);
      return;
    }
    const text = `{{${token}}}`;
    const start = node.selectionStart ?? node.value.length;
    const end = node.selectionEnd ?? start;
    node.value = node.value.slice(0, start) + text + node.value.slice(end);
    node.focus();
    node.setSelectionRange(start + text.length, start + text.length);
    node.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function keyFor(node) {
    if (node.dataset.tplKey) return node.dataset.tplKey;
    if (node.dataset.tplRef) return `${S.model.sheets[S.sheet].name}\u0001${node.dataset.tplRef}`;
    return null;
  }

  function originalFormat(key) {
    if (S.model.kind === "docx") {
      for (const block of S.model.blocks) {
        if (block.key === key) return block;
        for (const row of block.rows || []) for (const cell of row) if (cell.key === key) return cell;
      }
      return null;
    }
    const [, ref] = key.split("\u0001");
    return S.model.sheets[S.sheet].cells[ref] || { bold: false, align: "" };
  }

  function applyFormat(change) {
    const node = focusedTarget();
    const key = node && keyFor(node);
    if (!key || node.readOnly || node.disabled) {
      toast("Önce biçimlenecek paragrafı veya hücreyi seçin.", true);
      return;
    }
    const original = originalFormat(key) || {};
    const next = { ...(S.format.get(key) || {}) };
    if (change === "bold") next.bold = !(next.bold ?? original.bold);
    else next.align = change;
    if (next.bold === original.bold) delete next.bold;
    if (next.align !== undefined && (next.align || "left") === (original.align || "left")) delete next.align;
    if (Object.keys(next).length) S.format.set(key, next); else S.format.delete(key);
    const bold = next.bold ?? original.bold;
    const align = next.align ?? original.align;
    node.classList.toggle("is-bold", Boolean(bold));
    node.className = node.className.replace(/\balign-\w+/g, "").trim() + ` align-${align || "left"}`;
    document.querySelector('[data-tpl-format="bold"]').setAttribute("aria-pressed", String(Boolean(bold)));
    changed();
    node.focus();
  }

  function addParagraph() {
    const node = focusedTarget();
    const anchorKey = node?.dataset.tplAnchor || node?.dataset.tplKey;
    const block = node?.closest(".tpl-block");
    if (!node || !block || !anchorKey) {
      toast("Yeni paragraf, seçili paragrafın altına eklenir; önce bir paragraf seçin (tablo hücresinde Enter kullanın).", true);
      return;
    }
    const wrapper = document.createElement("div");
    wrapper.className = "tpl-block is-new";
    wrapper.innerHTML = `<span class="tpl-area">Yeni paragraf</span><textarea class="tpl-text align-left" rows="1"
      data-tpl-insert="1" data-tpl-anchor="${escape(anchorKey)}" aria-label="Yeni paragraf"></textarea>`;
    block.after(wrapper);
    const area = wrapper.querySelector("textarea");
    area.focus();
    changed();
  }

  function deleteParagraph() {
    const node = focusedTarget();
    const block = node?.closest(".tpl-block");
    if (!node || !block) {
      toast("Silmek için bir paragraf seçin; tablo hücresini boşaltabilirsiniz.", true);
      return;
    }
    if (node.dataset.tplInsert) {
      block.remove();
    } else if (S.deletes.has(node.dataset.tplKey)) {
      S.deletes.delete(node.dataset.tplKey);
      block.classList.remove("is-deleted");
      node.disabled = false;
    } else {
      S.deletes.add(node.dataset.tplKey);
      block.classList.add("is-deleted");
      node.disabled = true;
    }
    changed();
  }

  function onSelected(id) {
    if (id === S.id) return;
    discardOffice();
    clearEdits();
    S.id = id || "";
    S.model = null;
    S.sheet = 0;
    document.querySelectorAll('[data-form-tab="content"],[data-form-tab="versions"]').forEach((button) => {
      button.disabled = !S.id;
    });
    if (!S.id) selectTab("info");
    else if (S.tab === "content") loadModel();
    else if (S.tab === "versions") loadVersions();
  }

  function bind() {
    const canvas = $("#tpl-canvas");
    if (!canvas) return;
    document.addEventListener("vp:form-template-selected", (event) => onSelected(event.detail?.id || ""));
    document.querySelectorAll("[data-form-tab]").forEach((button) => {
      button.addEventListener("click", () => selectTab(button.dataset.formTab));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
        const tabs = [...document.querySelectorAll("[data-form-tab]:not([disabled])")];
        const next = tabs[(tabs.indexOf(button) + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
        next.focus();
        selectTab(next.dataset.formTab);
      });
    });
    canvas.addEventListener("focusin", (event) => {
      if (!event.target.matches("textarea,input")) return;
      S.focus = event.target;
      const key = keyFor(event.target);
      const original = key ? originalFormat(key) : null;
      const bold = key ? (S.format.get(key)?.bold ?? original?.bold) : false;
      document.querySelector('[data-tpl-format="bold"]').setAttribute("aria-pressed", String(Boolean(bold)));
    });
    canvas.addEventListener("input", (event) => {
      const node = event.target;
      autosize(node);
      if (node.dataset.tplInsert) { changed(); return; }
      const key = keyFor(node);
      if (!key) return;
      const original = S.model.kind === "docx"
        ? originalFormat(key)?.text ?? ""
        : (S.model.sheets[S.sheet].cells[node.dataset.tplRef]?.v ?? "");
      if (node.value === original) S.text.delete(key); else S.text.set(key, node.value);
      changed();
    });
    canvas.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || !event.target.dataset.tplRef) return;
      event.preventDefault();
      const match = event.target.dataset.tplRef.match(/^([A-Z]+)(\d+)$/);
      const below = canvas.querySelector(`[data-tpl-ref="${match[1]}${Number(match[2]) + 1 + (event.shiftKey ? -2 : 0)}"]`);
      below?.focus();
      below?.select();
    });
    $("#tpl-sheet-tabs").addEventListener("click", (event) => {
      const button = event.target.closest("[data-tpl-sheet]");
      if (!button) return;
      S.sheet = Number(button.dataset.tplSheet);
      render();
    });
    $("#tpl-field").addEventListener("change", (event) => {
      const token = event.target.value;
      event.target.value = "";
      if (token) insertField(token);
    });
    // Araç düğmeleri odağı paragraftan almasın; imleç konumu korunur.
    document.querySelector(".tpl-toolbar").addEventListener("mousedown", (event) => {
      if (event.target.closest("button")) event.preventDefault();
    });
    document.querySelector('[data-tpl-format="bold"]').addEventListener("click", () => applyFormat("bold"));
    document.querySelectorAll("[data-tpl-align]").forEach((button) =>
      button.addEventListener("click", () => applyFormat(button.dataset.tplAlign)));
    $("#tpl-add-paragraph").addEventListener("click", addParagraph);
    $("#tpl-delete-paragraph").addEventListener("click", deleteParagraph);
    $("#tpl-revert").addEventListener("click", () => {
      if (!window.confirm("Kaydedilmemiş içerik değişiklikleri geri alınsın mı?")) return;
      clearEdits();
      render();
      window.previewFormTemplate?.();
    });
    $("#tpl-save").addEventListener("click", async () => {
      const button = $("#tpl-save");
      button.disabled = true;
      try {
        if (await saveWithWarnings("/api/forms/edit-save", { id: S.id, edits: edits() })) {
          await reloadAfterSave("Şablon içeriği kaydedildi; yeni belgeler bu hali kullanır. Önceki hal sürüm geçmişinde.");
        } else {
          refreshDirty();
        }
      } catch (error) {
        toast(error.message, true);
        refreshDirty();
      }
    });
    $("#tpl-office-open").addEventListener("click", async () => {
      try {
        await discardOffice();
        S.office = await writeRequest("/api/forms/office-open", { id: S.id });
        $("#tpl-office-session-text").textContent = `${S.office.app}'de açıldı: ${S.office.file_name}. `
          + `${S.office.app}'de düzenleyip Kaydet'e basın ve dosyayı kapatın; sonra "Değişiklikleri al" ile uygulamaya alın.`;
        $("#tpl-office-session").hidden = false;
      } catch (error) {
        toast(error.message, true);
      }
    });
    $("#tpl-office-preview").addEventListener("click", () => {
      if (!S.office) return;
      S.previewVersion = null;
      S.officePreview = true;
      window.previewFormTemplate?.();
    });
    $("#tpl-office-discard").addEventListener("click", async () => {
      await discardOffice();
      window.previewFormTemplate?.();
    });
    $("#tpl-office-import").addEventListener("click", async () => {
      if (!S.office) return;
      if (dirty() && !window.confirm(`Uygulamadaki kaydedilmemiş değişiklikler bırakılıp ${S.office.app} dosyası alınsın mı?`)) return;
      try {
        if (await saveWithWarnings("/api/forms/office-import", { id: S.id, office: S.office.office })) {
          const app = S.office.app;
          S.office = null;
          $("#tpl-office-session").hidden = true;
          await reloadAfterSave(`${app}'de yapılan değişiklikler şablona alındı. Önceki hal sürüm geçmişinde.`);
        }
      } catch (error) {
        toast(error.message, true);
      }
    });
    $("#form-template-versions").addEventListener("click", async (event) => {
      const preview = event.target.closest("[data-tpl-version-preview]");
      const restore = event.target.closest("[data-tpl-version-restore]");
      if (preview) {
        const value = preview.dataset.tplVersionPreview;
        S.previewVersion = value === "factory" ? "factory" : Number(value);
        S.officePreview = false;
        markVersionPreview();
        window.previewFormTemplate?.();
      } else if (restore) {
        const value = restore.dataset.tplVersionRestore;
        const version = value === "factory" ? "factory" : Number(value);
        const label = value === "factory" ? "fabrika şablonuna" : `sürüm #${value}'e`;
        if (dirty() && !window.confirm("İçerikteki kaydedilmemiş değişiklikler bırakılsın mı?")) return;
        if (!window.confirm(`Şablon ${label} döndürülsün mü? Şu anki hali sürüm geçmişinde saklanır.`)) return;
        try {
          await writeRequest("/api/forms/restore", { id: S.id, version });
          await reloadAfterSave(`Şablon ${label} döndürüldü.`);
        } catch (error) {
          toast(error.message, true);
        }
      }
    });
    $("#form-settings-dialog").addEventListener("close", () => { discardOffice(); });
  }

  async function openTemplate(id, options = {}) {
    const dialog = $("#form-settings-dialog");
    if (dialog.open && dialog.classList.contains("settings-embedded")) dialog.close();
    if (!dialog.open) await window.openFormSettings();
    const templates = typeof state !== "undefined" ? state.formTemplates || [] : [];
    const form = templates.find((item) => item.id === id);
    if (!form) throw new Error("Form şablonu bulunamadı.");
    if (S.id !== id) {
      if (window.formSettingsDirty?.() && !window.confirm("Kaydedilmemiş şablon değişikliklerinden vazgeçilsin mi?")) return;
      await window.editFormTemplate(form);
    }
    await selectTab(options.tab || "content");
    if (options.office && S.model?.office) $("#tpl-office-open").click();
  }

  window.formTemplateEditor = { dirty, previewExtra, showWarnings, edits, selectTab, openTemplate, state: S };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
