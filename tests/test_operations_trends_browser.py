import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from datetime import date

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class OperationsTrendsBrowserTests(unittest.TestCase):
    def test_pdks_comparison_on_real_server_is_labeled_and_read_only(self):
        import scheduling
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        month = date.today().strftime("%Y-%m")
        day = month + "-01"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path) as store:
                person = store.add_people(["Sentetik Personel"])[0]
                entries = scheduling.normalize_schedule_entries(month, [{
                    "row_id": "pdks-person", "employee_id": person["id"], "section": "MARKET",
                    "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
                }], store.people())
                store.save_schedule_month(month, entries, store.schedule_month(month)["revision"])
                with store.connection:
                    store._write_setting("pdks_records", {month: {"file": "synthetic.csv", "records": [
                        {"name": person["name"], "date": day, "in": "08:30", "out": "16:00"},
                    ]}})
                before_schedule = store.schedule_month(month)
                before_pdks = store._setting("pdks_records", {})
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && window.operationsTools")
                        page.evaluate("window.operationsTools.open('trends')")
                        content = page.locator(".operations-dialog[open] [data-ops-content]")
                        content.get_by_text("PDKS ile eşleşen vardiya süreleri").wait_for()
                        for width in (390, 1280):
                            page.set_viewport_size({"width": width, "height": 844})
                            text = content.inner_text()
                            self.assertIn("1 / 1", text)
                            self.assertIn("7,5", text)
                            self.assertIn("fiili çalışma, bordro veya yasal mesai kanıtı değildir", text)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
            with Store(path) as store:
                self.assertEqual(store.schedule_month(month), before_schedule)
                self.assertEqual(store._setting("pdks_records", {}), before_pdks)

    def test_weekly_overtime_table_shows_basis_and_boundary_note(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        metrics = {
            "planned_hours": 0, "worked_hours": 0, "night_hours": 0, "overtime_hours": 5,
            "ubgt_hours": 0, "sick_days": 0, "absence_days": 0, "people": 0,
        }
        month_rows = [{
            "month": "2026-11", "metrics": metrics,
            "source": {"revisions": {"schedule": "synthetic"}},
            "drilldown": [],
        }]
        payload = {
            "month": "2026-11", "months": month_rows,
            "pdks_comparisons": [
                {"month": "2026-10", "status": "ok", "source_records": 5, "matched": 2,
                 "planned_hours": 16, "observed_hours": 16, "difference_hours": 0},
                {"month": "2026-11", "status": "missing", "message": "Bu ay için PDKS kaynağı yok."},
            ],
            "weekly_planned_hours": [{"week": "2026-10-26", "planned_hours": 40}],
            "weekly_planned_basis": (
                "Kayıtlı vardiya aralıkları; çakışan aralıklar kişi bazında birleştirilir ve gece vardiyası "
                "hafta sınırında bölünür. Yalnız çalışması kaydedilmiş haftalar gösterilir; eksik veya boş plan "
                "sıfır çalışma olarak yorumlanmaz. Bu değer tahmin veya fiili çalışma ölçümü değildir."
            ),
            "weekly_overtime": [{"week": "2026-10-26", "overtime_hours": 5}],
            "weekly_overtime_basis": (
                "Kayıtlı günlük mesai saatleri; pazartesi başlayan haftalar. "
                "Dönem sınırındaki haftalar yalnızca seçilen ayların günlerini kapsar."
            ),
            "staffing_patterns": {"source_basis": "Sentetik test", "has_thresholds": False, "patterns": []},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            with Store(path):
                pass
            server = create_server(path, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1200, "height": 900})
                        intercepted = []

                        def fulfill_trends(route):
                            intercepted.append(route.request.url)
                            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

                        page.route("**/api/operations/trends*", fulfill_trends)
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && window.operationsTools")
                        page.evaluate("window.operationsTools.open('trends')")
                        content = page.locator(".operations-dialog[open] [data-ops-content]")
                        content.wait_for()
                        page.wait_for_function(
                            "document.querySelector('.operations-dialog[open] [data-ops-content]')"
                            "?.innerText.includes('Haftalık plan yükü')"
                        )
                        text = content.inner_text()
                        self.assertTrue(intercepted)
                        self.assertIn("Haftalık plan yükü", text)
                        self.assertIn("Hafta başlangıcı (Pazartesi)", text)
                        self.assertIn("Yalnız çalışması kaydedilmiş haftalar gösterilir", text)
                        self.assertIn("40", text)
                        self.assertIn("Kayıtlı günlük mesai saatleri", text)
                        self.assertIn("yalnızca seçilen ayların günlerini kapsar", text)
                        self.assertIn("5", text)
                        self.assertIn("PDKS ile eşleşen vardiya süreleri", text)
                        self.assertIn("5 / 2", text)
                        self.assertIn("Bu ay için PDKS kaynağı yok.", text)
                        self.assertIn("fiili çalışma, bordro veya yasal mesai kanıtı değildir", text)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
