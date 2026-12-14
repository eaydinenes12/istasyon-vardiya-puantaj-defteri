from __future__ import annotations

import base64
import binascii
import hashlib
import html
import json
import re
import uuid
from datetime import date
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parent / "templates" / "forms"
MAX_BYTES = 5_000_000
TYPES = {"G", "S", "Ü", "GENEL"}
TOKEN_PATTERN = re.compile(
    r"\{\{(personel|bolum|aciklama|baslangic|bitis|aralik|donem|tarih|durum|olay_saati|kurum_adi)\}\}"
    r"|\[Olay saati\]"
)


def initialize(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS form_templates (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
        extension TEXT NOT NULL, content BLOB NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('draft','active','retired'))
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS form_template_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, template_id TEXT NOT NULL,
        created_at TEXT NOT NULL, source TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '',
        name TEXT NOT NULL, category TEXT NOT NULL, extension TEXT NOT NULL, content BLOB NOT NULL
    )""")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS form_template_versions_template ON form_template_versions(template_id, id)"
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(form_templates)")}
    if "status" not in columns:
        connection.execute(
            "ALTER TABLE form_templates ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        initialized = connection.execute(
            "SELECT 1 FROM app_settings WHERE name='form_templates_initialized'"
        ).fetchone()
        if not initialized:
            for item in json.loads((ROOT / "manifest.json").read_text(encoding="utf-8")):
                connection.execute(
                    """INSERT OR IGNORE INTO form_templates
                       (id,name,category,extension,content,status) VALUES (?, ?, ?, ?, ?, 'active')""",
                    (item["id"], item["name"], item["category"], item["extension"],
                     (ROOT / item["file"]).read_bytes()),
                )
            connection.execute(
                "INSERT INTO app_settings(name, payload) VALUES ('form_templates_initialized', 'true')"
            )
        _upgrade_untouched_factory_templates(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise


FACTORY_REVISION = 2  # 3.10.5: fabrika şablonlarına {{kurum_adi}} eklendi.


def _upgrade_untouched_factory_templates(connection):
    """Only templates still byte-identical to an earlier factory file are replaced; edits are never touched."""
    saved = connection.execute(
        "SELECT payload FROM app_settings WHERE name='form_templates_factory_revision'"
    ).fetchone()
    if saved and json.loads(saved[0]) >= FACTORY_REVISION:
        return
    for item in json.loads((ROOT / "manifest.json").read_text(encoding="utf-8")):
        row = connection.execute("SELECT * FROM form_templates WHERE id=?", (item["id"],)).fetchone()
        if row is None or row["extension"] != item["extension"]:
            continue
        content = (ROOT / item["file"]).read_bytes()
        if row["content"] != content and hashlib.sha256(row["content"]).hexdigest() in item.get("previous_sha256", []):
            record_version(connection, row, "factory", "Uygulama güncellemesi")
            connection.execute("UPDATE form_templates SET content=? WHERE id=?", (content, item["id"]))
    connection.execute(
        "INSERT INTO app_settings(name, payload) VALUES ('form_templates_factory_revision', ?) "
        "ON CONFLICT(name) DO UPDATE SET payload=excluded.payload", (json.dumps(FACTORY_REVISION),)
    )


def list_templates(connection):
    return [dict(row) for row in connection.execute(
        "SELECT id, name, category, extension, status FROM form_templates ORDER BY name COLLATE NOCASE"
    )]


def get_template(connection, template_id):
    if not isinstance(template_id, str):
        raise ValueError("Form seçimi geçersiz.")
    row = connection.execute("SELECT * FROM form_templates WHERE id=?", (template_id,)).fetchone()
    if row is None:
        raise ValueError("Form şablonu bulunamadı.")
    return row


def template_history_details(before, after):
    def metadata(row):
        return ({key: row[key] for key in ("category", "extension", "status")}
                if row is not None else None)

    return {
        "before": metadata(before),
        "after": metadata(after),
        "name_changed": before is None or after is None or before["name"] != after["name"],
        "content_changed": before is None or after is None or before["content"] != after["content"],
    }


def validate_content(extension, content):
    if extension not in ("docx", "xlsx"):
        raise ValueError("Yalnızca .docx veya .xlsx dosyaları desteklenir.")
    if not content or len(content) > MAX_BYTES:
        raise ValueError("Form dosyası boş veya 5 MB sınırından büyük.")
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 50_000_000:
                raise ValueError("Formun açılmış boyutu 50 MB sınırını aşıyor.")
        if extension == "docx":
            Document(BytesIO(content))
        else:
            workbook = load_workbook(BytesIO(content))
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        raise ValueError("Dosya geçerli bir Word veya Excel belgesi değil.") from exc
    if extension == "xlsx" and any(sheet.max_row > 5000 or sheet.max_column > 150 for sheet in workbook):
        raise ValueError("Excel şablonu en fazla 5000 satır ve 150 sütun içerebilir.")


def save_template(connection, payload):
    if set(payload) != {"id", "name", "category", "filename", "content"}:
        raise ValueError("Form bilgisi geçersiz.")
    template_id, name, category = payload["id"], payload["name"], payload["category"]
    if not isinstance(template_id, str) or not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise ValueError("Form adı 1-100 karakter olmalıdır.")
    if not isinstance(category, str) or category not in TYPES or not isinstance(payload["filename"], str):
        raise ValueError("Form türü veya dosya adı geçersiz.")
    extension = Path(payload["filename"]).suffix.lower().lstrip(".")
    try:
        content = base64.b64decode(payload["content"], validate=True)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ValueError("Form dosyası okunamadı.") from exc
    validate_content(extension, content)
    if template_id:
        before = get_template(connection, template_id)
        if before["content"] != content or before["extension"] != extension:
            record_version(connection, before, "upload")
        connection.execute(
            "UPDATE form_templates SET name=?,category=?,extension=?,content=? WHERE id=?",
            (name.strip(), category, extension, content, template_id),
        )
    else:
        template_id = uuid.uuid4().hex
        connection.execute(
            """INSERT INTO form_templates (id,name,category,extension,content,status)
               VALUES (?, ?, ?, ?, ?, 'draft')""",
            (template_id, name.strip(), category, extension, content),
        )
    return template_id


def set_template_status(connection, template_id, status):
    row = get_template(connection, template_id)
    if status not in ("active", "retired"):
        raise ValueError("Şablon durumu geçersiz.")
    if status == row["status"]:
        return status
    transitions = {"draft": "active", "active": "retired", "retired": None}
    if transitions.get(row["status"]) != status:
        raise ValueError("Şablon durumu yalnız taslaktan kullanıma, sonra kullanımdan kaldırılabilir.")
    connection.execute("UPDATE form_templates SET status=? WHERE id=?", (status, template_id))
    return status


def delete_template(connection, template_id):
    get_template(connection, template_id)
    connection.execute("DELETE FROM form_templates WHERE id=?", (template_id,))
    connection.execute("DELETE FROM form_template_versions WHERE template_id=?", (template_id,))


# --- Şablon içeriğini düzenleme, sürümler ve fabrika şablonu --------------------

MAX_VERSIONS = 30
SOURCES = {
    "upload": "Dosya yüklendi", "edit": "Uygulamada düzenlendi", "office": "Word/Excel'de düzenlendi",
    "restore": "Önceki sürüme dönüldü", "factory": "Fabrika şablonuna dönüldü",
}
ANY_TOKEN = re.compile(r"\{\{\s*([^{}]{0,40}?)\s*\}\}")
TOKEN_LABELS = {
    "personel": "Personel adı", "bolum": "Bölüm", "aciklama": "Açıklama", "baslangic": "Başlangıç tarihi",
    "bitis": "Bitiş tarihi", "aralik": "Tarih aralığı", "donem": "Dönem cümlesi", "tarih": "Düzenleme tarihi",
    "durum": "Puantaj durumu", "olay_saati": "Olay saati", "kurum_adi": "Kurum adı",
}
XLSX_EDIT_ROWS, XLSX_EDIT_COLUMNS = 250, 40


def _now():
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")


def record_version(connection, row, source, actor=""):
    """Keep the content that is about to be replaced so it can be restored later."""
    connection.execute(
        """INSERT INTO form_template_versions
           (template_id, created_at, source, actor, name, category, extension, content)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (row["id"], _now(), source if source in SOURCES else "edit", actor or "",
         row["name"], row["category"], row["extension"], row["content"]),
    )
    stale = connection.execute(
        "SELECT id FROM form_template_versions WHERE template_id=? ORDER BY id DESC LIMIT -1 OFFSET ?",
        (row["id"], MAX_VERSIONS),
    ).fetchall()
    connection.executemany("DELETE FROM form_template_versions WHERE id=?", [(item[0],) for item in stale])


def factory_item(template_id):
    for item in json.loads((ROOT / "manifest.json").read_text(encoding="utf-8")):
        if item["id"] == template_id:
            return item
    return None


def list_versions(connection, template_id):
    row = get_template(connection, template_id)
    versions = [
        {"id": item["id"], "created_at": item["created_at"], "source": item["source"],
         "source_label": SOURCES.get(item["source"], item["source"]), "actor": item["actor"],
         "name": item["name"], "extension": item["extension"], "size": item["size"]}
        for item in connection.execute(
            """SELECT id, created_at, source, actor, name, extension, LENGTH(content) AS size
               FROM form_template_versions WHERE template_id=? ORDER BY id DESC""", (template_id,))
    ]
    factory = factory_item(template_id)
    factory_same = bool(factory) and (ROOT / factory["file"]).read_bytes() == row["content"]
    return {"versions": versions, "factory": bool(factory), "factory_current": factory_same}


def version_content(connection, template_id, version_id):
    if version_id == "factory":
        item = factory_item(template_id)
        if item is None:
            raise ValueError("Bu şablonun fabrika sürümü yok; kendi eklediğiniz bir şablon.")
        return item["extension"], (ROOT / item["file"]).read_bytes()
    if not isinstance(version_id, int) or isinstance(version_id, bool):
        raise ValueError("Sürüm seçimi geçersiz.")
    row = connection.execute(
        "SELECT extension, content FROM form_template_versions WHERE id=? AND template_id=?",
        (version_id, template_id),
    ).fetchone()
    if row is None:
        raise ValueError("Şablon sürümü bulunamadı.")
    return row["extension"], row["content"]


def restore_version(connection, template_id, version_id, actor=""):
    row = get_template(connection, template_id)
    extension, content = version_content(connection, template_id, version_id)
    if content == row["content"] and extension == row["extension"]:
        raise ValueError("Seçilen sürüm zaten kullanılan şablonla aynı.")
    record_version(connection, row, "factory" if version_id == "factory" else "restore", actor)
    connection.execute(
        "UPDATE form_templates SET extension=?, content=? WHERE id=?", (extension, content, template_id)
    )


def replace_content(connection, template_id, extension, content, source, actor=""):
    row = get_template(connection, template_id)
    if extension != row["extension"]:
        raise ValueError(f"Bu şablon .{row['extension']} biçiminde; aynı biçimde kaydedin.")
    validate_content(extension, content)
    if content == row["content"]:
        raise ValueError("Şablonda değişiklik yok.")
    record_version(connection, row, source, actor)
    connection.execute("UPDATE form_templates SET content=? WHERE id=?", (content, template_id))


def _text_of(content, extension):
    template = {"extension": extension, "content": content}
    if extension == "docx":
        doc = Document(BytesIO(content))
        parts = [paragraph.text for paragraph in _paragraphs(doc)]
        for section in doc.sections:
            for part in (section.header, section.footer):
                parts.extend(paragraph.text for paragraph in _paragraphs(part))
        return "\n".join(parts)
    workbook = load_workbook(BytesIO(template["content"]))
    return "\n".join(str(cell.value) for sheet in workbook for row in sheet for cell in row
                     if isinstance(cell.value, str))


def field_warnings(before_content, after_content, extension):
    """Fields removed relative to the previous content and unknown {{...}} names are reported."""
    before = {match.group(1) or "olay_saati" for match in TOKEN_PATTERN.finditer(_text_of(before_content, extension))}
    after_text = _text_of(after_content, extension)
    after = {match.group(1) or "olay_saati" for match in TOKEN_PATTERN.finditer(after_text)}
    warnings = []
    missing = sorted(before - after)
    if missing:
        warnings.append("Şu alanlar artık şablonda yok, belgeye yazılmayacak: "
                        + ", ".join(f"{{{{{token}}}}} ({TOKEN_LABELS[token]})" for token in missing))
    unknown = sorted({match.group(1).strip() for match in ANY_TOKEN.finditer(after_text)
                      if match.group(1).strip() not in TOKEN_LABELS})
    if unknown:
        warnings.append("Tanınmayan alan adı, belgeye olduğu gibi yazılır: "
                        + ", ".join(f"{{{{{token}}}}}" for token in unknown))
    return warnings


def _unsupported_parts(content):
    with ZipFile(BytesIO(content)) as archive:
        names = archive.namelist()
    return [name for name in names if re.search(r"(drawings|charts|media|embeddings|vmlDrawing|pivot)", name)]


def _run_has_object(run):
    return bool(run._r.xpath(".//w:drawing|.//w:pict|.//w:fldChar|.//w:instrText|.//w:object"))


def _set_paragraph_text(paragraph, text):
    """Replace only the changed middle part so that the formatting of untouched runs survives."""
    runs = [run for run in paragraph.runs]
    old = "".join(run.text for run in runs)
    if old == text:
        return
    if not runs:
        paragraph.add_run(text)
        return
    prefix = 0
    while prefix < min(len(old), len(text)) and old[prefix] == text[prefix]:
        prefix += 1
    suffix = 0
    while (suffix < min(len(old), len(text)) - prefix
           and old[len(old) - 1 - suffix] == text[len(text) - 1 - suffix]):
        suffix += 1
    start, end, middle = prefix, len(old) - suffix, text[prefix:len(text) - suffix]
    cursor, placed = 0, False
    spans = []
    for run in runs:
        spans.append((run, cursor, cursor + len(run.text)))
        cursor += len(run.text)
    if start == end:
        # Insertion: continue the formatting of the text just before the caret.
        target = next((item for item in spans if item[1] < start <= item[2]), None) \
            or next((item for item in spans if item[1] == start), spans[-1])
        run, run_start, _ = target
        offset = start - run_start
        run.text = run.text[:offset] + middle + run.text[offset:]
        return
    for run, run_start, run_end in spans:
        if run_end <= start or run_start >= end:
            continue
        before = run.text[:max(0, start - run_start)]
        after = run.text[max(0, end - run_start):]
        if not placed:
            run.text = before + middle + after
            placed = True
        else:
            run.text = before + after


def _clone_paragraph_after(paragraph, text):
    import copy
    element = copy.deepcopy(paragraph._p)
    for child in list(element):
        if child.tag != qn("w:pPr"):
            element.remove(child)
    paragraph._p.addnext(element)
    clone = Paragraph(element, paragraph._parent)
    style_run = next((run for run in paragraph.runs if run.text), None)
    run = clone.add_run(text)
    if style_run is not None and style_run._r.rPr is not None:
        run._r.insert(0, copy.deepcopy(style_run._r.rPr))
    return clone


def _paragraph_info(paragraph):
    runs = [run for run in paragraph.runs if run.text.strip()]
    alignment = paragraph.alignment
    if alignment is None and paragraph.style is not None:
        alignment = paragraph.style.paragraph_format.alignment
    align = {0: "left", 1: "center", 2: "right", 3: "justify"}.get(int(alignment) if alignment is not None else 0, "left")
    style = paragraph.style.name if paragraph.style is not None else ""
    return {
        "text": "".join(run.text for run in paragraph.runs),
        "bold": bool(runs) and all(run.bold or (run.bold is None and paragraph.style is not None
                                               and paragraph.style.font.bold) for run in runs),
        "align": align, "style": style, "heading": style.lower().startswith(("heading", "başlık", "title")),
        "locked": any(_run_has_object(run) for run in paragraph.runs),
    }


def _docx_targets(doc):
    """Stable keys for body paragraphs, table cells (merged cells once) and header/footer paragraphs."""
    targets = {}
    blocks = []
    paragraph_index = table_index = 0
    for block in _iter_blocks(doc):
        if isinstance(block, Paragraph):
            key = f"p{paragraph_index}"
            paragraph_index += 1
            targets[key] = ("paragraph", block)
            blocks.append({"key": key, "type": "paragraph", **_paragraph_info(block)})
        else:
            rows, seen = [], set()
            for row_index, row in enumerate(block.rows):
                cells = []
                for column_index, cell in enumerate(row.cells):
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    key = f"t{table_index}.{row_index}.{column_index}"
                    targets[key] = ("cell", cell)
                    span = int(cell._tc.grid_span or 1)
                    first = cell.paragraphs[0] if cell.paragraphs else None
                    info = _paragraph_info(first) if first is not None else {"bold": False, "align": "left"}
                    cells.append({"key": key, "text": "\n".join(p.text for p in cell.paragraphs),
                                  "span": span, "bold": info["bold"], "align": info["align"],
                                  "locked": any(_paragraph_info(p)["locked"] for p in cell.paragraphs)
                                  or bool(cell.tables)})
                rows.append(cells)
            blocks.append({"key": f"t{table_index}", "type": "table", "rows": rows})
            table_index += 1
    for section_index, section in enumerate(doc.sections):
        for kind, part in (("header", section.header), ("footer", section.footer)):
            if part.is_linked_to_previous:
                continue
            for index, paragraph in enumerate(part.paragraphs):
                key = f"{kind[0]}{section_index}.{index}"
                targets[key] = ("paragraph", paragraph)
                blocks.append({"key": key, "type": "paragraph", "area": kind, **_paragraph_info(paragraph)})
    return blocks, targets


def _cell_column_letter(index):
    return get_column_letter(index)


def editor_model(extension, content):
    validate_content(extension, content)
    tokens = [{"token": token, "label": label} for token, label in TOKEN_LABELS.items()]
    if extension == "docx":
        blocks, _ = _docx_targets(Document(BytesIO(content)))
        return {"kind": "docx", "blocks": blocks, "fields": tokens}
    unsupported = _unsupported_parts(content)
    workbook = load_workbook(BytesIO(content))
    sheets = []
    for sheet in workbook:
        rows = min(max(sheet.max_row, 1), XLSX_EDIT_ROWS)
        columns = min(max(sheet.max_column, 1), XLSX_EDIT_COLUMNS)
        covered, merges = set(), []
        for merged in sheet.merged_cells.ranges:
            merges.append({"ref": merged.coord, "row": merged.min_row, "col": merged.min_col,
                           "rowspan": merged.max_row - merged.min_row + 1,
                           "colspan": merged.max_col - merged.min_col + 1})
            for row in range(merged.min_row, merged.max_row + 1):
                for column in range(merged.min_col, merged.max_col + 1):
                    if (row, column) != (merged.min_row, merged.min_col):
                        covered.add(f"{get_column_letter(column)}{row}")
        cells = {}
        for row in sheet.iter_rows(min_row=1, max_row=rows, max_col=columns):
            for cell in row:
                if cell.value is None and cell.coordinate not in covered:
                    continue
                if cell.coordinate in covered:
                    continue
                value = cell.value
                if hasattr(value, "isoformat"):
                    value = value.isoformat()
                cells[cell.coordinate] = {
                    "v": "" if value is None else str(value),
                    "type": "formula" if cell.data_type == "f" else "number" if isinstance(cell.value, (int, float)) else "text",
                    "bold": bool(cell.font and cell.font.b),
                    "align": (cell.alignment.horizontal or "") if cell.alignment else "",
                }
        widths = []
        for column in range(1, columns + 1):
            dimension = sheet.column_dimensions.get(get_column_letter(column))
            width = dimension.width if dimension is not None and dimension.width else 8.43
            widths.append(round(min(max(width, 3), 60) * 7 + 5))
        sheets.append({"name": sheet.title, "rows": rows, "cols": columns, "widths": widths, "merges": merges,
                       "covered": sorted(covered), "cells": cells, "print_area": sheet.print_area or "",
                       "truncated": sheet.max_row > rows or sheet.max_column > columns})
    return {"kind": "xlsx", "sheets": sheets, "fields": tokens,
            "locked": bool(unsupported),
            "locked_reason": ("Bu Excel dosyasında resim/grafik gibi öğeler var; bozulmaması için yalnız "
                              "'Excel'de düzenle' ile değiştirilebilir.") if unsupported else ""}


def apply_edits(extension, content, edits):
    """Return new template bytes; the original content is never modified in place."""
    validate_content(extension, content)
    if not isinstance(edits, list) or not edits or len(edits) > 2000:
        raise ValueError("Düzenleme listesi geçersiz.")
    output = BytesIO()
    if extension == "docx":
        doc = Document(BytesIO(content))
        _, targets = _docx_targets(doc)
        resolved = []
        for edit in edits:
            if not isinstance(edit, dict) or edit.get("op") not in ("text", "insert_after", "delete", "format"):
                raise ValueError("Word düzenlemesi geçersiz.")
            target = targets.get(edit.get("key"))
            if target is None:
                raise ValueError("Düzenlenen paragraf veya hücre bulunamadı; şablonu yeniden açın.")
            text = edit.get("text", "")
            if not isinstance(text, str) or len(text) > 5000:
                raise ValueError("Metin en fazla 5000 karakter olabilir.")
            resolved.append((edit, target))
        removed = set()
        tails = {}
        order = {"text": 0, "format": 0, "insert_after": 1, "delete": 2}
        resolved.sort(key=lambda pair: order[pair[0]["op"]])
        for edit, (kind, item) in resolved:
            op = edit["op"]
            paragraphs = [item] if kind == "paragraph" else item.paragraphs
            if any(id(paragraph._p) in removed for paragraph in paragraphs):
                continue
            if op == "text":
                if any(_paragraph_info(paragraph)["locked"] for paragraph in paragraphs):
                    raise ValueError("Bu bölümde resim veya alan kodu var; Word'de düzenleyin.")
                lines = edit["text"].split("\n")
                if kind == "paragraph":
                    _set_paragraph_text(item, lines[0])
                    anchor = item
                    for line in lines[1:]:
                        anchor = _clone_paragraph_after(anchor, line)
                    tails[edit["key"]] = anchor
                else:
                    existing = list(item.paragraphs)
                    for index, line in enumerate(lines):
                        if index < len(existing):
                            _set_paragraph_text(existing[index], line)
                        else:
                            _clone_paragraph_after(item.paragraphs[-1], line)
                    for extra in existing[len(lines):]:
                        extra._p.getparent().remove(extra._p)
            elif op == "insert_after":
                if kind != "paragraph":
                    raise ValueError("Yeni paragraf yalnız bir paragrafın altına eklenebilir.")
                anchor = tails.get(edit["key"], item)
                for line in edit["text"].split("\n"):
                    anchor = _clone_paragraph_after(anchor, line)
                tails[edit["key"]] = anchor
            elif op == "delete":
                if kind != "paragraph":
                    raise ValueError("Tablo hücresi silinemez; metnini boşaltın.")
                if len(item._p.getparent().findall(qn("w:p"))) <= 1:
                    raise ValueError("Bölümdeki son paragraf silinemez.")
                removed.add(id(item._p))
                item._p.getparent().remove(item._p)
            else:
                align = edit.get("align")
                if align not in (None, "left", "center", "right", "justify") or edit.get("bold") not in (None, True, False):
                    raise ValueError("Biçim seçimi geçersiz.")
                for paragraph in paragraphs:
                    if align:
                        paragraph.alignment = {"left": 0, "center": 1, "right": 2, "justify": 3}[align]
                    if edit.get("bold") is not None:
                        for run in paragraph.runs:
                            run.bold = edit["bold"]
        doc.save(output)
    else:
        if _unsupported_parts(content):
            raise ValueError("Bu Excel dosyasında resim/grafik gibi öğeler var; Excel'de düzenleyin.")
        workbook = load_workbook(BytesIO(content))
        for edit in edits:
            if not isinstance(edit, dict) or edit.get("op") not in ("cell", "format"):
                raise ValueError("Excel düzenlemesi geçersiz.")
            if edit.get("sheet") not in workbook.sheetnames:
                raise ValueError("Excel sayfası bulunamadı.")
            sheet = workbook[edit["sheet"]]
            reference = edit.get("ref")
            if not isinstance(reference, str) or not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,5}", reference):
                raise ValueError("Hücre adresi geçersiz.")
            cell = sheet[reference]
            if cell.row > XLSX_EDIT_ROWS or cell.column > XLSX_EDIT_COLUMNS:
                raise ValueError("Hücre düzenleme alanının dışında.")
            for merged in sheet.merged_cells.ranges:
                if cell.coordinate in merged and cell.coordinate != merged.start_cell.coordinate:
                    raise ValueError(f"{reference} birleştirilmiş bir hücrenin parçası; ilk hücresini düzenleyin.")
            if edit["op"] == "format":
                from copy import copy as clone
                if edit.get("bold") not in (None, True, False) or edit.get("align") not in (
                        None, "", "left", "center", "right"):
                    raise ValueError("Biçim seçimi geçersiz.")
                if edit.get("bold") is not None:
                    font = clone(cell.font)
                    font.b = edit["bold"]
                    cell.font = font
                if edit.get("align") is not None:
                    alignment = clone(cell.alignment)
                    alignment.horizontal = edit["align"] or None
                    cell.alignment = alignment
                continue
            value = edit.get("value", "")
            if not isinstance(value, str) or len(value) > 2000:
                raise ValueError("Hücre metni en fazla 2000 karakter olabilir.")
            if value == "":
                cell.value = None
            elif isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool) \
                    and re.fullmatch(r"-?\d+(?:[.,]\d+)?", value.strip()):
                number = value.strip().replace(",", ".")
                cell.value = float(number) if "." in number else int(number)
            else:
                cell.value = value
                if not value.startswith("="):
                    cell.data_type = "s"
        workbook.save(output)
    result = output.getvalue()
    validate_content(extension, result)
    return result


def _replace_paragraph(paragraph, values):
    # Placeholders can span runs; retain the formatting of the first matching run.
    runs = paragraph.runs
    text = "".join(run.text for run in runs)
    for match in reversed(list(TOKEN_PATTERN.finditer(text))):
        start, end = match.span()
        cursor = 0
        first = None
        for run in runs:
            run_start, run_end = cursor, cursor + len(run.text)
            cursor = run_end
            if run_end <= start or run_start >= end:
                continue
            before = run.text[:max(0, start - run_start)]
            after = run.text[max(0, end - run_start):]
            value = values[match.group(1) or "olay_saati"]
            if first is None:
                first = run
                run.text = before + value + after
            else:
                run.text = before + after


def _paragraphs(container):
    yield from container.paragraphs
    for table in container.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from _paragraphs(cell)


def _template_tokens(template):
    found = set()
    if template["extension"] == "docx":
        doc = Document(BytesIO(template["content"]))
        text = "\n".join(paragraph.text for paragraph in _paragraphs(doc))
        for section in doc.sections:
            for part in (section.header, section.footer):
                text += "\n" + "\n".join(paragraph.text for paragraph in _paragraphs(part))
    else:
        workbook = load_workbook(BytesIO(template["content"]), data_only=False)
        text = "\n".join(
            str(cell.value)
            for sheet in workbook
            for row in sheet
            for cell in row
            if cell.data_type == "s" and isinstance(cell.value, str)
        )
    found.update(match.group(1) or "olay_saati" for match in TOKEN_PATTERN.finditer(text))
    return found


def generate(template, person, start_text, end_text, category, section="", description="", event_time="",
             organization=""):
    if "status" in template.keys() and template["status"] != "active":
        raise ValueError("Yalnız kullanıma açık form şablonlarıyla belge oluşturulabilir.")
    if category not in ("G", "S", "Ü"):
        raise ValueError("Puantaj durumu geçersiz.")
    if template["category"] not in (category, "GENEL"):
        raise ValueError("Seçilen form bu durum için tanımlı değil.")
    if not isinstance(person, str) or not person.strip() or len(person) > 80:
        raise ValueError("Personel bilgisi geçersiz.")
    if not isinstance(section, str) or len(section) > 80:
        raise ValueError("Bölüm bilgisi en fazla 80 karakter olabilir.")
    if not isinstance(description, str) or len(description) > 500:
        raise ValueError("Açıklama en fazla 500 karakter olabilir.")
    if not isinstance(event_time, str) or (event_time and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", event_time)):
        raise ValueError("Olay saati SS:DD biçiminde olmalıdır.")
    required = _template_tokens(template)
    if "bolum" in required and not section.strip():
        raise ValueError("Şablonda bölüm alanı kullanılıyor; bölüm bilgisini doldurun.")
    if "aciklama" in required and not description.strip():
        raise ValueError("Şablonda açıklama alanı kullanılıyor; açıklamayı doldurun.")
    try:
        start, end = date.fromisoformat(start_text), date.fromisoformat(end_text)
    except (ValueError, TypeError) as exc:
        raise ValueError("Başlangıç ve bitiş tarihlerini seçin.") from exc
    if end < start:
        raise ValueError("Bitiş tarihi başlangıçtan önce olamaz.")
    first_date, last_date = start.strftime("%d.%m.%Y"), end.strftime("%d.%m.%Y")
    date_range = first_date if start == end else f"{first_date} - {last_date}"
    values = {
        "personel": person.strip(), "bolum": section.strip(), "aciklama": description.strip(),
        "baslangic": first_date, "bitis": last_date,
        "aralik": date_range,
        "donem": f"{date_range} tarihinde" if start == end else f"{date_range} tarihleri arasında",
        "tarih": date.today().strftime("%d.%m.%Y"),
        "olay_saati": event_time,
        "kurum_adi": organization.strip() if isinstance(organization, str) else "",
        "durum": {"G": "İşe gelmedi", "S": "Yıllık izin", "Ü": "Ücretsiz izin"}[category],
    }
    output = BytesIO()
    if template["extension"] == "docx":
        doc = Document(BytesIO(template["content"]))
        parts = [doc] + [part for section in doc.sections for part in (section.header, section.footer)]
        for part in parts:
            for paragraph in list(_paragraphs(part)):
                if not values["kurum_adi"] and paragraph.text.strip() == "{{kurum_adi}}":
                    holder = paragraph._element.getparent()
                    if len(holder.findall(paragraph._element.tag)) > 1:
                        # Kurum adı girilmemişse yalnız bu alanı taşıyan satır boş kalmasın.
                        holder.remove(paragraph._element)
                        continue
                _replace_paragraph(paragraph, values)
        doc.save(output)
    else:
        wb = load_workbook(BytesIO(template["content"]))
        for sheet in wb:
            for row in sheet:
                for cell in row:
                    if cell.data_type == "s" and isinstance(cell.value, str):
                        value = TOKEN_PATTERN.sub(
                            lambda match: values[match.group(1) or "olay_saati"], cell.value
                        )
                        if "{{kurum_adi}}" in cell.value and not values["kurum_adi"]:
                            value = value.strip()
                        if value != cell.value:
                            cell.value = value
                            cell.data_type = "s"
        wb.save(output)
    return output.getvalue()


def template_preview(extension, content, category="G", mode="sample", organization=""):
    """Show a stored or not-yet-saved template without writing anything."""
    if mode not in ("sample", "fields"):
        raise ValueError("Önizleme biçimi geçersiz.")
    if category not in TYPES:
        raise ValueError("Form türü geçersiz.")
    validate_content(extension, content)
    template = {"extension": extension, "content": content, "category": "GENEL"}
    tokens = sorted(_template_tokens(template))
    if mode == "sample":
        today = date.today()
        content = generate(
            template, "Örnek Personel", today.isoformat(), date.fromordinal(today.toordinal() + 2).isoformat(),
            category if category in ("G", "S", "Ü") else "G", "Örnek bölüm", "Örnek açıklama", "08:30",
            organization or "Örnek Kurum",
        )
    return {"text": preview(content, extension), "html": preview_layout(content, extension), "tokens": tokens}


def preview(content, extension):
    if extension == "docx":
        doc = Document(BytesIO(content))
        lines = [p.text for p in _paragraphs(doc) if p.text.strip()]
    else:
        workbook = load_workbook(BytesIO(content), data_only=False)
        lines = []
        for sheet in workbook:
            lines.append(f"[{sheet.title}]")
            for row in sheet:
                values = [str(cell.value) for cell in row if cell.value is not None and cell.data_type != "f"]
                if values:
                    lines.append(" | ".join(values))
    text = "\n".join(lines)
    if len(text) > 20000:
        return text[:20000] + "\n… (önizleme kısaltıldı)"
    return text or "Bu formda önizlenebilir metin bulunmuyor. Dosyayı kaydedip kontrol edin."


def _iter_blocks(container):
    element = getattr(container, "_tc", None)
    if element is None:
        root = container._element
        element = getattr(root, "body", root)
    for child in element.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, container)
        elif isinstance(child, CT_Tbl):
            yield Table(child, container)


def _docx_paragraph_html(paragraph):
    alignment = {
        0: "left", 1: "center", 2: "right", 3: "justify",
    }.get(paragraph.alignment, "left")
    runs = []
    for run in paragraph.runs:
        styles = []
        if run.bold:
            styles.append("font-weight:700")
        if run.italic:
            styles.append("font-style:italic")
        if run.underline:
            styles.append("text-decoration:underline")
        if run.font.size:
            styles.append(f"font-size:{min(72, max(4, run.font.size.pt)):.1f}pt")
        color = run.font.color.rgb
        if color and re.fullmatch(r"[0-9A-Fa-f]{6}", str(color)):
            styles.append(f"color:#{color}")
        text = html.escape(run.text).replace("\n", "<br>").replace("\t", "&emsp;")
        runs.append(f'<span style="{html.escape(";".join(styles), quote=True)}">{text}</span>')
    if not runs and paragraph.text:
        runs.append(html.escape(paragraph.text))
    return f'<p style="text-align:{alignment}">{"".join(runs) or "&nbsp;"}</p>'


def _docx_blocks_html(container):
    parts = []
    for block in _iter_blocks(container):
        if isinstance(block, Paragraph):
            parts.append(_docx_paragraph_html(block))
        else:
            rows = []
            for row in block.rows:
                cells = []
                for cell in row.cells:
                    cells.append(f"<td>{_docx_blocks_html(cell)}</td>")
                rows.append(f"<tr>{''.join(cells)}</tr>")
            parts.append(f'<table class="document-table"><tbody>{"".join(rows)}</tbody></table>')
    return "".join(parts)


def _xlsx_color(color):
    if color and color.type == "rgb" and color.rgb:
        value = str(color.rgb)[-6:]
        if re.fullmatch(r"[0-9A-Fa-f]{6}", value):
            return f"#{value}"
    return ""


def _xlsx_sheet_html(sheet):
    max_row, max_column = min(sheet.max_row, 60), min(sheet.max_column, 30)
    if max_row < 1 or max_column < 1:
        return "<p>Bu sayfada görüntülenecek hücre yok.</p>", False
    merges = {}
    covered = set()
    for merged in sheet.merged_cells.ranges:
        if merged.min_row <= max_row and merged.min_col <= max_column:
            merges[(merged.min_row, merged.min_col)] = (
                min(max_row, merged.max_row) - merged.min_row + 1,
                min(max_column, merged.max_col) - merged.min_col + 1,
            )
            covered.update(
                (row, column)
                for row in range(merged.min_row, min(max_row, merged.max_row) + 1)
                for column in range(merged.min_col, min(max_column, merged.max_col) + 1)
                if (row, column) != (merged.min_row, merged.min_col)
            )
    col_widths = [
        min(240, max(36, int((sheet.column_dimensions[get_column_letter(col)].width or 8) * 7)))
        for col in range(1, max_column + 1)
    ]
    rows = []
    for row_index in range(1, max_row + 1):
        cells = []
        for column in range(1, max_column + 1):
            if (row_index, column) in covered:
                continue
            cell = sheet.cell(row_index, column)
            value = "" if cell.data_type == "f" or cell.value is None else str(cell.value)
            style = [
                f"background:{_xlsx_color(cell.fill.fgColor)}" if cell.fill.fill_type == "solid" else "",
                f"color:{_xlsx_color(cell.font.color)}" if _xlsx_color(cell.font.color) else "",
                "font-weight:700" if cell.font.bold else "",
                "font-style:italic" if cell.font.italic else "",
                f"text-align:{cell.alignment.horizontal}" if cell.alignment.horizontal in ("left", "center", "right") else "",
                "vertical-align:middle" if cell.alignment.vertical == "center" else "",
                "white-space:pre-wrap" if cell.alignment.wrap_text else "white-space:nowrap",
                "border:1px solid #aeb8c2" if any(
                    getattr(cell.border, side).style for side in ("left", "right", "top", "bottom")
                ) else "",
            ]
            row_span, col_span = merges.get((row_index, column), (1, 1))
            spans = (f' rowspan="{row_span}"' if row_span > 1 else "")
            spans += (f' colspan="{col_span}"' if col_span > 1 else "")
            cells.append(
                f'<td{spans} style="{html.escape(";".join(item for item in style if item), quote=True)}">'
                f"{html.escape(value)}</td>"
            )
        height = sheet.row_dimensions[row_index].height
        row_style = f' style="height:{min(96, max(12, height)):.1f}pt"' if height else ""
        rows.append(f"<tr{row_style}>{''.join(cells)}</tr>")
    col_group = "".join(f'<col style="width:{width}px">' for width in col_widths)
    table = f'<table class="spreadsheet"><colgroup>{col_group}</colgroup><tbody>{"".join(rows)}</tbody></table>'
    truncated = sheet.max_row > max_row or sheet.max_column > max_column
    if truncated:
        table += "<p class=\"truncated\">Önizleme ilk 60 satır ve 30 sütunla sınırlıdır.</p>"
    return table, truncated


def preview_layout(content, extension):
    if extension == "docx":
        document = Document(BytesIO(content))
        section = document.sections[0]
        width = max(120, min(320, section.page_width / 36000))
        height = max(160, min(420, section.page_height / 36000))
        parts = [_docx_blocks_html(document)]
        for header_footer in (section.header, section.footer):
            rendered = _docx_blocks_html(header_footer)
            if rendered.strip():
                parts.append(f'<div class="page-note">{rendered}</div>')
        body = "".join(parts) or "<p>Bu belgede görüntülenecek metin yok.</p>"
        page = f'<main class="paper" style="width:{width:.1f}mm;min-height:{height:.1f}mm">{body}</main>'
    elif extension == "xlsx":
        workbook = load_workbook(BytesIO(content), data_only=False)
        sheets = []
        for sheet in workbook.worksheets[:8]:
            content_html, _ = _xlsx_sheet_html(sheet)
            sheets.append(
                f'<main class="paper spreadsheet-paper"><h1>{html.escape(sheet.title)}</h1>{content_html}</main>'
            )
        page = "".join(sheets) or "<p>Bu çalışma kitabında görüntülenecek sayfa yok.</p>"
        workbook.close()
    else:
        raise ValueError("Görsel önizleme yalnızca Word ve Excel belgelerinde kullanılabilir.")
    return (
        "<!doctype html><html lang=\"tr\"><head><meta charset=\"utf-8\"><style>"
        "html{background:#e8eeea;color:#172a21;font:10pt Arial,sans-serif}"
        "body{margin:0;padding:12px}.paper{box-sizing:border-box;margin:0 auto 12px;padding:15mm;"
        "background:#fff;box-shadow:0 2px 8px #183c2a22;overflow:hidden}"
        "p{margin:0 0 8pt;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.35}"
        ".document-table,.spreadsheet{border-collapse:collapse;max-width:100%;font-size:9pt}"
        ".document-table td,.spreadsheet td{border:1px solid #aeb8c2;padding:4px;vertical-align:top}"
        ".spreadsheet-paper{width:max-content;max-width:100%;padding:8mm;overflow:auto}"
        ".spreadsheet td{min-width:36px;max-width:240px;overflow-wrap:anywhere}"
        ".spreadsheet-paper h1{font-size:12pt}.page-note{margin-top:8mm;font-size:9pt}"
        ".truncated{margin-top:6px;color:#42584a;font-size:8pt}"
        "@media print{html{background:#fff}body{padding:0}.paper{margin:0 auto;box-shadow:none;"
        "page-break-after:always}.paper:last-child{page-break-after:auto}}"
        "</style></head><body>"
        f"{page}</body></html>"
    )
