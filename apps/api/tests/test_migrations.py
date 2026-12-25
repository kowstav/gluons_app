"""A fresh install reaches head, and the business-engine migrations downgrade and re-apply cleanly."""
from __future__ import annotations

import os
import subprocess
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from conftest import REPO_ROOT

# The last revision before the business engine. Downgrading to it removes every table it added.
BEFORE_ENGINE = "0021_alert_routing"
ENGINE_TABLES = ("discovery_sessions", "provider_webhook_endpoints", "provider_webhook_events")


def _alembic(url: str, *args: str) -> None:
    env = {**os.environ, "GLUONS_MIGRATION_DATABASE_URL": url, "GLUONS_DEV_ROLE_PASSWORDS": "1"}
    subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO_ROOT / "apps" / "api", env=env, check=True,  # noqa: S603
                   capture_output=True)


def _tables(url: str) -> dict[str, tuple[bool, bool]]:
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("select relname, relrowsecurity, relforcerowsecurity from pg_class "
                                     "where relkind = 'r' and relnamespace = 'public'::regnamespace")).all()
    finally:
        engine.dispose()
    return {row.relname: (row.relrowsecurity, row.relforcerowsecurity) for row in rows}


def test_fresh_install_downgrade_and_reapply(database):
    admin = make_url(database.migration_url)
    name = f"gluons_migrations_{os.getpid()}"
    engine = create_engine(admin.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with engine.connect() as conn:
        conn.execute(text(f'drop database if exists "{name}"'))
        conn.execute(text(f'create database "{name}"'))
    url = admin.set(database=name).render_as_string(hide_password=False)
    try:
        _alembic(url, "upgrade", "head")
        tables = _tables(url)
        for table in ENGINE_TABLES:
            assert tables[table] == (True, True), table
        _alembic(url, "downgrade", BEFORE_ENGINE)
        assert not set(ENGINE_TABLES) & set(_tables(url))
        _alembic(url, "upgrade", "head")
        assert all(_tables(url)[table] == (True, True) for table in ENGINE_TABLES)
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'drop database if exists "{name}" with (force)'))
        engine.dispose()
