"""Shared desktop and mobile attendance calculation, without an HTTP adapter."""
import calendar
from datetime import date, timedelta

import scheduling


def staff_for(store, month, entries, month_data, people=None, profiles=None):
    people = store.people() if people is None else people
    profiles = store.employee_profiles() if profiles is None else profiles
    by_id = {person["id"]: person for person in people}
    year, month_number = map(int, month.split("-"))
    first = date(year, month_number, 1)
    last = date(year, month_number, calendar.monthrange(year, month_number)[1])
    before_first = (first - timedelta(days=1)).isoformat()
    roster = month_data.get("roster") or {}
    removed = set(roster.get("removed") or [])
    added = [item for item in roster.get("added") or [] if item in by_id]
    order = {item: index for index, item in enumerate(roster.get("order") or [])}
    scheduled: dict[int, tuple] = {}

    def mark(entry):
        employee_id = int(entry["employee_id"])
        key = (scheduling._section_sort_key(str(entry.get("section", ""))), int(entry.get("slot") or 99))
        scheduled[employee_id] = min(scheduled.get(employee_id, key), key)

    for entry in store.schedule_month(month)["entries"]:
        days = entry.get("days") or {}
        if (not days and entry.get("weeks") != []) or any(day[:7] == month for day in days):
            mark(entry)
    for entry in entries:
        for day, item in (entry.get("days") or {}).items():
            overnight = (day == before_first and item.get("kind") == "work"
                         and str(item.get("end", "")) < str(item.get("start", "")))
            if day[:7] == month or overnight:
                mark(entry)
                break
    records = {int(person_id) for values in (month_data.get("overrides") or {}).values()
               if isinstance(values, dict) for person_id in values}
    records.update(int(person_id) for person_id in (month_data.get("deductions") or {}))
    records.update(int(person_id) for person_id in (month_data.get("overtime") or {}))

    def employed(profile):
        hire, leave = profile.get("hire_date") or "", profile.get("exit_date") or ""
        return not (hire and hire > last.isoformat()) and not (leave and leave < first.isoformat())

    groups: dict[int, tuple] = {}
    for employee_id, key in scheduled.items():
        groups[employee_id] = (1, *key)
    for person in people:
        profile = profiles.get(str(person["id"]), {})
        if ((person["active"] or profile.get("exit_date")) and profile.get("staff_type") == "nonshift" and employed(profile)
                and person["id"] not in groups):
            groups[person["id"]] = (2, 0, 0)
    for employee_id in added:
        if by_id[employee_id]["active"] or employee_id in records:
            groups.setdefault(employee_id, (3, 0, 0))
    for employee_id in records:
        groups.setdefault(employee_id, (4, 0, 0))
    staff = []
    for employee_id, group in groups.items():
        person = by_id.get(employee_id)
        if person is None or (employee_id in removed and employee_id not in scheduled):
            continue
        item = {"id": employee_id, "name": person["name"], "active": person["active"]}
        profile = profiles.get(str(employee_id), {})
        item["hire_date"] = profile.get("hire_date") or ""
        item["exit_date"] = profile.get("exit_date") or ""
        if profile.get("daily_limit_hours"):
            item["daily_limit_hours"] = profile["daily_limit_hours"]
        if profile.get("break_exempt"):
            item["break_exempt"] = True
        if profile.get("staff_type") == "nonshift":
            item["fixed_pattern"] = list(profile.get("fixed_pattern") or scheduling.DEFAULT_FIXED_PATTERN)
            item["fixed_pattern_exceptions"] = list(profile.get("fixed_pattern_exceptions") or [])
            item["fixed_pattern_changes"] = list(profile.get("fixed_pattern_changes") or [])
            item["fixed_start"] = profile.get("fixed_start") or "08:00"
            item["fixed_end"] = profile.get("fixed_end") or "16:00"
        item["_key"] = (order.get(employee_id, len(order)), *group, person["name"].casefold(), employee_id)
        staff.append(item)
    staff.sort(key=lambda item: item["_key"])
    labels = {1: "schedule", 2: "nonshift", 3: "added", 4: "records"}
    month_data["sources"] = {
        str(employee_id): labels[group[0]] for employee_id, group in groups.items()
    }
    for index, item in enumerate(staff):
        item.pop("_key")
        item["sort"] = index
    return staff


def calculate(store, month, entries=None, people=None, profiles=None, settings=None):
    if entries is None:
        entries = [
            entry for period in scheduling.adjacent_months(month)
            for entry in store.schedule_month(period)["entries"]
        ]
    month_data = store.attendance_month(month)
    staff = staff_for(store, month, entries, month_data, people, profiles)
    attendance = scheduling.calculate_attendance(
        month, entries, month_data["overrides"], staff, month_data["deductions"],
        store.overtime_settings(month) if settings is None else settings, month_data["overtime"],
    )
    for row in attendance["rows"]:
        source = month_data.get("overtime_sources", {}).get(str(row["employee_id"]))
        row["overtime_monthly_review"] = bool(
            row["overtime_monthly_manual"] and source
            and source != store.attendance_overtime_source(month, row["employee_id"])
        )
    return attendance, entries, month_data
