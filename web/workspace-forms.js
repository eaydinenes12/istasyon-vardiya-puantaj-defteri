"use strict";

(() => {
  const navClass = "form-section-jump", ids = new WeakMap();
  function setup() {
    const view = document.querySelector(".view.active");
    const modern = Boolean(view && !["schedule-view","attendance-view"].includes(view.id));
    document.body.classList.toggle("workspace-pages", modern);
    for (const dialog of document.querySelectorAll("dialog[open]")) {
      const old = dialog.querySelector(`.${navClass}`);
      const body = dialog.querySelector(".extras-body"), heading = dialog.querySelector(".dialog-heading");
      if (!modern || !heading || !body || dialog.matches(".extras-dialog-minimized,.settings-embedded") ||
          body.querySelector(".person-editor-nav")) { old?.remove(); continue; }
      const fields = [...body.querySelectorAll("h3,fieldset > legend")].filter(n =>
        n.getClientRects().length && n.textContent.trim() && !n.closest("table,.sr-only,template"));
      if (fields.length < 3) { old?.remove(); continue; }
      const entries = fields.map(n => [n,n.textContent.trim()]);
      const prev = ids.get(dialog);
      if (old && prev?.length === entries.length && prev.every(([node,label],i) =>
        entries[i][0] === node && entries[i][1] === label)) continue;
      ids.set(dialog,entries);
      const select = document.createElement("select"), label = document.createElement("label");
      label.className = navClass; label.append("Bölüme git", select);
      select.add(new Option("Bölüm seçin", ""));
      entries.forEach(([,text], i) => select.add(new Option(text,String(i))));
      select.addEventListener("change", () => {
        if (select.value === "") return;
        const node = fields[Number(select.value)]; select.value = "";
        if (!node.isConnected) return;
        node.scrollIntoView({block:"center", behavior:"instant"});
        if (!node.hasAttribute("tabindex")) {
          node.tabIndex = -1; node.addEventListener("blur",()=>node.removeAttribute("tabindex"),{once:true});
        }
        node.focus({preventScroll:true});
      });
      if (old) old.replaceWith(label); else heading.after(label);
    }
  }
  let queued = false;
  function schedule() {
    if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; setup(); }); }
  }
  new MutationObserver(changes => {
    if (changes.some(c => c.target.matches?.("dialog,.view") ||
      c.target.closest?.("dialog[open]") || [...c.addedNodes].some(n => n.matches?.("dialog[open]")))) schedule();
  }).observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:["open","class","hidden"]});
  document.addEventListener("vp-active-view-changed", schedule);
  schedule();
})();
