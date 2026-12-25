"""Simulated time for one disposable database and one process.

Product code asks `core.utcnow` for the time and leaves some timestamps to PostgreSQL's `now()`.
Both are moved to the invented week here, so windows, expiries and backoff behave as they would.
Only the throwaway pilot database is altered, and only its column defaults.
"""
from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, create_engine, text

from gluons import core

_FUNCTION = """
create table sim_clock (offset_seconds double precision not null);
insert into sim_clock values (0);
create function sim_now() returns timestamptz language sql stable security definer set search_path = public, pg_temp
  as $$ select transaction_timestamp() + make_interval(secs => (select offset_seconds from sim_clock)) $$;
"""


class SimClock:
    """Real time plus an offset. It runs forward by itself and can jump ahead, never back."""

    def __init__(self, migration_url: str) -> None:
        self._engine: Engine = create_engine(migration_url, isolation_level="AUTOCOMMIT")
        self._offset = timedelta(0)
        self._replaced: list[tuple[Any, Any]] = []

    def now(self) -> datetime:
        return datetime.now(UTC) + self._offset

    def install(self) -> None:
        with self._engine.connect() as connection:
            connection.execute(text(_FUNCTION))
            columns = connection.execute(text(
                "select table_name, column_name from information_schema.columns "
                "where table_schema = 'public' and column_default = 'now()'")).all()
            for table, column in columns:
                connection.execute(text(f'alter table "{table}" alter column "{column}" set default sim_now()'))
        original = core.utcnow
        for name, module in list(sys.modules.items()):
            if name.partition(".")[0] == "gluons" and getattr(module, "utcnow", None) is original:
                self._replaced.append((module, original))
                module.utcnow = self.now

    def jump(self, moment: datetime) -> None:
        ahead = moment - self.now()
        if ahead <= timedelta(0):
            return
        self._offset += ahead
        with self._engine.connect() as connection:
            connection.execute(text("update sim_clock set offset_seconds = :s"), {"s": self._offset.total_seconds()})

    def restore(self) -> None:
        for module, original in self._replaced:
            module.utcnow = original
        self._replaced.clear()
        self._engine.dispose()
