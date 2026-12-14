"use strict";

window.workspaceBrand = (() => {
  const key = "vp-workspace-brand-v1";
  const defaults = {mode: "none", name: "", accent: "", background: "", logo: "", picture: "", watermark: false};
  const modes = new Set(["none", "personal", "company"]);
  const color = x => /^#[0-9a-f]{6}$/i.test(x || "") ? x : "";
  const image = x => typeof x === "string" && x.length <= 1100000 &&
    /^data:image\/(?:png|webp);base64,[A-Za-z0-9+/]+=*$/.test(x) ? x : "";
  function read() {
    try {
      const b = JSON.parse(localStorage.getItem(key) || "{}");
      return {mode: modes.has(b.mode) ? b.mode : "none", name: String(b.name || "").slice(0, 60),
        accent: color(b.accent), background: color(b.background), logo: image(b.logo),
        picture: image(b.picture), watermark: b.watermark === true};
    } catch (error) { console.warn("Çalışma alanı görünümü okunamadı:", error); return {...defaults}; }
  }
  function apply(b) {
    const root = document.documentElement, company = b.mode === "company", active = b.mode !== "none";
    root.dataset.brandMode = b.mode;
    for (const [k,v] of Object.entries({
      "--brand-accent": company && b.accent, "--brand-canvas": active && b.background,
      "--brand-background-image": active && b.picture && `url("${b.picture}")`,
      "--brand-logo": company && b.logo && `url("${b.logo}")`,
    })) {
      if (v) root.style.setProperty(k, v); else root.style.removeProperty(k);
    }
    root.toggleAttribute("data-brand-picture", Boolean(active && b.picture));
    root.toggleAttribute("data-brand-logo", Boolean(company && b.logo));
    root.toggleAttribute("data-brand-watermark", Boolean(company && b.watermark));
    const brand = document.querySelector(".topbar .brand");
    if (!brand) return;
    let title = brand.querySelector(".workspace-brand-name");
    const name = window.organizationIdentity?.name || b.name;
    if (company && name) {
      if (!title) { title = document.createElement("span"); title.className = "workspace-brand-name"; brand.append(title); }
      title.textContent = name; title.title = name;
    } else title?.remove();
  }
  async function localImage(file, logo) {
    if (!file || !["image/png","image/jpeg","image/webp"].includes(file.type) || file.size > 6 * 1024 * 1024) {
      throw new Error("En fazla 6 MB boyutunda PNG, JPEG veya WebP seçin.");
    }
    const bitmap = await createImageBitmap(file);
    try {
      const scale = Math.min(1, (logo ? 256 : 1280) / Math.max(bitmap.width, bitmap.height));
      const c = document.createElement("canvas");
      c.width = Math.max(1, Math.round(bitmap.width * scale)); c.height = Math.max(1, Math.round(bitmap.height * scale));
      c.getContext("2d").drawImage(bitmap, 0, 0, c.width, c.height);
      const data = c.toDataURL("image/webp", .78);
      if (!image(data)) throw new Error("Görsel saklanamayacak kadar büyük. Daha küçük bir görsel seçin.");
      return data;
    } finally { bitmap.close(); }
  }
  const form = `<fieldset class="workspace-brand"><legend>Çalışma alanı kimliği</legend>
    <p>Arka plan, logo ve renkler bu cihazda kalır; görseller yüklenmez. Kurum adı ise uygulama verisinde ortak saklanır: diğer bilgisayar, tarayıcı ve belgelerde de aynı ad kullanılır.</p>
    <div class="workspace-brand-fields"><label>Kullanım <select data-identity="mode">
    <option value="none">Yalnız tema</option><option value="personal">Kişisel</option><option value="company">Kurumsal</option></select></label>
    <label data-company>Kurum adı <input maxlength="60" data-identity="name" autocomplete="off" aria-describedby="workspace-brand-name-help"></label>
    <small data-company id="workspace-brand-name-help">Tüm cihazlarda ve belgelerdeki {{kurum_adi}} alanında kullanılır.</small>
    <label data-company>Kurum rengi <input type="color" data-identity="accent"></label>
    <label data-active>Arka plan rengi <input type="color" data-identity="background"></label>
    <label data-company>Kurum logosu <input type="file" accept="image/png,image/jpeg,image/webp" data-image="logo"></label>
    <button type="button" class="button button-light" data-company data-remove-image="logo">Logoyu kaldır</button>
    <label data-active>Arka plan görseli <input type="file" accept="image/png,image/jpeg,image/webp" data-image="picture"></label>
    <button type="button" class="button button-light" data-active data-remove-image="picture">Görseli kaldır</button>
    <label data-company><input type="checkbox" data-identity="watermark"> Görseli filigran olarak kullan</label></div>
    <button type="button" class="button button-light" data-brand-clear>Kimlik ayarlarını sıfırla</button>
    <output role="status" aria-live="polite"></output></fieldset>`;
  function bind(root, signal) {
    const panel = root.querySelector(".workspace-brand");
    if (!panel) return;
    const status = panel.querySelector("output");
    function refresh() {
      const b = read();
      panel.querySelectorAll("[data-company]").forEach(n => n.hidden = b.mode !== "company");
      panel.querySelectorAll("[data-active]").forEach(n => n.hidden = b.mode === "none");
      panel.querySelectorAll("[data-identity]").forEach(n => {
        const k = n.dataset.identity;
        if (n.type === "checkbox") n.checked = b[k];
        else if (k === "name") { if (document.activeElement !== n) n.value = window.organizationIdentity?.name || b.name; }
        else n.value = b[k] || (n.type === "color" ? (k === "accent" ? "#007d78" : "#edf2f5") : "");
      });
      panel.querySelectorAll("[data-remove-image]").forEach(n => n.disabled = !b[n.dataset.removeImage]);
    }
    function persist(next) {
      try {
        deviceAppearance.save(key, next);
        apply(next); document.dispatchEvent(new Event("vp-brand-changed")); status.textContent = "Bu cihazda uygulandı.";
      } catch (error) { refresh(); status.textContent = `Kaydedilemedi: ${error.message}`; }
    }
    panel.addEventListener("change", async e => {
      const n = e.target, b = read(), k = n.dataset.identity;
      if (k === "name") {
        const value = n.value.trim();
        try {
          const saved = await window.organizationIdentity.save(value);
          deviceAppearance.save(key, {...read(), name: saved});
          apply(read()); document.dispatchEvent(new Event("vp-brand-changed"));
          status.textContent = "Kurum adı kaydedildi; tüm cihazlarda ve belgelerde kullanılır.";
        } catch (error) { n.value = window.organizationIdentity?.name || b.name; status.textContent = `Kurum adı kaydedilemedi: ${error.message}`; }
      } else if (k) persist({...b, [k]: n.type === "checkbox" ? n.checked : n.value.trim()});
      else if (n.dataset.image && n.files[0]) {
        const slot = n.dataset.image, chosen = n.files[0];
        panel.disabled = true;
        try {
          const value = await localImage(chosen, slot === "logo");
          if (panel.isConnected && !signal.aborted) persist({...read(), [slot]: value});
        } catch (error) { status.textContent = `Görsel uygulanmadı: ${error.message}`; }
        finally { n.value = ""; panel.disabled = false; }
      }
    }, {signal});
    panel.addEventListener("click", e => {
      const remove = e.target.closest("[data-remove-image]");
      if (remove) persist({...read(), [remove.dataset.removeImage]: ""});
      else if (e.target.closest("[data-brand-clear]")) persist({...defaults});
    }, {signal});
    document.addEventListener("vp-brand-changed", refresh, {signal});
    document.addEventListener("vp-organization-changed", refresh, {signal});
    refresh();
  }
  document.addEventListener("vp-organization-changed", () => apply(read()));
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) { apply(read()); document.dispatchEvent(new Event("vp-brand-changed")); }
  });
  document.addEventListener("DOMContentLoaded", () => apply(read()), {once:true});
  document.addEventListener("vp-device-appearance-ready", () => { apply(read()); document.dispatchEvent(new Event("vp-brand-changed")); });
  return {form, bind};
})();
