import csv
import errno
import tempfile
import unittest
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import load_workbook
from PIL import Image, ImageDraw
from pypdf import PdfReader

import reports
import scheduling


class HolidayOutputTests(unittest.TestCase):
    def test_pdf_preserves_large_deduction_value_instead_of_rounding(self):
        month = "2026-02"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": "Kabul", "codes": {},
            "overtime_hours": 0, "deduction_amount": 999999999.99,
        }]}
        excel = load_workbook(BytesIO(reports.payroll_xlsx(month, attendance)), data_only=True).active
        values = dict(zip((cell.value for cell in excel[3]), (cell.value for cell in excel[4])))
        drawn = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                drawn.append((position, text))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            reports.person_summary_pdf(month, attendance, {})
        position = next(position for position, text in drawn if text == "Kesinti tutarı")
        self.assertIn(((position[0] + 500, position[1]), str(values["Kesinti tutarı"])), drawn)

    def test_pdf_fits_long_names_and_custom_codes_without_truncating(self):
        month = "2026-03"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        name, long_code = "W" * 60, "W" * 8
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": name,
            "codes": {day: long_code if index == 0 else f"C{index:02d}"
                      for index, day in enumerate(dates)},
            "overtime_hours": 0,
        }]}
        rendered = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                if text in (name, long_code):
                    rendered.append((text, draw.textlength(text, font=kwargs["font"])))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            pdf = reports.person_summary_pdf(month, attendance, {})
        self.assertEqual(len(PdfReader(BytesIO(pdf)).pages), 2)
        name_widths = [width for text, width in rendered if text == name]
        code_widths = [width for text, width in rendered if text == long_code]
        self.assertEqual(len(name_widths), 2)
        self.assertEqual(len(code_widths), 1)
        self.assertTrue(all(width <= 1080 for width in name_widths))
        self.assertLessEqual(code_widths[0], (1240 - 160) // 7 - 54)

    def test_pdf_summary_labels_and_large_values_do_not_overlap(self):
        month = "2026-03"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        label = "Özel kod (WWWWWWWW)"
        value = "9" * 40
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": "Kabul",
            "codes": {dates[0]: "WWWWWWWW"},
            "overtime_hours": 0, "deduction_amount": value,
        }]}
        rendered = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                rendered.append((position, text, draw.textlength(text, font=kwargs["font"])))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            reports.person_summary_pdf(month, attendance, {})
        for label_text, value_text in ((label, "1"), ("Kesinti tutarı", value)):
            position, _, label_width = next(item for item in rendered if item[1] == label_text)
            value_x, _, value_width = next(
                item for item in rendered if item[0] == (position[0] + 500, position[1]) and item[1] == value_text
            )
            self.assertLessEqual(position[0] + label_width + 12, value_x[0] - value_width)
            self.assertGreaterEqual(value_x[0] - value_width, position[0])

    def test_program_pdf_fits_long_name_without_truncating(self):
        month, name = "2026-03", "W" * 60
        staff = [{"id": 1, "name": name}]
        entries = [{"employee_id": 1, "section": "MARKET", "days": {}}]
        rendered = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                if text == name:
                    rendered.append(draw.textlength(text, font=kwargs["font"]))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            self.assertEqual(len(PdfReader(BytesIO(reports.person_program_pdf(month, entries, staff))).pages), 1)
        self.assertEqual(len(rendered), 1)
        self.assertLessEqual(rendered[0], 1080)

    def test_program_pdf_closes_each_person_image_before_creating_the_next(self):
        month = "2026-03"
        staff = [{"id": 1, "name": "Birinci"}, {"id": 2, "name": "İkinci"}]
        entries = [{"employee_id": person["id"], "section": "MARKET", "days": {}} for person in staff]
        original_pages = reports._program_pages
        previous = []
        def capture_pages(*args):
            for image in previous:
                with self.assertRaises(ValueError):
                    image.getpixel((0, 0))
            for image in original_pages(*args):
                previous[:] = [image]
                yield image
        with patch("reports._program_pages", side_effect=capture_pages):
            pdf = reports.person_program_pdf(month, entries, staff)
        self.assertEqual(len(PdfReader(BytesIO(pdf)).pages), 2)
        with self.assertRaises(ValueError):
            previous[0].getpixel((0, 0))
        self.assertEqual(len(PdfReader(BytesIO(reports.person_program_pdf(month, entries, staff, 2))).pages), 1)

    def test_program_pdf_preserves_long_shift_and_note_on_continuation_pages(self):
        month = "2026-03"
        note = ("Uzun not ve açıklama " * 9).strip()
        label = "Vardiya" * 5
        staff = [{"id": 1, "name": "Kabul"}]
        entries = [{"employee_id": 1, "section": "MARKET", "days": {
            "2026-03-31": {"kind": "work", "start": "08:00", "end": "16:00",
                           "shift_label": label, "note": note},
        }}]
        expected = reports.program_days(month, entries, 1)[-1]
        rendered = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                if position[1] >= 259 and position[0] in (388, 908):
                    rendered.append((position[0], text, draw.textlength(text, font=kwargs["font"])))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            pdf = reports.person_program_pdf(month, entries, staff)
        self.assertGreaterEqual(len(PdfReader(BytesIO(pdf)).pages), 2)
        shift = "".join(text for x, text, _ in rendered if x == 388 and text != "—")
        notes = "".join(text for x, text, _ in rendered if x == 908)
        self.assertEqual(shift, expected["text"])
        self.assertEqual(notes, expected["note"])
        for x, _, width in rendered:
            self.assertLessEqual(width, 504 if x == 388 else 244)

    def test_program_pdf_splits_one_very_long_day_across_multiple_pages(self):
        month = "2026-03"
        note = "ABCDE" * 40
        staff = [{"id": 1, "name": "Kabul"}]
        entries = [{"employee_id": 1, "section": f"MARKET {index}", "days": {
            "2026-03-31": {"kind": "work", "start": "08:00", "end": "16:00", "note": note},
        }} for index in range(8)]
        expected = reports.program_days(month, entries, 1)[-1]["note"]
        parts = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                if position[0] == 908 and position[1] >= 259:
                    parts.append(text)
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            pdf = reports.person_program_pdf(month, entries, staff)
        self.assertGreaterEqual(len(PdfReader(BytesIO(pdf)).pages), 3)
        self.assertEqual("".join(parts), expected)

    def test_program_pdf_keeps_multiline_notes_and_blank_lines(self):
        month = "2026-03"
        staff = [{"id": 1, "name": "Kabul"}]
        entries = [{"employee_id": 1, "section": "MARKET", "days": {
            "2026-03-01": {"kind": "work", "start": "08:00", "end": "16:00",
                           "note": "ilk satır\r\n\r\nikinci satır"},
        }}]
        notes = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                if position[0] == 908 and position[1] >= 259:
                    notes.append(text)
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            pdf = reports.person_program_pdf(month, entries, staff)
        self.assertTrue(PdfReader(BytesIO(pdf)).pages)
        self.assertEqual(notes[:3], ["ilk satır", "", "ikinci satır"])

    def test_pdf_includes_zero_holiday_and_night_hours_matching_excel(self):
        month = "2026-02"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": "Kabul", "codes": {dates[0]: "X"},
            "worked_hours": 8, "holiday_hours": 0, "overtime_hours": 3.25, "night_hours": 4.5,
        }]}
        excel = load_workbook(BytesIO(reports.payroll_xlsx(month, attendance)), data_only=True).active
        values = dict(zip((cell.value for cell in excel[3]), (cell.value for cell in excel[4])))
        drawn = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                drawn.append((position, text))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            reports.person_summary_pdf(month, attendance, {})
        for label, header in (("Resmi tatil çalışma saati", "Resmi tatil saat"),
                              ("Gece çalışma saati", "Gece çalışma saat")):
            position = next(position for position, text in drawn if text == label)
            self.assertIn(((position[0] + 500, position[1]), f"{values[header]:g}"), drawn)

    def test_long_person_summary_keeps_all_totals_visible_on_a_continuation_page(self):
        month = "2026-03"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": "Kabul",
            "codes": {day: f"C{index:02d}" for index, day in enumerate(dates)},
            "worked_hours": 20, "holiday_hours": 8, "overtime_hours": 2,
        }]}
        balance = {"people": [{
            "employee_id": 1, "annual_leave_opening_days": 10, "annual_leave_used_days": 3,
            "annual_leave_remaining_days": 7, "sick_days": 2, "unpaid_leave_days": 1,
        }]}
        drawn = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            page_number = len(drawn)
            drawn.append([])
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                drawn[page_number].append((position, text))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            pdf = reports.person_summary_pdf(month, attendance, balance)
        pdf_pages = PdfReader(BytesIO(pdf)).pages
        self.assertEqual(len(pdf_pages), 2)
        for pdf_page in pdf_pages:
            self.assertAlmostEqual(float(pdf_page.mediabox.width), 1240 * 72 / 150, places=1)
            self.assertAlmostEqual(float(pdf_page.mediabox.height), 1754 * 72 / 150, places=1)
        continuation = drawn[1]
        for index in range(len(dates)):
            position = next(position for position, text in continuation if text == f"Özel kod (C{index:02d})")
            self.assertLess(position[1], 1400)
            self.assertIn(((position[0] + 500, position[1]), "1"), continuation)
        self.assertTrue(any(text == "Kalan yıllık izin" and position[1] < 1400
                            for position, text in continuation))
        other = {"employee_id": 2, "name": "İkinci", "codes": {dates[0]: "X"}, "overtime_hours": 0}
        mixed = {**attendance, "rows": [attendance["rows"][0], other]}
        original_person_page = reports._person_page
        previous = []
        def capture_person_pages(*args):
            for image in previous:
                with self.assertRaises(ValueError):
                    image.getpixel((0, 0))
            images = original_person_page(*args)
            previous[:] = images
            return images
        with patch("reports._person_page", side_effect=capture_person_pages):
            self.assertEqual(len(PdfReader(BytesIO(reports.person_summary_pdf(month, mixed, balance))).pages), 3)
        for image in previous:
            with self.assertRaises(ValueError):
                image.getpixel((0, 0))
        self.assertEqual(len(PdfReader(BytesIO(reports.person_summary_pdf(month, mixed, balance, 2))).pages), 1)

    def test_pdf_distinguishes_empty_days_from_custom_code_named_bos(self):
        month = "2026-02"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": "Kabul",
            "codes": {dates[0]: "Boş", dates[1]: "X"},
            "worked_hours": 8, "holiday_hours": 0, "overtime_hours": 0,
        }]}
        excel = load_workbook(BytesIO(reports.payroll_xlsx(month, attendance)), data_only=True).active
        excel_values = dict(zip((cell.value for cell in excel[3]), (cell.value for cell in excel[4])))
        self.assertEqual(excel_values["Boş gün"], 26)
        self.assertEqual(excel_values["Diğer kodlar"], "Boş: 1")
        drawn = []
        original_draw = ImageDraw.Draw
        def capture_draw(image):
            draw = original_draw(image)
            original_text = draw.text
            def capture_text(position, text, *args, **kwargs):
                drawn.append((position, text))
                return original_text(position, text, *args, **kwargs)
            draw.text = capture_text
            return draw
        with patch("reports.ImageDraw.Draw", side_effect=capture_draw):
            reports.person_summary_pdf(month, attendance, {})
        for label, value in (("Özel kod (Boş)", "1"), ("Boş gün (Boş)", "26")):
            position = next(position for position, text in drawn if text == label)
            self.assertIn(((position[0] + 500, position[1]), value), drawn)

    def test_payroll_csv_excel_and_pdf_agree_on_selected_totals(self):
        month = "2026-10"
        dates = [day.isoformat() for day in scheduling.month_dates(month)]
        attendance = {"dates": dates, "rows": [{
            "employee_id": 1, "name": "Kabul",
            "codes": {dates[0]: "X", dates[1]: "X", dates[2]: "H"},
            "worked_hours": 16.5, "holiday_hours": 8.25, "overtime_hours": 2.5,
            "night_hours": 0, "deduction_amount": 12.75,
        }]}
        excel = load_workbook(BytesIO(reports.payroll_xlsx(month, attendance)), data_only=True).active
        excel_values = dict(zip((cell.value for cell in excel[3]), (cell.value for cell in excel[4])))
        csv_rows = list(csv.reader(StringIO(reports.payroll_csv(attendance).decode("utf-8-sig")), delimiter=";"))
        csv_values = dict(zip(csv_rows[0], csv_rows[1]))
        for header, expected in {
            "Çalışılan gün (X)": 2, "Hafta tatili (H)": 1, "Boş gün": 28,
            "Toplam çalışma saat": 16.5, "Resmi tatil saat": 8.25,
            "Fazla mesai saat": 2.5, "Kesinti tutarı": 12.75,
        }.items():
            self.assertEqual(excel_values[header], expected)
            self.assertEqual(csv_values[header], str(expected).replace(".", ","))
        page = PdfReader(BytesIO(reports.person_summary_pdf(month, attendance, {}))).pages[0].images[0].image.convert("L")
        for x, y, value in ((580, 1004, "2"), (1120, 1004, "1"), (580, 1042, "28"),
                            (580, 1160, "16.5"), (1120, 1160, "8.25"),
                            (580, 1198, "2.5"), (1120, 1198, "12.75")):
            actual_image = page.crop((x - 90, y, x, y + 38))
            expected_image = Image.new("L", (90, 38), 255)
            ImageDraw.Draw(expected_image).text((90, 0), value, font=reports._font(24, True),
                                                fill="#1F2A37", anchor="ra")
            actual = {index for index, pixel in enumerate(actual_image.tobytes()) if pixel < 160}
            expected = {index for index, pixel in enumerate(expected_image.tobytes()) if pixel < 160}
            self.assertGreater(len(actual & expected) / len(actual | expected), 0.7, (x, y, value))

    def test_schedule_export_checks_disk_space_before_writing(self):
        staff = [{"id": index, "name": f"Person {index}"} for index in range(scheduling.MAX_MONTH_PERSONNEL)]
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "schedule.xlsx"
            usage = SimpleNamespace(total=1024, used=1024, free=0)
            with patch("scheduling.shutil.disk_usage", return_value=usage) as disk_usage:
                with self.assertRaises(OSError) as failure:
                    scheduling.export_schedule_xlsx(output, "2026-10", [], staff)
            self.assertEqual(failure.exception.errno, errno.ENOSPC)
            disk_usage.assert_called_once_with(Path(folder))
            self.assertFalse(output.exists())

    def test_large_attendance_export_checks_disk_space_before_writing(self):
        rows = [
            {"employee_id": index, "name": f"Person {index}",
             "codes": {day.isoformat(): "X" for day in scheduling.month_dates("2026-10")}}
            for index in range(scheduling.MAX_MONTH_PERSONNEL)
        ]
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "attendance.xlsx"
            usage = SimpleNamespace(total=1024, used=1024, free=0)
            with patch("scheduling.shutil.disk_usage", return_value=usage) as disk_usage:
                with self.assertRaises(OSError) as failure:
                    scheduling.export_attendance_xlsx(output, "2026-10", {"rows": rows})
            self.assertEqual(failure.exception.errno, errno.ENOSPC)
            disk_usage.assert_called_once_with(Path(folder))
            self.assertFalse(output.exists())

    def test_maximum_attendance_export_stays_within_preflight_estimate(self):
        dates = scheduling.month_dates("2026-10")
        rows = [
            {"employee_id": index, "name": f"Person {index}",
             "codes": {day.isoformat(): "X" for day in dates}}
            for index in range(scheduling.MAX_MONTH_PERSONNEL)
        ]
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "attendance.xlsx"
            template = scheduling._template_path("attendance.xlsx")
            estimate = template.stat().st_size + len(rows) * 8192 + 1024 * 1024
            enough_space = SimpleNamespace(total=estimate * 2, used=0, free=estimate * 2)
            with patch("scheduling.shutil.disk_usage", return_value=enough_space):
                scheduling.export_attendance_xlsx(output, "2026-10", {"rows": rows})
            self.assertLessEqual(output.stat().st_size, estimate)

    def test_export_marks_holiday_types_without_replacing_numeric_dates(self):
        holidays = {date(2026, 10, 13): "public", date(2026, 10, 14): "religious"}
        attendance = {"rows": [{"employee_id": 1, "name": "Kabul",
                                "codes": {"2026-10-13": "X", "2026-10-14": "H"}}]}
        with tempfile.TemporaryDirectory() as folder, patch.object(
            scheduling, "_active_holiday", side_effect=lambda day: holidays.get(day)
        ):
            output = Path(folder) / "attendance.xlsx"
            scheduling.export_attendance_xlsx(output, "2026-10", attendance)
            sheet = load_workbook(output).active
            official, religious, ordinary = (sheet.cell(2, 15), sheet.cell(2, 16), sheet.cell(2, 17))
            self.assertEqual((official.value, religious.value, ordinary.value), (13, 14, 15))
            self.assertEqual((official.number_format, religious.number_format), ('0"R"', '0"D"'))
            self.assertNotIn('"R"', ordinary.number_format)
            self.assertNotIn('"D"', ordinary.number_format)
            self.assertIn("R: Resmî tatil", sheet["A1"].value)
            self.assertIn("D: Dinî bayram", sheet["A1"].value)
            self.assertEqual(sheet.cell(3, 15).value.date(), date(2026, 10, 13))
            self.assertEqual((sheet.cell(4, 15).value, sheet.cell(4, 16).value), ("X", "H"))

    def test_pdf_holiday_markers_remain_distinct_without_calendar_colors(self):
        holidays = {date(2026, 10, 13): "public", date(2026, 10, 14): "religious"}
        dates = [day.isoformat() for day in scheduling.month_dates("2026-10")]
        attendance = {"dates": dates, "rows": [{"employee_id": 1, "name": "Kabul",
                      "codes": {}, "overtime_hours": 0}]}
        colors = {category: "#FFFFFF" for category in scheduling.ATTENDANCE_CATEGORY_COLORS}
        with patch.object(scheduling, "_active_holiday", side_effect=lambda day: holidays.get(day)), \
                patch.object(scheduling, "ATTENDANCE_CATEGORY_COLORS", colors):
            output = reports.person_summary_pdf("2026-10", attendance, {})
        page = PdfReader(BytesIO(output)).pages[0].images[0].image.convert("L")
        for day_number, marker in ((13, "R"), (14, "D")):
            slot = date(2026, 10, 1).weekday() + day_number - 1
            x = 80 + (slot % 7) * ((1240 - 160) // 7) + ((1240 - 160) // 7) - 18
            y = 304 + (slot // 7) * 120 + 22
            crop = page.crop((x - 15, y - 14, x + 15, y + 14))
            actual = {index for index, value in enumerate(crop.tobytes()) if value < 160}
            scores = {}
            for candidate in ("R", "D"):
                expected_image = Image.new("L", (30, 28), 255)
                ImageDraw.Draw(expected_image).text((15, 14), candidate, font=reports._font(20, True),
                                                    fill=75, anchor="mm")
                expected = {index for index, value in enumerate(expected_image.tobytes()) if value < 160}
                scores[candidate] = len(actual & expected) / len(actual | expected)
            self.assertGreater(scores[marker], 0.7, scores)
            self.assertGreater(scores[marker], scores["D" if marker == "R" else "R"], scores)


if __name__ == "__main__":
    unittest.main()
