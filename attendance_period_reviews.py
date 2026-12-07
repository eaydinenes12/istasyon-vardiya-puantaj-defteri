from __future__ import annotations

import math
import json
import re
import secrets
from datetime import datetime, timezone

import operations
import scheduling


SETTING = "attendance_period_reviews"
MAX_PUBLICATIONS = 120


def _now():
    return datetime.now(timezone.utc).isoformat()


def validate(records):
    try:
        if not isinstance(records, list) or len(records) > MAX_PUBLICATIONS:
            raise ValueError()
        ids = set()
        for item in records:
            if (not isinstance(item, dict)
                    or set(item) != {"id", "month", "attendance_revision", "fingerprint",
                                     "published_at", "actor", "people"}
                    or not isinstance(item["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", item["id"])
                    or item["id"] in ids or scheduling.validate_month(item["month"]) != item["month"]
                    or not isinstance(item["attendance_revision"], str)
                    or len(item["attendance_revision"]) > 64
                    or not isinstance(item["fingerprint"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", item["fingerprint"])
                    or not isinstance(item["published_at"], str)
                    or not isinstance(item["actor"], str) or not isinstance(item["people"], list)
                    or not item["people"]):
                raise ValueError()
            datetime.fromisoformat(item["published_at"])
            ids.add(item["id"])
            people = set()
            month_days = {day.isoformat() for day in scheduling.month_dates(item["month"])}
            for person in item["people"]:
                if (not isinstance(person, dict)
                        or set(person) != {"id", "name", "codes", "planned_hours", "overtime_hours",
                                           "response", "decision"}
                        or type(person["id"]) is not int or person["id"] < 1 or person["id"] in people
                        or not isinstance(person["name"], str) or not person["name"]
                        or not isinstance(person["codes"], dict)
                        or any(day not in month_days
                               or not isinstance(code, str) or len(code) > 80
                               for day, code in person["codes"].items())
                        or any(type(person[key]) not in (int, float) or not math.isfinite(person[key])
                               for key in ("planned_hours", "overtime_hours"))):
                    raise ValueError()
                people.add(person["id"])
                response, decision = person["response"], person["decision"]
                if response is not None:
                    if (not isinstance(response, dict) or set(response) != {"kind", "reason", "at"}
                            or response["kind"] not in ("confirm", "object")
                            or not isinstance(response["reason"], str)
                            or len(response["reason"]) > 500
                            or (response["kind"] == "confirm" and response["reason"])
                            or (response["kind"] == "object" and len(response["reason"].strip()) < 3)
                            or not isinstance(response["at"], str)):
                        raise ValueError()
                    datetime.fromisoformat(response["at"])
                if decision is not None:
                    if (response is None or not isinstance(decision, dict)
                            or set(decision) != {"kind", "note", "at", "actor"}
                            or decision["kind"] not in ("accepted", "rejected")
                            or not isinstance(decision["note"], str)
                            or not 3 <= len(decision["note"].strip()) <= 500
                            or not isinstance(decision["at"], str) or not isinstance(decision["actor"], str)):
                        raise ValueError()
                    datetime.fromisoformat(decision["at"])
            source = {"month": item["month"], "attendance_revision": item["attendance_revision"],
                      "people": [{key: value for key, value in person.items()
                                  if key not in {"response", "decision"}} for person in item["people"]]}
            if operations._fingerprint(source) != item["fingerprint"]:
                raise ValueError()
        return records
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError("Puantaj dönem teyitleri okunamıyor; kayıtlar değiştirilmedi.") from None


def publications(store):
    try:
        value = store._setting(SETTING, [])
    except json.JSONDecodeError:
        raise ValueError("Puantaj dönem teyitleri okunamıyor; kayıtlar değiştirilmedi.") from None
    return validate(value)


def preview(handler, store, month):
    month = scheduling.validate_month(month)
    if not hasattr(handler, "_attendance_for"):
        from server import ScheduleRequestHandler
        handler = object.__new__(ScheduleRequestHandler)
    attendance, _, saved = handler._attendance_for(store, month)
    people = [{"id": row["employee_id"], "name": row["name"], "codes": row["codes"],
               "planned_hours": row["worked_hours"], "overtime_hours": row["overtime_hours"]}
              for row in attendance["rows"]]
    if not people:
        raise ValueError("Bu dönem için puantaj personeli bulunamadı.")
    source = {"month": month, "attendance_revision": saved["revision"], "people": people}
    return {**source, "fingerprint": operations._fingerprint(source)}


def _require_write(store):
    if not store.connection.in_transaction:
        raise RuntimeError("Puantaj teyidi için yazma işlemi gereklidir.")


def publish(handler, store, payload):
    _require_write(store)
    if (not isinstance(payload, dict) or set(payload) != {"month", "fingerprint"}
            or not isinstance(payload["fingerprint"], str)):
        raise ValueError("Yayın bilgisi geçersiz.")
    source = preview(handler, store, payload["month"])
    if source["fingerprint"] != payload["fingerprint"]:
        raise ValueError("Puantaj önizlemeden sonra değişti; yeniden inceleyin.")
    records = publications(store)
    if len(records) >= MAX_PUBLICATIONS:
        raise ValueError("Puantaj teyit yayını sınırına ulaşıldı; kayıtlar değiştirilmedi.")
    latest = next((item for item in reversed(records) if item["month"] == source["month"]), None)
    if latest and latest["fingerprint"] == source["fingerprint"]:
        raise ValueError("Bu puantaj sürümü zaten yayımlanmış.")
    item = {"id": secrets.token_hex(16), "month": source["month"],
            "attendance_revision": source["attendance_revision"], "fingerprint": source["fingerprint"],
            "published_at": _now(), "actor": store.actor or store.user_name(),
            "people": [{**row, "response": None, "decision": None} for row in source["people"]]}
    validate([item])
    records.append(item)
    store._write_setting(SETTING, records)
    store.record_change("attendance.period_review.publish", "Puantaj teyidi için dönem yayımlandı",
                        {"id": item["id"], "month": item["month"], "people": len(item["people"])})
    return {"id": item["id"], "month": item["month"], "people": len(item["people"])}


def employee_publications(store, employee_id):
    latest = {}
    for item in publications(store):
        latest[item["month"]] = item
    result = []
    for item in latest.values():
        person = next((person for person in item["people"] if person["id"] == employee_id), None)
        if person is not None:
            result.append({"id": item["id"], "month": item["month"],
                           "published_at": item["published_at"], "person": person})
    return sorted(result, key=lambda item: item["month"], reverse=True)[:12]


def _find(records, identifier, employee_id, *, latest):
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise ValueError("Puantaj yayın kimliği geçersiz.")
    index = next((i for i, item in enumerate(records) if item["id"] == identifier), None)
    if index is None:
        raise ValueError("Puantaj yayını bulunamadı.")
    item = records[index]
    if latest and any(other["month"] == item["month"] for other in records[index + 1:]):
        raise ValueError("Daha yeni puantaj sürümü yayımlandı; sayfayı yenileyin.")
    person = next((person for person in item["people"] if person["id"] == employee_id), None)
    if person is None:
        raise ValueError("Bu yayında personel kaydı bulunamadı.")
    return item, person


def respond(handler, store, employee_id, payload):
    _require_write(store)
    if (not isinstance(payload, dict) or set(payload) != {"id", "kind", "reason"}
            or payload["kind"] not in ("confirm", "object") or not isinstance(payload["reason"], str)
            or len(payload["reason"]) > 500
            or (payload["kind"] == "object" and len(payload["reason"].strip()) < 3)
            or (payload["kind"] == "confirm" and payload["reason"].strip())):
        raise ValueError("Teyit veya en az 3 karakterli itiraz gerekçesi gereklidir.")
    records = publications(store)
    item, person = _find(records, payload["id"], employee_id, latest=True)
    if preview(handler, store, item["month"])["fingerprint"] != item["fingerprint"]:
        raise ValueError("Kayıtlı puantaj değişti; yöneticinin yeni sürümü yayımlaması gerekir.")
    if person["response"] is not None:
        raise ValueError("Bu puantaj sürümüne daha önce yanıt verdiniz.")
    person["response"] = {"kind": payload["kind"], "reason": payload["reason"].strip(), "at": _now()}
    store._write_setting(SETTING, records)
    store.record_change("attendance.period_review.respond", "Personel puantaj teyidine yanıt verdi",
                        {"id": item["id"], "month": item["month"], "employee_id": employee_id,
                         "kind": payload["kind"], "previous_status": "unanswered", "status": payload["kind"]})


def decide(store, payload):
    _require_write(store)
    if (not isinstance(payload, dict) or set(payload) != {"id", "employee_id", "kind", "note"}
            or type(payload["employee_id"]) is not int or payload["kind"] not in ("accepted", "rejected")
            or not isinstance(payload["note"], str) or not 3 <= len(payload["note"].strip()) <= 500):
        raise ValueError("Yönetici kararı ve 3–500 karakterli açıklama gereklidir.")
    from attendance_corrections import validate_safe_employee_id
    validate_safe_employee_id(payload["employee_id"])
    records = publications(store)
    item, person = _find(records, payload["id"], payload["employee_id"], latest=False)
    if person["response"] is None or person["decision"] is not None:
        raise ValueError("Bekleyen personel yanıtı bulunamadı.")
    person["decision"] = {"kind": payload["kind"], "note": payload["note"].strip(), "at": _now(),
                          "actor": store.actor or store.user_name()}
    store._write_setting(SETTING, records)
    store.record_change("attendance.period_review.decide", "Personel puantaj yanıtı incelendi",
                        {"id": item["id"], "month": item["month"], "employee_id": payload["employee_id"],
                         "kind": payload["kind"], "previous_status": "pending", "status": payload["kind"]})
