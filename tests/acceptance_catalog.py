"""Repeatable synthetic acceptance scenarios; not a substitute for real outage testing."""
import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SCENARIOS = {
    "month": [
        "tests.test_calendar_boundaries.CalendarBoundaryTests.test_leap_day_and_new_year_overnights_are_split_without_double_counting",
        "tests.test_operations.OperationsTests.test_emergency_preview_includes_adjacent_month_overnight_shifts",
    ],
    "year": [
        "tests.test_calendar_boundaries.CalendarBoundaryTests.test_midnight_end_at_year_boundary_does_not_add_work_to_next_year",
        "tests.test_calendar_boundaries.CalendarBoundaryTests.test_same_shift_has_one_identical_breakdown_in_each_affected_month",
    ],
    "holiday": [
        "tests.test_calendar_boundaries.CalendarBoundaryTests.test_calendar_and_calculation_agree_at_half_day_boundary",
        "tests.test_acceptance_120_holiday_output.HolidayOutputTests.test_export_marks_holiday_types_without_replacing_numeric_dates",
        "tests.test_acceptance_120_holiday_output.HolidayOutputTests.test_pdf_holiday_markers_remain_distinct_without_calendar_colors",
    ],
    "interruption": [
        "tests.test_workflow_integration.WorkflowIntegrationTests.test_linked_audit_failure_rolls_back_every_month_and_application",
        "tests.test_application.ApplicationTests.test_schedule_scenarios_concurrent_limit_and_transaction_rollback",
        "tests.test_application.ApplicationTests.test_schedule_scenarios_rollback_after_process_termination",
    ],
    "cancellation": [
        "tests.test_application.ApplicationTests.test_desktop_save_dialog_writes_to_selected_path_and_cancellation_does_not_write",
        "tests.test_document_workflows.DocumentWorkflowTests.test_calendar_save_cancellation_does_not_create_export_record",
    ],
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=["all", *SCENARIOS], nargs="?", default="all")
    args = parser.parse_args()
    names = [name for group, tests in SCENARIOS.items()
             if args.scenario in ("all", group) for name in tests]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
