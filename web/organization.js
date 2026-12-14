"use strict";

// Kurum adı uygulama verisinde ortak tutulur: tüm bilgisayar, tarayıcı ve belgelerde aynı ad kullanılır.
window.organizationIdentity = (() => {
  let current = { name: "", configured: false, loaded: false };
  const brandKey = "vp-workspace-brand-v1";

  function announce() { document.dispatchEvent(new CustomEvent("vp-organization-changed", { detail: { ...current } })); }

  function deviceName() {
    try { return String(JSON.parse(localStorage.getItem(brandKey) || "{}").name || "").trim().slice(0, 60); }
    catch { return ""; }
  }

  async function adoptDeviceName() {
    const name = deviceName();
    if (current.configured || !name) return;
    try {
      const saved = await request("/api/organization", {
        method: "PUT", vpSuppressSaved: true, body: JSON.stringify({ name, from_device: true }),
      });
      if (saved.adopted) current = { ...current, name: saved.name, configured: true };
    } catch (error) {
      console.warn("Kurum adı ortak ayara taşınamadı:", error);
    }
  }

  async function load() {
    try {
      const result = await request("/api/organization");
      current = { name: result.name || "", configured: Boolean(result.configured), loaded: true };
      await adoptDeviceName();
    } catch (error) {
      if (error.httpStatus !== 401 && error.httpStatus !== 403) console.warn("Kurum adı okunamadı:", error);
    }
    announce();
    return { ...current };
  }

  async function save(name) {
    const saved = await request("/api/organization", {
      method: "PUT", body: JSON.stringify({ name: String(name || "") }),
    });
    current = { name: saved.name, configured: true, loaded: true };
    announce();
    return saved.name;
  }

  function bindFormSettings() {
    const form = document.getElementById("form-settings-organization");
    if (!form) return;
    const input = form.querySelector("#form-settings-org-name"), status = form.querySelector("output");
    const sync = () => { if (document.activeElement !== input) input.value = current.name; };
    document.addEventListener("vp-organization-changed", sync);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      form.querySelector("button").disabled = true;
      try {
        await save(input.value);
        input.value = current.name;
        status.textContent = current.name ? "Kurum adı kaydedildi." : "Kurum adı kaldırıldı.";
        if (typeof previewFormTemplate === "function") previewFormTemplate();
      } catch (error) { status.textContent = error.message; }
      finally { form.querySelector("button").disabled = false; }
    });
    sync();
  }
  function formDirty() {
    const input = document.getElementById("form-settings-org-name");
    return Boolean(input) && input.value.trim().replace(/\s+/g, " ") !== current.name;
  }

  document.addEventListener("vp-device-appearance-ready", () => { if (!current.configured) load(); });
  document.addEventListener("DOMContentLoaded", () => { bindFormSettings(); load(); }, { once: true });
  return { load, save, formDirty, get name() { return current.name; }, get loaded() { return current.loaded; } };
})();
