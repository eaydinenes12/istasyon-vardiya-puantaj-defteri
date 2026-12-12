import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from types import SimpleNamespace

import linked_leave
import compliance
import document_workflows
import operations
import planning
import personnel_assets
import payroll
import scheduling
import task_points
from storage import Store


class OperationsTests(unittest.TestCase):
    def test_simulation_jobs_are_session_scoped_and_single_use(self):
        jobs = operations.SimulationJobs()
        job_id = jobs.create("session-a")
        with self.assertRaisesRegex(ValueError, "bulunamadı"):
            jobs.cancel(job_id, "session-b")
        event = jobs.claim(job_id, "session-a")
        with self.assertRaisesRegex(ValueError, "zaten çalışıyor"):
            jobs.claim(job_id, "session-a")
        jobs.cancel(job_id, "session-a")
        self.assertTrue(event.is_set())
        self.assertTrue(jobs.finish(job_id, "session-a"))
        with self.assertRaisesRegex(ValueError, "bulunamadı"):
            jobs.cancel(job_id, "session-a")

    def test_simulation_jobs_bound_and_expire_only_unstarted_jobs(self):
        jobs = operations.SimulationJobs()
        with mock.patch.object(operations.monotonic_time, "monotonic", return_value=0):
            running = jobs.create("session")
            jobs.claim(running, "session")
            for _ in range(31):
                jobs.create("session")
            with self.assertRaisesRegex(ValueError, "Çok fazla"):
                jobs.create("session")
        with mock.patch.object(operations.monotonic_time, "monotonic", return_value=121):
            fresh = jobs.create("session")
        self.assertEqual(len(jobs.jobs), 2)
        self.assertFalse(jobs.finish(running, "session"))
        self.assertFalse(jobs.finish(fresh, "session"))

    def test_hourly_staffing_counts_unique_people_and_partial_hour_gaps(self):
        night = {"kind": "work", "start": "22:00", "end": "01:15"}
        relief = {"kind": "work", "start": "00:30", "end": "02:00"}
        entries = [
            {"employee_id": 1, "section": "MARKET", "days": {"2026-09-30": night}},
            {"employee_id": 1, "section": "MARKET", "days": {"2026-09-30": night}},
            {"employee_id": 2, "section": "MARKET", "days": {"2026-10-01": relief}},
        ]
        rows = compliance.hourly_staffing(date(2026, 10, 1), entries, [
            {"section": "MARKET", "start": "00:15", "end": "01:30", "minimum": 2},
        ])
        self.assertEqual([(row["start"], row["end"], row["lowest"]) for row in rows],
                         [("00:15", "01:00", 1), ("01:00", "01:30", 1)])
        self.assertEqual([row["gaps"] for row in rows], [
            [{"start": "00:15", "end": "00:30", "shortfall": 1}],
            [{"start": "01:15", "end": "01:30", "shortfall": 1}],
        ])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "vardiya.sqlite3"
        self.store = Store(self.path)
        operations.initialize(self.store.connection)
        self.people = self.store.add_people(["Ada Operasyon", "Bora Yedek"])

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_trends_aggregate_recorded_overtime_by_monday_week_across_months(self):
        attendances = {
            "2026-10": {"dates": ["2026-10-31"], "rows": [{
                "employee_id": 1, "name": "Ada", "codes": {"2026-10-31": "X"},
                "overtime_days": {"2026-10-31": 2}, "worked_hours": 10,
                "overtime_hours": 2, "ubgt_hours": 0, "night_hours": 0,
            }]},
            "2026-11": {"dates": ["2026-11-01"], "rows": [{
                "employee_id": 1, "name": "Ada", "codes": {"2026-11-01": "X"},
                "overtime_days": {"2026-11-01": 3}, "worked_hours": 11,
                "overtime_hours": 3, "ubgt_hours": 0, "night_hours": 0,
            }]},
        }
        handler = SimpleNamespace(_month_attendance=lambda _store, month: (attendances[month], []))
        with mock.patch.object(operations, "current_snapshot", return_value={"revisions": {}}), \
                mock.patch.object(operations, "staffing_patterns", return_value={}):
            report = operations.trends(handler, self.store, "2026-11", 2)
            self.assertEqual(report["weekly_overtime"], [
                {"week": "2026-10-26", "overtime_hours": 5},
            ])
            self.assertIn("Dönem sınırındaki haftalar", report["weekly_overtime_basis"])
            november_only = operations.trends(handler, self.store, "2026-11", 1)
            self.assertEqual(november_only["weekly_overtime"], [
                {"week": "2026-10-26", "overtime_hours": 3},
            ])

    def save_schedule(self, entries, month="2026-10"):
        normalized = scheduling.normalize_schedule_entries(month, entries, self.store.people())
        revision = self.store.schedule_month(month)["revision"]
        return self.store.save_schedule_month(month, normalized, revision)

    def test_schedule_sections_recheck_concurrent_and_corrupt_schedules(self):
        sections = [dict(item) for item in scheduling.DEFAULT_SCHEDULE_SECTIONS]
        capacities = {item["name"]: min(scheduling.MAX_SECTION_ROWS,
                                       item["rows"] + scheduling.EXTRA_SECTION_ROWS) for item in sections}
        entry = [{"row_id": "custom", "employee_id": self.people[0]["id"], "section": "KASA",
                  "slot": 1, "days": {}}]

        def concurrent_save():
            other = sqlite3.connect(self.path)
            try:
                other.execute("INSERT INTO schedule_months(period,payload,revision) VALUES (?,?,?)",
                              ("2026-10", json.dumps(entry), "other"))
                other.commit()
            finally:
                other.close()

        with mock.patch.object(self.store, "_backup_before_change", side_effect=concurrent_save):
            with self.assertRaisesRegex(ValueError, "KASA"):
                self.store.save_schedule_sections(sections, capacities)
        self.assertIsNone(self.store.schedule_sections())
        self.assertEqual(self.store.schedule_month("2026-10")["entries"], entry)
        missing_slots = json.dumps([{"section": "MARKET"}] * (capacities["MARKET"] + 1))
        with self.store.connection:
            self.store.connection.execute(
                "UPDATE schedule_months SET payload=? WHERE period='2026-10'", (missing_slots,))
        with mock.patch.object(self.store, "_backup_before_change"):
            with self.assertRaisesRegex(ValueError, "MARKET"):
                self.store.save_schedule_sections(sections, capacities)
        self.assertIsNone(self.store.schedule_sections())
        for invalid in ("{", "{}", '[{"section":"MARKET","slot":"invalid"}]',
                        '[{"section":"MARKET","slot":1},{"section":"MARKET","slot":1}]'):
            with self.subTest(invalid=invalid):
                with self.store.connection:
                    self.store.connection.execute(
                        "UPDATE schedule_months SET payload=? WHERE period='2026-10'", (invalid,))
                with mock.patch.object(self.store, "_backup_before_change"):
                    with self.assertRaisesRegex(ValueError, "bölüm değişikliği yapılmadı"):
                        self.store.save_schedule_sections(sections, capacities)
                self.assertIsNone(self.store.schedule_sections())
                self.assertEqual(self.store.connection.execute(
                    "SELECT payload FROM schedule_months WHERE period='2026-10'").fetchone()[0], invalid)

    def test_schedule_sections_rechecks_authorization_and_rolls_back_history_failure(self):
        sections = [dict(item) for item in scheduling.DEFAULT_SCHEDULE_SECTIONS]
        capacities = {item["name"]: min(scheduling.MAX_SECTION_ROWS,
                                       item["rows"] + scheduling.EXTRA_SECTION_ROWS) for item in sections}
        authorization = mock.Mock(side_effect=[None, ValueError("Yetki değişti")])
        with mock.patch.object(self.store, "_backup_before_change"):
            with self.assertRaisesRegex(ValueError, "Yetki değişti"):
                self.store.save_schedule_sections(sections, capacities, authorize=authorization)
            self.assertEqual(authorization.call_count, 2)
            with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
                with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                    self.store.save_schedule_sections(sections, capacities)
        self.assertIsNone(self.store.schedule_sections())
        self.assertFalse(self.store.connection.in_transaction)
        with self.store.connection:
            self.store._write_setting("schedule_sections", [{"name": "MARKET", "rows": "bozuk"}])
        with mock.patch.object(self.store, "_backup_before_change"):
            with self.assertRaisesRegex(ValueError, "bölüm ayarları okunamıyor"):
                self.store.save_schedule_sections(sections, capacities)
        self.assertEqual(self.store._setting("schedule_sections", None), [{"name": "MARKET", "rows": "bozuk"}])

    def test_schedule_sections_preserves_invalid_or_out_of_capacity_templates(self):
        sections = [dict(item) for item in scheduling.DEFAULT_SCHEDULE_SECTIONS]
        capacities = {item["name"]: min(scheduling.MAX_SECTION_ROWS,
                                       item["rows"] + scheduling.EXTRA_SECTION_ROWS) for item in sections}
        examples = (
            ({"invalid": True}, "şablonları okunamıyor"),
            ([{"name": "Hafta", "entries": [{"section": "MARKET", "slot": "bozuk"}]}],
             "şablon satırı geçersiz"),
            ([{"name": "Hafta", "entries": [{"section": "MARKET", "slot": capacities["MARKET"] + 1}]}],
             "vardiya şablonu"),
        )
        for value, message in examples:
            with self.subTest(value=value):
                with self.store.connection:
                    self.store._write_setting("schedule_templates", value)
                with mock.patch.object(self.store, "_backup_before_change"):
                    with self.assertRaisesRegex(ValueError, message):
                        self.store.save_schedule_sections(sections, capacities)
                self.assertIsNone(self.store.schedule_sections())
                self.assertEqual(self.store.schedule_templates(), value)

    def test_overtime_history_records_settings_and_rolls_back(self):
        first = {"weekly_limit_hours": 40, "week_start": 0, "daily_limit_hours": 8, "break_rules": [[4, 30]]}
        second = {"weekly_limit_hours": 45, "week_start": 6, "daily_limit_hours": 9, "break_rules": []}
        self.store.save_overtime_settings(first)
        self.store.save_overtime_settings(second)
        history = self.store.change_history(action="settings.overtime")
        self.assertEqual(history[0]["details"], {"before": first, "after": second})
        with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("history failed")):
            with self.assertRaises(RuntimeError):
                self.store.save_overtime_settings(first)
        self.assertEqual(self.store.overtime_settings(), second)
        self.assertEqual(len(self.store.change_history(action="settings.overtime")), 2)
        with self.store.connection:
            self.store._write_setting("overtime_settings", {"weekly_limit_hours": "broken", "week_start": 0})
        with self.assertRaisesRegex(ValueError, "Önceki fazla mesai ayarları okunamıyor"):
            self.store.save_overtime_settings(first)
        self.assertEqual(self.store._setting("overtime_settings", None)["weekly_limit_hours"], "broken")

    def test_overtime_history_concurrent_writes_form_chain(self):
        barrier = threading.Barrier(2)
        def update(hours):
            with Store(self.path) as store:
                barrier.wait(timeout=10)
                store.save_overtime_settings({"weekly_limit_hours": hours, "week_start": 0})
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(update, hours) for hours in (35, 40)]
            for future in futures:
                future.result(timeout=30)
        history = self.store.change_history(action="settings.overtime")
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])

    def test_compliance_history_records_before_after_and_rolls_back(self):
        first = self.store.save_compliance_settings({"min_staffing": {"MARKET": 2}})
        second = self.store.save_compliance_settings({"legal_rest_hours": 10})
        history = self.store.change_history(action="settings.compliance")
        self.assertEqual(history[0]["details"]["before"], first)
        self.assertEqual(history[0]["details"]["after"], second)
        self.assertEqual(second["min_staffing"], {"MARKET": 2})
        with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("history failed")):
            with self.assertRaises(RuntimeError):
                self.store.save_compliance_settings({"legal_rest_hours": 9})
        self.assertEqual(self.store.compliance_settings(), second)
        self.assertEqual(len(self.store.change_history(action="settings.compliance")), 2)
        with self.store.connection:
            self.store._write_setting("compliance_settings", {"max_night_weeks": "broken"})
        with self.assertRaisesRegex(ValueError, "Önceki uyum ayarları okunamıyor"):
            self.store.save_compliance_settings({"legal_rest_hours": 8})
        self.assertEqual(self.store._setting("compliance_settings", None), {"max_night_weeks": "broken"})

    def test_compliance_partial_updates_merge_under_write_lock(self):
        barrier = threading.Barrier(2)
        def update(value):
            with Store(self.path) as store:
                barrier.wait(timeout=10)
                store.save_compliance_settings(value)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(update, value) for value in (
                {"legal_rest_hours": 10}, {"min_staffing": {"MARKET": 3}},
            )]
            for future in futures:
                future.result(timeout=30)
        settings = self.store.compliance_settings()
        self.assertEqual((settings["legal_rest_hours"], settings["min_staffing"]), (10, {"MARKET": 3}))
        history = self.store.change_history(action="settings.compliance")
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["details"]["before"], history[1]["details"]["after"])

    def test_staffing_rule_conflicts_only_reports_simultaneous_distinct_sections(self):
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-31",
                "weekdays": [0], "start": "08:00", "end": "12:00", "minimum": 2}
        first = {**base, "id": "market", "section": "MARKET", "severity": "warning"}
        second = {**base, "id": "cleaning", "section": "TEMİZLİK", "start": "10:00",
                  "skill": "Yetkinlik", "exception_reason": "İstisna"}
        for altered in (
            {**second, "section": "MARKET"},
            {**second, "start": "12:00", "end": "13:00"},
            {**second, "weekdays": [1]},
            {**second, "start_date": "2026-11-01", "end_date": "2026-11-30"},
            {**second, "minimum": 1, "section": "MARKET"},
        ):
            operations.save_rules(self.store.connection, [first, altered])
            self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")["total"], 0)
        operations.save_rules(self.store.connection, [first, second])
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((report["active_people"], report["total"], report["truncated"]), (2, 1, False))
        conflict = report["conflicts"][0]
        self.assertEqual((conflict["start"], conflict["end"], conflict["required"]), ("10:00", "12:00", 4))
        self.assertEqual(conflict["dates"], ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"])
        rules = {rule["id"]: rule for rule in conflict["rules"]}
        self.assertEqual((rules["cleaning"]["skill"], rules["cleaning"]["has_exception"]), ("Yetkinlik", True))
        self.assertEqual(rules["market"]["severity"], "warning")
        self.store.add_people(["Üçüncü", "Dördüncü"])
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")["total"], 0)

    def test_staffing_rule_conflicts_detect_shared_skill_shortage(self):
        ada, bora = [person["id"] for person in self.people]
        self.store.save_employee_profile(ada, {"skills": ["Kasa"]})
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-31",
                "weekdays": [0], "minimum": 1, "skill": "Kasa"}
        rules = [
            {**base, "id": "market", "section": "MARKET", "start": "08:00", "end": "12:00"},
            {**base, "id": "market-extra", "section": "MARKET", "start": "09:00", "end": "11:00"},
            {**base, "id": "clean", "section": "TEMİZLİK", "start": "10:00", "end": "11:00",
             "skill": "kasa", "exception_reason": "İstisna"},
        ]
        operations.save_rules(self.store.connection, rules)
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual(report["total"], 0)
        self.assertEqual(report["skill_total"], 1)
        item = report["skill_conflicts"][0]
        self.assertEqual((item["start"], item["end"], item["required"], item["available"]),
                         ("10:00", "11:00", 2, 1))
        self.assertEqual(item["dates"], ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"])
        self.assertTrue(next(rule for rule in item["rules"] if rule["id"] == "clean")["has_exception"])
        self.store.save_employee_profile(bora, {"skills": ["KASA"]})
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")["skill_total"], 0)
        self.store.set_person_active(bora, False)
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")
                         ["skill_conflicts"][0]["available"], 1)

    def test_staffing_skill_check_respects_distinct_skills_and_invalid_profiles(self):
        ada, bora = [person["id"] for person in self.people]
        self.store.save_employee_profile(ada, {"skills": ["Kasa"]})
        self.store.save_employee_profile(bora, {"skills": ["Teknik"]})
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01",
                "minimum": 1, "start": "08:00", "end": "12:00"}
        market = {**base, "id": "market", "section": "MARKET", "skill": "Kasa"}
        clean = {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Teknik"}
        operations.save_rules(self.store.connection, [market, clean])
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")["skill_total"], 0)
        operations.save_rules(self.store.connection, [{**market, "minimum": 2}])
        result = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual([(item["required"], item["available"]) for item in result["skill_conflicts"]], [(2, 1)])
        with self.store.connection:
            self.store._write_setting("employee_profiles", {str(ada): {"skills": "bozuk"}})
        before = self.store._setting("employee_profiles", {})
        with self.assertRaisesRegex(ValueError, "yetkinlik kayıtları okunamıyor"):
            operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual(self.store._setting("employee_profiles", {}), before)

    def test_staffing_different_skills_detect_shared_people_only_for_overlapping_sections(self):
        ada, bora = [person["id"] for person in self.people]
        self.store.save_employee_profile(ada, {"skills": ["Kasa", "Teknik"]})
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-31",
                "weekdays": [0], "minimum": 1, "start": "08:00", "end": "12:00"}
        first = {**base, "id": "market", "section": "MARKET", "skill": "Kasa"}
        second = {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Teknik",
                  "start": "10:00", "exception_reason": "İstisna"}
        operations.save_rules(self.store.connection, [first, second])
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((report["total"], report["skill_total"], report["shared_skill_total"]), (0, 0, 1))
        item = report["shared_skill_conflicts"][0]
        self.assertEqual((item["start"], item["end"], item["required"], item["available"]),
                         ("10:00", "12:00", 2, 1))
        self.assertEqual(item["dates"], ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"])
        self.assertTrue(next(rule for rule in item["rules"] if rule["id"] == "clean")["has_exception"])
        for altered in ({**second, "section": "MARKET"}, {**second, "start": "12:00", "end": "13:00"},
                        {**second, "weekdays": [1]}, {**second, "skill": "KASA"}):
            operations.save_rules(self.store.connection, [first, altered])
            self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")
                             ["shared_skill_total"], 0)
        operations.save_rules(self.store.connection, [first, second])
        self.store.save_employee_profile(bora, {"skills": ["Teknik"]})
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")
                         ["shared_skill_total"], 0)
        self.store.set_person_active(bora, False)
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")
                         ["shared_skill_total"], 1)

    def test_staffing_shared_multi_skill_shortage_uses_distinct_people_and_overlapping_rules(self):
        ada, bora = [person["id"] for person in self.people]
        self.store.add_people(["Üçüncü"])
        for employee_id in (ada, bora):
            self.store.save_employee_profile(employee_id, {"skills": ["Kasa", "Teknik", "Temizlik"]})
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-31",
                "weekdays": [0], "minimum": 1, "start": "08:00", "end": "12:00"}
        rules = [
            {**base, "id": "market", "section": "MARKET", "skill": "Kasa"},
            {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Teknik", "start": "09:00"},
            {**base, "id": "osse", "section": "ÖSSE", "skill": "Temizlik", "end": "11:00",
             "exception_reason": "İstisna"},
        ]
        operations.save_rules(self.store.connection, rules)
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((report["total"], report["shared_skill_total"], report["shared_multi_skill_total"]),
                         (0, 0, 1))
        item = report["shared_multi_skill_conflicts"][0]
        self.assertEqual((item["start"], item["end"], item["required"], item["available"]),
                         ("09:00", "11:00", 3, 2))
        self.assertEqual(item["dates"], ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"])
        self.assertTrue(next(rule for rule in item["rules"] if rule["id"] == "osse")["has_exception"])
        operations.save_rules(self.store.connection, [
            *rules, {**rules[0], "id": "market-z", "skill": "Teknik"},
        ])
        tied = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual(tied["shared_multi_skill_total"], 1)
        self.assertEqual({rule["id"] for rule in tied["shared_multi_skill_conflicts"][0]["rules"]},
                         {"market", "clean", "osse"})
        for changed in ({**rules[2], "start": "12:00", "end": "13:00"},
                        {**rules[2], "weekdays": [1]}, {**rules[2], "section": "MARKET"},
                        {**rules[2], "skill": "Kasa"}):
            operations.save_rules(self.store.connection, [*rules[:2], changed])
            self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")
                             ["shared_multi_skill_total"], 0)
        operations.save_rules(self.store.connection, rules)
        third = next(person["id"] for person in self.store.people() if person["id"] not in (ada, bora))
        self.store.save_employee_profile(third, {"skills": ["Temizlik"]})
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")
                         ["shared_multi_skill_total"], 0)

    def test_staffing_multi_skill_groups_limit_output_without_losing_total(self):
        ada, bora = [person["id"] for person in self.people]
        self.store.add_people(["Üçüncü"])
        for employee_id in (ada, bora):
            self.store.save_employee_profile(employee_id, {"skills": ["Kasa", "Teknik", "Pompa"]})
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01",
                "minimum": 1, "start": "00:00", "end": "04:00"}
        rules = [
            {**base, "id": "market", "section": "MARKET", "skill": "Kasa"},
            {**base, "id": "clean", "section": "TEMİZLİK", "skill": "Teknik"},
        ]
        for index in range(101):
            start = index * 2
            rules.append({**base, "id": f"osse-{index:03d}", "section": "ÖSSE", "skill": "Pompa",
                          "start": f"{start // 60:02d}:{start % 60:02d}",
                          "end": f"{(start + 1) // 60:02d}:{(start + 1) % 60:02d}"})
        operations.save_rules(self.store.connection, rules)
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((report["shared_multi_skill_total"], len(report["shared_multi_skill_conflicts"]),
                          report["shared_multi_skill_truncated"]), (101, 100, True))

    def test_staffing_shared_skill_pairs_limit_output_without_losing_total(self):
        ada = self.people[0]["id"]
        self.store.save_employee_profile(ada, {"skills": ["S0", "S1"]})
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01",
                "minimum": 1, "start": "08:00", "end": "09:00"}
        operations.save_rules(self.store.connection, [
            {**base, "id": "main", "section": "MARKET", "skill": "S0"},
            *[{**base, "id": f"rule-{index:03d}", "section": "TEMİZLİK", "skill": "S1"}
              for index in range(1, 102)]
        ])
        result = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((result["shared_skill_total"], len(result["shared_skill_conflicts"]),
                          result["shared_skill_truncated"]), (101, 100, True))

    def test_staffing_skill_conflicts_show_bounded_results_and_full_total(self):
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01",
                "minimum": 1, "section": "MARKET", "start": "08:00", "end": "09:00"}
        operations.save_rules(self.store.connection, [
            {**base, "id": f"rule-{index:03d}", "skill": f"skill-{index:03d}"}
            for index in range(101)
        ])
        result = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((result["skill_total"], len(result["skill_conflicts"]), result["skill_truncated"]),
                         (101, 100, True))

    def test_staffing_rule_conflicts_include_three_section_lower_bound(self):
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-31",
                "weekdays": [0], "minimum": 1}
        rules = [
            {**base, "id": "market", "section": "MARKET", "start": "08:00", "end": "12:00"},
            {**base, "id": "clean", "section": "TEMİZLİK", "start": "09:00", "end": "11:00",
             "severity": "warning", "exception_reason": "İstisna"},
            {**base, "id": "osse", "section": "ÖSSE", "start": "10:00", "end": "13:00"},
            {**base, "id": "market-extra", "section": "MARKET", "start": "10:30", "end": "12:00"},
        ]
        operations.save_rules(self.store.connection, rules)
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((report["total"], report["group_total"], report["group_truncated"]), (0, 1, False))
        group = report["group_conflicts"][0]
        self.assertEqual((group["start"], group["end"], group["required"]), ("10:00", "11:00", 3))
        self.assertEqual(group["dates"], ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"])
        self.assertEqual({rule["id"] for rule in group["rules"]}, {"market", "clean", "osse"})
        self.assertTrue(next(rule for rule in group["rules"] if rule["id"] == "clean")["has_exception"])
        operations.save_rules(self.store.connection, [rules[0], rules[1], {**rules[2], "start": "11:00"}])
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")["group_total"], 0)
        operations.save_rules(self.store.connection, rules)
        self.store.add_people(["Üçüncü"])
        self.assertEqual(operations.staffing_rule_conflicts(self.store.connection, "2026-10")["group_total"], 0)

    def test_staffing_group_respects_stronger_overlapping_pair(self):
        self.store.add_people(["Üçüncü", "Dördüncü"])
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01"}
        rules = [
            {**base, "id": "market", "section": "MARKET", "minimum": 2, "start": "08:00", "end": "12:00"},
            {**base, "id": "market-high", "section": "MARKET", "minimum": 3, "start": "10:30", "end": "10:45"},
            {**base, "id": "clean", "section": "TEMİZLİK", "minimum": 2, "start": "09:00", "end": "11:00"},
            {**base, "id": "osse", "section": "ÖSSE", "minimum": 1, "start": "10:00", "end": "13:00"},
        ]
        operations.save_rules(self.store.connection, rules)
        report = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual(report["total"], 1)
        self.assertEqual([(group["start"], group["end"], group["required"])
                          for group in report["group_conflicts"]],
                         [("10:00", "10:30", 5), ("10:30", "10:45", 6), ("10:45", "11:00", 5)])
        self.assertIn("market-high", {rule["id"] for rule in report["group_conflicts"][1]["rules"]})

    def test_staffing_group_conflicts_truncate_without_losing_total(self):
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01",
                "minimum": 1}
        rules = [
            {**base, "id": f"m{index}", "section": "MARKET",
             "start": f"{8 + index // 60:02d}:{index % 60:02d}",
             "end": f"{8 + (index + 1) // 60:02d}:{(index + 1) % 60:02d}"}
            for index in range(198)
        ] + [
            {**base, "id": "clean", "section": "TEMİZLİK", "start": "08:00", "end": "12:00"},
            {**base, "id": "osse", "section": "ÖSSE", "start": "08:00", "end": "12:00"},
        ]
        operations.save_rules(self.store.connection, rules)
        result = operations.staffing_rule_conflicts(self.store.connection, "2026-10")
        self.assertEqual((result["group_total"], len(result["group_conflicts"]), result["group_truncated"]),
                         (198, 100, True))

    def test_staffing_rule_conflicts_reports_truncation_and_uses_read_only_route(self):
        base = {"type": "staffing", "start_date": "2026-10-01", "end_date": "2026-10-01",
                "start": "23:00", "end": "24:00", "minimum": 2}
        rules = [{**base, "id": f"{label}-{index}", "section": section}
                 for label, section in (("market", "MARKET"), ("clean", "TEMİZLİK")) for index in range(11)]
        operations.save_rules(self.store.connection, rules)
        handler = SimpleNamespace(current_user={"role": "admin"}, server=SimpleNamespace(data_path=self.path),
                                  _json=mock.Mock(), _store=mock.Mock(side_effect=AssertionError("Must not open writable store")))
        self.assertTrue(operations.handle_get(handler, "/api/operations/rule-conflicts", {"month": ["2026-10"]}))
        result = handler._json.call_args.args[0]
        self.assertEqual((result["total"], len(result["conflicts"]), result["truncated"]), (121, 100, True))
        self.assertEqual(result["conflicts"][0]["end"], "24:00")
        handler._store.assert_not_called()
        handler.current_user = {"role": "viewer"}
        with self.assertRaises(PermissionError):
            operations.handle_get(handler, "/api/operations/rule-conflicts", {"month": ["2026-10"]})

    def test_trends_include_previous_months_not_future_months(self):
        handler = SimpleNamespace(_month_attendance=lambda store, month: (
            scheduling.calculate_attendance(month, [], {}, []), []
        ))
        result = operations.trends(handler, self.store, "2026-02", 3)
        self.assertEqual([item["month"] for item in result["months"]], ["2025-12", "2026-01", "2026-02"])
        self.assertEqual([(item["metrics"]["calendar_days"], item["metrics"]["normal_weekdays"],
                           item["metrics"]["work_days"]) for item in result["months"]],
                         [(31, 23, 0), (31, 21, 0), (28, 20, 0)])

    def test_trends_include_planned_worked_night_and_overtime_hours(self):
        ada = self.people[0]["id"]
        entries = [{
            "row_id": "ada", "employee_id": ada, "section": "MARKET",
            "days": {"2026-10-01": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }]
        self.save_schedule(entries)

        def month_attendance(store, month):
            saved = store.schedule_month(month)["entries"]
            return scheduling.calculate_attendance(month, saved, {}, store.people()), saved

        result = operations.trends(SimpleNamespace(_month_attendance=month_attendance), self.store, "2026-10", 1)
        month = result["months"][0]
        self.assertEqual(month["metrics"]["planned_hours"], 8)
        self.assertEqual(month["metrics"]["worked_hours"], 8)
        self.assertGreater(month["metrics"]["night_hours"], 0)
        self.assertEqual(month["metrics"]["overtime_hours"], 0)
        self.assertEqual(month["drilldown"][0]["planned_hours"], 8)
        self.assertGreater(month["drilldown"][0]["night_hours"], 0)

    def test_pdks_trends_compare_only_complete_matched_shift_start_dates(self):
        ada = self.people[0]
        entries = [{"row_id": "ada", "employee_id": ada["id"], "section": "MARKET", "days": {
            "2026-10-01": {"kind": "work", "start": "08:00", "end": "16:00"},
            "2026-10-31": {"kind": "work", "start": "22:00", "end": "06:00"},
            "2026-10-02": {"kind": "work", "start": "08:00", "end": "16:00"},
        }}]
        records = [
            {"name": ada["name"], "date": "2026-10-01", "in": "08:15", "out": "16:30"},
            {"name": ada["name"], "date": "2026-10-31", "in": "22:15", "out": "06:00"},
            {"name": ada["name"], "date": "2026-10-02", "in": "08:00", "out": ""},
            {"name": "Eşleşmeyen", "date": "2026-10-01", "in": "08:00", "out": "16:00"},
            {"name": ada["name"], "date": "2026-10-03", "in": "08:00", "out": "16:00"},
        ]
        with self.store.connection:
            self.store._write_setting("pdks_records", {"2026-10": {"records": records}})
        handler = SimpleNamespace(_month_attendance=lambda store, month: (
            scheduling.calculate_attendance(month, [], {}, store.people()), entries if month == "2026-10" else []
        ))
        report = operations.trends(handler, self.store, "2026-10", 2)
        self.assertEqual(report["pdks_comparisons"][0]["status"], "missing")
        actual = report["pdks_comparisons"][1]
        self.assertEqual(actual, {"month": "2026-10", "status": "ok", "source_records": 5, "matched": 2,
                                  "planned_hours": 16.0, "observed_hours": 16.0, "difference_hours": 0.0})
        with self.store.connection:
            self.store._write_setting("pdks_records", {"2026-10": {"records": [dict(records[0], **{"in": "25:00"})]}})
        invalid = operations.trends(handler, self.store, "2026-10", 1)
        self.assertEqual(invalid["pdks_comparisons"][0]["status"], "error")
        self.assertEqual(len(invalid["months"]), 1)
        with self.store.connection:
            self.store._write_setting("pdks_records", {"2026-10": {"records": [records[2]]}})
        empty = operations.trends(handler, self.store, "2026-10", 1)["pdks_comparisons"][0]
        self.assertEqual((empty["status"], empty["source_records"], empty["matched"]), ("empty", 1, 0))
        self.assertNotIn("observed_hours", empty)
        duplicate = [dict(records[0], employee_id=ada["id"]),
                     dict(records[0], name="Başka kaynak", employee_id=ada["id"])]
        with self.store.connection:
            self.store._write_setting("pdks_records", {"2026-10": {"records": duplicate}})
        ambiguous = operations.trends(handler, self.store, "2026-10", 1)["pdks_comparisons"][0]
        self.assertEqual(ambiguous["status"], "error")
        self.assertNotIn("observed_hours", ambiguous)

    def test_weekly_plan_trend_splits_overnight_shifts_and_unions_overlaps(self):
        ada = self.people[0]["id"]
        entries = [{"row_id": "weekly-plan", "employee_id": ada, "section": "MARKET", "days": {
            "2026-10-04": {"kind": "work", "start": "22:00", "end": "06:00"},
            "2026-10-05": {"kind": "work", "start": "04:00", "end": "12:00"},
        }}]

        def month_attendance(store, month):
            month_entries = entries if month == "2026-10" else []
            return scheduling.calculate_attendance(month, [], {}, store.people()), month_entries

        result = operations.trends(SimpleNamespace(_month_attendance=month_attendance), self.store, "2026-10", 1)
        self.assertEqual(result["weekly_planned_hours"], [
            {"week": "2026-09-28", "planned_hours": 2},
            {"week": "2026-10-05", "planned_hours": 12},
        ])
        self.assertIn("fiili çalışma ölçümü değildir", result["weekly_planned_basis"])

    def test_planned_hours_clip_cross_month_shifts_and_union_overlaps(self):
        planned = scheduling.planned_hours_by_employee("2026-10", [
            {"employee_id": 7, "days": {
                "2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"},
                "2026-10-31": {"kind": "work", "start": "22:00", "end": "06:00"},
            }},
            {"employee_id": 7, "days": {
                "2026-10-31": {"kind": "work", "start": "23:00", "end": "04:00"},
            }},
        ])
        self.assertEqual(planned, {7: 8})

    def test_staffing_trends_group_recurring_daily_gaps_with_source_revisions(self):
        ada = self.people[0]["id"]
        self.store.save_compliance_settings({"min_staffing": {"MARKET": 1}})
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            "2026-10-05": {"kind": "work", "start": "09:00", "end": "17:00"},
            "2026-10-12": {"kind": "work", "start": "09:00", "end": "17:00"},
        }}])

        report = operations.staffing_patterns(self.store, ["2026-10"])
        monday = next(item for item in report["patterns"]
                      if item["weekday"] == "Pazartesi")
        self.assertEqual((monday["kind"], monday["section"], monday["pattern"]), (
            "daily", "MARKET", "repeated",
        ))
        self.assertEqual(monday["dates"], ["2026-10-19", "2026-10-26"])
        self.assertEqual((monday["occurrence_count"], monday["week_count"]), (2, 2))
        self.assertEqual(monday["source_revisions"], [{
            "month": "2026-10", "revision": self.store.schedule_month("2026-10")["revision"],
        }])

    def test_publish_diff_groups_by_date_and_section_and_uses_only_recorded_emergency_reason(self):
        ada = self.people[0]["id"]
        before = [{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            "2026-10-12": {"kind": "work", "start": "09:00", "end": "17:00"},
        }}]
        with self.store.connection:
            self.store._write_setting("published_plans", {"2026-10": {
                "entries": before, "source_revision": "published-rev", "at": "2026-10-01T10:00:00+00:00",
            }})
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            "2026-10-12": {"kind": "work", "start": "10:00", "end": "18:00"},
        }}])
        diff = operations.publish_diff(self.store, "2026-10")
        self.assertEqual(len(diff["change_groups"]), 1)
        group = diff["change_groups"][0]
        self.assertEqual((group["date"], group["section"]), ("2026-10-12", "MARKET"))
        self.assertEqual(group["recorded_reasons"], [])

        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO operations_emergency_audit "
                "(id,month,employee_id,replacement_id,date,reason,source_revision,before_json,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("emergency-1", "2026-10", ada, self.people[1]["id"], "2026-10-12",
                 "Acil sağlık izni", "source-rev", "{}", "2026-10-12T08:00:00+00:00"),
            )
        with_reason = operations.publish_diff(self.store, "2026-10")["change_groups"][0]
        self.assertEqual(with_reason["recorded_reasons"], [{
            "id": "emergency-1", "reason": "Acil sağlık izni",
        }])

    def test_accounting_reconciliation_finds_person_day_mismatch_when_totals_match(self):
        attendance = {"rows": [
            {"employee_id": 1, "name": "Ada", "codes": {"2026-10-12": "X"},
             "worked_hours_by_day": {"2026-10-12": 8.0}},
            {"employee_id": 2, "name": "Bora", "codes": {"2026-10-12": "H"},
             "worked_hours_by_day": {}},
        ]}
        content = (
            "employee_id,date,code,hours\n"
            "1,2026-10-12,H,0\n"
            "2,2026-10-12,X,8\n"
        )
        report = payroll.reconcile_accounting_csv(
            "2026-10", attendance, {}, "..\\synthetic-accounting.csv", content,
        )
        self.assertEqual(report["file"], "synthetic-accounting.csv")
        self.assertTrue(report["hours_total_equal"])
        self.assertTrue(report["code_totals_equal"])
        self.assertFalse(report["matches"])
        self.assertEqual(report["difference_count"], 2)
        self.assertEqual([item["name"] for item in report["differences"]], ["Ada", "Bora"])
        self.assertEqual([field["field"] for field in report["differences"][0]["fields"]], ["code", "hours"])
        self.assertIn("ücret hesabı yapılmadı", report["scope"])
        with self.assertRaisesRegex(ValueError, "birden fazla kez"):
            payroll.reconcile_accounting_csv(
                "2026-10", attendance, {}, "dupe.csv",
                "employee_id,date,code,hours\n1,2026-10-12,X,8\n1,2026-10-12,X,8\n",
            )

    def test_fairness_keeps_shift_counts_and_adds_availability_period_context(self):
        ada, bora = [person["id"] for person in self.people]
        entries = {"2026-10": [
            {"employee_id": ada, "section": "MARKET", "days": {
                "2026-10-12": {"kind": "work", "start": "22:00", "end": "06:00"},
            }},
            {"employee_id": bora, "section": "MARKET", "days": {
                "2026-10-11": {"kind": "work", "start": "09:00", "end": "17:00"},
            }},
        ]}
        profiles = {str(ada): {
            "hire_date": "2026-10-01", "exit_date": "2026-10-31",
            "preferences": {
                "unavailable_weekdays": [0],
                "unavailable_ranges": [{"start": "2026-10-14", "end": "2026-10-15"}],
                "no_night": True, "no_weekend": True,
            },
        }}
        report = planning.fairness(entries, {ada: "Ada Operasyon", bora: "Bora Yedek"}, profiles)
        ada_row = next(row for row in report["people"] if row["employee_id"] == ada)
        self.assertEqual((ada_row["night"], ada_row["weekend"]), (1, 0))
        availability = ada_row["availability"]
        self.assertFalse(availability["confirmed"])
        self.assertEqual(availability["unavailable_weekdays"], ["Pazartesi"])
        self.assertEqual(availability["unavailable_ranges"], [
            {"start": "2026-10-14", "end": "2026-10-15"},
        ])
        self.assertTrue(availability["no_night_preference"])
        self.assertTrue(availability["no_weekend_preference"])
        self.assertEqual(availability["periods"], [{
            "month": "2026-10", "unrestricted_start_days": 25,
            "night_start_days": 0, "weekend_start_days": 0, "holiday_start_days": 2,
        }])

    def test_activities_reject_unsafe_numeric_person_ids(self):
        ada = self.people[0]["id"]
        common = {"month": "2026-10", "date": "2026-10-01", "section": "MARKET",
                  "start": "10:00", "end": "10:30"}
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(employee_id=unsafe):
                with self.assertRaises(ValueError):
                    operations.save_shift_activity(self.store, {
                        **common, "kind": "break", "employee_id": unsafe, "recipient_id": None})
                with self.assertRaises(ValueError):
                    operations.save_shift_activity(self.store, {
                        **common, "kind": "handover", "employee_id": ada, "recipient_id": unsafe})
                with self.assertRaises(ValueError):
                    operations.preview_break_distribution(self.store, {
                        **common, "action": "break-distribution-preview", "employee_ids": [unsafe], "duration": 15})
                with self.assertRaises(ValueError):
                    operations.preview_training(self.store, {
                        **common, "action": "training-preview", "employee_id": unsafe})
                with mock.patch.object(self.store, "_backup_before_change") as backup:
                    with self.assertRaisesRegex(ValueError, "Personel"):
                        operations.save_training_plan(self.store, {
                            **common, "action": "training-plan-save", "employee_id": unsafe,
                            "title": "Eğitim", "preview_fingerprint": "a" * 64})
                    backup.assert_not_called()
        self.assertEqual(self.store._setting("shift_activities", {}), {})
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_training_plans").fetchone()[0], 0)

    def test_shift_activity_backup_failure_and_authorization_change_preserve_records(self):
        ada = self.people[0]["id"]
        day = "2026-10-01"
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            day: {"kind": "work", "start": "08:00", "end": "16:00"}}}])
        payload = {"month": "2026-10", "date": day, "section": "MARKET", "kind": "break",
                   "start": "10:00", "end": "10:30", "employee_id": ada, "recipient_id": None}
        item = operations.save_shift_activity(self.store, payload)["items"][0]
        before = self.store._setting("shift_activities", {})
        with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            for attempt in (payload, {"month": "2026-10", "date": day, "remove_id": item["id"]}):
                with self.assertRaisesRegex(OSError, "yedek hatası"):
                    operations.save_shift_activity(self.store, attempt)
                self.assertEqual(self.store._setting("shift_activities", {}), before)
        with mock.patch.object(self.store, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki"):
                operations.save_shift_activity(self.store, payload, authorize=mock.Mock(side_effect=ValueError("yetki")))
            backup.assert_not_called()
        authorization = mock.Mock(side_effect=[None, ValueError("yetki değişti")])
        with mock.patch.object(self.store, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki değişti"):
                operations.save_shift_activity(self.store, payload, authorize=authorization)
            backup.assert_called_once()
        self.assertEqual(authorization.call_count, 2)
        self.assertEqual(self.store._setting("shift_activities", {}), before)

    def test_shift_activity_checks_night_shift_overlaps_and_lock_without_changing_schedule(self):
        ada, bora = [person["id"] for person in self.people]
        day = "2026-10-01"
        self.save_schedule([{"row_id": "night-ada", "employee_id": ada, "section": "MARKET", "days": {
            "2026-09-30": {"kind": "work", "start": "22:00", "end": "02:00"}}}], "2026-09")
        self.save_schedule([{"row_id": "relief-bora", "employee_id": bora, "section": "MARKET", "days": {
            day: {"kind": "work", "start": "00:00", "end": "03:00"}}}])
        before = self.store.schedule_month("2026-10")
        base = {"month": "2026-10", "date": day, "section": "MARKET", "kind": "break",
                "start": "00:20", "end": "00:40", "employee_id": ada, "recipient_id": None}
        first = operations.save_shift_activity(self.store, base)["items"][0]
        history = self.store.change_history(action="schedule.activities")
        self.assertEqual(history[0]["details"]["before"], [])
        self.assertEqual(history[0]["details"]["after"], [first])
        with self.assertRaises(ValueError):
            operations.save_shift_activity(self.store, base)
        report = operations.save_shift_activity(self.store, {**base, "employee_id": bora})
        self.assertEqual([item["kind"] for item in report["findings"]], ["parallel_break"])
        handover = {**base, "kind": "handover", "recipient_id": bora, "start": "00:35", "end": "01:00"}
        self.assertEqual([item["kind"] for item in operations.save_shift_activity(self.store, handover)["findings"]],
                         ["parallel_break", "person_overlap", "person_overlap"])
        with self.assertRaises(ValueError):
            operations.save_shift_activity(self.store, {**handover, "end": "02:30"})
        self.assertEqual(len(operations.shift_activity_report(self.store, date.fromisoformat(day))["items"]), 3)
        removal = {"month": "2026-10", "date": day, "remove_id": first["id"]}
        self.store.set_period_locked("2026-10", True)
        with self.assertRaises(ValueError):
            operations.save_shift_activity(self.store, removal)
        self.store.set_period_locked("2026-10", False)
        self.assertEqual(len(operations.save_shift_activity(self.store, removal)["items"]), 2)
        history = self.store.change_history(action="schedule.activities")
        self.assertEqual(history[0]["details"]["before"], [first])
        self.assertEqual(history[0]["details"]["after"], [])
        self.assertEqual(self.store.schedule_month("2026-10"), before)

    def test_shift_activity_history_failure_rolls_back_creation_and_removal(self):
        ada = self.people[0]["id"]
        day = "2026-10-01"
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            day: {"kind": "work", "start": "08:00", "end": "16:00"}}}])
        payload = {"month": "2026-10", "date": day, "section": "MARKET", "kind": "break",
                   "start": "10:00", "end": "10:30", "employee_id": ada, "recipient_id": None}
        with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                operations.save_shift_activity(self.store, payload)
        self.assertEqual(operations.shift_activity_report(self.store, date.fromisoformat(day))["items"], [])
        item = operations.save_shift_activity(self.store, payload)["items"][0]
        with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                operations.save_shift_activity(self.store, {"month": "2026-10", "date": day, "remove_id": item["id"]})
        self.assertEqual(operations.shift_activity_report(self.store, date.fromisoformat(day))["items"], [item])

    def test_break_coverage_distinguishes_new_and_existing_gaps_in_night_shift(self):
        ada, bora = [person["id"] for person in self.people]
        day = "2026-10-01"
        self.save_schedule([{"row_id": "night", "employee_id": ada, "section": "MARKET", "days": {
            "2026-09-30": {"kind": "work", "start": "22:00", "end": "02:00"}}}], "2026-09")
        self.save_schedule([{"row_id": "day", "employee_id": bora, "section": "MARKET", "days": {
            day: {"kind": "work", "start": "00:00", "end": "03:00"}}}])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "00:00", "end": "03:00", "minimum": 2},
        ]})
        before = self.store.schedule_month("2026-10")
        base = {"month": "2026-10", "date": day, "section": "MARKET", "kind": "break",
                "start": "00:20", "end": "00:40", "employee_id": ada, "recipient_id": None}
        operations.save_shift_activity(self.store, base)
        operations.save_shift_activity(self.store, {**base, "employee_id": bora, "start": "00:30", "end": "00:50"})
        report = operations.save_shift_activity(self.store, {**base, "employee_id": bora, "start": "02:10", "end": "02:20"})
        self.assertEqual([(row["start"], row["end"], row["scheduled"], row["on_break"],
                           row["available"], row["minimum"], row["status"]) for row in report["break_coverage"]], [
            ("00:20", "00:30", 2, 1, 1, 2, "break_gap"),
            ("00:30", "00:40", 2, 2, 0, 2, "break_gap"),
            ("00:40", "00:50", 2, 1, 1, 2, "break_gap"),
            ("02:10", "02:20", 1, 1, 0, 2, "existing_gap"),
        ])
        self.assertEqual(self.store.schedule_month("2026-10"), before)

    def test_activity_report_surfaces_task_point_gap_after_break_or_assignment_changes(self):
        ada, bora = [person["id"] for person in self.people]
        day = "2026-10-01"
        self.save_schedule([{"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
                            "days": {day: {"kind": "work", "start": "08:00", "end": "12:00"}}}
                           for person in (ada, bora)])
        point = task_points.create_point(self.store, "Kasa", "MARKET")
        revisions = {month: self.store.schedule_month(month)["revision"] for month in ("2026-09", "2026-10")}
        assignments = [
            task_points.assign(self.store, {"point_id": point["id"], "employee_id": person, "date": day,
                                            "start": "09:00", "end": "11:00", "revisions": revisions})
            for person in (ada, bora)
        ]
        activity = {"month": "2026-10", "date": day, "section": "MARKET", "kind": "break",
                    "start": "09:30", "end": "10:00", "employee_id": ada, "recipient_id": None}
        report = operations.save_shift_activity(self.store, activity)
        self.assertEqual(report["task_point_break_gaps"], [])

        task_points.cancel(self.store, assignments[1]["id"], day)
        report = operations.shift_activity_report(self.store, date.fromisoformat(day))
        self.assertEqual(report["task_point_break_gaps"], [{
            "point_id": point["id"], "point_name": "Kasa", "section": "MARKET",
            "start": "09:30", "end": "10:00",
        }])

    def test_break_distribution_preview_staggers_and_does_not_save(self):
        ada, bora = [person["id"] for person in self.people]
        day = "2026-10-01"
        self.save_schedule([
            {"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": "12:00"}}}
            for person in (ada, bora)
        ])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "09:00", "end": "10:00", "minimum": 1},
        ]})
        before = self.store.connection.total_changes
        payload = {"action": "break-distribution-preview", "month": "2026-10", "date": day,
                   "section": "MARKET", "employee_ids": [ada, bora],
                   "start": "09:00", "end": "10:00", "duration": 30}
        result = operations.preview_break_distribution(self.store, payload)
        self.assertEqual([(item["employee_id"], item["start"], item["end"]) for item in result["proposals"]],
                         [(ada, "09:00", "09:30"), (bora, "09:30", "10:00")])
        self.assertEqual(result["unavailable"], [])
        self.assertIn("kayıt yapmaz", result["notice"])
        self.assertEqual(self.store.connection.total_changes, before)
        self.assertEqual(self.store._setting("shift_activities", {}), {})
        self.assertFalse(self.store.connection.in_transaction)

        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "09:00", "end": "10:00", "minimum": 2},
        ]})
        result = operations.preview_break_distribution(self.store, payload)
        self.assertEqual(result["proposals"], [])
        self.assertEqual([item["employee_id"] for item in result["unavailable"]], [ada, bora])

    def test_break_distribution_retries_constrained_person_first(self):
        ada, bora = [person["id"] for person in self.people]
        extra = self.store.add_people(["Cem Destek"])[0]["id"]
        day = "2026-10-01"
        self.save_schedule([
            {"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": end}}}
            for person, end in ((ada, "12:00"), (bora, "09:30"), (extra, "12:00"))
        ])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "09:00", "end": "10:00", "minimum": 1},
        ]})
        before = self.store.schedule_month("2026-10")
        changes = self.store.connection.total_changes
        result = operations.preview_break_distribution(self.store, {
            "action": "break-distribution-preview", "month": "2026-10", "date": day,
            "section": "MARKET", "employee_ids": [ada, bora],
            "start": "09:00", "end": "10:00", "duration": 30,
        })
        self.assertEqual([(item["employee_id"], item["start"]) for item in result["proposals"]],
                         [(ada, "09:30"), (bora, "09:00")])
        self.assertEqual(result["unavailable"], [])
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store.connection.total_changes, changes)
        self.assertFalse(self.store.connection.in_transaction)

    def test_break_distribution_keeps_first_result_and_limits_retry_work(self):
        ada, bora = [person["id"] for person in self.people]
        cem, support = [person["id"] for person in self.store.add_people(["Cem", "Destek"])]
        day = "2026-10-01"
        self.save_schedule([
            {"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": "13:00"}}}
            for person in (ada, support)
        ])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "09:00", "end": "13:00", "minimum": 1},
        ]})
        with mock.patch.object(operations, "_shift_activity_report",
                               wraps=operations._shift_activity_report) as report:
            result = operations.preview_break_distribution(self.store, {
                "action": "break-distribution-preview", "month": "2026-10", "date": day,
                "section": "MARKET", "employee_ids": [ada, bora, cem],
                "start": "09:00", "end": "13:00", "duration": 15,
            })
        self.assertEqual([(item["employee_id"], item["start"]) for item in result["proposals"]],
                         [(ada, "09:00")])
        self.assertEqual([item["employee_id"] for item in result["unavailable"]], [bora, cem])
        self.assertGreater(report.call_count, 33)
        self.assertLessEqual(report.call_count, 96)
        self.assertFalse(self.store.connection.in_transaction)
        with mock.patch.object(operations, "_shift_activity_report",
                               wraps=operations._shift_activity_report) as report:
            result = operations.preview_break_distribution(self.store, {
                "action": "break-distribution-preview", "month": "2026-10", "date": day,
                "section": "MARKET", "employee_ids": [bora, ada, cem],
                "start": "09:00", "end": "13:00", "duration": 15,
            })
        self.assertEqual([item["employee_id"] for item in result["proposals"]], [ada])
        self.assertEqual(report.call_count, 48)

    def test_break_distribution_rejects_unchecked_windows_and_invalid_inputs(self):
        ada = self.people[0]["id"]
        day = "2026-10-01"
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET",
                             "days": {day: {"kind": "work", "start": "08:00", "end": "12:00"}}}])
        payload = {"action": "break-distribution-preview", "month": "2026-10", "date": day,
                   "section": "MARKET", "employee_ids": [ada],
                   "start": "09:00", "end": "09:30", "duration": 30}
        self.assertEqual(operations.preview_break_distribution(self.store, payload)["proposals"], [])
        for change in ({"employee_ids": [ada, ada]}, {"duration": True}, {"end": "23:00"}):
            with self.assertRaises(ValueError):
                operations.preview_break_distribution(self.store, {**payload, **change})
        self.assertFalse(self.store.connection.in_transaction)
        with self.store.connection:
            self.store._write_setting("shift_activities", {day: [{"id": "broken"}]})
        with self.assertRaises(ValueError):
            operations.preview_break_distribution(self.store, payload)
        self.assertEqual(self.store._setting("shift_activities", {})[day], [{"id": "broken"}])
        self.assertFalse(self.store.connection.in_transaction)

    def test_break_distribution_considers_previous_month_night_shift(self):
        ada, bora = [person["id"] for person in self.people]
        day = "2026-10-01"
        self.save_schedule([{"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
                             "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "02:00"}}}
                            for person in (ada, bora)], "2026-09")
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "00:00", "end": "01:00", "minimum": 1},
        ]})
        payload = {"action": "break-distribution-preview", "month": "2026-10", "date": day,
                   "section": "MARKET", "employee_ids": [ada, bora],
                   "start": "00:00", "end": "01:00", "duration": 30}
        result = operations.preview_break_distribution(self.store, payload)
        self.assertEqual([(item["start"], item["end"]) for item in result["proposals"]],
                         [("00:00", "00:30"), ("00:30", "01:00")])
        self.save_schedule([{"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
                             "days": {day: {"kind": "work", "start": "16:00", "end": "00:00"}}}
                            for person in (ada, bora)])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "23:30", "end": "24:00", "minimum": 1},
        ]})
        result = operations.preview_break_distribution(self.store, {**payload, "employee_ids": [ada],
            "start": "23:30", "end": "24:00"})
        self.assertEqual([(item["start"], item["end"]) for item in result["proposals"]], [("23:30", "24:00")])

    def test_break_coverage_requires_config_and_rolls_back_invalid_settings(self):
        ada = self.people[0]["id"]
        day = "2026-10-01"
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            day: {"kind": "work", "start": "16:00", "end": "00:00"}}}])
        base = {"month": "2026-10", "date": day, "section": "MARKET", "kind": "break",
                "start": "23:30", "end": "24:00", "employee_id": ada, "recipient_id": None}
        result = operations.save_shift_activity(self.store, base)
        self.assertEqual(result["coverage_window_count"], 0)
        self.assertEqual(result["break_coverage"], [])
        self.store.save_compliance_settings({"min_staffing_windows": [
            {"section": "MARKET", "start": "23:00", "end": "24:00", "minimum": 1},
        ]})
        report = operations.shift_activity_report(self.store, date.fromisoformat(day))
        self.assertEqual((report["break_coverage"][0]["end"], report["break_coverage"][0]["status"]),
                         ("24:00", "break_gap"))
        with self.store.connection:
            self.store._write_setting("compliance_settings", {"min_staffing_windows": [{"section": "MARKET"}]})
        with self.assertRaises(ValueError):
            operations.save_shift_activity(self.store, {**base, "start": "22:00", "end": "22:15"})
        self.assertEqual(len(self.store._setting("shift_activities", {})[day]), 1)

    def test_mutual_swap_backup_failure_and_revoked_authorization_do_not_mutate(self):
        ada, bora = [person["id"] for person in self.people]
        item = {"id": "test", "date": "2026-10-12", "employees": [ada, bora], "pair": [],
                "accepted": [ada, bora], "status": "pending"}
        with self.store.connection:
            self.store._write_setting("mutual_shift_swaps", {"test": item})
        before = self.store._setting("mutual_shift_swaps", {})
        schedule_before = self.store.schedule_month("2026-10")
        payloads = [
            {"action": "create", "date": "2026-10-12", "first_id": ada, "second_id": bora, "fingerprint": "x"},
            {"action": "cancel", "id": "test"},
            {"action": "approve", "id": "test"},
        ]
        for payload in payloads:
            with self.subTest(action=payload["action"]):
                with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
                    with self.assertRaisesRegex(OSError, "yedek hatası"):
                        operations.manage_mutual_swap(self.store, "2026-10", payload)
                authorization = mock.Mock(side_effect=[None, ValueError("yetki değişti")])
                with mock.patch.object(self.store, "_backup_before_change") as backup:
                    with self.assertRaisesRegex(ValueError, "yetki değişti"):
                        operations.manage_mutual_swap(self.store, "2026-10", payload, authorize=authorization)
                    backup.assert_called_once()
                self.assertEqual(authorization.call_count, 2)
                self.assertEqual(self.store._setting("mutual_shift_swaps", {}), before)
                self.assertEqual(self.store.schedule_month("2026-10"), schedule_before)

    def test_mutual_swap_rejects_unsafe_numeric_person_ids_and_preserves_cancel(self):
        ada = self.people[0]["id"]
        before = self.store.schedule_month("2026-10")
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(employee_id=unsafe):
                with self.assertRaisesRegex(ValueError, "personel"):
                    operations.preview_mutual_swap(None, self.store, "2026-10", {
                        "action": "preview", "date": "2026-10-12", "first_id": ada, "second_id": unsafe})
                with self.assertRaisesRegex(ValueError, "personel"):
                    operations.manage_mutual_swap(self.store, "2026-10", {
                        "action": "create", "date": "2026-10-12",
                        "first_id": ada, "second_id": unsafe, "fingerprint": "x"})
        item = {"id": "legacy", "date": "2026-10-12", "employees": [ada, 2**53],
                "pair": [], "accepted": [ada, 2**53], "status": "pending"}
        with self.store.connection:
            self.store._write_setting("mutual_shift_swaps", {"legacy": item})
        with self.assertRaisesRegex(ValueError, "kimliği güvenle okunamıyor"):
            operations.manage_mutual_swap(self.store, "2026-10", {"action": "approve", "id": "legacy"})
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store._setting("mutual_shift_swaps", {})["legacy"]["status"], "pending")
        operations.manage_mutual_swap(self.store, "2026-10", {"action": "cancel", "id": "legacy"})
        self.assertEqual(self.store._setting("mutual_shift_swaps", {})["legacy"]["status"], "cancelled")

    def test_mutual_swap_requires_separate_consents_and_applies_both_shifts(self):
        ada, bora = [person["id"] for person in self.people]
        month, day = "2026-10", "2026-10-12"
        entries = [
            {"row_id": f"worker-{person}", "employee_id": person, "section": "MARKET",
             "days": {day: {"kind": "work", "start": start, "end": end}}}
            for person, start, end in [(ada, "08:00", "16:00"), (bora, "16:00", "24:00")]
        ]
        revision = self.save_schedule(entries)
        operations.publish_in_transaction(self.store, month, revision)
        handler = SimpleNamespace(_attendance_for=lambda store, selected_month, entries=None:
                                  ({"rows": []}, entries, store.attendance_month(selected_month)))
        preview = operations.preview_mutual_swap(handler, self.store, month, {
            "action": "preview", "date": day, "first_id": ada, "second_id": bora,
        })
        self.assertTrue(preview["can_create"])
        self.assertEqual(preview["revision"], revision)
        self.assertTrue(all(item["cost_hours"] is None for item in preview["attendance_impacts"]))
        def attendance_with(hours):
            return {"rows": [
                {"employee_id": ada, "worked_hours": 20, "overtime_hours": 2, "ubgt_hours": hours,
                 "overtime_manual": True},
                {"employee_id": bora, "worked_hours": 16, "overtime_hours": 0, "ubgt_hours": 0,
                 "overtime_manual": False},
            ]}, None, None
        handler._attendance_for = lambda *args, **kwargs: attendance_with(1.5)
        cost_preview = operations.preview_mutual_swap(handler, self.store, month, {
            "action": "preview", "date": day, "first_id": ada, "second_id": bora,
        })
        self.assertEqual(cost_preview["attendance_impacts"][0]["cost_hours"]["before"]["ubgt_hours"], 1.5)
        self.assertTrue(cost_preview["attendance_impacts"][0]["cost_hours"]["overtime_manual"])
        for invalid_hours in (-1, float("nan"), None, True):
            handler._attendance_for = lambda *args, **kwargs: attendance_with(invalid_hours)
            invalid_preview = operations.preview_mutual_swap(handler, self.store, month, {
                "action": "preview", "date": day, "first_id": ada, "second_id": bora,
            })
            self.assertIsNone(invalid_preview["attendance_impacts"][0]["cost_hours"])
        self.assertEqual(self.store.schedule_month(month)["revision"], revision)
        item = operations.manage_mutual_swap(self.store, month, {
            "action": "create", "date": day, "first_id": ada, "second_id": bora,
            "fingerprint": preview["fingerprint"],
        })["items"][0]
        approve = {"action": "approve", "id": item["id"]}
        with self.store.connection:
            with self.assertRaises(ValueError):
                operations.respond_mutual_swap(self.store, 999, item["id"], "accept")
            operations.respond_mutual_swap(self.store, ada, item["id"], "accept")
            operations.respond_mutual_swap(self.store, ada, item["id"], "accept")
        with self.assertRaises(ValueError):
            operations.manage_mutual_swap(self.store, month, approve)
        self.assertEqual(self.store.schedule_month(month)["revision"], revision)
        with self.store.connection:
            operations.respond_mutual_swap(self.store, bora, item["id"], "accept")
        self.store.set_period_locked(month, True)
        with self.assertRaises(ValueError):
            operations.manage_mutual_swap(self.store, month, approve)
        self.store.set_period_locked(month, False)
        result = operations.manage_mutual_swap(self.store, month, approve)
        starts = {row["employee_id"]: row["days"][day]["start"] for row in self.store.schedule_month(month)["entries"]}
        self.assertEqual(starts, {ada: "16:00", bora: "08:00"})
        self.assertEqual(result["items"][0]["status"], "approved")
        self.assertNotEqual(result["revision"], revision)
        history = self.store.change_history(action="schedule.mutual_swap")
        created = next(record["details"] for record in history if record["action"] == "schedule.mutual_swap.create")
        approved = next(record["details"] for record in history if record["action"] == "schedule.mutual_swap")
        responses = [record["details"] for record in history if record["action"] == "schedule.mutual_swap.response"]
        self.assertEqual((created["previous_status"], created["status"]), (None, "pending"))
        self.assertEqual((approved["previous_status"], approved["status"]), ("pending", "approved"))
        self.assertEqual(sorted((record["previous_acceptances"], record["acceptances"]) for record in responses),
                         [(0, 1), (1, 1), (1, 2)])
        with self.assertRaises(ValueError):
            operations.manage_mutual_swap(self.store, month, approve)

    def test_swap_decline_and_cancel_history_are_atomic(self):
        ada, bora = [person["id"] for person in self.people]
        first, second = "a" * 24, "b" * 24
        with self.store.connection:
            self.store._write_setting(operations._SWAPS_KEY, {
                first: {"id": first, "date": "2026-10-12", "employees": [ada, bora],
                        "accepted": [ada], "status": "pending"},
                second: {"id": second, "date": "2026-10-13", "employees": [ada, bora],
                         "accepted": [], "status": "pending"},
            })
        with self.store.connection:
            operations.respond_mutual_swap(self.store, bora, first, "decline")
        operations.manage_mutual_swap(self.store, "2026-10", {"action": "cancel", "id": second})
        history = self.store.change_history(action="schedule.mutual_swap")
        response = next(item["details"] for item in history if item["action"] == "schedule.mutual_swap.response")
        cancelled = next(item["details"] for item in history if item["action"] == "schedule.mutual_swap.cancel")
        self.assertEqual((response["previous_status"], response["status"]), ("pending", "declined"))
        self.assertEqual((response["previous_acceptances"], response["acceptances"]), (1, 1))
        self.assertEqual((cancelled["previous_status"], cancelled["status"]), ("pending", "cancelled"))

        with self.store.connection:
            swaps = self.store._setting(operations._SWAPS_KEY, {})
            swaps[second]["status"] = "pending"
            self.store._write_setting(operations._SWAPS_KEY, swaps)
        with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("history failed")):
            with self.assertRaisesRegex(RuntimeError, "history failed"):
                operations.manage_mutual_swap(self.store, "2026-10", {"action": "cancel", "id": second})
        self.assertEqual(self.store._setting(operations._SWAPS_KEY, {})[second]["status"], "pending")

    def test_single_skill_warning_uses_active_cards_before_any_absence(self):
        first, second = (p["id"] for p in self.people)
        self.store.save_planning_settings({"daily_limit": 2, "skill_requirements": [{"section": "MARKET", "skill": "Kasa"}]})
        def warned():
            return [f["employee_id"] for f in operations.quality_report(self.store, "2026-11")["findings"]
                    if f["type"] == "single_skill_holder"]
        self.assertEqual(warned(), [])
        self.store.save_employee_profile(first, {"skills": ["Kasa"]})
        self.assertEqual(warned(), [first])
        self.store.save_employee_profile(second, {"skills": ["kasa"]})
        self.assertEqual(warned(), [])
        with self.store.connection:
            self.store.connection.execute("UPDATE employees SET active=0 WHERE id=?", (second,))
        self.assertEqual(warned(), [first])
        self.assertEqual(self.store.schedule_month("2026-11")["revision"], "")

    def test_quality_hub_counts_pending_work_for_selected_month(self):
        employee_id = self.people[0]["id"]
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO portal_requests(employee_id,kind,start_date,end_date,details,status,created_at) "
                "VALUES (?,?,?,?,?,?,?)", (employee_id, "leave", "2026-10-01", "2026-10-03", "", "pending", 1),
            )
        report = operations.quality_report(self.store, "2026-10")
        self.assertEqual(report["pending_work"][0]["count"], 1)
        self.assertEqual(operations.quality_report(self.store, "2026-11")["pending_work"][0]["count"], 0)

    def test_rotation_anchor_survives_partial_profile_updates(self):
        employee_id = self.people[0]["id"]
        self.store.save_employee_profile(employee_id, {
            "rotation": ["weekly-off"], "rotation_anchor": "2026-09-29",
            "rotation_resume_mode": "continue",
        })
        self.store.save_employee_profile(employee_id, {"title": "Görevli"})
        for invalid in ("20260929", "2026-02-29", False):
            with self.assertRaises(ValueError):
                self.store.save_employee_profile(employee_id, {"rotation_anchor": invalid})
        with self.assertRaises(ValueError):
            self.store.save_employee_profile(employee_id, {"rotation_resume_mode": "guess"})
        profile = self.store.employee_profile(employee_id)
        self.assertEqual(
            (profile["rotation"], profile["rotation_anchor"], profile["rotation_resume_mode"]),
            (["weekly-off"], "2026-09-29", "continue"),
        )

    def test_employee_title_history_records_effective_date(self):
        employee_id = self.people[0]["id"]
        self.store.save_employee_profile(employee_id, {
            "title": "Kasiyer", "title_effective_date": "2026-01-15",
        })
        self.store.save_employee_profile(employee_id, {
            "title": "Vardiya sorumlusu", "title_effective_date": "2026-03-01",
        })
        profile = self.store.employee_profile(employee_id)
        self.assertEqual(profile["title"], "Vardiya sorumlusu")
        self.assertEqual(profile["title_history"], [
            {"effective_date": "2026-01-15", "title": "Kasiyer"},
            {"effective_date": "2026-03-01", "title": "Vardiya sorumlusu"},
        ])
        with self.assertRaisesRegex(ValueError, "yürürlük tarihi"):
            self.store.save_employee_profile(employee_id, {
                "title": "Müdür", "title_effective_date": "2026-13-01",
            })
        with self.assertRaisesRegex(ValueError, "Gelecekteki unvan"):
            self.store.save_employee_profile(employee_id, {
                "title": "Müdür", "title_effective_date": (date.today() + timedelta(days=1)).isoformat(),
            })
        self.store.save_employee_profile(employee_id, {
            "title": "", "title_effective_date": "2026-04-01",
        })
        self.assertEqual(self.store.employee_profile(employee_id)["title_history"][-1], {
            "effective_date": "2026-04-01", "title": "",
        })

    def test_employee_weekly_hours_history_is_effective_dated_and_validated(self):
        employee_id = self.people[0]["id"]
        history = [
            {"effective_date": "2026-03-01", "hours": 32},
            {"effective_date": "2026-01-01", "hours": 40},
        ]
        self.store.save_employee_profile(employee_id, {"weekly_hours_history": history})
        self.assertEqual(self.store.employee_profile(employee_id)["weekly_hours_history"], [
            {"effective_date": "2026-01-01", "hours": 40.0},
            {"effective_date": "2026-03-01", "hours": 32.0},
        ])
        for invalid in (
            [{"effective_date": "2026-02-30", "hours": 32}],
            [{"effective_date": "2026-01-01", "hours": 32},
             {"effective_date": "2026-01-01", "hours": 40}],
            [{"effective_date": "2026-02-01", "hours": 0}],
            [{"effective_date": "2026-02-01", "hours": 169}],
            [{"effective_date": "2026-02-01", "hours": True}],
        ):
            with self.assertRaises(ValueError):
                self.store.save_employee_profile(employee_id, {"weekly_hours_history": invalid})
        self.store.save_employee_profile(employee_id, {"title": "Görevli"})
        self.assertEqual(self.store.employee_profile(employee_id)["weekly_hours_history"], [
            {"effective_date": "2026-01-01", "hours": 40.0},
            {"effective_date": "2026-03-01", "hours": 32.0},
        ])

    def test_mentoring_requires_real_same_section_hour_overlap(self):
        ada, bora = [person["id"] for person in self.people]
        self.store.save_employee_profile(ada, {"training_skills": ["Kasa"]})
        self.store.save_employee_profile(bora, {"experienced_skills": ["kasa"]})
        self.save_schedule([
            {"row_id": "trainee", "employee_id": ada, "section": "MARKET",
             "days": {"2026-10-05": {"kind": "work", "start": "08:00", "end": "16:00"}}},
            {"row_id": "mentor", "employee_id": bora, "section": "MARKET",
             "days": {"2026-10-05": {"kind": "work", "start": "12:00", "end": "20:00"}}},
        ])
        findings = [item for item in operations.quality_report(self.store, "2026-10")["findings"]
                    if item["type"] == "mentorship_gap"]
        self.assertEqual(findings[0]["uncovered"], [{"start": "08:00", "end": "12:00"}])
        self.assertIn("örtüşmeyen saatler: 08:00–12:00", findings[0]["message"])

    def test_availability_findings_explain_preference_vs_hard_constraint(self):
        employee_id = self.people[0]["id"]
        self.save_schedule([{"row_id": "ada", "employee_id": employee_id, "section": "MARKET",
                             "days": {"2026-10-05": {"kind": "work", "start": "08:00", "end": "16:00"}}}])
        base = {"employee_id": employee_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                "unavailable_weekdays": [0]}
        for preference, expected_kind, expected_severity in (
            (True, "preference", "info"), (False, "hard_constraint", "error"),
        ):
            operations.save_availability(self.store.connection, {**base, "preference": preference}, self.people)
            self.store.connection.commit()
            item = next(item for item in operations.quality_report(self.store, "2026-10")["findings"]
                        if item["type"] == "availability")
            self.assertEqual((item["constraint_kind"], item["severity"]),
                             (expected_kind, expected_severity))
            self.assertIn("Karşılanamayan tercih" if preference else "Kesin uygunluk kısıtı",
                          item["message"])

    def test_availability_checks_only_shift_portion_within_rule_validity(self):
        employee_id = self.people[0]["id"]
        rows = [{"row_id": "night", "employee_id": employee_id, "section": "MARKET",
                 "days": {"2026-10-31": {"kind": "work", "start": "22:00", "end": "06:00"}}}]
        with self.store.connection:
            operations.save_availability(self.store.connection, {
                "employee_id": employee_id, "start_date": "2026-11-01", "end_date": "2026-11-01",
                "no_night": True, "preference": False,
            }, self.people)
        findings = operations._availability_findings("2026-10", rows, self.store, {employee_id: "Ada"})
        self.assertEqual(len(findings), 1)
        self.assertIn("gece çalışmama kısıtı (2026-11-01)", findings[0]["message"])
        self.assertEqual(findings[0]["severity"], "error")
        with self.assertRaisesRegex(ValueError, "operasyon kuralı"):
            operations.validate_schedule_in_transaction(self.store, "2026-10", rows, before_entries=[])
        rows[0]["days"]["2026-10-31"]["end"] = "00:00"
        self.assertFalse(operations._availability_findings("2026-10", rows, self.store, {employee_id: "Ada"}))

    @mock.patch.object(operations, "_manager_authorizer", return_value=lambda: None)
    def test_rule_changes_are_audited_atomically_with_before_and_after(self, _authorizer):
        rule = {"id": "market", "type": "staffing", "section": "MARKET",
                "start_date": "2026-10-01", "end_date": "2026-10-31", "minimum": 1}
        responses = []

        def revision():
            return operations._fingerprint(operations._rules(self.store.connection))

        def send(rules, expected=None):
            handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                      _read_json=lambda: {"rules": rules, "revision": expected or revision()},
                                      _json=responses.append)
            self.assertTrue(operations.handle_write(handler, "PUT", "/api/operations/rules"))

        send([rule])
        old_revision = revision()
        fetched = []
        handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                  _json=fetched.append)
        self.assertTrue(operations.handle_get(handler, "/api/operations/rules", {}))
        self.assertEqual(fetched[0]["revision"], old_revision)
        first = self.store.change_history(action="operations.rules")[0]["details"]["changes"]
        self.assertIsNone(first[0]["before"])
        self.assertEqual(first[0]["after"]["minimum"], 1)
        send([{**rule, "minimum": 2}])
        history = self.store.change_history(action="operations.rules")
        self.assertEqual(history[0]["details"]["changes"][0]["before"], first[0]["after"])
        self.assertEqual(history[0]["details"]["changes"][0]["after"]["minimum"], 2)
        with self.assertRaisesRegex(ValueError, "kuralları değişti"):
            send([], old_revision)
        self.assertEqual(operations._rules(self.store.connection)[0]["minimum"], 2)
        self.assertEqual(len(self.store.change_history(action="operations.rules")), 2)
        old_client = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                     _read_json=lambda: {"rules": []}, _json=responses.append)
        with self.assertRaisesRegex(ValueError, "ekranı yeniden açın"):
            operations.handle_write(old_client, "PUT", "/api/operations/rules")
        self.assertEqual(operations._rules(self.store.connection)[0]["minimum"], 2)
        with mock.patch.object(Store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                send([])
        self.assertEqual(operations._rules(self.store.connection)[0]["minimum"], 2)
        self.assertEqual(len(self.store.change_history(action="operations.rules")), 2)
        self.assertEqual(len(responses), 2)
        send([])
        last = self.store.change_history(action="operations.rules")[0]["details"]["changes"][0]
        self.assertEqual(last["before"]["minimum"], 2)
        self.assertIsNone(last["after"])

    @mock.patch.object(operations, "_manager_authorizer", return_value=lambda: None)
    def test_rule_batch_history_groups_added_changed_and_removed_rules(self, _authorizer):
        base = {"type": "staffing", "section": "MARKET", "start_date": "2026-10-01",
                "end_date": "2026-10-31", "minimum": 1}
        operations.save_rules(self.store.connection, [{**base, "id": "removed"}, {**base, "id": "changed"}])
        before = operations._rules(self.store.connection)
        payload = {"rules": [{**base, "id": "changed", "minimum": 2}, {**base, "id": "added"}],
                   "revision": operations._fingerprint(before)}
        result = []
        handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                  _read_json=lambda: payload, _json=result.append)
        self.assertTrue(operations.handle_write(handler, "PUT", "/api/operations/rules"))
        changes = self.store.change_history(action="operations.rules")[0]["details"]["changes"]
        self.assertEqual([item["id"] for item in changes], ["added", "changed", "removed"])
        self.assertIsNone(changes[0]["before"])
        self.assertEqual((changes[1]["before"]["minimum"], changes[1]["after"]["minimum"]), (1, 2))
        self.assertIsNone(changes[2]["after"])
        self.assertEqual(result[0]["revision"], operations._fingerprint(operations._rules(self.store.connection)))

    @mock.patch.object(operations, "_manager_authorizer", return_value=lambda: None)
    def test_availability_write_rejects_unsafe_numeric_person_ids(self, _authorizer):
        unsafe_ids = (2**53, 2**53 + 1)
        with self.store.connection:
            for employee_id in unsafe_ids:
                self.store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                              (employee_id, f"Sentetik {employee_id}"))
                item = {"employee_id": employee_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                        "unavailable_weekdays": [], "preference": True}
                operations.save_availability(self.store.connection, item, self.store.people())
        before = self.store.connection.execute(
            "SELECT employee_id,payload FROM operations_availability ORDER BY employee_id").fetchall()
        for employee_id in unsafe_ids:
            row = self.store.connection.execute(
                "SELECT payload FROM operations_availability WHERE employee_id=?", (employee_id,)).fetchone()
            revision = operations._fingerprint(json.loads(row["payload"]))
            for payload in ({"employee_id": employee_id, "delete": True},
                            {"employee_id": employee_id, "start_date": "2026-10-01",
                             "end_date": "2026-10-31", "preference": False}):
                handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                          _read_json=lambda: {**payload, "revision": revision}, _json=lambda _: None)
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.handle_write(handler, "PUT", "/api/operations/availability")
        after = self.store.connection.execute(
            "SELECT employee_id,payload FROM operations_availability ORDER BY employee_id").fetchall()
        self.assertEqual([tuple(row) for row in after], [tuple(row) for row in before])
        with self.store.connection:
            self.store.connection.execute("INSERT INTO employees(id, name, active) VALUES (?, ?, 1)",
                                          (2**53 - 1, "Güvenli sınır"))
        payload = {"employee_id": 2**53 - 1, "start_date": "2026-10-01", "end_date": "2026-10-31",
                   "preference": False, "revision": operations._fingerprint(None)}
        responses = []
        handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                  _read_json=lambda: payload, _json=responses.append)
        self.assertTrue(operations.handle_write(handler, "PUT", "/api/operations/availability"))
        self.assertEqual(responses[0]["availability"]["employee_id"], 2**53 - 1)

    @mock.patch.object(operations, "_manager_authorizer", return_value=lambda: None)
    def test_availability_history_captures_changes_and_rolls_back_on_audit_failure(self, _authorizer):
        employee_id = self.people[0]["id"]
        base = {"employee_id": employee_id, "start_date": "2026-10-01", "end_date": "2026-10-31",
                "unavailable_weekdays": [0], "preference": False}
        responses = []

        def revision():
            row = self.store.connection.execute(
                "SELECT payload FROM operations_availability WHERE employee_id=?", (employee_id,)
            ).fetchone()
            return operations._fingerprint(json.loads(row["payload"]) if row else None)

        def send(payload, expected=None):
            handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                      _read_json=lambda: {**payload, "revision": expected or revision()},
                                      _json=responses.append)
            self.assertTrue(operations.handle_write(handler, "PUT", "/api/operations/availability"))

        initial_revision = revision()
        fetched = []
        handler = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                  _json=fetched.append)
        self.assertTrue(operations.handle_get(handler, "/api/operations/availability", {}))
        self.assertEqual(fetched[0]["empty_revision"], initial_revision)
        send(base)
        first = self.store.change_history(action="operations.availability")[0]["details"]
        self.assertIsNone(first["before"])
        self.assertEqual(first["after"]["unavailable_weekdays"], [0])
        first_revision = revision()
        with self.assertRaisesRegex(ValueError, "uygunluk kaydı değişti"):
            send({"employee_id": employee_id, "delete": True}, initial_revision)
        send({**base, "unavailable_weekdays": [1], "preference": True})
        history = self.store.change_history(action="operations.availability")
        self.assertEqual(history[0]["details"]["before"], first["after"])
        self.assertEqual(history[0]["details"]["after"]["unavailable_weekdays"], [1])
        self.assertTrue(history[0]["details"]["after"]["preference"])
        with self.assertRaisesRegex(ValueError, "uygunluk kaydı değişti"):
            send(base, first_revision)
        old_client = SimpleNamespace(current_user={"role": "admin"}, _store=lambda: Store(self.path),
                                     _read_json=lambda: {"employee_id": employee_id, "delete": True},
                                     _json=responses.append)
        with self.assertRaisesRegex(ValueError, "ekranı yeniden açın"):
            operations.handle_write(old_client, "PUT", "/api/operations/availability")
        with mock.patch.object(Store, "record_change", side_effect=RuntimeError("geçmiş hatası")):
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                send({**base, "unavailable_weekdays": [2]})
            with self.assertRaisesRegex(RuntimeError, "geçmiş hatası"):
                send({"employee_id": employee_id, "delete": True})
        current = json.loads(self.store.connection.execute(
            "SELECT payload FROM operations_availability WHERE employee_id=?", (employee_id,)
        ).fetchone()["payload"])
        self.assertEqual(current, history[0]["details"]["after"])
        self.assertEqual(len(self.store.change_history(action="operations.availability")), 2)
        self.assertEqual(len(responses), 2)
        send({"employee_id": employee_id, "delete": True})
        deleted = self.store.change_history(action="operations.availability.delete")[0]["details"]
        self.assertEqual(deleted["before"], current)
        self.assertIsNone(deleted["after"])

    def test_preference_warnings_cover_overnight_days_without_including_midnight(self):
        names = {1: "Ada"}
        cases = [
            ("2026-10-30", {"unavailable_weekdays": [5], "no_weekend": True}, ("Cumartesi", "hafta sonu")),
            ("2026-10-31", {"unavailable_weekdays": [6]}, ("Pazar",)),
        ]
        for day, preferences, expected in cases:
            with self.subTest(day=day):
                entries = [{"employee_id": 1, "section": "MARKET",
                            "days": {day: {"kind": "work", "start": "22:00", "end": "06:00"}}}]
                profiles = {"1": {"preferences": preferences}}
                findings = planning.preference_items("2026-10", entries, names, profiles)
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0]["severity"], "warning")
                for text in expected:
                    self.assertIn(text, findings[0]["message"])
                entries[0]["days"][day]["end"] = "00:00"
                self.assertFalse(planning.preference_items("2026-10", entries, names, profiles))

    def test_leave_calendar_reports_section_density_and_unconfigured_type_priority(self):
        employee_id = self.people[0]["id"]
        requests = [
            {"id": "annual", "employee_id": employee_id, "start": "2026-10-05", "end": "2026-10-05",
             "code": "S", "status": "approved"},
            {"id": "sick", "employee_id": employee_id, "start": "2026-10-05", "end": "2026-10-05",
             "code": "R", "status": "approved"},
        ]
        result = planning.leave_calendar(
            "2026-10", requests, {employee_id: self.people[0]["name"]}, 2,
            section_for=lambda _employee_id, _day: "MARKET",
        )
        day = next(item for item in result["days"] if item["date"] == "2026-10-05")
        self.assertEqual(day["sections"], [{
            "section": "MARKET", "count": 1, "people": [self.people[0]["name"]],
        }])
        self.assertEqual(result["overlaps"][0]["priority"], "not_configured")
        self.assertIn("otomatik tür seçilmedi", result["overlaps"][0]["message"])

    def test_special_day_warns_only_for_selected_date_and_does_not_block_saving(self):
        rule = {"id": "inventory", "type": "staffing", "section": "MARKET",
                "start_date": "2026-10-04", "end_date": "2026-10-04",
                "start": "08:00", "end": "09:00", "minimum": 2, "severity": "error",
                "special_day": "Sayım"}
        operations.save_rules(self.store.connection, [rule])
        self.store.connection.commit()
        self.assertTrue(self.save_schedule([]))
        findings = [item for item in operations.quality_report(self.store, "2026-10")["findings"]
                    if item.get("rule_id") == "inventory"]
        self.assertEqual([(item["date"], item["severity"], item["expected"]) for item in findings],
                         [("2026-10-04", "warning", 2)])
        self.assertIn("Sayım", findings[0]["message"])
        with self.assertRaisesRegex(ValueError, "tek tarihli"):
            operations.normalize_rule({**rule, "end_date": "2026-10-05"})

    def test_rules_validate_date_time_weekday_and_bounds(self):
        valid = {
            "id": "market-day", "type": "staffing", "section": "MARKET",
            "start_date": "2026-10-01", "end_date": "2026-10-31",
            "weekdays": [0, 4], "start": "08:00", "end": "16:00",
            "minimum": 2, "skill": "Kasa", "severity": "error",
            "exception_reason": "Onaylı geçici istisna",
        }
        self.assertEqual(operations.normalize_rule(valid)["weekdays"], [0, 4])
        for invalid in (
            valid | {"end_date": "2026-09-30"},
            valid | {"start": "25:00"},
            valid | {"start": "-1:00"},
            valid | {"end": "08:+1"},
            valid | {"weekdays": [7]},
            valid | {"minimum": 100},
            valid | {"section": "NOT-A-SECTION"},
        ):
            with self.assertRaises(ValueError):
                operations.normalize_rule(invalid)
        self.assertEqual(
            operations.normalize_availability(
                {"employee_id": 1001, "start_date": "2026-10-01", "end_date": "2026-10-01"},
                {1001},
            )["employee_id"],
            1001,
        )

    def test_time_window_finds_exact_skilled_coverage_gap(self):
        day = "2026-10-05"
        self.store.save_employee_profile(self.people[0]["id"], {"skills": ["Kasa"]})
        entries = [
            {"row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": "12:00"}}},
        ]
        rule = operations.normalize_rule({
            "id": "staff", "type": "staffing", "section": "MARKET", "start_date": day,
            "end_date": day, "weekdays": [0], "start": "08:00", "end": "16:00",
            "minimum": 1, "skill": "Kasa",
        })
        findings = operations._custom_rule_findings(
            "2026-10", entries, [rule], self.store.employee_profiles(),
        )
        self.assertEqual(len(findings), 1)
        self.assertEqual((findings[0]["start"], findings[0]["end"]), ("12:00", "16:00"))

    def test_skill_rule_finds_gap_even_when_total_staff_is_higher(self):
        day = "2026-10-05"
        rule = operations.normalize_rule({
            "id": "skill-gap", "type": "staffing", "section": "MARKET", "start_date": day,
            "end_date": day, "start": "08:00", "end": "12:00", "minimum": 1, "skill": "Kasa",
        })
        entries = [
            {"employee_id": 1, "section": "MARKET", "days": {day: {"kind": "work", "start": "08:00", "end": "10:00"}}},
            {"employee_id": 2, "section": "MARKET", "days": {day: {"kind": "work", "start": "10:00", "end": "12:00"}}},
            {"employee_id": 3, "section": "MARKET", "days": {day: {"kind": "work", "start": "10:00", "end": "12:00"}}},
        ]
        findings = operations._custom_rule_findings("2026-10", entries, [rule], {"1": {"skills": ["Kasa"]}})
        self.assertEqual([(item["actual"], item["start"], item["end"]) for item in findings],
                         [(0, "10:00", "12:00")])

    def test_skill_coverage_detects_uncovered_shift_intervals(self):
        day = "2026-10-05"
        skilled, unskilled = (person["id"] for person in self.people)
        entries = [
            {"employee_id": skilled, "section": "MARKET",
             "days": {day: {"kind": "work", "start": "10:00", "end": "12:00"}}},
            {"employee_id": unskilled, "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}},
        ]
        findings = planning.skill_items(
            "2026-10", entries, {skilled: "Ada", unskilled: "Bora"},
            {str(skilled): {"skills": ["Kasa"]}},
            [{"skill": "Kasa", "section": "MARKET"}],
        )
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["date"], day)
        self.assertIn("08:00–10:00, 12:00–16:00", findings[0]["message"])

    def test_global_skill_requirement_is_checked_per_section_and_across_month_boundary(self):
        unskilled = self.people[0]["id"]
        entries = [
            {"employee_id": unskilled, "section": "MARKET",
             "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "02:00"}}},
            {"employee_id": unskilled, "section": "AKARYAKIT",
             "days": {"2026-10-01": {"kind": "work", "start": "08:00", "end": "16:00"}}},
        ]
        findings = planning.skill_items(
            "2026-10", entries, {unskilled: "Ada"}, {},
            [{"skill": "Kasa", "section": ""}],
        )
        self.assertEqual(len(findings), 2)
        market = next(item for item in findings if "MARKET" in item["message"])
        fuel = next(item for item in findings if "AKARYAKIT" in item["message"])
        self.assertEqual({item["date"] for item in findings}, {"2026-10-01"})
        self.assertIn("00:00–02:00", market["message"])
        self.assertIn("08:00–16:00", fuel["message"])

    def test_absence_simulation_counts_previous_month_overnight_for_custom_rule(self):
        previous, current = "2026-09-30", "2026-10-01"
        self.save_schedule([{"row_id": "night", "employee_id": self.people[0]["id"], "section": "MARKET",
                             "days": {previous: {"kind": "work", "start": "22:00", "end": "02:00"}}}], "2026-09")
        self.save_schedule([{"row_id": "morning", "employee_id": self.people[1]["id"], "section": "MARKET",
                             "days": {current: {"kind": "work", "start": "02:00", "end": "04:00"}}}])
        operations.save_rules(self.store.connection, [{
            "id": "night-rule", "type": "staffing", "section": "MARKET",
            "start_date": current, "end_date": current, "start": "00:00", "end": "04:00", "minimum": 1,
        }])
        result = operations.absence_simulation(self.store, {"date": current, "employee_ids": [self.people[1]["id"]]})
        self.assertEqual([item for item in result["before"] if item.get("rule_id") == "night-rule"], [])
        gaps = [item for item in result["after"] if item.get("rule_id") == "night-rule"]
        self.assertEqual([(item["actual"], item["start"], item["end"]) for item in gaps], [(0, "02:00", "04:00")])

    def test_absence_simulation_reports_unverified_skills_when_scope_becomes_empty(self):
        day = "2026-10-12"
        self.store.save_employee_profile(self.people[0]["id"], {"skills": ["Kasa"]})
        self.save_schedule([{"row_id": "cashier", "employee_id": self.people[0]["id"], "section": "MARKET",
                             "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}}])
        with self.store.connection:
            self.store._write_setting("skill_requirements", [
                {"skill": "Kasa", "section": "MARKET"},
                {"skill": "İlk yardım", "section": "AKARYAKIT"},
            ])
        before = self.store.schedule_month("2026-10")
        result = operations.absence_simulation(self.store, {"date": day, "employee_ids": [self.people[0]["id"]]})
        warnings = [item for item in result["after"] if item["type"] == "skill_coverage_unverified"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("MARKET", warnings[0]["message"])
        self.assertIn("Kasa", warnings[0]["message"])
        self.assertIn("doğrulanamıyor", warnings[0]["message"])
        self.assertEqual(self.store.schedule_month("2026-10"), before)

    def test_absence_simulation_skill_coverage_is_interval_and_cross_month_aware(self):
        night, day = (person["id"] for person in self.people)
        self.store.save_employee_profile(night, {"skills": ["Kasa"]})
        self.save_schedule([{"row_id": "night", "employee_id": night, "section": "MARKET",
                             "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "02:00"}}}],
                           "2026-09")
        self.save_schedule([{"row_id": "day", "employee_id": day, "section": "MARKET",
                             "days": {"2026-10-01": {"kind": "work", "start": "08:00", "end": "16:00"}}}],
                           "2026-10")
        with self.store.connection:
            self.store._write_setting("skill_requirements", [{"skill": "Kasa", "section": "MARKET"}])
        before = {month: self.store.schedule_month(month) for month in ("2026-09", "2026-10")}
        night_absent = operations.absence_simulation(self.store, {"date": "2026-10-01", "employee_ids": [night]})
        before_skills = [item for item in night_absent["before"] if item["type"] == "skill_coverage"]
        after_skills = [item for item in night_absent["after"] if item["type"] == "skill_coverage"]
        self.assertEqual(len(before_skills), 1)
        self.assertIn("08:00–16:00", before_skills[0]["message"])
        self.assertEqual(len(after_skills), 1)
        self.assertIn("08:00–16:00", after_skills[0]["message"])
        day_absent = operations.absence_simulation(self.store, {"date": "2026-10-01", "employee_ids": [day]})
        self.assertFalse([item for item in day_absent["after"] if item["type"].startswith("skill_coverage")])
        self.assertIn("her saat aralığını", day_absent["notice"])
        self.assertEqual({month: self.store.schedule_month(month) for month in before}, before)
        previous = self.store.schedule_month("2026-09")
        previous["entries"][0]["days"]["2026-09-30"]["end"] = "00:00"
        self.store.save_schedule_month("2026-09", previous["entries"], previous["revision"])
        midnight = operations.absence_simulation(self.store, {"date": "2026-10-01", "employee_ids": [day]})
        self.assertEqual(len([item for item in midnight["before"] if item["type"] == "skill_coverage"]), 1)

    def test_absence_simulation_includes_previous_night_and_cross_month(self):
        ada = self.people[0]["id"]
        self.save_schedule([{"row_id": "night", "employee_id": ada, "section": "MARKET",
                             "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "02:00"}}}],
                           "2026-09")
        self.save_schedule([{"row_id": "oct", "employee_id": ada, "section": "MARKET",
                             "days": {"2026-10-31": {"kind": "work", "start": "08:00", "end": "16:00"}}}],
                           "2026-10")
        self.save_schedule([{"row_id": "nov", "employee_id": ada, "section": "MARKET",
                             "days": {"2026-11-01": {"kind": "work", "start": "08:00", "end": "16:00"}}}],
                           "2026-11")
        operations.save_rules(self.store.connection, [
            {"id": "early", "type": "staffing", "section": "MARKET", "start_date": "2026-10-01",
             "end_date": "2026-10-01", "start": "00:00", "end": "02:00", "minimum": 1},
            {"id": "oct", "type": "staffing", "section": "MARKET", "start_date": "2026-10-31",
             "end_date": "2026-10-31", "start": "08:00", "end": "16:00", "minimum": 1},
            {"id": "nov", "type": "staffing", "section": "MARKET", "start_date": "2026-11-01",
             "end_date": "2026-11-01", "start": "08:00", "end": "16:00", "minimum": 1},
        ])
        before = {month: self.store.schedule_month(month) for month in ("2026-09", "2026-10", "2026-11")}
        night = operations.absence_simulation(self.store, {"date": "2026-10-01", "employee_ids": [ada]})
        self.assertFalse([item for item in night["before"] if item.get("rule_id") == "early"])
        gap = [item for item in night["after"] if item.get("rule_id") == "early"]
        self.assertEqual([(item["date"], item["start"], item["end"]) for item in gap],
                         [("2026-10-01", "00:00", "02:00")])
        cross = operations.absence_simulation(self.store, {
            "date": "2026-10-31", "end_date": "2026-11-01", "employee_ids": [ada],
        })
        self.assertFalse([item for item in cross["before"] if item.get("rule_id") in ("oct", "nov")])
        self.assertEqual({item["rule_id"] for item in cross["after"] if item.get("rule_id") in ("oct", "nov")},
                         {"oct", "nov"})
        self.assertEqual(set(cross["revisions"]), {"2026-10", "2026-11"})
        self.assertEqual({month: self.store.schedule_month(month) for month in before}, before)
        previous = self.store.schedule_month("2026-09")
        previous["entries"][0]["days"]["2026-09-30"]["end"] = "00:00"
        self.store.save_schedule_month("2026-09", previous["entries"], previous["revision"])
        with self.assertRaisesRegex(ValueError, "örtüşen"):
            operations.absence_simulation(self.store, {"date": "2026-10-01", "employee_ids": [ada]})

    def test_emergency_rejects_unsafe_numeric_person_ids(self):
        day = "2026-10-12"
        employee = self.people[0]["id"]
        self.save_schedule([{"row_id": "ada", "employee_id": employee, "section": "MARKET",
                             "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}}])
        before = self.store.schedule_month("2026-10")
        for unsafe in (2**53, 2**53 + 1):
            with self.subTest(unsafe=unsafe):
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.emergency_preview(self.store, {"employee_id": unsafe, "date": day, "reason": "Acil"})
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.absence_simulation(self.store, {"date": day, "employee_ids": [unsafe]})
                with self.assertRaisesRegex(ValueError, "Yedek personel"):
                    operations.apply_emergency(self.store, {
                        "employee_id": employee, "date": day, "reason": "Acil", "status": "absent",
                        "replacement_id": unsafe, "revision": before["revision"], "confirm": True,
                    })
        with self.assertRaisesRegex(ValueError, "çalışma vardiyası yok"):
            operations.emergency_preview(self.store, {"employee_id": 2**53 - 1, "date": day, "reason": "Acil"})
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM operations_emergency_audit").fetchone()[0], 0)

    def test_emergency_rejects_multiple_shifts_for_same_person_and_date(self):
        day = "2026-10-12"
        employee = self.people[0]["id"]
        self.save_schedule([
            {"row_id": "market", "employee_id": employee, "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": "12:00"}}},
            {"row_id": "cleaning", "employee_id": employee, "section": "TEMİZLİK",
             "days": {day: {"kind": "work", "start": "14:00", "end": "18:00"}}},
        ])
        before = self.store.schedule_month("2026-10")
        request = {"employee_id": employee, "date": day, "reason": "Acil devamsızlık"}
        with self.assertRaisesRegex(ValueError, "birden fazla çalışma vardiyası"):
            operations.emergency_preview(self.store, request)
        with self.assertRaisesRegex(ValueError, "birden fazla çalışma vardiyası"):
            operations.apply_emergency(self.store, {
                **request, "status": "absent", "replacement_id": self.people[1]["id"],
                "revision": before["revision"], "confirm": True,
            })
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_emergency_audit"
        ).fetchone()[0], 0)

    def test_emergency_apply_rechecks_stale_revision_and_lock_without_mutation(self):
        day = "2026-10-12"
        original = {"kind": "work", "start": "08:00", "end": "16:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        self.assertEqual(preview["coverage_gaps"], [{"start": "08:00", "end": "16:00"}])
        self.assertTrue(any(item["eligible"] for item in preview["alternatives"]))
        self.store._write_setting("locked_periods", ["2026-10"])
        self.store.connection.commit()
        payload = {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
            "status": "absent", "replacement_id": self.people[1]["id"],
            "revision": preview["revision"], "confirm": True,
        }
        with self.assertRaises(ValueError):
            operations.apply_emergency(self.store, payload)
        saved = self.store.schedule_month("2026-10")
        self.assertEqual(saved["entries"][0]["days"][day], original)
        self.store._write_setting("locked_periods", [])
        self.store.connection.commit()
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original, "2026-10-13": {"kind": "weekly_off"}},
        }])
        with self.assertRaisesRegex(ValueError, "değişti"):
            operations.apply_emergency(self.store, payload)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_emergency_audit"
        ).fetchone()[0], 0)

    def test_emergency_preview_reads_one_snapshot_and_preserves_caller_transaction(self):
        day = "2026-10-01"
        absent, replacement = (person["id"] for person in self.people)
        self.store.connection.execute("PRAGMA journal_mode=WAL")
        self.save_schedule([{"row_id": "absent", "employee_id": absent, "section": "MARKET",
                             "days": {day: {"kind": "work", "start": "00:00", "end": "04:00"}}}])
        before = self.store.schedule_month("2026-10")
        request = {"employee_id": absent, "date": day, "reason": "Acil devamsızlık"}
        original_candidates = linked_leave._replacement_candidates

        def update_during_preview(store, payload):
            entries = [{
                "row_id": "replacement", "employee_id": replacement, "section": "MARKET",
                "days": {"2026-09-30": {"kind": "work", "start": "23:00", "end": "02:00"}},
            }]
            other = sqlite3.connect(self.path)
            try:
                other.execute("INSERT INTO schedule_months (payload, revision, period) VALUES (?, ?, ?)",
                              (json.dumps(entries, ensure_ascii=False), "updated", "2026-09"))
                other.commit()
            finally:
                other.close()
            return original_candidates(store, payload)

        with mock.patch.object(linked_leave, "_replacement_candidates", side_effect=update_during_preview):
            preview = operations.emergency_preview(self.store, request)
        self.assertEqual(preview["revision"], before["revision"])
        self.assertTrue(next(item for item in preview["alternatives"]
                             if item["employee_id"] == replacement)["eligible"])
        self.assertEqual(preview["coverage_gaps"], [{"start": "00:00", "end": "04:00"}])
        self.assertFalse(self.store.connection.in_transaction)
        fresh = operations.emergency_preview(self.store, request)
        self.assertFalse(next(item for item in fresh["alternatives"]
                              if item["employee_id"] == replacement)["eligible"])
        with self.assertRaises(ValueError):
            operations.emergency_preview(self.store, {**request, "reason": ""})
        self.assertFalse(self.store.connection.in_transaction)
        self.store.connection.execute("BEGIN")
        try:
            operations.emergency_preview(self.store, request)
            self.assertTrue(self.store.connection.in_transaction)
            with self.assertRaises(ValueError):
                operations.emergency_preview(self.store, {**request, "reason": ""})
            self.assertTrue(self.store.connection.in_transaction)
        finally:
            self.store.connection.rollback()

    def test_emergency_preview_uses_only_remaining_staff_for_coverage(self):
        day = "2026-10-12"
        self.save_schedule([
            {"row_id": "absent", "employee_id": self.people[0]["id"], "section": "MARKET",
             "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}},
            {"row_id": "present", "employee_id": self.people[1]["id"], "section": "MARKET",
             "days": {day: {"kind": "work", "start": "10:00", "end": "14:00"}}},
        ])
        before = self.store.schedule_month("2026-10")
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        self.assertEqual(preview["coverage_gaps"], [
            {"start": "08:00", "end": "10:00"}, {"start": "14:00", "end": "16:00"},
        ])
        self.assertEqual(self.store.schedule_month("2026-10"), before)

    def test_emergency_preview_includes_adjacent_month_overnight_shifts(self):
        ada, bora = (person["id"] for person in self.people)
        self.save_schedule([{"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
            "2026-10-01": {"kind": "work", "start": "00:00", "end": "04:00"},
            "2026-10-31": {"kind": "work", "start": "22:00", "end": "02:00"},
        }}])
        self.save_schedule([{"row_id": "bora-sep", "employee_id": bora, "section": "MARKET", "days": {
            "2026-09-30": {"kind": "work", "start": "23:00", "end": "01:00"},
        }}], "2026-09")
        self.save_schedule([{"row_id": "bora-nov", "employee_id": bora, "section": "MARKET", "days": {
            "2026-11-01": {"kind": "work", "start": "00:00", "end": "01:00"},
        }}], "2026-11")
        def gaps(day):
            return operations.emergency_preview(self.store, {
                "employee_id": ada, "date": day, "reason": "Acil devamsızlık",
            })["coverage_gaps"]
        self.assertEqual(gaps("2026-10-01"), [{"start": "01:00", "end": "04:00"}])
        self.assertEqual(gaps("2026-10-31"), [
            {"start": "22:00", "end": "2026-11-01 00:00"},
            {"start": "2026-11-01 01:00", "end": "2026-11-01 02:00"},
        ])

    def test_absence_simulation_across_days_is_one_read_only_scenario(self):
        ada, bora = [person["id"] for person in self.people]
        self.save_schedule([
            {"row_id": "ada", "employee_id": ada, "section": "MARKET", "days": {
                "2026-10-12": {"kind": "work", "start": "22:00", "end": "02:00"}}},
            {"row_id": "bora", "employee_id": bora, "section": "MARKET", "days": {
                "2026-10-13": {"kind": "work", "start": "00:00", "end": "04:00"}}},
        ])
        operations.save_rules(self.store.connection, [{
            "id": "early", "type": "staffing", "section": "MARKET",
            "start_date": "2026-10-13", "end_date": "2026-10-13",
            "start": "00:00", "end": "02:00", "minimum": 1, "severity": "warning",
        }])
        before = self.store.schedule_month("2026-10")
        changes = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        result = operations.absence_simulation(self.store, {
            "date": "2026-10-12", "end_date": "2026-10-13", "employee_ids": [ada, bora]})
        self.assertEqual(result["end_date"], "2026-10-13")
        self.assertFalse([item for item in result["before"] if item.get("rule_id") == "early"])
        gap = [item for item in result["after"] if item.get("rule_id") == "early"]
        self.assertEqual([(item["date"], item["actual"]) for item in gap], [("2026-10-13", 0)])
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], changes)
        full_month = operations.absence_simulation(self.store, {
            "date": "2026-10-01", "end_date": "2026-10-31", "employee_ids": [ada, bora]})
        self.assertEqual((full_month["date"], full_month["end_date"]), ("2026-10-01", "2026-10-31"))
        self.assertEqual([(item["date"], item["actual"]) for item in full_month["after"]
                          if item.get("rule_id") == "early"], [("2026-10-13", 0)])
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], changes)
        previous_night = operations.absence_simulation(self.store, {
            "date": "2026-10-13", "employee_ids": [bora]})
        self.assertFalse([item for item in previous_night["after"] if item.get("rule_id") == "early"])
        self.assertIn("Önceki gün başlayan gece vardiyasının", previous_night["notice"])
        for end in ("2026-10-11", "2026-11-12", "invalid"):
            with self.subTest(end=end), self.assertRaises(ValueError):
                operations.absence_simulation(self.store, {
                    "date": "2026-10-12", "end_date": end, "employee_ids": [ada]})
        self.assertFalse(self.store.connection.in_transaction)

    def test_absence_simulation_compares_multiple_people_without_writing(self):
        day = "2026-10-12"
        people = [person["id"] for person in self.people]
        self.save_schedule([{"row_id": f"row-{employee}", "employee_id": employee, "section": "MARKET",
                             "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}}}
                            for employee in people])
        operations.save_rules(self.store.connection, [{
            "id": "minimum", "type": "staffing", "section": "MARKET",
            "start_date": day, "end_date": day, "start": "08:00", "end": "16:00",
            "minimum": 2, "severity": "warning",
        }])
        before = self.store.schedule_month("2026-10")
        changes = self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        one = operations.absence_simulation(self.store, {"date": day, "employee_ids": people[:1]})
        self.assertEqual([(item["actual"], item["expected"]) for item in one["after"]], [(1, 2)])
        result = operations.absence_simulation(self.store, {"date": day, "employee_ids": people})
        self.assertEqual(result["before"], [])
        self.assertEqual([(item["actual"], item["expected"]) for item in result["after"]], [(0, 2)])
        self.assertEqual(result["revision"], before["revision"])
        self.assertEqual(self.store.schedule_month("2026-10"), before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], changes)
        for invalid in ([], [people[0], people[0]], [people[0], 999999], [True], list(range(1, 27))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                operations.absence_simulation(self.store, {"date": day, "employee_ids": invalid})
        self.assertFalse(self.store.connection.in_transaction)
        operations.save_rules(self.store.connection, [])
        no_rules = operations.absence_simulation(self.store, {"date": day, "employee_ids": people})
        self.assertEqual((no_rules["before"], no_rules["after"]), ([], []))
        self.assertIn("kural bulunmaması yeterli kapsama kanıtı değildir", no_rules["notice"])
        invalid_settings = (
            ("compliance_settings", []),
            ("skill_requirements", {"invalid": []}),
            ("employee_profiles", []),
            ("employee_profiles", {str(people[0]): {"skills": "ilk yardım"}}),
            ("employee_profiles", {str(people[0]): {"training_skills": [1]}}),
        )
        for key, value in invalid_settings:
            with self.store.connection:
                self.store._write_setting(key, value)
            with self.assertRaisesRegex(ValueError, "okunamıyor"):
                operations.absence_simulation(self.store, {"date": day, "employee_ids": people})
            self.assertFalse(self.store.connection.in_transaction)
            with self.store.connection:
                self.store.connection.execute("DELETE FROM app_settings WHERE name=?", (key,))

    def test_emergency_apply_rechecks_hard_availability_and_records_linked_leave(self):
        day = "2026-10-12"
        original = {"kind": "work", "start": "08:00", "end": "16:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        self.assertTrue(any(item["eligible"] for item in preview["alternatives"]))
        payload = {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
            "status": "absent", "replacement_id": self.people[1]["id"],
            "revision": preview["revision"], "confirm": True,
        }
        with self.store.connection:
            operations.save_availability(self.store.connection, {
                "employee_id": self.people[1]["id"], "start_date": day, "end_date": day,
                "unavailable_weekdays": [date.fromisoformat(day).weekday()], "preference": False,
            }, self.store.people())
        with self.assertRaisesRegex(ValueError, "artık uygun değil"):
            operations.apply_emergency(self.store, payload)
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day], original)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_emergency_audit"
        ).fetchone()[0], 0)

        with self.store.connection:
            self.store.connection.execute(
                "DELETE FROM operations_availability WHERE employee_id=?", (self.people[1]["id"],)
            )
        with mock.patch.object(
            linked_leave, "prepare_schedule_save", wraps=linked_leave.prepare_schedule_save,
        ) as prepare, mock.patch.object(
            linked_leave, "record_applications_in_transaction",
            wraps=linked_leave.record_applications_in_transaction,
        ) as record:
            operations.apply_emergency(self.store, payload)
        prepare.assert_called_once()
        record.assert_called_once()
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day]["kind"], "absent")

    def test_emergency_previews_linked_leave_and_rechecks_its_confirmation(self):
        day, leave_day = "2026-10-12", "2026-10-13"
        original = {"kind": "work", "start": "22:00", "end": "06:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO linked_leave_requests"
                "(id,employee_id,pattern,start_date,end_date,weekdays,kind,status,note,revision,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("approved-leave", self.people[0]["id"], "single", leave_day, leave_day, "[]",
                 "annual_leave", "approved", "", 1, now, now),
            )
        current = self.store.schedule_month("2026-10")
        prior = linked_leave.reconcile_month(self.store, "2026-10", current["entries"])
        self.assertEqual(prior["applications"], [])
        self.assertTrue(prior["conflicts"])
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        payload = {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
            "status": "absent", "replacement_id": self.people[1]["id"],
            "revision": preview["revision"], "confirm": True,
        }
        with self.assertRaisesRegex(ValueError, "Bağlı izinlerin etkisi"):
            operations.apply_emergency(self.store, payload)
        impact = operations.apply_emergency(self.store, {**payload, "confirm": False}, preview_only=True)
        self.assertEqual([(item["employee_id"], item["date"], item["kind"]) for item in impact["applications"]],
                         [(self.people[0]["id"], leave_day, "annual_leave")])
        self.assertEqual(self.store.schedule_month("2026-10"), current)
        self.assertFalse(self.store.connection.in_transaction)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_emergency_audit"
        ).fetchone()[0], 0)
        with self.store.connection:
            self.store.connection.execute(
                "UPDATE linked_leave_requests SET kind='sick_leave',revision=revision+1 WHERE id='approved-leave'"
            )
        with self.assertRaisesRegex(ValueError, "Bağlı izinlerin etkisi"):
            operations.apply_emergency(self.store, {**payload, "leave_impact_hash": impact["leave_impact_hash"]})
        self.assertEqual(self.store.schedule_month("2026-10"), current)
        impact = operations.apply_emergency(self.store, {**payload, "confirm": False}, preview_only=True)
        operations.apply_emergency(self.store, {**payload, "leave_impact_hash": impact["leave_impact_hash"]})
        saved = self.store.schedule_month("2026-10")
        source = next(row for row in saved["entries"] if row["row_id"] == "ada")
        self.assertEqual(source["days"][day], {"kind": "absent"})
        self.assertEqual(source["days"][leave_day], {"kind": "sick_leave"})

    def test_emergency_leave_impact_hash_stable_for_new_replacement_row(self):
        day, leave_day = "2026-10-12", "2026-10-20"
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
        }])
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO linked_leave_requests"
                "(id,employee_id,pattern,start_date,end_date,weekdays,kind,status,note,revision,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("approved-leave", self.people[1]["id"], "single", leave_day, leave_day, "[]",
                 "annual_leave", "approved", "", 1, now, now),
            )
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        payload = {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
            "status": "absent", "replacement_id": self.people[1]["id"],
            "revision": preview["revision"], "confirm": True,
        }
        impact = operations.apply_emergency(self.store, {**payload, "confirm": False}, preview_only=True)
        self.assertEqual(len(impact["applications"]), 1)
        operations.apply_emergency(self.store, {**payload, "leave_impact_hash": impact["leave_impact_hash"]})
        target = next(row for row in self.store.schedule_month("2026-10")["entries"]
                      if row["employee_id"] == self.people[1]["id"])
        self.assertEqual(target["days"][leave_day], {"kind": "annual_leave"})

    def test_emergency_impact_route_requires_admin_and_rechecks_empty_preview(self):
        day, leave_day = "2026-10-12", "2026-10-20"
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
        }])
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        payload = {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
            "status": "absent", "replacement_id": self.people[1]["id"],
            "revision": preview["revision"], "confirm": False,
        }
        replies = []
        handler = SimpleNamespace(current_user={"role": "personnel"}, _store=lambda: Store(self.path),
                                  _read_json=lambda: payload, _json=replies.append)
        with self.assertRaises(PermissionError):
            operations.handle_write(handler, "POST", "/api/operations/emergency/impact")
        handler.current_user = {"role": "admin"}
        self.assertTrue(operations.handle_write(handler, "POST", "/api/operations/emergency/impact"))
        self.assertEqual(replies[0]["applications"], [])
        before = self.store.schedule_month("2026-10")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO linked_leave_requests"
                "(id,employee_id,pattern,start_date,end_date,weekdays,kind,status,note,revision,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("approved-leave", self.people[1]["id"], "single", leave_day, leave_day, "[]",
                 "annual_leave", "approved", "", 1, now, now),
            )
        with self.assertRaisesRegex(ValueError, "Bağlı izinlerin etkisi"):
            operations.apply_emergency(self.store, {
                **payload, "confirm": True, "leave_impact_hash": replies[0]["leave_impact_hash"],
            })
        self.assertEqual(self.store.schedule_month("2026-10"), before)

    def test_emergency_rechecks_next_day_availability_before_overnight_replacement(self):
        day = "2026-10-16"
        original = {"kind": "work", "start": "22:00", "end": "06:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        replacement_id = next(item["employee_id"] for item in preview["alternatives"] if item["eligible"])
        self.store.save_employee_profile(replacement_id, {
            "preferences": {"unavailable_ranges": [{"start": "2026-10-17", "end": "2026-10-17"}]},
        })
        with self.assertRaisesRegex(ValueError, "artık uygun değil"):
            operations.apply_emergency(self.store, {
                "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
                "status": "absent", "replacement_id": replacement_id,
                "revision": preview["revision"], "confirm": True,
            })
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day], original)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_emergency_audit"
        ).fetchone()[0], 0)

    def test_emergency_respects_cross_month_hard_rule_but_allows_preference(self):
        day = "2026-10-31"
        original = {"kind": "work", "start": "22:00", "end": "06:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        request = {"employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık"}
        preview = operations.emergency_preview(self.store, request)
        replacement_id = next(item["employee_id"] for item in preview["alternatives"] if item["eligible"])
        payload = {**request, "status": "absent", "replacement_id": replacement_id,
                   "revision": preview["revision"], "confirm": True}
        availability = {"employee_id": replacement_id, "start_date": "2026-11-01",
                        "end_date": "2026-11-01", "unavailable_weekdays": [6]}
        with self.store.connection:
            operations.save_availability(self.store.connection, {**availability, "preference": False}, self.people)
        hard = next(item for item in operations.emergency_preview(self.store, request)["alternatives"]
                    if item["employee_id"] == replacement_id)
        self.assertFalse(hard["eligible"])
        with self.assertRaisesRegex(ValueError, "artık uygun değil"):
            operations.apply_emergency(self.store, payload)
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day], original)
        with self.store.connection:
            operations.save_availability(self.store.connection, {**availability, "preference": True}, self.people)
        soft = next(item for item in operations.emergency_preview(self.store, request)["alternatives"]
                    if item["employee_id"] == replacement_id)
        self.assertTrue(soft["eligible"])
        self.assertIn("2026-11-01", soft["advisories"][0])
        with self.assertRaisesRegex(ValueError, "tercih uyarıları değişti"):
            operations.apply_emergency(self.store, {**payload, "expected_advisories": []})
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day], original)
        operations.apply_emergency(self.store, {**payload, "expected_advisories": soft["advisories"]})
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day]["kind"], "absent")

    def test_emergency_rechecks_approved_leave_added_after_preview(self):
        day = "2026-10-12"
        original = {"kind": "work", "start": "08:00", "end": "16:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        preview = operations.emergency_preview(self.store, {
            "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
        })
        replacement_id = next(item["employee_id"] for item in preview["alternatives"] if item["eligible"])
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO linked_leave_requests"
                "(id,employee_id,pattern,start_date,end_date,weekdays,kind,status,note,revision,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("approved-leave", replacement_id, "single", day, day, "[]", "annual_leave",
                 "approved", "", 1, now, now),
            )
        with self.assertRaisesRegex(ValueError, "artık uygun değil"):
            operations.apply_emergency(self.store, {
                "employee_id": self.people[0]["id"], "date": day, "reason": "Acil devamsızlık",
                "status": "absent", "replacement_id": replacement_id,
                "revision": preview["revision"], "confirm": True,
            })
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day], original)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_emergency_audit"
        ).fetchone()[0], 0)

    def test_hard_availability_only_applies_within_validity_range(self):
        employee_id = self.people[0]["id"]
        with self.store.connection:
            operations.save_availability(self.store.connection, {
                "employee_id": employee_id, "start_date": "2026-10-06", "end_date": "2026-10-06",
                "unavailable_weekdays": [1], "preference": False,
            }, self.store.people())
        entries = [{
            "row_id": "ada", "employee_id": employee_id, "section": "MARKET",
            "days": {
                "2026-10-05": {"kind": "work", "start": "08:00", "end": "16:00"},
                "2026-10-06": {"kind": "work", "start": "08:00", "end": "16:00"},
            },
        }]
        findings = operations._availability_findings(
            "2026-10", entries, self.store, {employee_id: self.people[0]["name"]},
        )
        self.assertEqual([item["date"] for item in findings], ["2026-10-06"])
        self.assertEqual(findings[0]["severity"], "error")
        with self.assertRaises(ValueError):
            operations.validate_schedule_in_transaction(self.store, "2026-10", entries)
        self.assertNotIn(employee_id, operations._effective_availability(self.store, "2026-10-05"))
        self.assertIn(str(employee_id), operations._effective_availability(self.store, "2026-10-06"))

    def test_closing_fingerprint_invalidates_step_after_upstream_change(self):
        data = operations.closing_checklist(self.store, "2026-10")
        fingerprint = operations._step_fingerprint(data["source"], "quality")
        self.assertEqual(data["steps"][0]["fingerprint"], fingerprint)
        self.assertTrue(all(step["fingerprint"] for step in data["steps"]))
        operations.mark_closing_step(self.store, "2026-10", "quality", "Ada Kontrol", fingerprint)
        self.assertTrue(operations.closing_checklist(self.store, "2026-10")["steps"][0]["done"])
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {"2026-10-01": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }])
        refreshed = operations.closing_checklist(self.store, "2026-10")
        self.assertTrue(refreshed["steps"][0]["stale"])
        with self.assertRaises(ValueError):
            operations.mark_closing_step(self.store, "2026-10", "attendance", "Ada Kontrol", fingerprint)
        next_fingerprint = refreshed["steps"][0]["fingerprint"]
        operations.mark_closing_step(self.store, "2026-10", "quality", "Bora Kontrol", next_fingerprint)
        history = self.store.change_history(action="operations.close_step")
        self.assertIsNone(history[1]["details"]["previous_name"])
        self.assertEqual(history[0]["details"]["previous_name"], "Ada Kontrol")
        self.assertTrue(history[0]["details"]["previous_stale"])
        self.assertTrue(history[0]["details"]["previous_checked_at"])
        self.assertEqual(history[0]["details"]["name"], "Bora Kontrol")
        operations.mark_closing_step(self.store, "2026-10", "quality", "Derya Kontrol", next_fingerprint)
        history = self.store.change_history(action="operations.close_step")
        self.assertEqual(history[0]["details"]["previous_name"], "Bora Kontrol")
        self.assertFalse(history[0]["details"]["previous_stale"])
        with mock.patch.object(self.store, "record_change", side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                operations.mark_closing_step(self.store, "2026-10", "quality", "Ceren Kontrol", next_fingerprint)
        self.assertEqual(operations.closing_checklist(self.store, "2026-10")["steps"][0]["name"], "Derya Kontrol")

    def test_closing_attendance_fingerprint_tracks_related_sources(self):
        baseline = operations.current_snapshot(self.store, "2026-10")["attendance_fingerprint"]
        self.save_schedule([{
            "row_id": "neighbor", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {"2026-09-30": {"kind": "work", "start": "22:00", "end": "06:00"}},
        }], month="2026-09")
        after_schedule = operations.current_snapshot(self.store, "2026-10")["attendance_fingerprint"]
        self.assertNotEqual(baseline, after_schedule)
        self.store.save_employee_profile(self.people[0]["id"], {"home_section": "MARKET"})
        after_profile = operations.current_snapshot(self.store, "2026-10")["attendance_fingerprint"]
        self.assertNotEqual(after_schedule, after_profile)
        self.store.save_custom_holidays([{"date": "2026-10-12", "kind": "public", "name": "Test"}])
        after_holiday = operations.current_snapshot(self.store, "2026-10")["attendance_fingerprint"]
        self.assertNotEqual(after_profile, after_holiday)
        operations.save_rules(self.store.connection, [{
            "id": "staff", "type": "staffing", "section": "MARKET",
            "start_date": "2026-10-01", "end_date": "2026-10-31",
            "weekdays": [0], "start": "08:00", "end": "16:00", "minimum": 1,
        }])
        self.assertNotEqual(after_holiday,
                            operations.current_snapshot(self.store, "2026-10")["attendance_fingerprint"])

    def test_publication_diff_keys_section_and_includes_hours_and_type(self):
        employee_id = self.people[0]["id"]
        before = [{
            "row_id": "old", "employee_id": employee_id, "section": "MARKET",
            "days": {"2026-10-01": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }]
        after = [{
            "row_id": "new", "employee_id": employee_id, "section": "ÖSSE",
            "days": {"2026-10-01": {"kind": "work", "start": "10:00", "end": "18:00"}},
        }]
        diff = operations._publication_changes(
            "2026-10", before, after, {employee_id: self.people[0]["name"]},
        )
        self.assertEqual(len(diff), 2)
        self.assertEqual({item["section"] for item in diff}, {"MARKET", "ÖSSE"})
        self.assertEqual({item["type"] for item in diff}, {"added", "removed"})
        self.assertTrue(all(item["before_hours"] or item["after_hours"] for item in diff))

    def test_publish_requires_exact_revision_and_records_section_aware_diff(self):
        day = "2026-10-02"
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: {"kind": "work", "start": "08:00", "end": "16:00"}},
        }])
        revision = self.store.schedule_month("2026-10")["revision"]
        with self.assertRaisesRegex(ValueError, "önizlemesinden"):
            operations.publish_in_transaction(self.store, "2026-10", "stale")
        published = operations.publish_in_transaction(self.store, "2026-10", revision)
        self.assertEqual(published["revision"], revision)
        self.assertEqual(published["changes"][0]["type"], "added")
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM access_notifications WHERE category='published'"
        ).fetchone()[0], 1)

    def test_publish_preserves_invalid_previous_publications(self):
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {"2026-10-02": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }])
        revision = self.store.schedule_month("2026-10")["revision"]
        for raw in ('[]', '{bozuk'):
            with self.subTest(raw=raw):
                with self.store.connection:
                    self.store.connection.execute(
                        "INSERT OR REPLACE INTO app_settings(name,payload) VALUES ('published_plans',?)", (raw,))
                with self.assertRaisesRegex(ValueError, "Önceki yayınlar okunamıyor"):
                    operations.publish_in_transaction(self.store, "2026-10", revision)
                self.assertEqual(self.store.connection.execute(
                    "SELECT payload FROM app_settings WHERE name='published_plans'").fetchone()[0], raw)
                self.assertEqual(self.store.change_history(action="schedule.publish"), [])
                self.assertEqual(self.store.connection.execute(
                    "SELECT COUNT(*) FROM access_notifications WHERE category='published'").fetchone()[0], 0)

    def test_publish_rejects_empty_plan_and_caps_history(self):
        self.save_schedule([], month="2026-10")
        revision = self.store.schedule_month("2026-10")["revision"]
        with self.assertRaises(ValueError):
            operations.publish_in_transaction(self.store, "2026-10", revision)
        with self.assertRaises(ValueError):
            operations.publish_in_transaction(self.store, "2026-10", None)
        plans = {
            f"{year}-{month:02d}": {"entries": [], "at": f"{year}-{month:02d}-01T00:00:00+00:00"}
            for year in (2023, 2024) for month in range(1, 13)
        }
        self.store._write_setting("published_plans", plans)
        self.store.connection.commit()
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {"2026-10-02": {"kind": "work", "start": "08:00", "end": "16:00"}},
        }])
        revision = self.store.schedule_month("2026-10")["revision"]
        preview = operations.publish_diff(self.store, "2026-10")["retention"]
        self.assertEqual(preview["discard_month"], "2023-01")
        with self.assertRaisesRegex(ValueError, "onaylayın"):
            operations.publish_in_transaction(self.store, "2026-10", revision)
        self.assertEqual(self.store._setting("published_plans", {}), plans)
        self.assertEqual(self.store.change_history(action="schedule.publish"), [])
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM access_notifications WHERE category='published'").fetchone()[0], 0)
        invalid = dict(plans)
        invalid["2023-01"] = {"entries": [], "at": "geçersiz"}
        self.store._write_setting("published_plans", invalid)
        self.store.connection.commit()
        with self.assertRaisesRegex(ValueError, "tarihi geçersiz"):
            operations.publish_in_transaction(self.store, "2026-10", revision, retention=preview)
        self.assertEqual(self.store._setting("published_plans", {}), invalid)
        modified = dict(plans)
        modified["2023-01"] = {**modified["2023-01"], "at": "2025-01-01T00:00:00+00:00"}
        self.store._write_setting("published_plans", modified)
        self.store.connection.commit()
        with self.assertRaisesRegex(ValueError, "onaylayın"):
            operations.publish_in_transaction(self.store, "2026-10", revision, retention=preview)
        self.assertEqual(self.store._setting("published_plans", {}), modified)
        self.store._write_setting("published_plans", plans)
        self.store.connection.commit()
        operations.publish_in_transaction(self.store, "2026-10", revision, retention=preview)
        retained = self.store._setting("published_plans", {})
        self.assertEqual(len(retained), 24)
        self.assertIn("2026-10", retained)
        self.assertNotIn("2023-01", retained)
        self.assertEqual(self.store.change_history(action="schedule.publish")[0]["details"]["discarded_month"], "2023-01")
        operations.publish_in_transaction(self.store, "2026-10", revision)
        self.assertEqual(self.store._setting("published_plans", {}).keys(), retained.keys())

    def test_temporary_assignment_backup_failure_and_authorization_change_preserve_records(self):
        assignment = {
            "employee_id": self.people[0]["id"], "location_type": "branch", "location": "Şube A",
            "start_date": "2026-10-12", "end_date": "2026-10-12",
            "start_time": "09:00", "end_time": "17:00", "note": "",
        }
        preview = operations.temporary_assignment_preview(self.store, assignment)
        payload = {"assignment": assignment, "preview": preview["preview"]}
        with mock.patch.object(self.store, "_backup_before_change", side_effect=OSError("yedek hatası")):
            with self.assertRaisesRegex(OSError, "yedek hatası"):
                operations.save_temporary_assignment(self.store, payload)
        authorization = mock.Mock(side_effect=[None, ValueError("yetki değişti")])
        with mock.patch.object(self.store, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki değişti"):
                operations.save_temporary_assignment(self.store, payload, authorize=authorization)
            backup.assert_called_once()
        self.assertEqual(authorization.call_count, 2)
        self.store.connection.execute("BEGIN")
        try:
            with mock.patch.object(self.store, "_backup_before_change") as backup:
                with self.assertRaisesRegex(ValueError, "açık işlem"):
                    operations.save_temporary_assignment(self.store, payload)
                backup.assert_not_called()
            self.assertTrue(self.store.connection.in_transaction)
        finally:
            self.store.connection.rollback()
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_temporary_assignments").fetchone()[0], 0)
        saved = operations.save_temporary_assignment(self.store, payload)
        self.assertEqual(saved["employee_id"], assignment["employee_id"])

    def test_temporary_assignment_rejects_unsafe_numeric_person_ids(self):
        assignment = {
            "employee_id": 1, "location_type": "branch", "location": "Şube A",
            "start_date": "2026-10-12", "end_date": "2026-10-12",
            "start_time": "09:00", "end_time": "17:00", "note": "",
        }
        for employee_id in (2**53, 2**53 + 1):
            payload = {**assignment, "employee_id": employee_id}
            with self.subTest(employee_id=employee_id):
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.temporary_assignment_preview(self.store, payload)
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.save_temporary_assignment(self.store, {"assignment": payload, "preview": "x"})
        with self.assertRaisesRegex(ValueError, "Personel bulunamadı"):
            operations.temporary_assignment_preview(self.store, {**assignment, "employee_id": 2**53 - 1})
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_temporary_assignments").fetchone()[0], 0)

    def test_lifecycle_rechecks_authorization_after_backup(self):
        request = {"employee_id": self.people[0]["id"], "action": "exit", "effective_date": "2026-10-12"}
        preview = operations.lifecycle_preview(self.store, request)
        payload = {**request, "confirm": True, "revision": preview["revision"]}
        before_people = self.store.people()
        before_profiles = self.store.employee_profiles()
        authorization = mock.Mock(side_effect=[None, ValueError("yetki değişti")])
        with mock.patch.object(self.store, "_backup_before_change") as backup:
            with self.assertRaisesRegex(ValueError, "yetki değişti"):
                operations.apply_lifecycle(self.store, payload, authorize=authorization)
            backup.assert_called_once()
        self.assertEqual(authorization.call_count, 2)
        self.assertEqual(self.store.people(), before_people)
        self.assertEqual(self.store.employee_profiles(), before_profiles)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_lifecycle_events").fetchone()[0], 0)

    def test_lifecycle_rejects_unsafe_numeric_person_ids(self):
        for employee_id in (2**53, 2**53 + 1):
            payload = {"employee_id": employee_id, "action": "exit", "effective_date": "2026-10-12"}
            with self.subTest(employee_id=employee_id):
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.lifecycle_preview(self.store, payload)
                with self.assertRaisesRegex(ValueError, "Personel seçimi"):
                    operations.apply_lifecycle(self.store, {**payload, "confirm": True, "revision": "x"})
        with self.assertRaisesRegex(ValueError, "Personel bulunamadı"):
            operations.lifecycle_preview(self.store, {
                "employee_id": 2**53 - 1, "action": "exit", "effective_date": "2026-10-12",
            })
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM operations_lifecycle_events").fetchone()[0], 0)

    def test_lifecycle_exit_keeps_schedule_cells_unchanged(self):
        day = "2026-10-02"
        original = {"kind": "work", "start": "08:00", "end": "16:00"}
        self.save_schedule([{
            "row_id": "ada", "employee_id": self.people[0]["id"], "section": "MARKET",
            "days": {day: original},
        }])
        preview = operations.lifecycle_preview(self.store, {
            "employee_id": self.people[0]["id"], "action": "exit", "effective_date": day,
        })
        result = operations.apply_lifecycle(self.store, {
            "employee_id": self.people[0]["id"], "action": "exit", "effective_date": day,
            "revision": preview["revision"], "confirm": True,
        })
        self.assertTrue(result["applied"])
        self.assertEqual(result["future_work"], [])
        self.assertEqual(self.store.schedule_month("2026-10")["entries"][0]["days"][day], original)
        self.assertFalse(next(person for person in self.store.people() if person["id"] == self.people[0]["id"])["active"])

    def test_lifecycle_transfer_keeps_dated_home_section_history(self):
        employee_id = self.people[0]["id"]
        self.store.save_employee_profile(employee_id, {"home_section": "MARKET"})
        effective = (date.today() + timedelta(days=4)).isoformat()
        preview_payload = {
            "employee_id": employee_id, "action": "transfer", "effective_date": effective, "section": "ÖSSE",
        }
        with self.assertRaises(ValueError):
            operations.lifecycle_preview(self.store, {
                "employee_id": employee_id, "action": "transfer", "value": "ÖSSE",
            })
        preview = operations.lifecycle_preview(self.store, preview_payload)
        self.assertEqual(preview["changes"]["from_section"], "MARKET")
        result = operations.apply_lifecycle(self.store, {
            **preview_payload, "revision": preview["revision"], "confirm": True,
        })
        self.assertTrue(result["pending"])
        self.assertEqual(self.store.employee_profile(employee_id)["home_section"], "MARKET")
        self.assertEqual(operations.effective_home_section(
            self.store, employee_id, (date.fromisoformat(effective) - timedelta(days=1)).isoformat(),
        ), "MARKET")
        self.assertEqual(operations.effective_home_section(self.store, employee_id, effective), "ÖSSE")
        row, created = linked_leave._slot_and_section(self.store, [], employee_id, effective)
        self.assertTrue(created)
        self.assertEqual(row["section"], "ÖSSE")
        self.assertEqual(operations.lifecycle_pending(self.store)[0]["section"], "ÖSSE")

    def test_future_exit_keeps_access_until_due_then_revokes_atomically(self):
        employee_id = self.people[0]["id"]
        effective = (date.today() + timedelta(days=3)).isoformat()
        now = int(datetime.now(timezone.utc).timestamp())
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO portal_tokens(token_hash,employee_id,expires_at,revoked_at,created_at) "
                "VALUES (?,?,?,?,?)",
                ("a" * 64, employee_id, now + 86400 * 30, None, now),
            )
            self.store.connection.execute(
                "INSERT INTO workflow_shares"
                "(id,token_hash,employee_id,person_name,month,snapshot,expires_at,revoked_at,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("share", "b" * 64, employee_id, self.people[0]["name"], "2026-10", "{}",
                 "2099-01-01T00:00:00+00:00", "", "2026-10-01T00:00:00+00:00"),
            )
        payload = {"employee_id": employee_id, "action": "exit", "effective_date": effective}
        preview = operations.lifecycle_preview(self.store, payload)
        operations.apply_lifecycle(self.store, {
            **payload, "revision": preview["revision"], "confirm": True,
        })
        self.assertTrue(next(person for person in self.store.people() if person["id"] == employee_id)["active"])
        self.assertIsNone(self.store.connection.execute(
            "SELECT revoked_at FROM portal_tokens WHERE token_hash=?", ("a" * 64,)
        ).fetchone()["revoked_at"])
        self.assertEqual(self.store.connection.execute(
            "SELECT revoked_at FROM workflow_shares WHERE id='share'"
        ).fetchone()["revoked_at"], "")
        self.assertEqual(operations.process_due_lifecycle(
            self.store, (date.fromisoformat(effective) - timedelta(days=1)).isoformat(),
        ), [])
        self.assertEqual(operations.process_due_lifecycle(self.store, effective), [])
        due = operations.process_due_lifecycle(self.store, (date.fromisoformat(effective) + timedelta(days=1)).isoformat())
        self.assertEqual(due[0]["action"], "exit")
        self.assertFalse(next(person for person in self.store.people() if person["id"] == employee_id)["active"])
        self.assertIsInstance(self.store.connection.execute(
            "SELECT revoked_at FROM portal_tokens WHERE token_hash=?", ("a" * 64,)
        ).fetchone()["revoked_at"], int)
        self.assertNotEqual(self.store.connection.execute(
            "SELECT revoked_at FROM workflow_shares WHERE id='share'"
        ).fetchone()["revoked_at"], "")

    def test_exit_preview_lists_future_work_assets_pending_documents_and_access(self):
        employee_id = self.people[0]["id"]
        effective = (date.today() + timedelta(days=10)).isoformat()
        personnel_assets.initialize(self.store.connection)
        document_workflows.initialize(self.store.connection)
        personnel_assets.issue_asset(self.store, {
            "action": "issue", "employee_id": employee_id, "category": "card",
            "item": "Giriş kartı", "note": "",
        })
        created_at = datetime.now(timezone.utc).isoformat()
        with self.store.connection:
            self.store.connection.execute(
                "INSERT INTO workflow_documents "
                "(id,employee_id,person_name,exact_dates,code,template_id,filename,content_type,content,"
                "status,source_revisions,app_version,code_revision,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("pending-doc", employee_id, self.people[0]["name"], "[]", "S", "test",
                 "teslim.pdf", "application/pdf", b"%PDF-test", "draft", "{}", "test", "test",
                 created_at, created_at),
            )
            now = int(datetime.now(timezone.utc).timestamp())
            self.store.connection.execute(
                "INSERT INTO portal_tokens(token_hash,employee_id,expires_at,revoked_at,created_at) "
                "VALUES (?,?,?,?,?)",
                ("c" * 64, employee_id, now + 86400 * 30, None, now),
            )
            share_expiry = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
            self.store.connection.execute(
                "INSERT INTO workflow_shares"
                "(id,token_hash,employee_id,person_name,month,snapshot,expires_at,revoked_at,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                ("exit-share", "d" * 64, employee_id, self.people[0]["name"], effective[:7], "{}",
                 share_expiry, "", created_at),
            )
        self.save_schedule([{
            "row_id": "exit-future", "employee_id": employee_id, "section": "MARKET",
            "days": {effective: {"kind": "work", "start": "08:00", "end": "16:00"}},
        }], effective[:7])

        preview = operations.lifecycle_preview(self.store, {
            "employee_id": employee_id, "action": "exit", "effective_date": effective,
        })
        self.assertEqual(preview["future_work"], [])
        checklist = preview["offboarding_checklist"]
        self.assertEqual([item["item"] for item in checklist["open_assets"]], ["Giriş kartı"])
        self.assertEqual([item["filename"] for item in checklist["pending_documents"]], ["teslim.pdf"])
        self.assertEqual(len(checklist["active_portal_tokens"]), 1)
        self.assertEqual(len(checklist["active_workflow_shares"]), 1)

    def test_linked_leave_failures_are_not_silently_discarded(self):
        with mock.patch.object(linked_leave, "calendar_requests", side_effect=ValueError("broken leave source")):
            with self.assertRaisesRegex(ValueError, "broken leave source"):
                operations.quality_report(self.store, "2026-10")
            with self.assertRaisesRegex(ValueError, "broken leave source"):
                operations.leave_conflicts(self.store, "2026-10")

    def test_cost_never_fills_an_unprovided_rate(self):
        attendance = {
            "month": "2026-10",
            "rows": [{
                "employee_id": self.people[0]["id"], "name": self.people[0]["name"],
                "codes": {"2026-10-01": "X"}, "worked_hours": 8, "overtime_hours": 0, "ubgt_hours": 0,
            }],
        }
        with self.assertRaises(ValueError):
            operations.cost_simulation(attendance, {"hours_per_month": 225})
        result = operations.cost_simulation(attendance, {
            "rates": {}, "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 1,
        })
        self.assertEqual(result["totals"]["total"], 0)
        self.assertEqual(result["missing_rates"], [self.people[0]["name"]])
        self.assertTrue(result["estimate_only"])
        self.assertIn("sabit çalışma düzeninden", result["notice"])
        self.assertIn("puantaj kodları", result["notice"])
        self.assertIn("vardiya saatini değiştirmez", result["notice"])

    def test_wage_change_comparison_uses_same_attendance_and_reports_missing_rates(self):
        attendance = {"month": "2026-10", "rows": [
            {"employee_id": 1, "name": "Bir", "codes": {"2026-10-01": "X"},
             "worked_hours": 10, "overtime_hours": 2, "ubgt_hours": 0},
            {"employee_id": 2, "name": "İki", "codes": {"2026-10-01": "X"},
             "worked_hours": 8, "overtime_hours": 0, "ubgt_hours": 0},
        ]}
        payload = {"rates": {"1": {"basis": "hourly", "amount": 100}},
                   "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 2,
                   "change_percent": 10}
        result = operations.compare_wage_change(attendance, payload)
        self.assertEqual(result["baseline"]["totals"]["total"], 1100)
        self.assertEqual(result["changed"]["totals"]["total"], 1210)
        self.assertEqual(result["difference"], 110)
        self.assertEqual(result["baseline"]["missing_rates"], ["İki"])
        self.assertEqual(result["changed"]["missing_rates"], ["İki"])
        self.assertIn("değiştirilmez", result["notice"])
        self.assertIn("sabit çalışma düzeninden", result["notice"])
        self.assertIn("elle girilmiş fazla mesai", result["notice"])
        self.assertIn("vardiya saatini değiştirmez", result["notice"])
        self.assertEqual(operations.compare_wage_change(attendance, {**payload, "change_percent": -10})["difference"], -110)
        monthly = {**payload, "rates": {"1": {"basis": "monthly", "amount": 22500}}}
        self.assertEqual(operations.compare_wage_change(attendance, monthly)["difference"], 110)
        self.assertEqual(operations.compare_wage_change(attendance, {**payload, "change_percent": 0})["difference"], 0)
        for invalid in (None, True, float("nan"), float("inf"), 10 ** 400, -100, 1001, "10"):
            with self.subTest(change=invalid), self.assertRaises(ValueError):
                operations.compare_wage_change(attendance, {**payload, "change_percent": invalid})

    def test_budget_comparison_rejects_incomplete_or_invalid_inputs(self):
        attendance = {"month": "2026-10", "rows": [
            {"employee_id": 1, "name": "Bir", "codes": {"2026-10-01": "X"},
             "worked_hours": 10, "overtime_hours": 2, "ubgt_hours": 0},
            {"employee_id": 2, "name": "İki", "codes": {"2026-10-01": "X"},
             "worked_hours": 8, "overtime_hours": 0, "ubgt_hours": 0},
        ]}
        payload = {"rates": {"1": {"basis": "hourly", "amount": 100}, "2": {"basis": "hourly", "amount": 100}},
                   "hours_per_month": 225, "overtime_multiplier": 1.5, "holiday_multiplier": 2, "budget": 1899.99}
        result = operations.compare_cost_budget(attendance, payload)
        self.assertTrue(result["comparable"])
        self.assertIn("sabit çalışma düzeninden", result["notice"])
        self.assertEqual(result["estimate"]["totals"]["total"], 1900)
        self.assertEqual(result["difference"], 0.01)
        self.assertIn("puantaj kodlarına", result["notice"])
        self.assertIn("vardiya saatini değiştirmez", result["notice"])
        self.assertEqual(operations.compare_cost_budget(attendance, {**payload, "budget": 1900})["difference"], 0)
        self.assertEqual(operations.compare_cost_budget(attendance, {**payload, "budget": 2000})["difference"], -100)
        self.assertEqual(operations.compare_cost_budget(attendance, {**payload, "budget": 0})["difference"], 1900)
        missing = operations.compare_cost_budget(attendance, {**payload, "rates": {"1": payload["rates"]["1"]}})
        self.assertFalse(missing["comparable"])
        self.assertIsNone(missing["difference"])
        self.assertEqual(missing["estimate"]["missing_rates"], ["İki"])
        attendance["rows"][1]["codes"] = {}
        missing = operations.compare_cost_budget(attendance, payload)
        self.assertFalse(missing["comparable"])
        self.assertIsNone(missing["difference"])
        self.assertEqual(missing["missing_attendance"], ["İki"])
        self.assertFalse(operations.compare_cost_budget({"rows": []}, payload)["comparable"])
        for invalid in (None, True, float("nan"), float("inf"), -1, 10000001, 10 ** 400, 1.001, "10"):
            with self.subTest(budget=invalid), self.assertRaises(ValueError):
                operations.compare_cost_budget(attendance, {**payload, "budget": invalid})

    def test_branch_compare_reads_configured_file_readonly_without_migration(self):
        root = Path(self.temp.name) / "workspace"
        branch_path = root / "subeler" / "sube-b" / "vardiya_puantaj.sqlite3"
        branch_path.parent.mkdir(parents=True)
        (root / "branches.json").write_text(json.dumps({
            "active": "ana", "branches": [{"id": "ana", "name": "Ana"},
                                            {"id": "sube-b", "name": "Şube B"}],
        }), encoding="utf-8")
        connection = sqlite3.connect(branch_path)
        connection.execute("CREATE TABLE schedule_months(period TEXT PRIMARY KEY,payload TEXT,revision TEXT)")
        connection.execute(
            "INSERT INTO schedule_months VALUES (?,?,?)",
            ("2026-10", json.dumps([{"employee_id": 1, "days": {
                "2026-10-01": {"kind": "work", "start": "22:00", "end": "06:00"},
            }}]), "branch-revision"),
        )
        connection.commit()
        connection.close()
        result = operations.branch_comparison(root / "vardiya_puantaj.sqlite3", "sube-b", "2026-10")
        self.assertEqual(result["work_hours"], 8)
        reopened = sqlite3.connect(branch_path.as_uri() + "?mode=ro", uri=True)
        try:
            tables = {row[0] for row in reopened.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            self.assertEqual(tables, {"schedule_months"})
        finally:
            reopened.close()
        with self.assertRaises(ValueError):
            operations.branch_comparison(root / "vardiya_puantaj.sqlite3", "..", "2026-10")


if __name__ == "__main__":
    unittest.main()
