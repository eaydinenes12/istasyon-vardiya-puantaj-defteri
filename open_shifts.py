"""Manager-approved open shifts and employee volunteering."""
from __future__ import annotations

import re
import secrets
import json
from html import escape
from datetime import date, datetime, time, timedelta
from typing import Any

import controls
import linked_leave
import planning
import scheduling


_KEY = "open_shift_offers"
_LIMIT = 500
_ID = re.compile(r"[a-f0-9]{24}")


def validate(offers: Any, employee_ids: set[int] | None = None) -> None:
    try:
        if not isinstance(offers, list) or len(offers) > _LIMIT:
            raise ValueError()
        seen = set()
        for item in offers:
            if not isinstance(item, dict) or set(item) != {
                "id", "date", "section", "start", "end", "status", "applicants", "selected",
            }:
                raise ValueError()
            identifier = item["id"]
            day = date.fromisoformat(item["date"])
            if (not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier in seen
                    or day.isoformat() != item["date"] or not isinstance(item["section"], str)
                    or not 1 <= len(item["section"]) <= 80
                    or scheduling._validate_time(item["start"]) != item["start"]
                    or scheduling._validate_time(item["end"]) != item["end"]
                    or item["start"] == item["end"]
                    or item["status"] not in ("open", "approved", "cancelled")
                    or not isinstance(item["applicants"], list) or len(item["applicants"]) > 500):
                raise ValueError()
            applicants = item["applicants"]
            if (any(type(person) is not int or person < 1 for person in applicants)
                    or (employee_ids is not None and any(person not in employee_ids for person in applicants))
                    or len(set(applicants)) != len(applicants)
                    or (item["status"] == "approved"
                        and (type(item["selected"]) is not int or item["selected"] not in applicants))
                    or (item["status"] != "approved" and item["selected"] is not None)):
                raise ValueError()
            seen.add(identifier)
    except (ValueError, TypeError, KeyError):
        raise ValueError("Açık vardiya kayıtları okunamıyor; kayıtlar değiştirilmedi.") from None


def _offers(store) -> list[dict[str, Any]]:
    return validate_connection(store.connection)


def validate_connection(connection) -> list[dict[str, Any]]:
    try:
        row = connection.execute("SELECT payload FROM app_settings WHERE name=?", (_KEY,)).fetchone()
        if row is None:
            raise ValueError()
        offers = json.loads(row[0])
        validate(offers, {row[0] for row in connection.execute("SELECT id FROM employees")})
    except (ValueError, TypeError, KeyError):
        raise ValueError("Açık vardiya kayıtları okunamıyor; kayıtlar değiştirilmedi.") from None
    return offers


def _find(offers: list[dict[str, Any]], identifier: Any) -> dict[str, Any]:
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise ValueError("Açık vardiya seçimi geçersiz.")
    item = next((offer for offer in offers if offer["id"] == identifier), None)
    if item is None:
        raise ValueError("Açık vardiya bulunamadı.")
    return item


def _started(item: dict[str, Any]) -> bool:
    return datetime.combine(date.fromisoformat(item["date"]), time.fromisoformat(item["start"])) <= datetime.now()


def _last_day(item: dict[str, Any]) -> str:
    _, end = scheduling._time_interval(item["date"], item["start"], item["end"])
    return (end - timedelta(microseconds=1)).date().isoformat()


def _locked(store, item: dict[str, Any]) -> bool:
    locked = store.locked_periods()
    return item["date"][:7] in locked or _last_day(item)[:7] in locked


def _check_open(store, item: dict[str, Any]) -> None:
    if item["status"] != "open" or _started(item):
        raise ValueError("Açık vardiya artık başvuruya veya onaya açık değil.")
    store.assert_date_range_unlocked(item["date"], _last_day(item))


def _eligibility(store, item: dict[str, Any], employee_id: int) -> tuple[list[str], list[str]]:
    month = item["date"][:7]
    if item["section"] not in scheduling.section_names():
        return ["Vardiyanın bölümü artık tanımlı değil."], []
    required = [
        rule["skill"] for rule in planning.normalize_skill_requirements(
            store._setting("skill_requirements", [])
        ) if not rule["section"] or rule["section"].casefold() == item["section"].casefold()
    ]
    advisories: list[str] = []
    schedules = linked_leave._schedules_around(store, month)
    reasons = linked_leave._candidate_reasons(
        store, employee_id, item["date"], item["section"], item["start"], item["end"],
        schedules, required, advisories,
    )
    rules = scheduling.normalize_overtime_settings(store.overtime_settings(month))
    interval = linked_leave._shift_interval(item["date"], {"start": item["start"], "end": item["end"]})
    projection = linked_leave._candidate_hour_projection(
        employee_id, interval, schedules, rules["week_start"], rules["weekly_limit_hours"],
    )
    for week in projection["weeks"]:
        if week["limit_assessment"] == "exceeds_configured_limit":
            advisories.append(f"{week['start']} haftasında kayıtlı planla {week['projected_hours']:g} saat; "
                              f"ayarlı sınır {week['configured_limit_hours']:g} saat.")
    entries = store.schedule_month(month)["entries"]
    if (not any(row["employee_id"] == employee_id and row["section"] == item["section"] for row in entries)
            and sum(row["section"] == item["section"] for row in entries) >= scheduling.section_capacity(item["section"])):
        reasons.append("Bu bölümde boş çizelge satırı yok.")
    return reasons, advisories


def mentions_employee(store, employee_id: int) -> bool:
    return any(employee_id in item["applicants"] for item in _offers(store))


def employee_offers(store, employee_id: int) -> list[dict[str, Any]]:
    """Return no other employee identities or applications."""
    result = []
    for item in _offers(store):
        applied = employee_id in item["applicants"]
        if item["status"] == "open" and not _started(item):
            if _locked(store, item):
                if not applied:
                    continue
                result.append({key: item[key] for key in ("id", "date", "section", "start", "end")} | {
                    "status": "locked", "advisories": [],
                })
                continue
            reasons, advisories = _eligibility(store, item, employee_id)
            if reasons:
                if not applied:
                    continue
                status = "ineligible"
            else:
                status = "pending" if applied else "available"
        elif applied:
            advisories = []
            status = ("selected" if item["status"] == "approved" and item["selected"] == employee_id
                      else "not_selected" if item["status"] == "approved"
                      else "cancelled" if item["status"] == "cancelled" else "expired")
        else:
            continue
        result.append({key: item[key] for key in ("id", "date", "section", "start", "end")} | {
            "status": status, "advisories": advisories,
        })
    return result


def employee_markup(store, employee_id: int, form) -> str:
    labels = {
        "available": "Başvuruya açık", "pending": "Başvurunuz yönetici kararını bekliyor",
        "ineligible": "Uygunluk değişti; başvurunuzu geri çekebilirsiniz",
        "locked": "Dönem kilitli; işlem yapılamaz", "selected": "Yönetici atadı; yayınlanan planı kontrol edin",
        "not_selected": "Başka bir personel seçildi", "cancelled": "İptal edildi",
        "expired": "Vardiya tarihi geçti",
    }
    rows = []
    for item in employee_offers(store, employee_id):
        heading = escape(f"{item['date']} · {item['section']} · {item['start']}–{item['end']}")
        details = "".join(f"<li>{escape(text)}</li>" for text in item["advisories"])
        action = ("volunteer" if item["status"] == "available" else
                  "withdraw" if item["status"] in ("pending", "ineligible") else "")
        controls_html = ""
        if action:
            button = "Gönüllü ol" if action == "volunteer" else "Başvuruyu geri çek"
            controls_html = form(
                f'<input type="hidden" name="id" value="{escape(item["id"], quote=True)}">'
                f'<input type="hidden" name="decision" value="{action}"><button>{button}</button>'
            )
        rows.append(f"<li><strong>{heading}</strong><p>{escape(labels[item['status']])}</p>"
                    f"{'<ul>' + details + '</ul>' if details else ''}{controls_html}</li>")
    return ("<p>Yalnız kayıtlı uygunluk kontrollerini geçen açık vardiyalar gösterilir; "
            "başvuru çizelgeyi değiştirmez. Son karar yöneticinindir.</p>"
            f"<ul>{''.join(rows) or '<li>Açık vardiya veya başvurunuz yok.</li>'}</ul>")


def respond(store, employee_id: int, identifier: str, decision: str) -> None:
    """Caller owns the write transaction and revalidates the employee credential."""
    item = _find(offers := _offers(store), identifier)
    _check_open(store, item)
    if decision == "volunteer":
        if employee_id in item["applicants"]:
            raise ValueError("Bu vardiyaya zaten başvurdunuz.")
        if len(item["applicants"]) >= 500:
            raise ValueError("Bu vardiyanın başvuru sınırına ulaşıldı.")
        reasons, _ = _eligibility(store, item, employee_id)
        if reasons:
            raise ValueError("Vardiyaya uygunluk değişti; başvuru kaydedilmedi.")
        item["applicants"].append(employee_id)
    elif decision == "withdraw":
        if employee_id not in item["applicants"]:
            raise ValueError("Geri çekilecek başvuru bulunamadı.")
        item["applicants"].remove(employee_id)
    else:
        raise ValueError("Başvuru işlemi geçersiz.")
    store._write_setting(_KEY, offers)
    store.record_change("schedule.open_shift.response", f"Açık vardiya başvurusu: {item['date']}",
                        {"offer_id": identifier, "employee_id": employee_id, "decision": decision,
                         "previous_status": "none" if decision == "volunteer" else "volunteered",
                         "status": "volunteered" if decision == "volunteer" else "none"})


def manager_offers(store, month: str) -> list[dict[str, Any]]:
    result = []
    names = {person["id"]: person["name"] for person in store.people()}
    for item in _offers(store):
        if item["date"][:7] != month:
            continue
        applicants = []
        for employee_id in item["applicants"]:
            reasons, advisories = ([], [])
            if item["status"] == "open" and not _started(item):
                reasons, advisories = _eligibility(store, item, employee_id)
            applicants.append({"employee_id": employee_id, "name": names.get(employee_id, f"Personel #{employee_id}"),
                               "reasons": reasons, "advisories": advisories})
        display_status = item["status"]
        if display_status == "open":
            display_status = "expired" if _started(item) else "locked" if _locked(store, item) else "open"
        result.append({**item, "applicants": applicants, "display_status": display_status,
                       "accepting": display_status == "open"})
    return result


def _validated_shift(payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict) or set(payload) != {"date", "section", "start", "end"}:
        raise ValueError("Açık vardiya bilgileri geçersiz.")
    try:
        day = date.fromisoformat(payload["date"])
        start = scheduling._validate_time(payload["start"])
        end = scheduling._validate_time(payload["end"])
    except (ValueError, TypeError):
        raise ValueError("Açık vardiya tarihi veya saatleri geçersiz.") from None
    if (day.isoformat() != payload["date"] or not date.today() <= day <= date.today() + timedelta(days=366)
            or datetime.combine(day, time.fromisoformat(start)) <= datetime.now()
            or payload["section"] not in scheduling.section_names() or start == end):
        raise ValueError("Gelecekteki bir yıl için geçerli bölüm ve farklı vardiya saatleri seçin.")
    return {"date": day.isoformat(), "section": payload["section"], "start": start, "end": end}


def candidate_pool(store, payload: Any) -> dict[str, Any]:
    item = _validated_shift(payload)
    store.assert_date_range_unlocked(item["date"], _last_day(item))
    candidates = []
    for person in store.people(active_only=True):
        reasons, advisories = _eligibility(store, item, person["id"])
        candidates.append({
            "employee_id": person["id"], "name": person["name"],
            "eligible": not reasons, "reasons": reasons, "advisories": advisories,
        })
    candidates.sort(key=lambda candidate: (
        not candidate["eligible"], len(candidate["reasons"]), len(candidate["advisories"]),
        candidate["name"].casefold(), candidate["employee_id"],
    ))
    return {
        **item,
        "revision": store.schedule_month(item["date"][:7])["revision"],
        "checked_rules": [
            "Etkin personel ve görev tarihleri",
            "Bölüm için gereken yetkinlikler",
            "Kayıtlı uygunluk kuralları ve tercihler",
            "Onaylı izinler ve devamsızlık",
            "Mevcut vardiya çakışmaları ve tanımlı dinlenme süresi",
            "Kayıtlı haftalık saat toplamı",
            "Bölümdeki boş çizelge satırı",
        ],
        "candidates": candidates,
    }


def create(store, payload: dict[str, Any], authorize=None) -> dict[str, Any]:
    item = _validated_shift(payload)
    day = date.fromisoformat(item["date"])
    if authorize:
        authorize()
    store._backup_before_change()
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        offers = _offers(store)
        if len(offers) >= _LIMIT:
            raise ValueError("Açık vardiya kayıt sınırına ulaşıldı.")
        offer = {"id": secrets.token_hex(12), **item, "status": "open", "applicants": [], "selected": None}
        store.assert_date_range_unlocked(offer["date"], _last_day(offer))
        offers.append(offer)
        store._write_setting(_KEY, offers)
        store.record_change("schedule.open_shift.create", f"Açık vardiya oluşturuldu: {day.isoformat()}",
                            {"offer_id": offer["id"], "date": offer["date"], "section": offer["section"],
                             "start": offer["start"], "end": offer["end"],
                             "previous_status": None, "status": "open"})
    return offer


def cancel(store, identifier: str, authorize=None) -> None:
    if authorize:
        authorize()
    store._backup_before_change()
    store.connection.execute("BEGIN IMMEDIATE")
    with store.connection:
        if authorize:
            authorize()
        offers = _offers(store)
        item = _find(offers, identifier)
        if item["status"] != "open":
            raise ValueError("Yalnız açık vardiya iptal edilebilir.")
        item["status"] = "cancelled"
        store._write_setting(_KEY, offers)
        store.record_change("schedule.open_shift.cancel", f"Açık vardiya iptal edildi: {item['date']}",
                            {"offer_id": identifier, "previous_status": "open", "status": "cancelled"})


def approve(store, identifier: str, employee_id: int, revision: str,
            expected_advisories: list[str], authorize=None) -> str:
    if type(employee_id) is not int or not 1 <= employee_id < 2**53 or not isinstance(revision, str) \
            or not isinstance(expected_advisories, list) \
            or any(not isinstance(value, str) for value in expected_advisories):
        raise ValueError("Açık vardiya onayı geçersiz.")
    offer = _find(_offers(store), identifier)
    month = offer["date"][:7]

    def apply():
        import operations
        if authorize:
            authorize()
        offers = _offers(store)
        item = _find(offers, identifier)
        _check_open(store, item)
        if employee_id not in item["applicants"]:
            raise ValueError("Personelin güncel gönüllü başvurusu yok.")
        reasons, advisories = _eligibility(store, item, employee_id)
        if reasons:
            raise ValueError("Personel artık uygun değil; vardiya atanmadı: " + " ".join(reasons))
        if advisories != expected_advisories:
            raise ValueError("Personel tercih uyarıları değişti; listeyi yenileyin.")
        current = store.schedule_month(month)
        entries = operations._shift_copy(current["entries"])
        target = next((row for row in entries if row["employee_id"] == employee_id
                       and row["section"] == item["section"]), None)
        if target is None:
            target = {"row_id": "open-" + secrets.token_hex(8), "employee_id": employee_id,
                      "section": item["section"], "days": {}}
            entries.append(target)
        if item["date"] in target["days"]:
            raise ValueError("Personelin vardiya hücresi artık boş değil.")
        target["days"][item["date"]] = {"kind": "work", "start": item["start"], "end": item["end"]}
        entries = scheduling.normalize_schedule_entries(month, entries, store.people())
        prepared = linked_leave.prepare_schedule_save(store, month, entries)
        if prepared["conflicts"] or prepared["entries"] != entries:
            raise ValueError("Bağlı izin nedeniyle açık vardiya atanamadı.")
        neighbors = [row for period in scheduling.adjacent_months(month) if period != month
                     for row in store.schedule_month(period)["entries"]]
        controls.assert_no_new_overlaps(current["entries"] + neighbors, entries + neighbors,
                                        {person["id"]: person["name"] for person in store.people()})
        operations.validate_schedule_in_transaction(store, month, entries, before_entries=current["entries"])
        _, blockers = operations._mutual_swap_findings(
            store, month, current, entries, neighbors,
            {person["id"]: person["name"] for person in store.people()},
        )
        if blockers:
            raise ValueError("Açık vardiya atanamadı: " + blockers[0]["message"])
        item["status"] = "approved"
        item["selected"] = employee_id
        store._write_setting(_KEY, offers)
        return entries

    new_revision = store._save_month(
        "schedule_months", month, None, revision, "schedule.open_shift.approve",
        f"Açık vardiya atandı: {offer['date']}",
        {"offer_id": identifier, "employee_id": employee_id, "previous_status": "open", "status": "approved"},
        prepare_payload=apply,
    )
    if not new_revision:
        raise ValueError("Çizelge değişti; başvuru listesini yenileyip tekrar inceleyin.")
    return new_revision
