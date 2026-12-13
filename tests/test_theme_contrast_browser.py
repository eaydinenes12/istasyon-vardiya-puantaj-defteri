import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from playwright.sync_api import sync_playwright

from server import create_server


ROOT = Path(__file__).resolve().parents[1]
CHROME = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
REPORT = os.environ.get("VP_CONTRAST_REPORT", "")

# WCAG 2.x AA: 4.5:1 for normal text, 3:1 for large text (24px, or 18.66px bold). Inactive controls are exempt.
SCAN = r"""
(scope) => {
  const parse = (value) => {
    if (!value || value === "transparent") return null;
    let m = value.match(/^rgba?\(([^)]+)\)$/);
    if (m) {
      const p = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    }
    m = value.match(/^color\(srgb\s+([^)]+)\)$/);
    if (m) {
      const p = m[1].split(/[\s/]+/).filter(Boolean).map(Number);
      return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
    }
    return null;
  };
  const over = (top, bottom) => {
    const a = top[3];
    return [0, 1, 2].map((i) => top[i] * a + bottom[i] * (1 - a)).concat(1);
  };
  const lum = (c) => {
    const [r, g, b] = c.slice(0, 3).map((v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (a, b) => {
    const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
    return (x + 0.05) / (y + 0.05);
  };
  const canvas = () => {
    for (const node of [document.body, document.documentElement]) {
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c[3] > 0) return c[3] >= 1 ? c : over(c, [255, 255, 255, 1]);
    }
    return [255, 255, 255, 1];
  };
  const base = canvas();
  const background = (node) => {
    const layers = [];
    let image = false;
    for (let n = node; n && n.nodeType === 1; n = n.parentElement) {
      const style = getComputedStyle(n);
      if (style.backgroundImage && style.backgroundImage !== "none" && !/gradient/.test(style.backgroundImage)) image = true;
      const c = parse(style.backgroundColor);
      if (c && c[3] > 0) {
        layers.push(c);
        if (c[3] >= 1) break;
      }
      if (n.matches("dialog[open]")) break;
    }
    let result = layers.length && layers[layers.length - 1][3] >= 1 ? layers.pop() : base;
    while (layers.length) result = over(layers.pop(), result);
    return { color: result, image };
  };
  const visible = (node) => {
    if (!node.getClientRects().length) return false;
    const style = getComputedStyle(node);
    if (style.visibility !== "visible" || Number(style.opacity) === 0) return false;
    for (let n = node; n; n = n.parentElement) if (Number(getComputedStyle(n).opacity) === 0) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 1 && rect.height > 1;
  };
  const inactive = (node) => Boolean(node.closest(":disabled, [aria-disabled='true'], fieldset:disabled, .strip-item-hidden"));
  const path = (node) => {
    const parts = [];
    for (let n = node; n && n !== document.body && parts.length < 4; n = n.parentElement) {
      parts.unshift(n.id ? `#${n.id}` : n.tagName.toLowerCase() + (n.classList.length ? "." + [...n.classList].slice(0, 2).join(".") : ""));
      if (n.id) break;
    }
    return parts.join(" > ");
  };
  const root = document.querySelector(scope) || document.body;
  const failures = [];
  let checked = 0;
  const nodes = [root, ...root.querySelectorAll("*")];
  for (const node of nodes) {
    if (["SCRIPT", "STYLE", "SVG", "OPTION", "TITLE", "NOSCRIPT"].includes(node.tagName) || node.closest("svg, [hidden], .sr-only")) continue;
    const field = node.matches("input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=color]):not([type=hidden]):not([type=file]), select, textarea");
    const text = field ? (node.value || "") : [...node.childNodes].filter((c) => c.nodeType === 3).map((c) => c.textContent).join("").trim();
    if (!text || !visible(node) || inactive(node)) continue;
    const style = getComputedStyle(node);
    const fgRaw = parse(style.color);
    if (!fgRaw || fgRaw[3] === 0) continue;
    const bg = background(node);
    const fg = fgRaw[3] < 1 ? over(fgRaw, bg.color) : fgRaw;
    const size = parseFloat(style.fontSize);
    const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
    const value = ratio(fg, bg.color);
    checked += 1;
    if (value + 1e-6 < (large ? 3 : 4.5) && !bg.image) {
      failures.push({
        path: path(node), text: text.slice(0, 40), ratio: Math.round(value * 100) / 100,
        fg: style.color, bg: `rgb(${bg.color.slice(0, 3).map(Math.round).join(",")})`,
      });
    }
  }
  return { checked, failures };
}
"""

# Tools that download, print, reload or change data at once instead of opening a window.
SKIP_TOOLS = r"/PDF|ZIP|Excel çıktı|Örnek veri|güncelleme|Sorun raporu|E-posta taslağı|Yazdırma önizlemesi|Biçimi şablona|Sıkı \/ rahat|Kısayol halkasını (aç|büyüt|küçült)|sayfa adlarını|Şifreli tam|Risksiz örnek|Çevrimdışı|Eksik \/ hatalı|Puantajı plana/"
THEMES = ["light", "dark", "forest", "ocean", "warm", "slate", "plum", "rose", "graphite", "terracotta", "mint", "midnight"]
DIALOG_TOOLS = [
    "openDashboard()", "openAppearance()", "openSearch()", "openShortcuts()", "easyMenu.openRingEditor()",
    "easyMenu.openEditor()", "openHolidays()", "openSectionsDialog()", "openFormSettings()",
    "formTemplateEditor.openTemplate('absence', {tab: 'content'})",
    "formTemplateEditor.openTemplate('annual', {tab: 'content'})",
    "formTemplateEditor.openTemplate('absence', {tab: 'versions'})",
    "documentWorkflows.openSelection([{employee_id: state.people[0].id, date: state.scheduleMonth + '-01', code: 'G'}], {editable: true})",
]


@unittest.skipUnless(CHROME.exists(), "Chrome is required for contrast checks")
class ThemeContrastBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = create_server(Path(self.temp.name) / "synthetic.sqlite3", ROOT / "web")
        self.server.easy_mode = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True, executable_path=str(CHROME))
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("dialog", lambda dialog: dialog.dismiss())
        self.page.goto(f"http://127.0.0.1:{self.server.server_address[1]}/")
        self.page.wait_for_function("state.schedule && state.people && state.uiSettings && window.easyMenu && window.easyHubs")
        self.page.evaluate("""async () => {
          const first = (await request('/api/people', {method:'POST', body:JSON.stringify({name:'Sentetik Birinci'})})).person;
          await request('/api/schedule', {method:'PUT', body:JSON.stringify({month: state.scheduleMonth, revision:'',
            entries:[{row_id:'contrast-row', employee_id:first.id, section:'MARKET', slot:1, days:{}}]})});
          await loadPeople();
        }""")

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    def scan(self, scope="body"):
        return self.page.evaluate(SCAN, scope)

    def close_dialogs(self):
        self.page.evaluate("""() => document.querySelectorAll('dialog[open]').forEach((d) => {
          d.dispatchEvent(new Event('cancel', {cancelable: true})); if (d.open) d.close(); })""")

    def test_every_theme_keeps_page_and_dialog_text_readable(self):
        views = self.page.evaluate("""() => ['schedule', 'attendance', 'archive', 'templates', 'settings',
          ...easyHubs.list().map((hub) => hub.view)]""")
        report, total = {}, 0
        for palette in ("normal", "contrast"):
            for theme in THEMES if palette == "normal" else ["light", "dark"]:
                self.page.evaluate("([theme, palette]) => applyAppearance({theme, palette}, false)", [theme, palette])
                key = theme if palette == "normal" else f"{theme}+contrast"
                for view in views:
                    self.page.evaluate("(view) => switchView(view)", view)
                    self.page.wait_for_function("(view) => state.view === view", arg=view)
                    # The month and week panel of the table pages is part of the page; scan it open.
                    self.page.evaluate("""(view) => {
                      const panel = document.querySelector(`#${view}-period-label`)?.closest('details');
                      if (panel && !panel.open) document.querySelector(`#${view}-period-label`).click();
                    }""", view)
                    self.page.wait_for_timeout(60)
                    result = self.scan()
                    total += result["checked"]
                    if result["failures"]:
                        report[f"{key} · {view}"] = result["failures"]
                if palette == "normal" and theme not in ("light", "dark"):
                    continue
                self.page.evaluate("switchView('archive')")
                for tool in DIALOG_TOOLS:
                    self.page.evaluate(f"async () => {{ try {{ await {tool}; }} catch (error) {{}} }}")
                    self.page.wait_for_timeout(250)
                    result = self.scan("dialog[open]")
                    total += result["checked"]
                    if result["failures"]:
                        report[f"{key} · {tool}"] = result["failures"]
                    self.close_dialogs()
        if REPORT:
            Path(REPORT).write_text(json.dumps({"checked": total, "failures": report}, ensure_ascii=False, indent=1), encoding="utf-8")
        self.assertGreater(total, 2000)
        summary = {key: [f"{item['ratio']} {item['path']} «{item['text']}» {item['fg']} on {item['bg']}" for item in items[:4]]
                   for key, items in report.items()}
        self.assertEqual(summary, {})
        self.assertEqual(self.errors, [])

    def test_dark_and_light_tools_menu_search_and_advanced_sections_stay_readable(self):
        report, total = {}, 0

        def record(key, scope):
            nonlocal total
            result = self.scan(scope)
            total += result["checked"]
            if result["failures"]:
                report[key] = result["failures"]

        for theme, palette in (("dark", "normal"), ("light", "normal"), ("dark", "contrast"), ("midnight", "normal")):
            self.page.evaluate("([theme, palette]) => applyAppearance({theme, palette}, false)", [theme, palette])
            key = theme if palette == "normal" else f"{theme}+contrast"
            self.page.evaluate("switchView('schedule')")
            self.page.click("#tools-menu-button")
            self.page.wait_for_selector("#tools-menu:not([hidden])")
            record(f"{key} · Tüm araçlar", "#tools-menu")
            headings = self.page.locator("#tools-menu .easy-tool-heading")
            for index in range(headings.count()):
                heading = headings.nth(index)
                name = heading.inner_text().strip()
                heading.scroll_into_view_if_needed()
                box = heading.bounding_box()
                self.page.mouse.move(box["x"] + 12, box["y"] + box["height"] / 2, steps=4)
                try:
                    self.page.wait_for_selector(".easy-tool-flyout:not([hidden])", timeout=5000)
                except Exception as error:
                    raise AssertionError(f"{key}: «{name}» alt listesi fareyle açılmadı") from error
                self.page.wait_for_timeout(180)
                record(f"{key} · Tüm araçlar › {name}", ".easy-tool-flyout:not([hidden])")
                record(f"{key} · Tüm araçlar (açık: {name})", "#tools-menu")
            self.page.fill("#easy-tools-search", "izin")
            self.page.wait_for_timeout(150)
            record(f"{key} · Araç arama", "#tools-menu")
            self.page.fill("#easy-tools-search", "")
            self.page.keyboard.press("Escape")
            self.assertTrue(self.page.evaluate(
                "() => document.querySelector('#tools-menu').hidden && document.querySelector('.easy-tool-flyout').hidden"),
                "Esc Tüm araçlar menüsünü ve açık alt listeyi birlikte kapatmalı")
            for view in ("schedule", "attendance", "archive", "templates", "settings"):
                self.page.evaluate("(view) => switchView(view)", view)
                self.page.evaluate("(view) => document.querySelectorAll(`#${view}-view details:not([open])`).forEach((d) => { d.open = true; d.dataset.contrastOpened = ''; })", view)
                self.page.wait_for_timeout(80)
                record(f"{key} · {view} (Gelişmiş açık)", f"#{view}-view")
                self.page.evaluate("() => document.querySelectorAll('details[data-contrast-opened]').forEach((d) => { d.open = false; delete d.dataset.contrastOpened; })")
            self.page.evaluate("switchView('archive')")
            for tool in DIALOG_TOOLS:
                self.page.evaluate(f"async () => {{ try {{ await {tool}; }} catch (error) {{}} }}")
                self.page.wait_for_timeout(250)
                self.page.evaluate("() => document.querySelectorAll('dialog[open] details').forEach((d) => { d.open = true; })")
                self.page.wait_for_timeout(60)
                record(f"{key} · {tool} (Gelişmiş açık)", "dialog[open]")
                self.close_dialogs()
        if REPORT:
            Path(REPORT).with_suffix(".menu.json").write_text(
                json.dumps({"checked": total, "failures": report}, ensure_ascii=False, indent=1), encoding="utf-8")
        self.assertGreater(total, 1500)
        summary = {key: [f"{item['ratio']} {item['path']} «{item['text']}» {item['fg']} on {item['bg']}" for item in items[:4]]
                   for key, items in report.items()}
        self.assertEqual(summary, {})
        self.assertEqual(self.errors, [])

    def test_dark_and_light_tools_opened_in_their_pages_keep_text_readable(self):
        tools = self.page.evaluate("""() => easyHubs.list().concat([{view: 'templates', label: 'Belgeler ve şablonlar'}])
          .map((hub) => [hub.view,
          [...document.querySelectorAll(`#tools-menu .easy-tool-group`)].find((group) =>
            group.querySelector('.easy-tool-heading').textContent.trim() === hub.label)
            ?.querySelectorAll('.easy-tool-items button').length || 0])""")
        report, total, opened = {}, 0, 0
        for theme in ("dark", "light"):
            self.page.evaluate("(theme) => applyAppearance({theme}, false)", theme)
            for view, count in tools:
                for index in range(count):
                    self.page.evaluate("(view) => switchView(view)", view)
                    self.page.wait_for_function("(view) => state.view === view", arg=view)
                    label = self.page.evaluate("""([view, index]) => {
                      const tile = document.querySelectorAll(`#${view}-view .easy-hub-tile-open`)[index];
                      if (!tile || tile.disabled) return '';
                      const name = tile.textContent.trim();
                      if (SKIP_TOOLS.test(name)) return '';
                      tile.click();
                      return name;
                    }""".replace("SKIP_TOOLS", SKIP_TOOLS), [view, index])
                    if not label:
                        continue
                    self.page.wait_for_timeout(350)
                    result = self.scan(f"#{view}-view .easy-hub-slot > dialog[open], dialog[open]:modal")
                    if result["checked"]:
                        opened += 1
                    total += result["checked"]
                    if result["failures"]:
                        report[f"{theme} · {label}"] = result["failures"]
                    self.close_dialogs()
        if REPORT:
            Path(REPORT).with_suffix(".tools.json").write_text(
                json.dumps({"checked": total, "opened": opened, "failures": report}, ensure_ascii=False, indent=1), encoding="utf-8")
        self.assertGreater(opened, 100)
        summary = {key: [f"{item['ratio']} {item['path']} «{item['text']}» {item['fg']} on {item['bg']}" for item in items[:4]]
                   for key, items in report.items()}
        self.assertEqual(summary, {})


if __name__ == "__main__":
    unittest.main()
