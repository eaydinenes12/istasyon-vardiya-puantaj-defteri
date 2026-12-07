import contextlib
from email.message import Message
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from http_request_safety import discard_rejected_body


class RejectedBodyTests(unittest.TestCase):
    def test_untrusted_framing_is_not_awaited(self):
        examples = (
            [("Content-Length", "1000001")],
            [("Content-Length", "2"), ("Content-Length", "2")],
            [("Content-Length", "2"), ("Transfer-Encoding", "chunked")],
            [("Content-Length", "2"), ("Expect", "100-continue")],
        )
        for fields in examples:
            with self.subTest(fields=fields):
                headers = Message()
                for name, value in fields:
                    headers.add_header(name, value)
                handler = SimpleNamespace(headers=headers, connection=Mock(), rfile=Mock())
                with contextlib.redirect_stderr(io.StringIO()) as log:
                    discard_rejected_body(handler)
                handler.connection.gettimeout.assert_not_called()
                handler.connection.settimeout.assert_not_called()
                handler.rfile.read1.assert_not_called()
                self.assertIn("güvenli sınır dışında", log.getvalue())


if __name__ == "__main__":
    unittest.main()
