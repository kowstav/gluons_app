"""Isolated real API and PostgreSQL for browser QA; cleans temporary cluster on exit."""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "apps" / "api" / "src"))


def _pid_exists(pid: int) -> bool:
    return pid > 0 and psutil.pid_exists(pid)


def _sweep_stale_temp_clusters() -> None:
    """Remove abandoned gluons-web-e2e-* temp clusters once all recorded PIDs have exited."""
    for entry in Path(tempfile.gettempdir()).glob("gluons-web-e2e-*"):
        if not entry.is_dir():
            continue
        pids: set[int] = set()
        parts = entry.name.split("-")
        # Expected prefix: gluons-web-e2e-<pid>-<random>
        if len(parts) >= 5 and parts[3].isdigit():
            pids.add(int(parts[3]))
        handle_file = entry / ".handle_pids.json"
        if handle_file.is_file():
            with contextlib.suppress(OSError, ValueError):
                loaded = json.loads(handle_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    pids.update(int(pid) for pid in loaded if str(pid).isdigit())
        postmaster_file = entry / "postmaster.pid"
        if postmaster_file.is_file():
            with contextlib.suppress(OSError, ValueError):
                first_line = postmaster_file.read_text(encoding="utf-8").partition("\n")[0].strip()
                if first_line.isdigit():
                    pids.add(int(first_line))
        if not pids or any(_pid_exists(pid) for pid in pids):
            continue
        shutil.rmtree(entry, ignore_errors=True)


def _cleanup_shared_database(db_url: str, db_name: str) -> None:
    admin_url = make_url(db_url).set(database="postgres")
    with create_engine(admin_url, isolation_level="AUTOCOMMIT").connect() as conn:
        conn.execute(text(f'drop database if exists "{db_name}" with (force)'))


def main() -> None:
    from gluons import devdb
    from gluons.config import get_settings
    from gluons.db.session import reset_engines

    explicit_pgdata = (os.environ.get("GLUONS_E2E_PGDATA") or "").strip()
    temp_root: Path | None = None
    if explicit_pgdata:
        pgdata = Path(explicit_pgdata)
        cleanup_mode = "stop"
    else:
        _sweep_stale_temp_clusters()
        temp_root = Path(tempfile.mkdtemp(prefix=f"gluons-web-e2e-{os.getpid()}-"))
        pgdata = temp_root
        cleanup_mode = "delete"

    db_name = f"gluons_web_e2e_{os.getpid()}_{secrets.token_hex(4)}"
    db = devdb.start(pgdata, database=db_name, cleanup_mode=cleanup_mode)
    os.environ.update(db.environment())
    mail_override = (os.environ.get("GLUONS_E2E_MAIL_DIR") or "").strip()
    mail_dir = Path(mail_override) if mail_override else ROOT / "apps" / "web" / ".e2e-mail"
    mail_dir.mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "GLUONS_ENV": "test",
        # Both browser projects use one loopback address. Rate limits have API tests.
        "GLUONS_RATE_LIMITS_ENABLED": "false",
        "GLUONS_DEMO_MODE": "true",
        "GLUONS_MAIL_TRANSPORT": "file",
        "GLUONS_MAIL_DIR": str(mail_dir),
        "GLUONS_PUBLIC_API_URL": "http://localhost:8001",
        "GLUONS_PUBLIC_WEB_URL": "http://localhost:3001",
        "GLUONS_ALLOWED_WEB_ORIGINS": "http://localhost:3001",
        "GLUONS_GOOGLE_CLIENT_ID": "",
        "GLUONS_GOOGLE_CLIENT_SECRET": "",
        "GLUONS_GOOGLE_SIGN_IN_ENABLED": "true",
        "GLUONS_GOOGLE_SIGN_IN_CLIENT_ID": "browser-test-client",
        "GLUONS_GOOGLE_SIGN_IN_CLIENT_SECRET": "browser-test-placeholder",
    })
    devdb.migrate(db)
    get_settings.cache_clear()
    reset_engines()

    from datetime import timedelta

    from gluons import google_identity, second_factor
    from gluons.runtime import worker

    # Account recovery waits three days. Browser tests cannot, so only this test server shortens it.
    second_factor.RECOVERY_WAIT = timedelta(seconds=6)

    # A stand-in for Google. The "code" names who signs in, and real token checks have API tests.
    google_identity.exchange_code = lambda *, code, **_: code

    def who(token: str, **_: object) -> google_identity.VerifiedIdentity:
        subject, _separator, email = token.partition("~")
        return google_identity.VerifiedIdentity("https://accounts.google.com", subject, email, "Synthetic Person")

    google_identity.verify_id_token = who

    stop = threading.Event()

    def advance() -> None:
        while not stop.is_set():
            worker.drain()
            time.sleep(0.25)

    worker_thread = threading.Thread(target=advance, daemon=True)
    worker_thread.start()

    import simulated_orders
    import uvicorn

    simulated_orders.add()
    server = uvicorn.Server(
        uvicorn.Config("gluons.api.app:app", host="127.0.0.1", port=8001, log_level="warning", access_log=False)
    )

    def _request_shutdown(_signum, _frame) -> None:
        server.should_exit = True

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _request_shutdown)

    try:
        server.run()
    finally:
        stop.set()
        worker_thread.join(timeout=2)
        reset_engines()
        if temp_root is not None:
            try:
                db.server.cleanup()
            except OSError:
                with contextlib.suppress(OSError):
                    db.server.stop()
                shutil.rmtree(temp_root, ignore_errors=True)
        else:
            with contextlib.suppress(Exception):
                _cleanup_shared_database(db.migration_url, db_name)
            with contextlib.suppress(OSError):
                db.server.stop()


if __name__ == "__main__":
    main()
