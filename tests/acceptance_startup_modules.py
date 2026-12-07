"""Verify startup profiling in a real WebView2 window with a temporary database."""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(folder):
    os.environ.update({
        "TEMP": str(folder),
        "TMP": str(folder),
        "WEBVIEW2_USER_DATA_FOLDER": str(folder / "browser"),
        "NO_PROXY": "127.0.0.1,localhost",
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": (
            "--disable-background-networking --disable-component-update --disable-sync "
            "--disable-quic --proxy-server=http://127.0.0.1:0 "
            "--proxy-bypass-list=127.0.0.1;localhost"
        ),
    })
    tempfile.tempdir = str(folder)
    import main
    import webview
    from storage import Store

    path = folder / "startup.sqlite3"
    original = webview.create_window
    failures = []
    completed = threading.Event()

    def create_window(*args, **kwargs):
        window = original(*args, **kwargs)
        watchdog = threading.Timer(45, window.destroy)
        watchdog.daemon = True
        watchdog.start()

        def verify():
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    with Store(path) as store:
                        history = store._setting("startup_performance", [])
                    if history and history[-1].get("initialization"):
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError("Startup sample was not recorded")
                sample = history[-1]
                assert "modules" in sample["stages_ms"]
                assert sample["total_ms"] >= sample["stages_ms"]["modules"]
                assert sample["initialization"]["outcome"] == "complete", sample
                assert sample["initialization"]["total_ms"] >= sample["stages_ms"]["modules"], sample
                window.evaluate_js("openTechnicalErrors(); true")
                while time.monotonic() < deadline:
                    text = window.evaluate_js(
                        "document.querySelector('#technical-errors-dialog')?.innerText || ''"
                    )
                    if "Uygulama modülleri" in text and "Ana akış tamamlandı" in text:
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError("Module stage was not shown in diagnostics")
            except Exception as exc:
                failures.append(exc)
            finally:
                completed.set()
                watchdog.cancel()
                window.destroy()

        window.events.loaded += lambda: threading.Thread(target=verify, daemon=True).start()
        return window

    webview.create_window = create_window
    try:
        result = main.main(data_path=path, module_import_seconds=main._MODULE_IMPORT_SECONDS)
    finally:
        webview.create_window = original
    if result != 0 or not completed.is_set():
        raise AssertionError("Application did not complete startup verification")
    if failures:
        raise failures[0]
    print("Startup module and initialization timing and diagnostics: OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temporary:
        run(Path(temporary))
