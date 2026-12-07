"""Renders a generated workbook's active sheet as static HTML for the in-app output preview."""
from __future__ import annotations

from datetime import date, datetime
from html import escape
from io import BytesIO
from typing import Any, NamedTuple

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, range_boundaries

MAX_ROWS = 160
MAX_COLS = 60
PAPER_INCHES = {
    1: (8.5, 11),
    3: (11, 17),
    4: (17, 11),
    5: (8.5, 14),
    8: (11.69, 16.54),
    9: (8.27, 11.69),
    11: (5.83, 8.27),
    12: (9.84, 13.9),
    13: (7.17, 10.12),
}


def _color(value: Any) -> str:
    rgb = getattr(value, "rgb", None)
    if isinstance(rgb, str) and len(rgb) == 8 and rgb not in ("00000000",):
        return "#" + rgb[2:]
    return ""


def _border(side: Any) -> str:
    style = getattr(side, "style", None)
    if not style:
        return ""
    width = "2px" if style in ("medium", "thick", "double") else "1px"
    return f"{width} solid {_color(side.color) or '#000'}"


def _text(value: Any, number_format: str) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        if "dddd" in number_format or "aaaa" in number_format:
            days = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]
            return days[value.weekday()]
        return value.strftime("%d.%m.%Y" if "yy" in number_format.lower() else "%d.%m")
    if isinstance(value, str) and value.startswith("="):
        return "ƒ"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return str(value)


class _Axis(NamedTuple):
    sizes: list[float]
    titles_before: list[float]
    title_band: float


def _axis_sizes(
    first: int, last: int, default: float, overrides: dict[int, float], titles: tuple[int, int] | None,
) -> _Axis:
    sizes = [overrides.get(i, default) for i in range(first, last + 1)]
    start, end = titles or (1, 0)
    # Repeated titles can precede the print area, even on the first page.
    def title_points(last_title: int) -> float:
        stop = min(end, last_title)
        return (max(0, stop - start + 1) * default
                + sum(size - default for i, size in overrides.items() if start <= i <= stop))

    before = title_points(first - 1)
    repeated = []
    for i, size in enumerate(sizes, first):
        repeated.append(before)
        if start <= i <= end:
            before += size
    return _Axis(sizes, repeated, title_points(end))


def _sheet_sizes(ws: Any, first_row: int, first_col: int, max_row: int, max_col: int) -> tuple[_Axis, _Axis]:
    def column_points(width: float) -> float:
        return (width * 7 + 5) * 0.75 if width else 0

    col_titles = range_boundaries(ws.print_title_cols)[::2] if ws.print_title_cols else None
    last_needed = max(max_col, col_titles[1]) if col_titles else max_col
    col_sizes = {}
    for letter, dim in ws.column_dimensions.items():
        start = dim.min or column_index_from_string(letter)
        size = 0 if dim.hidden else column_points(dim.width)
        for col in range(start, min(dim.max or start, last_needed) + 1):
            col_sizes[col] = size
    default_width = ws.sheet_format.defaultColWidth
    columns = _axis_sizes(
        first_col, max_col, column_points(8.43 if default_width is None else default_width), col_sizes,
        col_titles,
    )
    default_height = ws.sheet_format.defaultRowHeight or 15
    row_sizes = {i: 0 if dim.hidden else (dim.height if dim.height is not None else default_height)
                 for i, dim in ws.row_dimensions.items()}
    rows = _axis_sizes(
        first_row, max_row, default_height, row_sizes,
        range_boundaries(ws.print_title_rows)[1::2] if ws.print_title_rows else None,
    )
    return rows, columns


def _page_breaks(
    ws: Any, first_row: int, first_col: int, rows: _Axis, columns: _Axis,
) -> tuple[set[int], set[int], str]:
    try:
        paper_id = int(ws.page_setup.paperSize or 9)
    except (TypeError, ValueError):
        paper_id = 9
    known_paper = paper_id in PAPER_INCHES
    paper_width, paper_height = PAPER_INCHES.get(paper_id, PAPER_INCHES[9])
    if ws.page_setup.orientation == "landscape":
        paper_width, paper_height = paper_height, paper_width
    margins = ws.page_margins
    page_width = max(1, (paper_width - margins.left - margins.right) * 72)
    page_height = max(1, (paper_height - margins.top - margins.bottom) * 72)
    setup = ws.page_setup
    percent = max(1, int(setup.scale or 100))
    fit = bool(ws.sheet_properties.pageSetUpPr and ws.sheet_properties.pageSetUpPr.fitToPage)

    def split_sizes(axis: _Axis, first_index: int, capacity: float, manual: set[int], *, fitting=False) -> set[int]:
        sizes = axis.sizes
        breaks: set[int] = set()
        def title_space(offset: int) -> float:
            return axis.title_band if fitting else axis.titles_before[offset]

        used = title_space(0)
        has_content = False
        for offset, size in enumerate(sizes):
            index = first_index + offset
            if size and has_content and used + size > capacity:
                breaks.add(index)
                used = title_space(offset)
            used += size
            has_content = has_content or bool(size)
            if index in manual and offset + 1 < len(sizes):
                breaks.add(index + 1)
                used = title_space(offset + 1)
                has_content = False
        return breaks

    if fit:
        # Omitted axes default to one page. An explicit zero leaves the axis unconstrained.
        wide = 1 if setup.fitToWidth is None else setup.fitToWidth
        high = 1 if setup.fitToHeight is None else setup.fitToHeight

        def axis_fits(axis: _Axis, first: int, capacity: float, limit: int) -> bool:
            if not limit:
                return True
            # Fit trials reserve the entire title band even on the first page.
            if max(axis.sizes) + axis.title_band > capacity:
                return False
            return len(split_sizes(axis, first, capacity, set(), fitting=True)) < limit

        low, upper = 1, 100
        while low < upper:
            mid = (low + upper + 1) // 2
            if (axis_fits(columns, first_col, page_width * 100 / mid, wide)
                    and axis_fits(rows, first_row, page_height * 100 / mid, high)):
                low = mid
            else:
                upper = mid - 1
        percent = low
    row_breaks = split_sizes(rows, first_row, page_height * 100 / percent, {int(b.id) for b in ws.row_breaks.brk})
    col_breaks = split_sizes(columns, first_col, page_width * 100 / percent, {int(b.id) for b in ws.col_breaks.brk})
    pages_wide, pages_high = len(col_breaks) + 1, len(row_breaks) + 1
    total_pages = pages_wide * pages_high
    summary = (
        f"Tahmini yazdırma alanı: {pages_wide} sayfa genişlik × "
        f"{pages_high} sayfa yükseklik ({total_pages} sayfa). "
        f"Tahmini ölçek: %{percent}. "
        "Yinelenen başlıklar hesaba katılır. Kesikli çizgiler yaklaşık sayfa sınırlarıdır; "
        "Excel ve yazıcı ayarlarına göre değişebilir."
    )
    overflow_cols = sum(1 for width in columns.sizes if width * percent / 100 > page_width)
    overflow_rows = sum(1 for height in rows.sizes if height * percent / 100 > page_height)
    if overflow_cols or overflow_rows:
        summary += f" Tek sayfaya sığmayan: {overflow_cols} sütun, {overflow_rows} satır."
    if not known_paper:
        summary += " Kağıt boyutu tanınmadı; tahmin A4 üzerinden yapıldı."
    return row_breaks, col_breaks, summary


def workbook_html(content: bytes) -> str:
    ws = load_workbook(BytesIO(content)).active
    first_row = first_col = 1
    max_row = min(ws.max_row, MAX_ROWS)
    max_col = min(ws.max_column, MAX_COLS)
    preview_truncated = ws.max_row > MAX_ROWS or ws.max_column > MAX_COLS
    outside_check_truncated = False
    print_bounds = None
    if ws.print_area:
        area = ws.print_area if isinstance(ws.print_area, str) else ws.print_area[0]
        area = area.split("!")[-1].replace("$", "")
        try:
            first_col, first_row, last_col, last_row = range_boundaries(area)
            print_bounds = (first_col, first_row, last_col, last_row)
            preview_truncated = last_row - first_row + 1 > MAX_ROWS or last_col - first_col + 1 > MAX_COLS
            outside_check_truncated = ws.max_row > MAX_ROWS or ws.max_column > MAX_COLS
            max_row = min(last_row, first_row + MAX_ROWS - 1)
            max_col = min(last_col, first_col + MAX_COLS - 1)
        except ValueError:
            pass
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    hidden: set[tuple[int, int]] = set()
    for merged in ws.merged_cells.ranges:
        if (merged.min_row > max_row or merged.min_col > max_col
                or merged.max_row < first_row or merged.max_col < first_col):
            continue
        spans[(merged.min_row, merged.min_col)] = (
            min(merged.max_row, max_row) - merged.min_row + 1,
            min(merged.max_col, max_col) - merged.min_col + 1,
        )
        for row in range(max(merged.min_row, first_row), min(merged.max_row, max_row) + 1):
            for col in range(max(merged.min_col, first_col), min(merged.max_col, max_col) + 1):
                if (row, col) != (merged.min_row, merged.min_col):
                    hidden.add((row, col))
    rows, columns = _sheet_sizes(ws, first_row, first_col, max_row, max_col)
    widths = [f'<col style="width:{round(points / 0.75)}px">' for points in columns.sizes]
    row_breaks, col_breaks, page_summary = _page_breaks(
        ws, first_row, first_col, rows, columns,
    )
    if print_bounds:
        first_col, first_row, last_col, last_row = print_bounds
        excluded = sum(
            1
            for row in ws.iter_rows(max_row=min(ws.max_row, MAX_ROWS), max_col=min(ws.max_column, MAX_COLS))
            for cell in row
            if cell.value is not None
            and not (first_row <= cell.row <= last_row and first_col <= cell.column <= last_col)
        )
        if excluded:
            page_summary += f" Yazdırma alanı dışında kalıp yazdırılmayacak dolu hücre: {excluded}."
    if preview_truncated:
        page_summary += f" Önizleme en fazla {MAX_ROWS} satır ve {MAX_COLS} sütun gösterir; sayfa tahmini yalnız gösterilen alan içindir."
    if outside_check_truncated:
        page_summary += f" Yazdırma alanı dışındaki dolu hücre denetimi yalnız ilk {MAX_ROWS} satır ve {MAX_COLS} sütunla sınırlıdır."
    parts = [
        f'<table class="xl-preview" data-sheet="{escape(ws.title)}"><caption class="xl-page-guide">{escape(page_summary)}</caption>',
        f'<colgroup>{"".join(widths)}</colgroup>',
    ]
    for row in range(first_row, max_row + 1):
        points = rows.sizes[row - first_row]
        if not points:
            continue
        height = round(points * 4 / 3)
        row_marker = ' class="xl-page-break-row"' if row in row_breaks else ""
        parts.append(f'<tr{row_marker} style="height:{height}px">')
        for col in range(first_col, max_col + 1):
            if (row, col) in hidden:
                continue
            cell = ws.cell(row, col)
            styles = []
            fill = cell.fill
            if fill is not None and fill.fill_type == "solid":
                color = _color(fill.fgColor)
                if color:
                    styles.append(f"background:{color}")
            font = cell.font
            if font is not None:
                if font.b:
                    styles.append("font-weight:700")
                if font.i:
                    styles.append("font-style:italic")
                if font.sz:
                    styles.append(f"font-size:{round(float(font.sz) * 4 / 3)}px")
                color = _color(font.color) if font.color is not None else ""
                if color:
                    styles.append(f"color:{color}")
            alignment = cell.alignment
            if alignment is not None:
                if alignment.horizontal in ("center", "centerContinuous", "right", "left", "justify"):
                    styles.append(f"text-align:{'center' if alignment.horizontal.startswith('center') else alignment.horizontal}")
                if alignment.vertical in ("top", "center", "bottom"):
                    styles.append(f"vertical-align:{'middle' if alignment.vertical == 'center' else alignment.vertical}")
                if alignment.text_rotation in (90, 180):
                    styles.append("writing-mode:vertical-rl;transform:rotate(180deg)")
                if alignment.wrap_text:
                    styles.append("white-space:normal")
            border = cell.border
            if border is not None:
                for side_name in ("top", "right", "bottom", "left"):
                    value = _border(getattr(border, side_name))
                    if value:
                        styles.append(f"border-{side_name}:{value}")
            if row in row_breaks:
                styles.append("border-top:2px dashed #c24f35")
            if col in col_breaks:
                styles.append("border-left:2px dashed #c24f35")
            attrs = ""
            if (row, col) in spans:
                rowspan, colspan = spans[(row, col)]
                if rowspan > 1:
                    attrs += f' rowspan="{rowspan}"'
                if colspan > 1:
                    attrs += f' colspan="{colspan}"'
            text = _text(cell.value, cell.number_format or "")
            title = f' title="{escape(str(cell.value))}"' if text == "ƒ" else ""
            parts.append(f'<td{attrs}{title} style="{";".join(styles)}">{escape(text)}</td>')
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)
