"use strict";
(() => {
  const theme = () => {
    try { return JSON.parse(localStorage.getItem("vp-appearance") || "{}").theme === "dark"; } catch { return false; }
  };
  const applyTheme = () => { document.documentElement.dataset.theme = theme() ? "dark" : "light"; };
  applyTheme();
  window.addEventListener("storage", event => { if (event.key === "vp-appearance" || event.key === null) applyTheme(); });
  const counts = document.getElementById("widget-counts");
  const status = document.getElementById("widget-status");
  const fields = ["working", "off", "pending"];
  let generation = 0, pending = null;
  function clear(message) {
    counts.hidden = true;
    for (const field of fields) document.getElementById(`widget-${field}`).textContent = "";
    status.textContent = message;
  }
  function invalidate(message) {
    generation++;
    pending?.abort();
    clear(message);
  }
  async function refresh() {
    if (document.hidden) return;
    const seq = ++generation;
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch("/api/dashboard?summary=widget", {
        cache:"no-store", credentials:"same-origin", signal:controller.signal,
      });
      if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ?
        "Özeti görmek için ana pencerede yetkili oturum açın." : "Özet alınamadı. Yenile ile tekrar deneyin.");
      const data = await response.json();
      const updated = new Date(data.as_of);
      if (Number.isNaN(updated.getTime()) || fields.some(k=>!Number.isSafeInteger(data[k]) || data[k]<0))
        throw new Error("Özet doğrulanamadı. Yenile ile tekrar deneyin.");
      if (seq !== generation) return;
      fields.forEach(k => document.getElementById(`widget-${k}`).textContent = String(data[k]));
      counts.hidden = false;
      status.textContent = "Son güncelleme: " + updated.toLocaleString("tr-TR",{dateStyle:"short", timeStyle:"medium"});
    } catch (error) {
      if (seq === generation) clear(error.name === "TypeError" || error.name === "AbortError" ?
        "Bağlantı yok veya süre doldu. Güncel sayılar gösterilemiyor." : error.message);
    } finally { clearTimeout(timeout); }
  }
  if ("BroadcastChannel" in window) {
    const channel = new BroadcastChannel("vp-widget-session");
    channel.onmessage = () => invalidate("Oturum değişti. Gün özeti için yeniden giriş gerekebilir.");
  }
  document.addEventListener("visibilitychange", () => document.hidden ?
    invalidate("Pencere açıldığında güncellenecek.") : refresh());
  document.getElementById("widget-refresh").addEventListener("click", refresh);
  setInterval(refresh, 15000);
  refresh();
})();
