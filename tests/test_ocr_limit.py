import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import ocr_windows


@unittest.skipUnless(os.name == "nt", "Windows OCR path")
class OcrEvidenceLimitTests(unittest.TestCase):
    def test_limit_returns_all_rows_or_rejects_without_partial_result(self):
        pdf = MagicMock()
        pdf.__getitem__.return_value.get_size.return_value = (100, 100)
        output = SimpleNamespace(returncode=0, stdout=json.dumps({"pages": [[]]}).encode())
        rows = [{"cells": ("test",), "bounds": (0, 0, 1, 1)}] * 1000
        with (
            patch.object(ocr_windows.pdfium, "PdfDocument", return_value=pdf),
            patch.object(ocr_windows.subprocess, "run", return_value=output),
            patch.object(ocr_windows, "_lines_to_rows", return_value=rows),
            patch.object(ocr_windows, "_crop_ocr_region", return_value="image"),
            patch("PIL.Image.open") as image_open,
        ):
            image_open.return_value.__enter__.return_value = MagicMock()
            result = ocr_windows.recognize_pdf_pages_with_evidence(b"pdf", [0])
            self.assertEqual(len(result["tables"][0]), 1000)
            self.assertEqual(len(result["evidence"]), 1000)
            rows.append(rows[0])
            with self.assertRaisesRegex(ValueError, "1000 OCR satırı.*belge okunamadı"):
                ocr_windows.recognize_pdf_pages_with_evidence(b"pdf", [0])
