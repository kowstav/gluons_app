"""The check CI runs inside the containers, run here against the test database and a worker thread."""
from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

import pytest

from gluons.config import get_settings
from gluons.runtime import worker


@pytest.fixture
def smoke():
    spec = importlib.util.spec_from_file_location("compose_smoke", Path(__file__).resolve().parents[3] / "scripts/compose_smoke.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_one_order_goes_all_the_way(database, sandbox_erp, smoke, monkeypatch, capsys):
    monkeypatch.setattr(smoke, "get_settings", lambda: get_settings().model_copy(update={"env": "local", "sandbox_erp_url": sandbox_erp}))
    stop = threading.Event()

    def work():
        while not stop.is_set():
            if worker.run_once("compose-check") == 0:
                time.sleep(0.05)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        smoke.main()
    finally:
        stop.set()
        thread.join(timeout=10)
    assert "PASSED (simulator)" in capsys.readouterr().out


def test_it_reports_a_worker_that_never_answers_and_refuses_a_hosted_database(database, sandbox_erp, smoke, monkeypatch):
    with pytest.raises(SystemExit, match="Refused"):
        smoke.main()
    monkeypatch.setattr(smoke, "get_settings", lambda: get_settings().model_copy(update={"env": "local", "sandbox_erp_url": sandbox_erp}))
    monkeypatch.setattr(smoke, "LIMIT", 1)
    with pytest.raises(SystemExit, match="FAILED: the question"):
        smoke.main()
