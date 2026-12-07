from pathlib import Path
from datetime import date
import os
import tempfile
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sync_playwright, "Playwright is required for the synthetic browser test")
class ContextHelpBrowserTests(unittest.TestCase):
    def test_personnel_home_refresh_loads_updated_profile_from_server(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic.sqlite3"
            with Store(database) as store:
                person = store.add_person("Sentetik Personel")
            server = create_server(database, ROOT / "web")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 1000, "height": 800})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.personnelHome")
                        page.evaluate("(id) => window.personnelHome.open(id)", person["id"])
                        dialog = page.locator("#personnel-home-dialog")
                        self.assertIn("Bölüm belirtilmemiş", dialog.locator(".personnel-home-summary").inner_text())
                        month = dialog.locator("[data-personnel-home-month]").input_value()
                        with Store(database) as store:
                            store.save_employee_profile(person["id"], {"home_section": "MARKET"})
                        dialog.locator("[data-personnel-home-refresh]").click()
                        page.wait_for_function(
                            "document.querySelector('#personnel-home-dialog .personnel-home-summary')?.textContent.includes('MARKET')")
                        self.assertEqual(dialog.locator("[data-personnel-home-month]").input_value(), month)
                        self.assertEqual(dialog.locator("[data-personnel-home-person]").input_value(), str(person["id"]))
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_portal_leave_overlap_warning_and_confirmation(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic.sqlite3"
            with Store(database) as store:
                person = store.add_people(["Sentetik Personel"])[0]
                with store.connection:
                    store.connection.execute(
                        "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                        "VALUES(?,'leave','2026-10-10','2026-10-11','İzin','accepted',1)", (person["id"],))
                    store.connection.execute(
                        "INSERT INTO linked_leave_requests(id,employee_id,pattern,start_date,end_date,weekdays,"
                        "kind,status,note,excluded_dates,revision,created_at,updated_at) "
                        "VALUES(?,?,'single','2026-10-10','2026-10-10','[]','annual_leave','pending','',"
                        "'[]',1,'2026-01-01','2026-01-01')", ("a" * 24, person["id"]))
            server = create_server(database, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 900, "height": 700})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && !!window.linkedLeave")
                        page.evaluate("EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()")
                        page.locator("#access-requests [data-leave]").click()
                        form = page.locator("#linked-leave-dialog [data-linked-form]")
                        form.locator('[name="kind"]').select_option("annual_leave")
                        page.route("**/api/linked-leave/overlap-preview", lambda route: route.fulfill(
                            status=503, content_type="application/json", body='{"error":"Önizleme alınamadı"}'))
                        form.locator("[data-linked-submit]").click()
                        page.wait_for_function("document.querySelector('#toast')?.textContent.includes('Önizleme alınamadı')")
                        self.assertNotIn("İşlem gerçekleşmiş olabilir", page.locator("#toast").inner_text())
                        page.unroute("**/api/linked-leave/overlap-preview")
                        page.route("**/api/linked-leave/impact-preview", lambda route: route.fulfill(
                            status=503, content_type="application/json", body='{"error":"Onay önizlemesi alınamadı"}'))
                        page.once("dialog", lambda dialog: dialog.accept())
                        form.locator("[data-linked-submit-approve]").click()
                        page.wait_for_function("document.querySelector('#toast')?.textContent.includes('Onay önizlemesi alınamadı')")
                        self.assertNotIn("gerçekleşmiş olabilir", page.locator("#toast").inner_text().lower())
                        with Store(database) as store:
                            self.assertEqual(store.connection.execute(
                                "SELECT COUNT(*) FROM linked_leave_requests").fetchone()[0], 1)
                        page.unroute("**/api/linked-leave/impact-preview")
                        messages = []
                        decisions = [False, True]
                        def answer(dialog):
                            messages.append(dialog.message)
                            if decisions.pop(0):
                                dialog.accept()
                            else:
                                dialog.dismiss()
                        page.on("dialog", answer)
                        form.locator("[data-linked-submit]").click()
                        with Store(database) as store:
                            self.assertEqual(store.connection.execute(
                                "SELECT COUNT(*) FROM linked_leave_requests").fetchone()[0], 1)
                        with page.expect_response(lambda response: response.url.endswith("/api/linked-leave/requests")
                                                  and response.request.method == "POST") as result:
                            form.locator("[data-linked-submit]").click()
                        self.assertEqual(result.value.status, 201)
                        self.assertTrue(result.value.request.post_data_json["overlap_review"]["confirmed"])
                        with Store(database) as store:
                            self.assertEqual(store.connection.execute(
                                "SELECT COUNT(*) FROM linked_leave_requests").fetchone()[0], 2)
                        self.assertEqual(len(messages), 2)
                        self.assertTrue(all("kalıcı eşleştirme yapmaz" in message and "ortak gün" in message
                                            for message in messages))
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_request_pagination_reaches_old_pending_request(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic.sqlite3"
            with Store(database) as store:
                person = store.add_people(["Sentetik Personel"])[0]
                with store.connection:
                    store.connection.executemany(
                        "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                        "VALUES(?,'leave','2026-10-10','2026-10-10',?,'pending',1)",
                        [(person["id"], "En eski talep" if index == 0 else f"Talep {index}")
                         for index in range(501)],
                    )
            server = create_server(database, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 900, "height": 700})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof EXTRAS_MENU !== 'undefined'")
                        page.evaluate("EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()")
                        body = page.locator("#access-requests")
                        body.get_by_text("Sayfa 1 · Bu sayfada 500 talep.", exact=False).wait_for()
                        self.assertEqual(body.get_by_text("En eski talep", exact=True).count(), 0)
                        page.route("**/api/access/requests?before=*", lambda route: route.fulfill(
                            status=503, content_type="application/json", body='{"error":"Geçici bağlantı hatası"}'))
                        body.locator('[data-request-page="next"]').click()
                        page.wait_for_function("document.querySelector('#access-requests [data-error]')?.textContent.includes('Geçici bağlantı hatası')")
                        self.assertIn("Sayfa 1", body.inner_text())
                        self.assertTrue(body.locator('[data-request-page="next"]').is_enabled())
                        page.unroute("**/api/access/requests?before=*")
                        body.locator('[data-request-page="next"]').click()
                        body.get_by_text("Sayfa 2 · Bu sayfada 1 talep.", exact=False).wait_for()
                        self.assertEqual(body.get_by_text("En eski talep", exact=True).count(), 1)
                        self.assertEqual(page.evaluate("document.activeElement.dataset.requestPage"), "refresh")
                        page.on("dialog", lambda dialog: dialog.accept())
                        body.locator('[data-review="1"][data-decision="accepted"]').click()
                        body.locator('[data-leave="1"]').wait_for()
                        self.assertIn("Sayfa 2", body.inner_text())
                        self.assertEqual(page.evaluate("document.activeElement.dataset.leave"), "1")
                        body.locator('[data-request-page="previous"]').click()
                        body.get_by_text("Sayfa 1 · Bu sayfada 500 talep.", exact=False).wait_for()
                        with Store(database) as store:
                            self.assertEqual(store.connection.execute(
                                "SELECT status FROM portal_requests WHERE id=1").fetchone()[0], "accepted")
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_large_request_id_review_targets_the_exact_record(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic.sqlite3"
            ids = (2**53, 2**53 + 1)
            with Store(database) as store:
                person = store.add_people(["Sentetik Personel"])[0]
                with store.connection:
                    store.connection.execute(
                        "INSERT INTO employees(id,name,active) VALUES(?,?,1)",
                        (2**53 + 1, "Büyük kimlikli sentetik personel"),
                    )
                    store.connection.executemany(
                        "INSERT INTO portal_requests(id,employee_id,kind,start_date,end_date,details,status,created_at) "
                        "VALUES(?,?,'leave','2026-10-10','2026-10-10',?,'pending',1)",
                        [(identifier, person["id"], f"Talep {identifier}") for identifier in ids],
                    )
                    store.connection.execute(
                        "INSERT INTO portal_requests(id,employee_id,kind,start_date,end_date,details,status,created_at) "
                        "VALUES(?,?, 'leave','2026-10-10','2026-10-10','Büyük personel','accepted',1)",
                        (2**53 + 2, 2**53 + 1),
                    )
                    store.connection.executemany(
                        "INSERT INTO portal_announcements(id,employee_id,title,message,created_at,expires_at,created_by) "
                        "VALUES(?,?,'Sentetik duyuru','Test',1,9999999999,'Admin')",
                        [(identifier, person["id"]) for identifier in ids],
                    )
                    store.connection.executemany(
                        "INSERT INTO access_notifications(id,recipient,category,message,created_at) "
                        "VALUES(?,'','test','Sentetik bildirim',1)",
                        [(identifier,) for identifier in ids],
                    )
            server = create_server(database, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page()
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof EXTRAS_MENU !== 'undefined'")
                        page.evaluate("EXTRAS_MENU.find(item => item[0] === 'Personel talepleri')[1]()")
                        body = page.locator("#access-requests")
                        page.on("dialog", lambda dialog: dialog.accept())
                        body.locator(f'[data-review="{ids[1]}"][data-decision="accepted"]').click()
                        body.locator(f'[data-leave="{ids[1]}"]').wait_for()
                        self.assertEqual(body.locator(f'[data-review="{ids[0]}"]').count(), 2)
                        body.locator(f'[data-leave="{2**53 + 2}"]').click()
                        self.assertIn("Personel kimliği güvenle okunamadı", body.locator("[data-error]").inner_text())
                        with Store(database) as store:
                            states = [row["status"] for row in store.connection.execute(
                                "SELECT status FROM portal_requests WHERE id IN (?,?) ORDER BY id", ids
                            )]
                        self.assertEqual(states, ["pending", "accepted"])
                        page.locator("#access-requests .dialog-close").click()
                        page.evaluate("EXTRAS_MENU.find(item => item[0] === 'Personel bağlantıları')[1]()")
                        links = page.locator("#access-links")
                        links.locator(f'[data-announcement-revoke="{ids[1]}"]').click()
                        links.locator(f'[data-announcement-revoke="{ids[1]}"]').wait_for(state="detached")
                        self.assertEqual(links.locator(f'[data-announcement-revoke="{ids[0]}"]').count(), 1)
                        with Store(database) as store:
                            revoked = [row["revoked_at"] is not None for row in store.connection.execute(
                                "SELECT revoked_at FROM portal_announcements WHERE id IN (?,?) ORDER BY id", ids
                            )]
                        self.assertEqual(revoked, [False, True])
                        page.locator("#access-links .dialog-close").click()
                        page.evaluate("EXTRAS_MENU.find(item => item[0] === 'Bildirimler')[1]()")
                        notices = page.locator("#access-notifications")
                        notices.locator(f'[data-read="{ids[1]}"]').click()
                        notices.locator(f'[data-read="{ids[1]}"]').wait_for(state="detached")
                        self.assertEqual(notices.locator(f'[data-read="{ids[0]}"]').count(), 1)
                        with Store(database) as store:
                            read = [row["read_at"] is not None for row in store.connection.execute(
                                "SELECT read_at FROM access_notifications WHERE id IN (?,?) ORDER BY id", ids
                            )]
                        self.assertEqual(read, [False, True])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_publication_limit_requires_visible_consent_in_both_screens(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic.sqlite3"
            today = date.today()
            month = today.strftime("%Y-%m")
            plans = {
                f"{year}-{number:02d}": {"entries": [], "at": f"{year}-{number:02d}-01T00:00:00+00:00"}
                for year in (2023, 2024) for number in range(1, 13)
            }
            if month in plans:
                self.skipTest("The current month must be outside the synthetic publication history")
            with Store(database) as store:
                person = store.add_people(["Sentetik Personel"])[0]
                store.save_schedule_month(month, [{
                    "row_id": "synthetic", "employee_id": person["id"], "section": "MARKET", "slot": 1,
                    "days": {today.isoformat(): {"kind": "work", "start": "08:00", "end": "16:00"}},
                }], "")
                with store.connection:
                    store._write_setting("published_plans", plans)
            server = create_server(database, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 900, "height": 700})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openPlanDiff === 'function'")
                        responses = [False, True, False, True]
                        messages = []
                        def answer(dialog):
                            messages.append(dialog.message)
                            if responses.pop(0):
                                dialog.accept()
                            else:
                                dialog.dismiss()
                        page.on("dialog", answer)
                        page.evaluate("openPlanDiff()")
                        page.get_by_text("2023-01 döneminin yayın kaydı kalıcı olarak silinir", exact=False).wait_for()
                        page.locator("#plan-publish").click()
                        with Store(database) as store:
                            self.assertEqual(store._setting("published_plans", {}), plans)
                        page.locator("#plan-publish").click()
                        page.wait_for_function("document.querySelector('#plan-diff-meta')?.textContent.includes('Son yayın:')")
                        with Store(database) as store:
                            self.assertNotIn("2023-01", store._setting("published_plans", {}))
                        page.locator("#plan-diff-dialog [data-extras-close]").first.click()
                        with Store(database) as store, store.connection:
                            store._write_setting("published_plans", plans)
                        page.evaluate("operationsTools.open('publish')")
                        page.locator("#operations-center [data-publish]").wait_for()
                        self.assertIn("2023-01 döneminin yayın kaydı kalıcı olarak silinir",
                                      page.locator("#operations-center").inner_text())
                        page.locator("#operations-center [data-publish]").click()
                        with Store(database) as store:
                            self.assertEqual(store._setting("published_plans", {}), plans)
                        page.locator("#operations-center [data-publish]").click()
                        page.wait_for_function("!document.querySelector('#operations-center [role=status]')?.textContent.includes('2023-01')")
                        with Store(database) as store:
                            self.assertNotIn("2023-01", store._setting("published_plans", {}))
                        self.assertEqual(len(messages), 4)
                        self.assertTrue(all("2023-01" in message and "kalıcı olarak silinir" in message
                                            for message in messages))
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_manager_reporting_help_on_live_dialogs(self):
        from server import create_server
        from storage import Store

        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "synthetic.sqlite3"
            with Store(database) as store:
                person = store.add_people(["Sentetik Personel"])[0]
                store.save_schedule_month(date.today().strftime("%Y-%m"), [{
                    "row_id": "synthetic", "employee_id": person["id"], "section": "MARKET", "days": {},
                }], "")
            server = create_server(database, ROOT / "web")
            server.easy_mode = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
                    try:
                        page = browser.new_page(viewport={"width": 900, "height": 700})
                        page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
                        page.wait_for_function("!document.querySelector('#app-loader') && typeof openManagerSummary === 'function'")
                        for function, dialog, phrase in (
                            ("openManagerSummary", "manager-summary-dialog", "kaynak dönemleri"),
                            ("openPayroll", "payroll-dialog", "gerçek pdks"),
                            ("openSickReports", "sick-report-dialog", "kendiliğinden değiştirmez"),
                            ("openAttendanceImport", "attendance-import-dialog", "boş hücreler"),
                            ("openCostEstimate", "cost-estimate-dialog", "sonuç bordro değildir"),
                            ("openAbsencePatterns", "absence-pattern-dialog", "bir suçlama"),
                            ("openUsers", "users-dialog", "parola korumasını kapatır"),
                            ("openEmployeeCard", "employee-card-dialog", "mesai hesabını değiştirmez"),
                            ("openCompliance", "compliance-dialog", "mevzuatla ayrıca doğrulayın"),
                            ("openSectionsDialog", "sections-dialog", "dolu satırların altına inilmez"),
                            ("ttOpenShiftTypes", "shift-types-dialog", "fiili çalışmayı doğrulamaz"),
                            ("openPhoneView", "phone-view-dialog", "istasyon dışı güvenli erişim değildir"),
                            ("openMobileDiagnostics", "mobile-diagnostics-dialog", "güvenliği kapatmayın"),
                            ("openLeaveCarry", "leave-carry-dialog", "eksik bakiye veya ücret"),
                            ("openBranches", "branches-dialog", "veri dosyasını silmez"),
                            ("openPayrollExtras", "payroll-extras-dialog", "hukuki uygunluğu ayrıca doğrulayın"),
                            ("openBalancingReport", "balancing-report-dialog", "elle girilen fazla mesai"),
                            ("openUpdate", "update-dialog", "güvenilir kaynaktan"),
                            ("openDashboard", "dashboard-dialog", "fiili çalışmayı doğrulamaz"),
                            ("openPersonnelHome", "personnel-home-dialog", "kayıtlı verilere dayanır"),
                            ("openMonthCharts", "month-charts-dialog", "fiili giriş çıkışı ayrıca doğrulamaz"),
                            ("openBorrowed", "borrowed-dialog", "tahmin olarak kullanır"),
                            ("openSearch", "search-dialog", "filtre"),
                            ("saveProgramPdf", "person-program-dialog", "kaydedilmemiş taslakları"),
                            ("openPersonalCard", "personal-card-dialog", "alıcıyı"),
                            ("ttOpenLibrary", "template-library-dialog", "vardiya verilerini değiştirmez"),
                            ("openTechnicalErrors", "technical-errors-dialog", "tüm araçların hazır olduğunu garanti etmez"),
                            ("openAppInfo", "app-info-dialog", "kayıtları ve ayarları değiştirmez"),
                            ("saveProblemReport", "problem-report-dialog", "kimseye gönderilmez"),
                            ("openLockStatus", "lock-dialog", "diğer kullanıcıyla görüşün"),
                            ("openMailDraft", "mail-dialog", "otomatik gönderim yapılabilir"),
                            ("openAppearance", "appearance-dialog", "kayıtlarını değiştirmez"),
                        ):
                            with self.subTest(dialog=dialog):
                                page.evaluate("name => window[name]()", function)
                                details = page.locator(f"#{dialog} [data-extras-help]")
                                details.locator("summary").click()
                                self.assertIn(phrase, details.inner_text().lower())
                                page.locator(f"#{dialog} [data-extras-close]").first.click()
                        for expression, dialog, phrase in (
                            ("ttOpenShortcuts()", "shortcuts-dialog", "açık ekrana"),
                            ("easyMenu.openEditor()", "easy-menu-dialog", "yetkiyi kaldırmaz"),
                            ("easyMenu.openRingEditor()", "easy-ring-dialog", "yetkilerini"),
                            ("easyAssistant.openTaskFlows()", "easy-task-flows", "gerçek onay değildir"),
                            ("EXTRAS_MENU.find(item => item[0] === 'Risksiz örnek çalışma')[1]()", "easy-training", "gerçek personel"),
                            ("EXTRAS_MENU.find(item => item[0] === 'Çalışma düzenleri')[1]()", "easy-workspaces", "çizelge verilerini değiştirmez"),
                            ("void easyAssistant.openChanges('schedule')", "easy-changes", "kayıtlı dönemlere dokunmaz"),
                        ):
                            with self.subTest(dialog=dialog):
                                page.evaluate(expression)
                                details = page.locator(f"#{dialog} [data-extras-help]")
                                details.locator("summary").click()
                                self.assertIn(phrase, details.inner_text().lower())
                                page.locator(f"#{dialog} [data-extras-close]").first.click()
                        page.evaluate("fxOpenVersions('schedule')")
                        details = page.locator("#template-versions-dialog [data-extras-help]")
                        details.locator("summary").click()
                        self.assertIn("vardiya verileri değişmez", details.inner_text().lower())
                        page.locator("#template-versions-dialog [data-extras-close]").first.click()
                        page.evaluate("fxOpenPageSetup('schedule')")
                        details = page.locator("#page-setup-dialog [data-extras-help]")
                        details.locator("summary").click()
                        self.assertIn("yazıcıya ve excel'e göre değişebilir", details.inner_text().lower())
                        page.locator("#page-setup-dialog [data-extras-close]").first.click()
                        page.evaluate("day => openHourlyDayTimeline(day)", date.today().isoformat())
                        details = page.locator("#hourly-day-dialog [data-extras-help]")
                        details.locator("summary").click()
                        self.assertIn("fiili çalışmayı doğrulamaz", details.inner_text().lower())
                        page.locator("#hourly-day-dialog [data-extras-close]").first.click()
                        for function, dialog, phrase in (
                            ("showScheduleSaveConflicts", "schedule-sharing-conflicts", "güncel kayıtla karşılaştırın"),
                            ("showAttendanceSaveConflicts", "attendance-sharing-conflicts", "taslak açık kalır"),
                        ):
                            page.evaluate("""name => window[name]([{
                              date: '2026-10-05', month: '2026-10', row_id: 'row-1',
                              employee_id: 1, saved: null, draft: null
                            }])""", function)
                            details = page.locator(f"#{dialog} [data-extras-help]")
                            details.locator("summary").click()
                            self.assertIn(phrase, details.inner_text().lower())
                            page.locator(f"#{dialog} [data-extras-close]").first.click()
                        page.evaluate("openHealth()")
                        health_text = page.locator("#health-dialog .extras-body").inner_text()
                        self.assertIn("Son listelenen yerel yedek", health_text)
                        self.assertIn("Bu liste yedeğin sağlamlığını doğrulamaz", health_text)
                        self.assertNotIn("Son başarılı yerel yedek", health_text)
                        self.assertIn("Aktarım ve entegrasyon kayıtları", health_text)
                        self.assertIn("canlı sağlayıcı bağlantısını", health_text)
                        self.assertIn("E-posta gönderim kayıtları", health_text)
                        self.assertIn("PDKS dosya aktarımları", health_text)
                        self.assertIn("Mobil HTTPS başlangıç tanısı", health_text)
                        self.assertIn("mevcut hizmet veya dış ağ erişimi doğrulanmaz", health_text)
                        self.assertNotIn("undefined", health_text)
                        self.assertIn("Kayıt: Bilinmiyor · Eksik: Bilinmiyor · Yinelenen: Bilinmiyor · Gece yarısı: Bilinmiyor", health_text)
                        self.assertIn("Bu kaydın uyarısız zamanı: Bilinmiyor", health_text)
                        with Store(database) as store, store.connection:
                            store._write_setting("pdks_records", {"2026-10": {
                                "imported_at": "2026-10-01T10:00:00", "records": [],
                                "source_health": {"counts": {"duplicate": 0, "missing": 0, "midnight": 0}},
                            }})
                        page.locator("#health-recheck").click()
                        expected = page.evaluate("new Date('2026-10-01T10:00:00').toLocaleString('tr-TR')")
                        page.get_by_text(f"Bu kaydın uyarısız zamanı: {expected}", exact=False).wait_for()
                        page.locator("#health-dialog [data-extras-close]").first.click()
                        page.evaluate("switchView('attendance')")
                        cell = page.locator(f'#attendance-table input[data-person="{person["id"]}"][data-day]').first
                        cell.click()
                        page.locator("#easy-cell-actions").get_by_role("button", name="Gün işlemleri").click()
                        details = page.locator("#easy-attendance-actions [data-extras-help]")
                        details.locator("summary").click()
                        self.assertIn("ayrı işlemlerdir", details.inner_text().lower())
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_closing_dialog_does_not_steal_new_focus(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        source = source[source.index("const extras = "):source.index("async function extrasRun(")]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page()
                page.set_content('<button id="opener">Open</button><input id="next">')
                page.add_script_tag(content="""
                  function escapeHtml(value) { return String(value); }
                  function extrasScopeLabel() { return ""; }
                """ + source)
                result = page.evaluate("""() => {
                  const opener = document.getElementById("opener");
                  const next = document.getElementById("next");
                  opener.focus();
                  const dialog = extrasDialog("focus-dialog", "Focus");
                  dialog.querySelector(".extras-body").innerHTML = "<input>";
                  showExtras(dialog);
                  const timers = [];
                  const original = window.setTimeout;
                  window.setTimeout = callback => { timers.push(callback); return 1; };
                  dialog.close();
                  dialog.dispatchEvent(new Event("close"));
                  next.dispatchEvent(new Event("pointerdown", {bubbles: true}));
                  next.focus();
                  timers.forEach(callback => callback());
                  const afterMove = document.activeElement.id;
                  opener.focus();
                  showExtras(dialog);
                  timers.length = 0;
                  dialog.close();
                  dialog.dispatchEvent(new Event("close"));
                  document.activeElement.blur();
                  timers.forEach(callback => callback());
                  window.setTimeout = original;
                  const restored = document.activeElement.id;
                  showExtras(dialog);
                  dialog.close();
                  showExtras(dialog);
                  dialog.dispatchEvent(new Event("close"));
                  const reopened = dialog.open && document.activeElement.closest("#focus-dialog") === dialog
                    && !!dialog._extrasFocusGuard;
                  dialog.close();
                  return [afterMove, restored, reopened];
                }""")
                self.assertEqual(result, ["next", "opener", True])
            finally:
                browser.close()

    def test_tool_help_is_specific_keyboard_accessible_and_hidden_when_minimized(self):
        chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if not chrome.exists():
            self.skipTest("Chrome is not installed")
        source = (ROOT / "web" / "extras.js").read_text(encoding="utf-8")
        start = source.index("const extras = ")
        end = source.index("async function extrasRun(", start)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 900, "height": 700})
                page.set_content("<main></main>")
                page.add_style_tag(path=str(ROOT / "web" / "app.css"))
                page.add_script_tag(content="""
                  function escapeHtml(value) {
                    return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
                      .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
                  }
                  function extrasScopeLabel() { return ""; }
                """ + source[start:end])
                for tool, word in (("rotation-dialog", "döngü"), ("swap-dialog", "takas"),
                                   ("schedule-scenarios-dialog", "senaryo"), ("new-month-dialog", "kilitleme"),
                                   ("linked-leave-dialog", "kilitli"), ("pdks-dialog", "değiştirmez"),
                                   ("fairness-dialog", "fiili"), ("personnel-dialog", "silme"),
                                   ("operations-center", "yayınlama"), ("alert-center", "gizlemek"),
                                   ("plan-diff-dialog", "önceki yayının yerini alır"),
                                   ("approval-dialog", "onay eskir"),
                                   ("planning-rules-dialog", "sıfır izin sınırı"),
                                   ("leave-requests-dialog", "kendiliğinden değiştirmez"),
                                   ("warning-rules", "görünürlüğünü"), ("staffing-windows-dialog", "engellemez"),
                                   ("xl-output-preview", "taslak"), ("print-wizard", "yazıcının"),
                                   ("duty-board-dialog", "kimliğini doğrulamaz"),
                                   ("duty-board-dialog", "her tarih için ayrı sorumlu"),
                                   ("custom-reports-dialog", "fiili çalışma değildir"),
                                   ("health-dialog", "uyumluluk doğrulanırsa"),
                                   ("holidays-dialog", "güvenilir takvimden"),
                                   ("settings-transfer-dialog", "sonraki grupları"),
                                   ("manager-summary-dialog", "kaynak dönemleri"),
                                   ("payroll-dialog", "gerçek pdks süresi değildir"),
                                   ("sick-report-dialog", "kendiliğinden değiştirmez"),
                                   ("attendance-import-dialog", "boş hücreler"),
                                   ("cost-estimate-dialog", "sonuç bordro değildir"),
                                   ("absence-pattern-dialog", "bir suçlama"),
                                   ("users-dialog", "parola korumasını kapatır"),
                                   ("employee-card-dialog", "mesai hesabını değiştirmez"),
                                   ("compliance-dialog", "mevzuatla ayrıca doğrulayın"),
                                   ("template-versions-dialog", "vardiya verileri değişmez"),
                                   ("sections-dialog", "dolu satırların altına inilmez"),
                                   ("page-setup-dialog", "yazıcıya ve excel'e göre değişebilir"),
                                   ("shift-types-dialog", "fiili çalışmayı doğrulamaz"),
                                   ("phone-view-dialog", "istasyon dışı güvenli erişim değildir"),
                                   ("mobile-diagnostics-dialog", "güvenliği kapatmayın"),
                                   ("leave-carry-dialog", "eksik bakiye veya ücret"),
                                   ("branches-dialog", "veri dosyasını silmez"),
                                   ("payroll-extras-dialog", "hukuki uygunluğu ayrıca doğrulayın"),
                                   ("balancing-report-dialog", "elle girilen fazla mesai"),
                                   ("access-permissions", "yetkiyi kaldırmaz"),
                                   ("access-links", "telefon hizmeti ayrıca açılmalıdır"),
                                   ("access-requests", "kayıtları kontrol edin"),
                                   ("access-notifications", "yasal tebligat değildir"),
                                   ("attendance-period-reviews", "puantajı değiştirmez"),
                                   ("draft-schedule-dialog", "kurtarma kopyasını kaldırır"),
                                   ("draft-attendance-dialog", "kurtarma kopyasını kaldırır"),
                                   ("easy-detailed-guide", "gerçek işlem onayı değildir"),
                                   ("example-tables-dialog", "gerçek personel"),
                                   ("easy-usage-metrics", "dışarı gönderilmez"),
                                   ("whats-new-dialog", "kayıt yerine geçmez"),
                                   ("update-dialog", "güvenilir kaynaktan"),
                                   ("dashboard-dialog", "fiili çalışmayı doğrulamaz"),
                                   ("personnel-home-dialog", "kayıtlı verilere dayanır"),
                                   ("month-charts-dialog", "fiili giriş çıkışı ayrıca doğrulamaz"),
                                   ("borrowed-dialog", "tahmin olarak kullanır"),
                                   ("search-dialog", "filtre"),
                                   ("person-program-dialog", "kaydedilmemiş taslakları"),
                                   ("personal-card-dialog", "alıcıyı"),
                                   ("template-library-dialog", "vardiya verilerini değiştirmez"),
                                   ("hourly-day-dialog", "fiili çalışmayı doğrulamaz"),
                                   ("technical-errors-dialog", "tüm araçların hazır olduğunu garanti etmez"),
                                   ("app-info-dialog", "kayıtları ve ayarları değiştirmez"),
                                   ("problem-report-dialog", "kimseye gönderilmez"),
                                   ("schedule-sharing-conflicts", "güncel kayıtla karşılaştırın"),
                                   ("attendance-sharing-conflicts", "taslak açık kalır"),
                                   ("schedule-linked-leave-conflicts", "çakışan hücreler korunmuştur"),
                                   ("easy-bulk-editor", "kalıcı kayıt"),
                                   ("easy-bulk-preview", "eski ve yeni değerleri"),
                                   ("grid-bulk-preview-dialog", "ilk 60 hücreyi"),
                                   ("lock-dialog", "diğer kullanıcıyla görüşün"),
                                   ("mail-dialog", "otomatik gönderim yapılabilir"),
                                   ("appearance-dialog", "kayıtlarını değiştirmez"),
                                   ("shortcuts-dialog", "açık ekrana"),
                                   ("easy-menu-dialog", "yetkiyi kaldırmaz"),
                                   ("easy-ring-dialog", "yetkilerini"),
                                   ("easy-changes", "kayıtlı dönemlere dokunmaz"),
                                   ("easy-training", "gerçek personel"),
                                   ("easy-workspaces", "çizelge verilerini değiştirmez"),
                                   ("easy-task-flows", "kişisel işaret gerçek onay değildir"),
                                   ("easy-attendance-actions", "ayrı işlemlerdir"),
                                   ("month-end-dialog", "açık onay")):
                    with self.subTest(tool=tool):
                        page.evaluate("""id => {
                          const d = extrasDialog(id, "Araç");
                          d.querySelector(".extras-body").innerHTML = "<input>";
                          showExtras(d);
                        }""", tool)
                        details = page.locator(f"#{tool} [data-extras-help]")
                        summary = details.locator("summary")
                        self.assertTrue(summary.is_visible())
                        self.assertFalse(details.evaluate("element => element.open"))
                        summary.focus()
                        page.keyboard.press("Space")
                        self.assertTrue(details.evaluate("element => element.open"))
                        self.assertIn(word, details.inner_text().lower())
                        page.locator(f"#{tool} [data-extras-minimize]").click()
                        self.assertFalse(details.is_visible())
                        page.locator(f"#{tool} [data-extras-restore]").click()
                        self.assertTrue(details.is_visible())
                        self.assertTrue(details.evaluate("element => element.open"))
                        page.evaluate("id => document.getElementById(id).close()", tool)
                page.evaluate('extrasDialog("other-dialog", "Başka araç")')
                self.assertEqual(page.locator("#other-dialog [data-extras-help]").count(), 0)
            finally:
                browser.close()
