"use strict";

window.deviceAppearance = (() => {
  const keys = ["vp-appearance", "vp-workspace-brand-v1", "vp-ring-position-v1", "vp-dashboard"];
  const edited = new Set();
  let loading = false, writes = Promise.resolve();
  const report = e => toast(`Cihazdaki görünüm tercihleri kullanılamadı: ${e.message || e}`, true);
  function mirror(key, value) {
    const api = window.pywebview?.api;
    if (api?.save_presentation_preference) {
      writes = writes.then(() => api.save_presentation_preference(key, value)).catch(report);
    }
  }
  function save(key, prefs) {
    if (!keys.includes(key)) throw new Error("Bilinmeyen görünüm tercihi.");
    const value = prefs === null ? null : JSON.stringify(prefs);
    if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value);
    edited.add(key);
    mirror(key, value);
  }
  async function restore() {
    const api = window.pywebview?.api;
    if (loading || !api?.load_presentation_preferences || document.readyState === "loading") return;
    loading = true;
    try {
      const saved = await api.load_presentation_preferences();
      for (const key of keys) {
        const local = localStorage.getItem(key);
        if (edited.has(key)) { mirror(key, local); continue; }
        if (!Object.hasOwn(saved, key)) {
          if (local !== null) mirror(key, local);
          continue;
        }
        if (saved[key] === null) localStorage.removeItem(key);
        else if (local !== saved[key]) localStorage.setItem(key, saved[key]);
      }
      document.dispatchEvent(new Event("vp-device-appearance-ready"));
    } catch (error) { report(error); }
  }
  document.addEventListener("DOMContentLoaded", restore, {once:true});
  window.addEventListener("pywebviewready", restore, {once:true});
  return {save};
})();
