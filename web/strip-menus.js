"use strict";

(() => {
  const nav = document.querySelector(".main-nav");
  if (!nav || !window.easyMenu) return;
  const fresh = () => ({collapsed:false, order:[], hidden:[], names:{}, groups:{}});
  const layout = scope => state.uiSettings?.strip_layouts?.[scope] || fresh();
  const strips = () => [nav, ...document.querySelectorAll(".view > .control-strip:not(.easy-hub-strip), .easy-hub-ribbon")];
  const scopeOf = strip => strip === nav ? "top" : strip.closest(".view").id.replace(/-view$/, "");
  const scopeStrip = scope => strips().find(s => scopeOf(s) === scope);
  const toggleFor = strip => strip.closest(".view")?.querySelector(".easy-ribbon-toggle, .easy-hub-ribbon-toggle");
  const keyOf = n => n.dataset.menuId || n.dataset.entryId || n.dataset.stripGroup || n.id ||
    (n.matches(".period-panel,.easy-more,.easy-guide,.quick-panel") ? [...n.classList].find(c => ["period-panel","easy-more","easy-guide","quick-panel"].includes(c)) : "");
  const controls = strip => [...strip.children].filter(n => keyOf(n) && n.matches("button,details,.nav-tab") &&
    !n.matches("#tools-menu-button,.easy-ribbon-toggle,[data-page-settings],.strip-restore") &&
    (strip !== nav || n.dataset.menuId));
  const nameOf = n => n.dataset.stripName || n.getAttribute("aria-label") || n.querySelector(":scope > summary")?.textContent.trim() || n.textContent.trim();
  const toolMap = () => new Map(easyMenu.stripItems().map(item => [item.id,item]));
  const textButton = (text, click, cls = "") => {
    const b = document.createElement("button"); b.type = "button"; b.textContent = text; b.className = cls;
    b.addEventListener("click", click); return b;
  };
  let saving = false, pop, invoker, hold, held, start;
  function available() {
    if (saving || window.pageSettings?.hasDraft() || document.querySelector("#easy-menu-dialog[open],#easy-ring-dialog[open],#strip-editor[open]")) {
      toast("Önce açık düzenlemenizi kaydedin veya kapatın."); return false;
    }
    return true;
  }
  async function save(scope, next, topMenu) {
    if (saving) return false;
    saving = true;
    try {
      const patch = {strip_layouts:{...state.uiSettings.strip_layouts, [scope]:next}};
      if (topMenu) patch.easy_menu = topMenu;
      await saveUiSettings(patch);
      return true;
    } catch (error) { toast(`Şerit kaydedilemedi: ${error.message}`, true); return false; }
    finally { saving = false; }
  }
  function close(focus = false) {
    pop?.remove(); pop = null;
    if (focus && invoker?.isConnected) invoker.focus({preventScroll:true});
  }
  function popup(anchor, choices, point) {
    close(); invoker = anchor;
    pop = document.createElement("div"); pop.className = "strip-popup"; pop.setAttribute("role","menu");
    for (const [label, action, disabled] of choices) {
      const b = textButton(label, () => { close(); action(); }); b.disabled = Boolean(disabled); b.setAttribute("role","menuitem");
      pop.append(b);
    }
    document.body.append(pop);
    const rect = (anchor.getClientRects().length ? anchor : nav.querySelector(".easy-nav-more")).getBoundingClientRect();
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    pop.style.left = `${Math.max(4,Math.min((point?.x ?? rect.left)/z,innerWidth/z-pop.offsetWidth-5))}px`;
    pop.style.top = `${Math.max(4,Math.min((point?.y ?? rect.bottom)/z,innerHeight/z-pop.offsetHeight-5))}px`;
    pop.querySelector("button:enabled")?.focus({preventScroll:true});
    pop.addEventListener("keydown", e => {
      const items = [...pop.querySelectorAll("button:enabled")], i = items.indexOf(document.activeElement);
      if (e.key === "Escape" || e.key === "Tab") { if (e.key !== "Tab") e.preventDefault(); close(true); }
      if (["ArrowDown","ArrowUp","Home","End"].includes(e.key)) {
        e.preventDefault(); items[e.key === "Home" ? 0 : e.key === "End" ? items.length-1 :
          (i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
      }
    });
  }
  function openGroup(scope,id,anchor) {
    const map = toolMap();
    const items = (layout(scope).groups[id] || []).map(k => map.get(k)).filter(Boolean);
    if (!items.length) { toast("Bu başlığın araçları artık kullanılabilir değil.", true); return; }
    popup(anchor || nav,items.map(i => [i.name,() => easyMenu.runItem(i.id),i.disabled]));
  }
  function apply(strip) {
    const scope = scopeOf(strip), prefs = layout(scope), top = strip === nav;
    strip.classList.toggle("strip-collapsed",prefs.collapsed);
    if (!top) {
      for (const n of strip.querySelectorAll(":scope > [data-strip-group]")) if (!prefs.groups[n.dataset.stripGroup]) n.remove();
      for (const [id] of Object.entries(prefs.groups)) {
        let b = [...strip.children].find(n => n.dataset.stripGroup === id);
        if (!b) { b = textButton("", () => openGroup(scope,id,b),"button button-light"); b.dataset.stripGroup = id; strip.append(b); }
        b.textContent = prefs.names[id]; b.setAttribute("aria-haspopup","menu");
      }
      for (const n of controls(strip)) {
        const key = keyOf(n), alias = prefs.names[key];
        n.classList.toggle("strip-item-hidden",prefs.hidden.includes(key));
        n.style.order = prefs.order.length ? String(prefs.order.includes(key) ? prefs.order.indexOf(key) + 1 : prefs.order.length + 1) : "";
        const label = n.matches("details") ? n.querySelector("summary") : n;
        if (alias) {
          if (!label.hasAttribute("data-strip-alias")) label.dataset.stripOriginalLabel = label.getAttribute("aria-label") || "";
          label.dataset.stripAlias = alias; label.setAttribute("aria-label",alias);
        } else if (label.hasAttribute("data-strip-alias")) {
          if (label.dataset.stripOriginalLabel) label.setAttribute("aria-label",label.dataset.stripOriginalLabel);
          else label.removeAttribute("aria-label");
          delete label.dataset.stripAlias; delete label.dataset.stripOriginalLabel;
        }
      }
    }
    if (strip.classList.contains("easy-hub-ribbon")) {
      const items = [...strip.querySelectorAll(".easy-hub-ribbon-item:not(:disabled):not(.strip-item-hidden)")];
      if (items.length && !items.some(n => n.tabIndex === 0)) items[0].tabIndex = 0;
    }
    let restore = strip.querySelector(":scope > .strip-restore");
    if (prefs.collapsed && !restore) {
      restore = textButton("Şeridi göster", () => { if (available()) save(scope,{...layout(scope),collapsed:false}); }, "button button-light strip-restore");
      strip.prepend(restore);
    } else if (!prefs.collapsed) restore?.remove();
  }
  const refresh = () => strips().forEach(apply);
  const currentOrder = (strip,l) => [...new Set([...(strip === nav ? easyMenu.topOrder() : l.order), ...controls(strip).map(keyOf)])];
  function editor(strip, id, operation) {
    if (!available()) return;
    const scope = scopeOf(strip), l = structuredClone(layout(scope)), top = strip === nav;
    const menu = structuredClone(state.uiSettings.easy_menu), map = toolMap();
    const order = currentOrder(strip,l), nodes = new Map(controls(strip).map(n => [keyOf(n),n]));
    const label = k => l.names[k] || map.get(k)?.name || (nodes.has(k) ? nameOf(nodes.get(k)) : k);
    const d = extrasDialog("strip-editor","Şeridi düzenle",top ? "Üst menü" : "Bu sayfanın araç şeridi");
    const body = d.querySelector(".extras-body"); body.replaceChildren();
    const title = document.createElement("label"), name = document.createElement("input");
    name.maxLength = 60; title.textContent = operation === "new" ? "Yeni başlık adı" : "Görünen ad"; title.append(name);
    const members = document.createElement("fieldset");
    if (operation === "new" || operation === "rename") {
      name.value = operation === "new" ? "" : label(id); body.append(title);
      if (operation === "new" || l.groups[id]) {
        const legend = document.createElement("legend"); legend.textContent = "Başlıktan açılacak araçlar"; members.append(legend);
        for (const item of map.values()) if (!item.id.startsWith("group:custom-")) {
          const row = document.createElement("label"), c = document.createElement("input");
          c.type="checkbox"; c.value=item.id; c.checked = l.groups[id]?.includes(item.id) || false;
          row.append(c,document.createTextNode(item.name)); members.append(row);
        }
        body.append(members);
      }
    } else {
      const list = document.createElement("ol"); body.append(list);
      const redraw = focus => {
        list.replaceChildren();
        order.forEach((key,i) => {
          const row = document.createElement("li"), check = document.createElement("input"), caption = document.createElement("label");
          check.type = "checkbox"; const hidden = top ? menu.hidden : l.hidden;
          check.checked = !hidden.includes(key);
          check.addEventListener("change", () => {
            if (top && key.startsWith("tool:")) { if (!check.checked) order.splice(order.indexOf(key),1); redraw(); return; }
            if (check.checked) hidden.splice(hidden.indexOf(key),1); else hidden.push(key);
          });
          caption.append(check,document.createTextNode(label(key))); row.append(caption);
          for (const [text,delta] of [["↑",-1],["↓",1]]) {
            const b=textButton(text,()=>{ [order[i],order[i+delta]]=[order[i+delta],order[i]]; redraw(key); },"icon-button");
            b.setAttribute("aria-label",`${label(key)} · ${delta<0?"Öne":"Arkaya"} taşı`);
            b.disabled = i+delta < 0 || i+delta >= order.length; row.append(b);
          }
          list.append(row);
          if (focus === key) check.focus();
        });
      }; redraw();
    }
    const status = document.createElement("p"); status.setAttribute("role","status"); body.append(status);
    const saveButton = textButton("Kaydet",async () => {
      if (operation !== "order") {
        const text = name.value.trim(); if (!text) { status.textContent="Bir başlık adı girin."; name.focus(); return; }
        const key = id && operation !== "new" ? id : `group:custom-${crypto.randomUUID()}`;
        if (members.isConnected) {
          const selected = [...members.querySelectorAll("input:checked")].map(c=>c.value);
          if (!selected.length || selected.length>40) { status.textContent="Başlık için 1–40 araç seçin."; return; }
          l.groups[key] = selected;
        }
        l.names[key]=text; if (!order.includes(key)) order.push(key);
      }
      if (top) menu.order=order; else l.order=order;
      saveButton.disabled=true;
      if (await save(scope,l,top ? menu : null)) d.close(); else saveButton.disabled=false;
    },"button button-primary");
    d.querySelector(".extras-actions").prepend(saveButton); showExtras(d);
    if (name.isConnected) name.focus();
  }
  function context(target,point) {
    const strip = target.closest(".main-nav,.easy-hub-ribbon,.control-strip") ||
      (target.closest(".easy-hub-ribbon-toggle") && target.closest(".view").querySelector(".easy-hub-ribbon"));
    if (!strip || !strips().includes(strip)) return false;
    if (!available()) return true;
    const scope = scopeOf(strip), l = layout(scope), native = toggleFor(strip);
    const item = controls(strip).find(n=>n.contains(target)), id = item && keyOf(item);
    const hidden = native ? native.getAttribute("aria-expanded") === "false" : l.collapsed;
    const options = [[hidden?"Şeridi göster":"Şeridi gizle",()=>native ? native.click() : save(scope,{...l,collapsed:!hidden})],
      ["Yeni başlık ekle…",()=>editor(strip,null,"new")]];
    if (id) options.push(["Yeniden adlandır…",()=>editor(strip,id,"rename")],["Öğeyi gizle",()=>{
      if (scope === "top") {
        const m = structuredClone(state.uiSettings.easy_menu);
        if (id.startsWith("tool:")) m.order=m.order.filter(k=>k!==id); else m.hidden=[...new Set([...m.hidden,id])];
        save(scope,l,m);
      } else save(scope,{...l,hidden:[...new Set([...l.hidden,id])]});
    }]);
    options.push(["Sıra ve görünürlük…",()=>editor(strip,id,"order")]);
    if (scope==="top") options.push(["Menüyü özelleştir…",()=>easyMenu.openEditor()]);
    else options.push(["Şeridi özelleştir…",()=>editor(strip,id,"order")]);
    popup(item || target,options,point); return true;
  }
  document.addEventListener("contextmenu",e=>{ if (context(e.target,{x:e.clientX,y:e.clientY})) e.preventDefault(); });
  document.addEventListener("keydown",e=>{ if ((e.key==="ContextMenu" || (e.shiftKey && e.key==="F10")) && context(e.target)) {e.preventDefault(); e.stopImmediatePropagation();} },true);
  document.addEventListener("pointerdown",e=>{
    if (pop && !pop.contains(e.target)) close();
    clearTimeout(hold); held=null;
    if (e.pointerType!=="touch" || !e.target.closest(".main-nav,.easy-hub-ribbon,.control-strip,.easy-hub-ribbon-toggle")) return;
    start={x:e.clientX,y:e.clientY}; const node=e.target;
    hold=setTimeout(()=>{if(context(node,start)) held=node;},550);
  },true);
  document.addEventListener("pointermove",e=>{if(start && Math.hypot(e.clientX-start.x,e.clientY-start.y)>8) clearTimeout(hold);});
  for (const type of ["pointerup","pointercancel"]) document.addEventListener(type,()=>{clearTimeout(hold); start=null;});
  document.addEventListener("click",e=>{ if(held && (held.contains(e.target)||e.target.contains(held))) {held=null;e.preventDefault();e.stopImmediatePropagation();} },true);
  window.addEventListener("resize",()=>close());
  document.addEventListener("ui-settings-changed",refresh);
  document.addEventListener("vp-active-view-changed",refresh);
  for (const strip of strips().filter(s=>s.classList.contains("easy-hub-ribbon"))) {
    new MutationObserver(records=>{if(records.some(r=>[...r.addedNodes].some(n=>n.matches?.(".easy-hub-ribbon-item")))) apply(strip);}).observe(strip,{childList:true});
  }
  window.stripMenus = {openGroup}; refresh();
})();
