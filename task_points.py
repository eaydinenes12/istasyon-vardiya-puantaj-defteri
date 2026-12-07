"""Vardiya içindeki görev noktaları ve kişi atamaları."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import json
import re
import secrets
from typing import Any

import scheduling


KEY = "task_point_assignments"
OUTAGES_KEY = "task_point_outages"
_ID = re.compile(r"[a-f0-9]{24}")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_MAX_POINTS = 200
_MAX_ASSIGNMENTS = 5000
_MAX_OUTAGES = 5000


def _minutes(value: Any, *, end: bool = False) -> int:
    if end and value == "24:00":
        return 1440
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise ValueError("Saat SS:DD biçiminde olmalıdır; gün sonu için 24:00 kullanın.")
    return int(value[:2]) * 60 + int(value[3:])


def validate(value: Any, employee_ids: set[int] | None = None) -> None:
    try:
        if not isinstance(value, dict) or set(value) != {"points", "assignments"}:
            raise ValueError()
        points, assignments = value["points"], value["assignments"]
        if (not isinstance(points, list) or len(points) > _MAX_POINTS
                or not isinstance(assignments, list) or len(assignments) > _MAX_ASSIGNMENTS):
            raise ValueError()
        point_ids, point_names, ids = set(), set(), set()
        for point in points:
            if not isinstance(point, dict) or set(point) != {"id", "name", "section"}:
                raise ValueError()
            identifier, name, section = point["id"], point["name"], point["section"]
            if (not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier in point_ids
                    or not isinstance(name, str) or not 1 <= len(name) <= 80 or name != " ".join(name.split())
                    or not isinstance(section, str) or not 1 <= len(section) <= 80
                    or (section.casefold(), name.casefold()) in point_names):
                raise ValueError()
            point_ids.add(identifier)
            point_names.add((section.casefold(), name.casefold()))
        active = {}
        for item in assignments:
            if not isinstance(item, dict) or set(item) != {
                "id", "point_id", "employee_id", "date", "start", "end", "status",
            }:
                raise ValueError()
            identifier, person = item["id"], item["employee_id"]
            day = date.fromisoformat(item["date"])
            start, end = _minutes(item["start"]), _minutes(item["end"], end=True)
            if (not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier in ids
                    or item["point_id"] not in point_ids or type(person) is not int or person < 1
                    or (employee_ids is not None and person not in employee_ids)
                    or day.isoformat() != item["date"] or start >= end
                    or item["status"] not in ("assigned", "cancelled")):
                raise ValueError()
            if item["status"] == "assigned":
                active.setdefault((person, item["date"]), []).append((start, end))
            ids.add(identifier)
        for intervals in active.values():
            intervals.sort()
            if any(previous[1] > current[0] for previous, current in zip(intervals, intervals[1:])):
                raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise ValueError("Görev noktası kayıtları okunamıyor; kayıtlar değiştirilmedi.") from None


def validate_connection(connection) -> dict[str, Any]:
    try:
        row = connection.execute("SELECT payload FROM app_settings WHERE name=?", (KEY,)).fetchone()
        if row is None:
            raise ValueError()
        value = json.loads(row[0])
        validate(value, {row[0] for row in connection.execute("SELECT id FROM employees")})
    except (ValueError, TypeError, KeyError):
        raise ValueError("Görev noktası kayıtları okunamıyor; kayıtlar değiştirilmedi.") from None
    return value


def _validate_outages(outages: Any, point_ids: set[str]) -> None:
    try:
        if not isinstance(outages, list) or len(outages) > _MAX_OUTAGES:
            raise ValueError()
        identifiers = set()
        for item in outages:
            if not isinstance(item, dict) or set(item) != {
                "id", "point_id", "date", "start", "end", "reason", "status",
            }:
                raise ValueError()
            day = date.fromisoformat(item["date"])
            start, end = _minutes(item["start"]), _minutes(item["end"], end=True)
            reason = item["reason"]
            if (not isinstance(item["id"], str) or not _ID.fullmatch(item["id"])
                    or item["id"] in identifiers or item["point_id"] not in point_ids
                    or day.isoformat() != item["date"] or start >= end
                    or not isinstance(reason, str) or not 1 <= len(reason) <= 160
                    or reason != " ".join(reason.split())
                    or item["status"] not in ("active", "cancelled")):
                raise ValueError()
            identifiers.add(item["id"])
    except (ValueError, TypeError, KeyError):
        raise ValueError("Ekipman kesintisi kayıtları okunamıyor; kayıtlar değiştirilmedi.") from None


def _outages(store, value: dict[str, Any]) -> list[dict[str, Any]]:
    outages = store._setting(OUTAGES_KEY, [])
    _validate_outages(outages, {point["id"] for point in value["points"]})
    return outages


def _overlapping_outages(outages: list[dict[str, Any]], point_id: str, day_text: str,
                         start: int, end: int) -> list[dict[str, Any]]:
    return [outage for outage in outages
            if outage["status"] == "active" and outage["point_id"] == point_id
            and outage["date"] == day_text
            and _minutes(outage["start"]) < end and start < _minutes(outage["end"], end=True)]


def mentions_employee(store, employee_id: int) -> bool:
    return any(item["employee_id"] == employee_id for item in validate_connection(store.connection)["assignments"])


def _point(value: dict[str, Any], identifier: str) -> dict[str, Any]:
    point = next((item for item in value["points"] if item["id"] == identifier), None)
    if point is None:
        raise ValueError("Görev noktası bulunamadı.")
    return point


def _interval(day: date, start: str, end: str) -> tuple[datetime, datetime]:
    midnight = datetime.combine(day, time.min)
    return midnight + timedelta(minutes=_minutes(start)), midnight + timedelta(minutes=_minutes(end, end=True))


def _within_shift(store, point: dict[str, Any], item: dict[str, Any], entries=None) -> bool:
    day = date.fromisoformat(item["date"])
    start, end = _interval(day, item["start"], item["end"])
    previous = day - timedelta(days=1) if day > date.min else day
    if entries is None:
        entries = [row for period in sorted({previous.strftime("%Y-%m"), day.strftime("%Y-%m")})
                   for row in store.schedule_month(period)["entries"]]
    for row in entries:
        if row["employee_id"] != item["employee_id"] or row["section"] != point["section"]:
            continue
        for selected in (previous, day):
            shift = row["days"].get(selected.isoformat(), {})
            if shift.get("kind") == "work":
                left, right = scheduling._time_interval(selected.isoformat(), shift["start"], shift["end"])
                if left <= start < end <= right:
                    return True
    return False


def _breaks_for_day(store, day_text: str) -> list[tuple[int, int, int]]:
    try:
        days = store._setting("shift_activities", {})
        if not isinstance(days, dict):
            raise ValueError()
        records = days.get(day_text, [])
        if not isinstance(records, list):
            raise ValueError()
        result = []
        for item in records:
            if not isinstance(item, dict) or item.get("kind") not in ("break", "handover"):
                raise ValueError()
            person = item["employee_id"]
            start, end = _minutes(item["start"]), _minutes(item["end"], end=True)
            if type(person) is not int or person < 1 or start >= end:
                raise ValueError()
            if item["kind"] == "break":
                result.append((person, start, end))
        return result
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("Mola veya devir kayıtları okunamıyor; görev kapsaması değerlendirilemedi.") from exc


def _break_conflict(store, item: dict[str, Any]) -> bool:
    start, end = _minutes(item["start"]), _minutes(item["end"], end=True)
    return any(person == item["employee_id"] and left < end and right > start
               for person, left, right in _breaks_for_day(store, item["date"]))


def list_day(store, day_text: str) -> dict[str, Any]:
    day = date.fromisoformat(day_text)
    if day.isoformat() != day_text:
        raise ValueError("Görev noktası tarihi geçersiz.")
    started = not store.connection.in_transaction
    if started:
        store.connection.execute("BEGIN")
    try:
        value = validate_connection(store.connection)
        outages = _outages(store, value)
        people = {person["id"]: person for person in store.people()}
        previous = day - timedelta(days=1) if day > date.min else day
        periods = {previous.strftime("%Y-%m"), day_text[:7]}
        schedules = {period: store.schedule_month(period) for period in periods}
        entries = [row for schedule in schedules.values() for row in schedule["entries"]]
        profiles = store.employee_profiles()
        items = []
        for item in value["assignments"]:
            if item["date"] != day_text:
                continue
            point = _point(value, item["point_id"])
            reasons = []
            if item["status"] == "assigned":
                if not _within_shift(store, point, item, entries):
                    reasons.append("Kayıtlı vardiya değişti; görev aralığını artık kapsamıyor.")
                if _break_conflict(store, item):
                    reasons.append("Kayıtlı mola görev aralığıyla çakışıyor.")
                profile = profiles.get(str(item["employee_id"]), {})
                if (not people[item["employee_id"]]["active"]
                        or not (profile.get("hire_date") or "0001-01-01") <= day_text
                        <= (profile.get("exit_date") or "9999-12-31")):
                    reasons.append("Personelin etkinlik veya çalışma tarihlerini yeniden kontrol edin.")
                for outage in _overlapping_outages(
                        outages, item["point_id"], day_text, _minutes(item["start"]),
                        _minutes(item["end"], end=True)):
                    reasons.append(f"Nokta yönetici bildirimiyle kullanım dışı: {outage['reason']}")
            items.append({**item, "point_name": point["name"], "section": point["section"],
                          "employee_name": people[item["employee_id"]]["name"], "reasons": reasons})
        revisions = {period: schedule["revision"] for period, schedule in schedules.items()}
        return {"date": day_text, "points": value["points"], "items": items, "people": list(people.values()),
                "sections": scheduling.section_names(), "revisions": revisions,
                "outages": [{**item, "point_name": _point(value, item["point_id"])["name"]}
                           for item in outages if item["date"] == day_text],
                "locked": day_text[:7] in store.locked_periods()}
    finally:
        if started and store.connection.in_transaction:
            store.connection.rollback()


def preview_equipment_outage(store, day_text: str, point_id: str, start_text: str, end_text: str) -> dict[str, Any]:
    start, end = _minutes(start_text), _minutes(end_text, end=True)
    if start >= end:
        raise ValueError("Arıza önizlemesinin bitişi başlangıçtan sonra olmalıdır.")
    data = list_day(store, day_text)
    point = _point(data, point_id)

    def clock(minutes: int) -> str:
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    affected = []
    for item in data["items"]:
        if item["status"] != "assigned" or item["point_id"] != point_id:
            continue
        left, right = _minutes(item["start"]), _minutes(item["end"], end=True)
        if left < end and start < right:
            affected.append({
                "employee_name": item["employee_name"],
                "start": clock(max(start, left)), "end": clock(min(end, right)),
                "reasons": item["reasons"],
            })
    affected.sort(key=lambda item: (item["start"], item["end"], item["employee_name"].casefold()))
    return {"date": day_text, "point": point, "start": start_text, "end": end_text,
            "affected": affected, "revisions": data["revisions"]}


def _backup_before_mutation(store, authorize) -> None:
    if authorize:
        authorize()
    store._backup_before_change()


def create_equipment_outage(store, payload: dict[str, Any], authorize=None) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != {"date", "point_id", "start", "end", "reason"}:
        raise ValueError("Ekipman kesintisi kaydı geçersiz.")
    try:
        day = date.fromisoformat(payload["date"])
        start, end = _minutes(payload["start"]), _minutes(payload["end"], end=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Ekipman kesintisi tarihi veya saatleri geçersiz.") from exc
    reason = payload["reason"]
    if (day.isoformat() != payload["date"] or start >= end or not isinstance(reason, str)
            or not 1 <= len(" ".join(reason.split())) <= 160):
        raise ValueError("Ekipman kesintisi bilgileri geçersiz.")
    reason = " ".join(reason.split())
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        store.assert_periods_unlocked([day.strftime("%Y-%m")])
        value = validate_connection(store.connection)
        point = _point(value, payload["point_id"])
        outages = _outages(store, value)
        if len(outages) >= _MAX_OUTAGES:
            raise ValueError("Ekipman kesintisi geçmişi sınırına ulaşıldı.")
        if _overlapping_outages(outages, point["id"], payload["date"], start, end):
            raise ValueError("Bu görev noktası için seçilen aralıkta etkin kesinti zaten var.")
        item = {"id": secrets.token_hex(12), "point_id": point["id"], "date": payload["date"],
                "start": payload["start"], "end": payload["end"], "reason": reason, "status": "active"}
        outages.append(item)
        _validate_outages(outages, {entry["id"] for entry in value["points"]})
        store._write_setting(OUTAGES_KEY, outages)
        affected = preview_equipment_outage(
            store, payload["date"], point["id"], payload["start"], payload["end"],
        )["affected"]
        store.record_change(
            "schedule.task_point.equipment_outage",
            f"Ekipman kesintisi kaydedildi: {point['name']}",
            {"outage_id": item["id"], "point_id": point["id"], "date": item["date"],
             "start": item["start"], "end": item["end"], "reason": reason,
             "previous_status": None, "status": "active"},
        )
        return {"item": item, "affected": affected}


def cancel_equipment_outage(store, identifier: Any, day_text: Any, authorize=None) -> None:
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or not isinstance(day_text, str):
        raise ValueError("Ekipman kesintisi seçimi geçersiz.")
    try:
        day = date.fromisoformat(day_text)
    except ValueError as exc:
        raise ValueError("Ekipman kesintisi tarihi geçersiz.") from exc
    if day.isoformat() != day_text:
        raise ValueError("Ekipman kesintisi tarihi geçersiz.")
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        store.assert_periods_unlocked([day_text[:7]])
        value = validate_connection(store.connection)
        outages = _outages(store, value)
        item = next((entry for entry in outages if entry["id"] == identifier
                     and entry["date"] == day_text and entry["status"] == "active"), None)
        if item is None:
            raise ValueError("Etkin ekipman kesintisi bulunamadı.")
        item["status"] = "cancelled"
        store._write_setting(OUTAGES_KEY, outages)
        store.record_change(
            "schedule.task_point.equipment_outage_cancel",
            f"Ekipman kesintisi kaldırıldı: {day_text}",
            {"outage_id": item["id"], "point_id": item["point_id"], "date": day_text,
             "start": item["start"], "end": item["end"],
             "previous_status": "active", "status": "cancelled"},
        )


def preview_coverage(store, day_text: str, point_id: str, start_text: str, end_text: str) -> dict[str, Any]:
    try:
        day = date.fromisoformat(day_text)
        start, end = _minutes(start_text), _minutes(end_text, end=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Kapsama önizlemesi tarihi veya saatleri geçersiz.") from exc
    if day.isoformat() != day_text or start >= end:
        raise ValueError("Kapsama önizlemesinin bitişi başlangıçtan sonra olmalıdır.")
    started = not store.connection.in_transaction
    if started:
        store.connection.execute("BEGIN")
    try:
        value = validate_connection(store.connection)
        point = _point(value, point_id)
        previous = day - timedelta(days=1) if day > date.min else day
        periods = {previous.strftime("%Y-%m"), day_text[:7]}
        schedules = {period: store.schedule_month(period) for period in periods}
        entries = [row for schedule in schedules.values() for row in schedule["entries"]]
        people = {person["id"]: person for person in store.people()}
        profiles = store.employee_profiles()
        assignments = []
        for item in value["assignments"]:
            if item["status"] != "assigned" or item["point_id"] != point_id or item["date"] != day_text:
                continue
            left, right = _minutes(item["start"]), _minutes(item["end"], end=True)
            profile = profiles.get(str(item["employee_id"]), {})
            if (left < end and right > start and people[item["employee_id"]]["active"]
                    and (profile.get("hire_date") or "0001-01-01") <= day_text
                    <= (profile.get("exit_date") or "9999-12-31")
                    and _within_shift(store, point, item, entries)):
                assignments.append((item["employee_id"], left, right))
        breaks = _breaks_for_day(store, day_text)
        boundaries = {start, end}
        for _, left, right in assignments + breaks:
            if left < end and right > start:
                boundaries.update((max(start, left), min(end, right)))
        def clock(minutes):
            return f"{minutes // 60:02d}:{minutes % 60:02d}"
        rows = []
        boundaries = sorted(boundaries)
        for left, right in zip(boundaries, boundaries[1:]):
            scheduled = {person for person, a, b in assignments if a < right and b > left}
            on_break = {person for person, a, b in breaks if a < right and b > left}
            available = scheduled - on_break
            status = "covered" if available else "break_gap" if scheduled else "existing_gap"
            row = {"start": clock(left), "end": clock(right), "scheduled": len(scheduled),
                   "on_break": len(scheduled & on_break), "available": len(available), "status": status}
            if rows and rows[-1]["end"] == row["start"] and all(
                    rows[-1][key] == row[key] for key in ("scheduled", "on_break", "available", "status")):
                rows[-1]["end"] = row["end"]
            else:
                rows.append(row)
        return {"date": day_text, "point": point, "start": start_text, "end": end_text,
                "rows": rows, "revisions": {period: schedule["revision"] for period, schedule in schedules.items()}}
    finally:
        if started and store.connection.in_transaction:
            store.connection.rollback()


def preview_rotation(store, day_text: str, first_id: str, second_id: str,
                     start_text: str, switch_text: str, end_text: str,
                     first_skill: str, second_skill: str) -> dict[str, Any]:
    try:
        day = date.fromisoformat(day_text)
        start, switch, end = _minutes(start_text), _minutes(switch_text), _minutes(end_text, end=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Rotasyon tarihi veya saatleri geçersiz.") from exc
    if day.isoformat() != day_text or not start < switch < end:
        raise ValueError("Rotasyon saatleri başlangıç, geçiş ve bitiş sırasıyla artmalıdır.")
    if not isinstance(first_skill, str) or not isinstance(second_skill, str):
        raise ValueError("Yetkinlik adları geçersiz.")
    skills = [" ".join(value.split()) for value in (first_skill, second_skill)]
    if any(len(value) > 60 for value in skills):
        raise ValueError("Yetkinlik adı en fazla 60 karakter olmalıdır.")
    if first_id == second_id:
        raise ValueError("Rotasyon için iki farklı görev noktası seçin.")
    started = not store.connection.in_transaction
    if started:
        store.connection.execute("BEGIN")
    try:
        value = validate_connection(store.connection)
        outages = _outages(store, value)
        points = [_point(value, first_id), _point(value, second_id)]
        if any(point["section"] not in scheduling.section_names() for point in points):
            raise ValueError("Görev noktalarından birinin bölümü artık tanımlı değil.")
        previous = day - timedelta(days=1) if day > date.min else day
        periods = {previous.strftime("%Y-%m"), day.strftime("%Y-%m")}
        schedules = {period: store.schedule_month(period) for period in periods}
        entries = [row for schedule in schedules.values() for row in schedule["entries"]]
        profiles = store._setting("employee_profiles", {})
        if not isinstance(profiles, dict):
            raise ValueError("Personel kartları okunamıyor; rotasyon önizlemesi yapılamadı.")
        breaks = _breaks_for_day(store, day_text)
        people = store.people()
        result = []
        for person in people:
            profile = profiles.get(str(person["id"]), {})
            try:
                if not isinstance(profile, dict):
                    raise ValueError()
                hire_value, exit_value = profile.get("hire_date", ""), profile.get("exit_date", "")
                if not all(value is None or isinstance(value, str) for value in (hire_value, exit_value)):
                    raise ValueError()
                hire = date.fromisoformat(hire_value) if hire_value else date.min
                exit_day = date.fromisoformat(exit_value) if exit_value else date.max
                if hire > exit_day:
                    raise ValueError()
                registered_skills = profile.get("skills", [])
                if not isinstance(registered_skills, list) or any(not isinstance(skill, str) for skill in registered_skills):
                    raise ValueError()
            except (TypeError, ValueError):
                raise ValueError("Personel tarihleri veya yetkinlikleri okunamıyor; rotasyon önizlemesi yapılamadı.") from None
            base_reasons = []
            if not person["active"] or not hire <= day <= exit_day:
                base_reasons.append("Personel görev günü için etkin değil.")
            known_skills = {skill.casefold() for skill in registered_skills}
            segments = []
            for point, skill, left_text, right_text, (segment_start, segment_end) in zip(
                    points, skills, (start_text, switch_text), (switch_text, end_text),
                    ((start, switch), (switch, end))):
                reasons = list(base_reasons)
                if any(owner == person["id"] and left < segment_end and segment_start < right
                       for owner, left, right in breaks):
                    reasons.append("Bu aralık kayıtlı molayla çakışıyor.")
                if any(item["status"] == "assigned" and item["date"] == day_text
                       and item["employee_id"] == person["id"]
                       and _minutes(item["start"]) < segment_end
                       and segment_start < _minutes(item["end"], end=True)
                       for item in value["assignments"]):
                    reasons.append("Bu aralıkta kayıtlı görev var.")
                if _overlapping_outages(outages, point["id"], day_text, segment_start, segment_end):
                    reasons.append(f"{point['name']}: yönetici bildirimiyle kullanım dışı.")
                if skill and skill.casefold() not in known_skills:
                    reasons.append(f"{point['name']}: “{skill}” yetkinliği kayıtlı değil.")
                if not _within_shift(store, point, {"date": day_text, "start": left_text, "end": right_text,
                                                   "employee_id": person["id"]}, entries):
                    reasons.append(f"{point['name']}: bu aralıkta uygun bölümde kayıtlı vardiya yok.")
                segments.append({
                    "point_id": point["id"], "point_name": point["name"],
                    "start": left_text, "end": right_text,
                    "eligible": not reasons, "reasons": reasons,
                })
            eligible = all(segment["eligible"] for segment in segments)
            reasons = list(dict.fromkeys(
                reason for segment in segments for reason in segment["reasons"]
            ))
            result.append({"employee_id": person["id"], "name": person["name"],
                           "eligible": eligible, "reasons": reasons, "segments": segments,
                           "rotation": [
                               {"point_id": segment["point_id"], "point_name": segment["point_name"],
                                "start": segment["start"], "end": segment["end"]}
                               for segment in segments
                           ] if eligible else None})
        return {"date": day_text, "points": points, "candidates": result,
                "revisions": {period: schedule["revision"] for period, schedule in schedules.items()}}
    finally:
        if started and store.connection.in_transaction:
            store.connection.rollback()


def coverage_for_break(store, day_text: str, item: dict[str, Any]) -> dict[str, dict[str, Any]]:
    start, end = _minutes(item["start"]), _minutes(item["end"], end=True)
    points = {
        assignment["point_id"] for assignment in validate_connection(store.connection)["assignments"]
        if assignment["status"] == "assigned" and assignment["date"] == day_text
        and assignment["employee_id"] == item["employee_id"]
        and _minutes(assignment["start"]) < end and _minutes(assignment["end"], end=True) > start
    }
    return {point_id: preview_coverage(store, day_text, point_id, item["start"], item["end"])
            for point_id in points}


def new_break_coverage_gap(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> bool:
    for point_id, report in before.items():
        for old in report["rows"]:
            if old["status"] != "covered":
                continue
            for new in after[point_id]["rows"]:
                if (new["status"] == "break_gap"
                        and _minutes(old["start"]) < _minutes(new["end"], end=True)
                        and _minutes(new["start"]) < _minutes(old["end"], end=True)):
                    return True
    return False


def create_point(store, name: Any, section: Any, authorize=None) -> dict[str, Any]:
    if not isinstance(name, str) or not 1 <= len(name := " ".join(name.split())) <= 80:
        raise ValueError("Görev noktası adı en fazla 80 karakter olmalıdır.")
    if not isinstance(section, str) or section not in scheduling.section_names():
        raise ValueError("Görev noktası bölümü geçersiz.")
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        value = validate_connection(store.connection)
        if len(value["points"]) >= _MAX_POINTS:
            raise ValueError("Görev noktası sınırına ulaşıldı.")
        if any(point["section"].casefold() == section.casefold() and point["name"].casefold() == name.casefold()
               for point in value["points"]):
            raise ValueError("Bu bölümde aynı adlı görev noktası var.")
        point = {"id": secrets.token_hex(12), "name": name, "section": section}
        value["points"].append(point)
        store._write_setting(KEY, value)
        store.record_change("schedule.task_point.create", f"Görev noktası oluşturuldu: {name}",
                            {"point_id": point["id"], "section": section})
        return point


def remove_unused_point(store, identifier: Any, authorize=None) -> None:
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise ValueError("Görev noktası seçimi geçersiz.")
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        value = validate_connection(store.connection)
        point = _point(value, identifier)
        if any(item["point_id"] == identifier for item in value["assignments"]):
            raise ValueError("Atama geçmişi bulunan görev noktası silinemez.")
        if any(item["point_id"] == identifier for item in _outages(store, value)):
            raise ValueError("Ekipman kesintisi geçmişi bulunan görev noktası silinemez.")
        value["points"].remove(point)
        store._write_setting(KEY, value)
        store.record_change("schedule.task_point.remove", f"Boş görev noktası silindi: {point['name']}",
                            {"point_id": identifier, "section": point["section"]})


def _append_assignment(store, value: dict[str, Any], payload: dict[str, Any], day: date) -> dict[str, Any]:
    point = _point(value, payload["point_id"])
    if point["section"] not in scheduling.section_names():
        raise ValueError("Görev noktasının bölümü artık tanımlı değil.")
    if not any(person["id"] == payload["employee_id"] and person["active"] for person in store.people()):
        raise ValueError("Etkin personel seçin.")
    profile = store.employee_profile(payload["employee_id"])
    if not (profile.get("hire_date") or "0001-01-01") <= day.isoformat() <= (profile.get("exit_date") or "9999-12-31"):
        raise ValueError("Personel görev günü için etkin değil.")
    start, end = _minutes(payload["start"]), _minutes(payload["end"], end=True)
    item = {key: payload[key] for key in ("point_id", "employee_id", "date", "start", "end")}
    item.update({"id": secrets.token_hex(12), "status": "assigned"})
    if len(value["assignments"]) >= _MAX_ASSIGNMENTS:
        raise ValueError("Görev atama sınırına ulaşıldı.")
    if not _within_shift(store, point, item):
        raise ValueError("Görev, personelin bu bölümdeki kayıtlı vardiyası içinde olmalıdır.")
    if _break_conflict(store, item):
        raise ValueError("Görev aralığı personelin kayıtlı molasıyla çakışıyor.")
    if _overlapping_outages(_outages(store, value), point["id"], item["date"], start, end):
        raise ValueError("Görev noktası bu aralıkta yönetici bildirimiyle kullanım dışı.")
    if any(other["status"] == "assigned" and other["employee_id"] == item["employee_id"]
           and other["date"] == item["date"] and _minutes(other["start"]) < end
           and _minutes(other["end"], end=True) > start for other in value["assignments"]):
        raise ValueError("Personelin bu saatlerde başka bir görev noktası ataması var.")
    value["assignments"].append(item)
    return item


def assign(store, payload: dict[str, Any], authorize=None) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != {"point_id", "employee_id", "date", "start", "end", "revisions"}:
        raise ValueError("Görev ataması geçersiz.")
    try:
        day = date.fromisoformat(payload["date"])
        start, end = _minutes(payload["start"]), _minutes(payload["end"], end=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Görev ataması tarihi veya saatleri geçersiz.") from exc
    if (day.isoformat() != payload["date"] or start >= end or type(payload["employee_id"]) is not int
            or not 1 <= payload["employee_id"] < 2**53 or not isinstance(payload["revisions"], dict)):
        raise ValueError("Görev ataması bilgileri geçersiz.")
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        store.assert_periods_unlocked([day.strftime("%Y-%m")])
        previous = day - timedelta(days=1) if day > date.min else day
        periods = {day.strftime("%Y-%m"), previous.strftime("%Y-%m")}
        revisions = {period: store.schedule_month(period)["revision"] for period in periods}
        if revisions != payload["revisions"]:
            raise ValueError("Vardiya çizelgesi değişti; listeyi yenileyin.")
        value = validate_connection(store.connection)
        item = _append_assignment(store, value, payload, day)
        validate(value, {person["id"] for person in store.people()})
        store._write_setting(KEY, value)
        store.record_change("schedule.task_point.assign", f"Görev noktası ataması: {day.isoformat()}",
                            {"assignment_id": item["id"], "point_id": item["point_id"],
                             "employee_id": item["employee_id"], "date": item["date"],
                             "start": item["start"], "end": item["end"],
                             "previous_status": None, "status": "assigned"})
        return item


def assign_rotation(store, payload: dict[str, Any], authorize=None) -> list[dict[str, Any]]:
    fields = {
        "date", "first_id", "second_id", "employee_id", "start", "switch", "end",
        "first_skill", "second_skill", "revisions",
    }
    if not isinstance(payload, dict) or set(payload) != fields:
        raise ValueError("Rotasyon ataması geçersiz.")
    try:
        day = date.fromisoformat(payload["date"])
        start, switch, end = (
            _minutes(payload["start"]), _minutes(payload["switch"]), _minutes(payload["end"], end=True)
        )
    except (ValueError, TypeError) as exc:
        raise ValueError("Rotasyon tarihi veya saatleri geçersiz.") from exc
    if (day.isoformat() != payload["date"] or not start < switch < end
            or type(payload["employee_id"]) is not int or not 1 <= payload["employee_id"] < 2**53
            or not isinstance(payload["revisions"], dict)):
        raise ValueError("Rotasyon ataması bilgileri geçersiz.")
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        store.assert_periods_unlocked([day.strftime("%Y-%m")])
        preview = preview_rotation(
            store, payload["date"], payload["first_id"], payload["second_id"],
            payload["start"], payload["switch"], payload["end"],
            payload["first_skill"], payload["second_skill"],
        )
        if preview["revisions"] != payload["revisions"]:
            raise ValueError("Vardiya çizelgesi değişti; rotasyon önizlemesini yenileyin.")
        candidate = next((item for item in preview["candidates"]
                          if item["employee_id"] == payload["employee_id"] and item["eligible"]), None)
        if candidate is None:
            raise ValueError("Personel artık iki rotasyon aralığına da uygun değil; önizlemeyi yenileyin.")
        value = validate_connection(store.connection)
        assignments = []
        for segment in candidate["rotation"]:
            assignments.append(_append_assignment(store, value, {
                "point_id": segment["point_id"], "employee_id": payload["employee_id"],
                "date": payload["date"], "start": segment["start"], "end": segment["end"],
            }, day))
        validate(value, {person["id"] for person in store.people()})
        store._write_setting(KEY, value)
        store.record_change(
            "schedule.task_point.rotation_assign",
            f"Görev noktası rotasyonu atandı: {day.isoformat()}",
            {"assignment_ids": [item["id"] for item in assignments],
             "point_ids": [item["point_id"] for item in assignments],
             "employee_id": payload["employee_id"],
             "segments": [{key: item[key] for key in ("id", "point_id", "date", "start", "end")}
                          for item in assignments]},
        )
        return assignments


def cancel(store, identifier: Any, day_text: Any, authorize=None) -> None:
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or not isinstance(day_text, str):
        raise ValueError("Görev ataması seçimi geçersiz.")
    try:
        day = date.fromisoformat(day_text)
    except ValueError as exc:
        raise ValueError("Görev ataması tarihi geçersiz.") from exc
    if day.isoformat() != day_text:
        raise ValueError("Görev ataması tarihi geçersiz.")
    _backup_before_mutation(store, authorize)
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        store.assert_periods_unlocked([day_text[:7]])
        value = validate_connection(store.connection)
        item = next((entry for entry in value["assignments"] if entry["id"] == identifier
                     and entry["date"] == day_text), None)
        if item is None or item["status"] != "assigned":
            raise ValueError("İptal edilecek görev ataması bulunamadı.")
        item["status"] = "cancelled"
        store._write_setting(KEY, value)
        store.record_change("schedule.task_point.cancel", f"Görev noktası ataması iptal edildi: {day_text}",
                            {"assignment_id": item["id"], "point_id": item["point_id"],
                             "employee_id": item["employee_id"], "date": item["date"],
                             "start": item["start"], "end": item["end"],
                             "previous_status": "assigned", "status": "cancelled"})
