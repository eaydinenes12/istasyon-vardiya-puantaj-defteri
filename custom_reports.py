from __future__ import annotations

import secrets
import math
from decimal import Decimal
from io import BytesIO
from typing import Any

from openpyxl import Workbook
import scheduling


FIELDS = {
    "name": "Personel",
    "active": "Güncel personel durumu",
    "planned_hours": "Planda hesaplanan çalışma saati",
    "annual_leave_codes": "Puantajdaki S kodu sayısı",
    "overtime_hours": "Puantaj mesai saati",
    "night_hours": "Puantaj gece saati",
    "ubgt_hours": "Puantaj UBGT saati",
    "open_tasks": "Dönem sonuna kadar tarihli, şu an açık görevler",
}
COMPARABLE_FIELDS = {"planned_hours", "annual_leave_codes", "overtime_hours", "night_hours", "ubgt_hours"}
REPORT_CODES = {"X", *scheduling.KIND_CODES.values()}


def definitions(store) -> list[dict[str, Any]]:
    items = store._setting("custom_reports", [])
    if not isinstance(items, list) or len(items) > 50:
        raise ValueError("Özel rapor tanımları okunamıyor; kayıtlar değiştirilmedi.")
    seen = set()
    for item in items:
        if (not isinstance(item, dict) or set(item) not in (
                    {"id", "name", "fields", "active_only"},
                    {"id", "name", "fields", "active_only", "count_codes"})
                or not isinstance(item["id"], str) or not item["id"] or item["id"] in seen
                or not isinstance(item["name"], str) or not item["name"].strip() or len(item["name"]) > 80
                or not isinstance(item["fields"], list) or not item["fields"]
                or any(not isinstance(field, str) or field not in FIELDS for field in item["fields"])
                or len(set(item["fields"])) != len(item["fields"]) or type(item["active_only"]) is not bool
                or ("count_codes" in item and (
                    not isinstance(item["count_codes"], list) or len(item["count_codes"]) > len(REPORT_CODES)
                    or any(not isinstance(code, str) or code not in REPORT_CODES for code in item["count_codes"])
                    or len(set(item["count_codes"])) != len(item["count_codes"])))):
            raise ValueError("Özel rapor tanımları okunamıyor; kayıtlar değiştirilmedi.")
        seen.add(item["id"])
    return items


def _validate_payload(payload: Any) -> dict[str, Any]:
    if (not isinstance(payload, dict) or set(payload) not in (
                {"name", "fields", "active_only"}, {"name", "fields", "active_only", "count_codes"})
            or not isinstance(payload["name"], str) or not payload["name"].strip()
            or len(payload["name"].strip()) > 80 or not isinstance(payload["fields"], list)
            or not payload["fields"] or any(not isinstance(field, str) or field not in FIELDS for field in payload["fields"])
            or len(set(payload["fields"])) != len(payload["fields"]) or type(payload["active_only"]) is not bool):
        raise ValueError("Rapor adı, geçerli alanlar ve personel filtresi gereklidir.")
    values = {"name": payload["name"].strip(), "fields": list(payload["fields"]),
              "active_only": payload["active_only"]}
    if "count_codes" in payload:
        codes = payload["count_codes"]
        if (not isinstance(codes, list) or len(codes) > len(REPORT_CODES)
                or any(not isinstance(code, str) or code not in REPORT_CODES for code in codes)
                or len(set(codes)) != len(codes)):
            raise ValueError("Raporda sayılacak puantaj kodları geçersiz veya tekrarlı.")
        values["count_codes"] = list(codes)
    return values


def _history_definition(item: dict[str, Any]) -> dict[str, Any]:
    return {"fields": list(item["fields"]), "active_only": item["active_only"],
            "count_codes": list(item.get("count_codes", []))}


def create(store, payload: Any, authorize=None) -> dict[str, Any]:
    item = {"id": secrets.token_hex(8), **_validate_payload(payload)}
    if authorize:
        authorize()
    store._backup_before_change()
    store.connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        items = definitions(store)
        if len(items) >= 50:
            raise ValueError("Özel rapor sınırına ulaşıldı.")
        if any(existing["name"].casefold() == item["name"].casefold() for existing in items):
            raise ValueError("Bu adla bir rapor zaten var.")
        items.append(item)
        store._write_setting("custom_reports", items)
        store.record_change("custom_report.add", "Özel rapor tanımı eklendi",
                            {"id": item["id"], "before": None, "after": _history_definition(item)})
        store.connection.commit()
    except Exception:
        store.connection.rollback()
        raise
    return item


def update(store, report_id: Any, expected: Any, payload: Any, authorize=None) -> dict[str, Any]:
    if not isinstance(report_id, str) or not report_id:
        raise ValueError("Rapor seçimi geçersiz.")
    values = _validate_payload(payload)
    if authorize:
        authorize()
    store._backup_before_change()
    store.connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        items = definitions(store)
        index = next((i for i, item in enumerate(items) if item["id"] == report_id), None)
        if index is None:
            raise ValueError("Rapor bulunamadı; listeyi yenileyin.")
        if items[index] != expected:
            raise ValueError("Rapor başka bir işlemde değişti; listeyi yenileyip tekrar düzenleyin.")
        if any(item["id"] != report_id and item["name"].casefold() == values["name"].casefold()
               for item in items):
            raise ValueError("Bu adla bir rapor zaten var.")
        previous = items[index]
        updated = {"id": report_id, **values}
        items[index] = updated
        store._write_setting("custom_reports", items)
        store.record_change("custom_report.update", "Özel rapor tanımı güncellendi",
                            {"id": report_id, "before": _history_definition(previous),
                             "after": _history_definition(updated),
                             "name_changed": previous["name"] != updated["name"]})
        store.connection.commit()
    except Exception:
        store.connection.rollback()
        raise
    return updated


def delete(store, report_id: Any, authorize=None) -> None:
    if not isinstance(report_id, str) or not report_id:
        raise ValueError("Rapor seçimi geçersiz.")
    if authorize:
        authorize()
    store._backup_before_change()
    store.connection.execute("BEGIN IMMEDIATE")
    try:
        if authorize:
            authorize()
        items = definitions(store)
        remaining = [item for item in items if item["id"] != report_id]
        if len(remaining) == len(items):
            raise ValueError("Rapor bulunamadı; listeyi yenileyin.")
        store._write_setting("custom_reports", remaining)
        previous = next(item for item in items if item["id"] == report_id)
        store.record_change("custom_report.delete", "Özel rapor tanımı silindi",
                            {"id": report_id, "before": _history_definition(previous), "after": None})
        store.connection.commit()
    except Exception:
        store.connection.rollback()
        raise


def parse_filters(query: dict[str, list[str]]) -> dict[str, Any]:
    filters = {}
    for key in ("person_id", "min_overtime", "open_tasks", "compare_month", "count_code"):
        if key in query and len(query[key]) != 1:
            raise ValueError("Rapor filtresi birden fazla kez gönderildi.")
    if "person_id" in query:
        value = query["person_id"][0]
        if not value.isascii() or not value.isdigit() or len(value) > 19 or not 1 <= int(value) <= 9223372036854775807:
            raise ValueError("Personel filtresi geçersiz.")
        filters["person_id"] = int(value)
    if "min_overtime" in query:
        try:
            value = float(query["min_overtime"][0])
        except ValueError:
            raise ValueError("En az mesai filtresi geçersiz.") from None
        if not math.isfinite(value) or not 0 <= value <= 1000000:
            raise ValueError("En az mesai filtresi geçersiz.")
        filters["min_overtime"] = value
    if "open_tasks" in query:
        if query["open_tasks"] != ["1"]:
            raise ValueError("Açık görev filtresi geçersiz.")
        filters["open_tasks"] = True
    if "compare_month" in query:
        filters["compare_month"] = scheduling.validate_month(query["compare_month"][0])
    if "count_code" in query:
        if query["count_code"][0] not in REPORT_CODES:
            raise ValueError("Sayılacak puantaj kodu geçersiz.")
        filters["count_code"] = query["count_code"][0]
    if "count_codes" in query:
        codes = query["count_codes"]
        if ("count_code" in query or not codes or len(codes) > len(REPORT_CODES)
                or any(code not in REPORT_CODES for code in codes) or len(set(codes)) != len(codes)):
            raise ValueError("Sayılacak puantaj kodları geçersiz veya tekrarlı.")
        filters["count_codes"] = codes
    return filters


def run(store, report_id: str, month: str, attendance: dict, filters: dict[str, Any] | None = None,
        comparison_attendance: dict | None = None) -> dict[str, Any]:
    month = scheduling.validate_month(month)
    if not isinstance(report_id, str) or not report_id:
        raise ValueError("Rapor seçimi geçersiz.")
    definition = next((item for item in definitions(store) if item["id"] == report_id), None)
    if definition is None:
        raise ValueError("Rapor bulunamadı; listeyi yenileyin.")
    people = store.people(active_only=definition["active_only"])
    attendance_rows = {row["employee_id"]: row for row in attendance["rows"]}
    last_day = scheduling.month_dates(month)[-1].isoformat()
    filters = filters or {}
    run_codes = filters.get("count_codes", [filters["count_code"]] if filters.get("count_code") else [])
    count_codes = list(dict.fromkeys([*definition.get("count_codes", []), *run_codes]))
    compare_month = filters.get("compare_month")
    if compare_month:
        if compare_month == month:
            raise ValueError("Karşılaştırma için farklı bir dönem seçin.")
        if comparison_attendance is None:
            raise ValueError("Karşılaştırma dönemi okunamadı.")
        if not COMPARABLE_FIELDS.intersection(definition["fields"]) and not count_codes:
            raise ValueError("Karşılaştırma için çalışma, izin, mesai, gece, UBGT veya ek puantaj kodu seçin.")
        comparison_rows = {row["employee_id"]: row for row in comparison_attendance["rows"]}
    else:
        comparison_rows = {}
    tasks = store.handover_notes(end=last_day) if "open_tasks" in definition["fields"] or filters.get("open_tasks") else []
    counts = {}
    for task in tasks:
        if task.get("kind") == "task" and task.get("status") != "completed" and task.get("assignee_id") is not None:
            person_id = task["assignee_id"]
            counts[person_id] = counts.get(person_id, 0) + 1
    rows = []
    for person in people:
        attendance_row = attendance_rows.get(person["id"])
        if "person_id" in filters and person["id"] != filters["person_id"]:
            continue
        if "min_overtime" in filters and (attendance_row is None
                or attendance_row["overtime_hours"] < filters["min_overtime"]):
            continue
        if filters.get("open_tasks") and not counts.get(person["id"], 0):
            continue
        values = {
            "name": person["name"],
            "active": "Etkin" if person["active"] else "Pasif",
            "planned_hours": attendance_row["worked_hours"] if attendance_row else None,
            "annual_leave_codes": sum(value == "S" for value in attendance_row["codes"].values()) if attendance_row else None,
            "overtime_hours": attendance_row["overtime_hours"] if attendance_row else None,
            "night_hours": attendance_row["night_hours"] if attendance_row else None,
            "ubgt_hours": attendance_row["ubgt_hours"] if attendance_row else None,
            "open_tasks": counts.get(person["id"], 0),
        }
        other = comparison_rows.get(person["id"])
        other_values = {
            "planned_hours": other["worked_hours"] if other else None,
            "annual_leave_codes": sum(value == "S" for value in other["codes"].values()) if other else None,
            "overtime_hours": other["overtime_hours"] if other else None,
            "night_hours": other["night_hours"] if other else None,
            "ubgt_hours": other["ubgt_hours"] if other else None,
        }
        row = []
        for field in definition["fields"]:
            value = values[field]
            row.append(value)
            if compare_month and field in COMPARABLE_FIELDS:
                previous = other_values[field]
                difference = None if value is None or previous is None else float(Decimal(str(value)) - Decimal(str(previous)))
                row.extend([previous, difference])
        for code in count_codes:
            count = sum(value == code for value in attendance_row["codes"].values()) if attendance_row else None
            row.append(count)
            if compare_month:
                previous = sum(value == code for value in other["codes"].values()) if other else None
                row.extend([previous, None if count is None or previous is None else count - previous])
        rows.append(row)
    columns = []
    for field in definition["fields"]:
        columns.append(FIELDS[field])
        if compare_month and field in COMPARABLE_FIELDS:
            columns.extend([f"{FIELDS[field]} · {compare_month}", f"{FIELDS[field]} · fark"])
    for code in count_codes:
        label = f"Ek puantajdaki {code} kodu sayısı"
        columns.append(label)
        if compare_month:
            columns.extend([f"{label} · {compare_month}", f"{label} · fark"])
    result = {"name": definition["name"], "month": month,
              "columns": columns, "rows": rows}
    result_filters = {key: value for key, value in filters.items() if key not in {"count_code", "count_codes"}}
    if count_codes:
        result_filters["count_codes"] = count_codes
    if result_filters:
        result["filters"] = result_filters
    return result


def workbook(result: dict[str, Any]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Rapor"
    for row in [result["columns"], *result["rows"]]:
        values = ["Puantaj kaydı yok" if value is None else value for value in row]
        sheet.append(values)
        for cell, value in zip(sheet[sheet.max_row], values):
            if isinstance(value, str):
                cell.data_type = "s"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.print_title_rows = "1:1"
    explanation = book.create_sheet("Açıklama")
    for text in (
        f"Rapor: {result['name']}",
        f"Dönem: {result['month']}",
        "Yalnız kaydedilmiş veriler kullanılır.",
        "Çalışma saati plandan hesaplanır; gerçek giriş-çıkış ölçümü değildir.",
        "S sayısı puantaj kodlarını sayar. Mesai, gece ve UBGT saatleri kayıtlı puantaj hesabından gelir; gece ve UBGT değerleri bağımsız PDKS ölçümü değildir.",
        "Açık görevler dönem sonuna kadar tarihli ve şu anda açık olanlardır.",
        "Personel durumu günceldir; geçmişteki durumu göstermez.",
        "Puantajda olmayan personelin saat ve izin alanları 'Puantaj kaydı yok' olarak gösterilir.",
    ):
        explanation.append([text])
        explanation.cell(explanation.max_row, 1).data_type = "s"
    if result.get("filters"):
        filters = result["filters"]
        details = []
        if "person_id" in filters:
            details.append(f"Personel kimliği: {filters['person_id']}")
        if "min_overtime" in filters:
            details.append(f"En az mesai: {filters['min_overtime']} saat (puantajı olmayanlar dahil edilmez)")
        if filters.get("open_tasks"):
            details.append("Yalnız dönem sonuna kadar tarihli, şu anda açık görevi olanlar")
        if filters.get("count_code"):
            details.append(f"Ek puantaj kodu sayısı: {filters['count_code']} (kod sayısı izin hakkı veya fiili çalışma değildir)")
        if filters.get("count_codes"):
            details.append(f"Ek puantaj kodu sayıları: {', '.join(filters['count_codes'])} (kod sayısı izin hakkı veya fiili çalışma değildir)")
        if filters.get("compare_month"):
            details.append(f"Karşılaştırma: {filters['compare_month']}; fark rapor dönemi eksi karşılaştırma dönemidir. "
                           "Filtreler yalnız rapor dönemine uygulanır; eksik puantaj farkı hesaplanmaz")
        explanation.append(["Filtreler: " + "; ".join(details)])
        explanation.cell(explanation.max_row, 1).data_type = "s"
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()
