"""Proves that upgrading a deployed database gives the same schema as a fresh install.

Edited historical migrations never re-run on an existing deployment, so a fresh install
passing CI does not show that the deployed database ends up the same. This script:

1. installs the migrations of a deployed revision (``--from``, a git commit) into one
   empty database and upgrades it with this checkout's migrations;
2. installs this checkout's migrations into a second empty database;
3. compares row level security, policies, grants, columns, indexes, constraints and
   triggers between the two, and checks that every table in TENANT_TABLES is secured;
4. downgrades the upgraded database back to the deployed head and compares it with a
   fresh install of the deployed revision, so a traffic rollback finds the schema it knew.

It uses the embedded PostgreSQL from ``gluons.devdb`` and changes nothing outside a
temporary directory. Run it from the repository root:

    python scripts/check_migration_upgrade.py --from 94141d4999748bbeb2e0029cd2d6ea9b6eb3fa2b
"""
from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
NEW_API = REPO / "apps" / "api"
sys.path.insert(0, str(NEW_API / "src"))

from gluons import devdb
from sqlalchemy import create_engine, text

CATALOG = {
    "row security": "select relname, relrowsecurity, relforcerowsecurity from pg_class "
                    "where relkind = 'r' and relnamespace = 'public'::regnamespace",
    "policies": "select tablename, policyname, cmd, roles::text, qual, with_check from pg_policies where schemaname = 'public'",
    "grants": "select table_name, grantee, privilege_type from information_schema.role_table_grants "
              "where table_schema = 'public' and grantee in ('gluons_app', 'gluons_system')",
    "columns": "select table_name, column_name, data_type, is_nullable, column_default "
               "from information_schema.columns where table_schema = 'public'",
    "indexes": "select tablename, indexname, indexdef from pg_indexes where schemaname = 'public'",
    "constraints": "select conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
                   "from pg_constraint where connamespace = 'public'::regnamespace",
    "triggers": "select event_object_table, trigger_name, action_statement "
                "from information_schema.triggers where trigger_schema = 'public'",
}


def _extract_api(commit: str, into: Path) -> Path:
    """Unpack apps/api at the deployed commit, without touching the working tree."""
    archive = subprocess.run(["git", "archive", "--format=tar", commit, "apps/api"],
                             cwd=REPO, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(into, filter="data")
    return into / "apps" / "api"


def _alembic(api: Path, db: devdb.LocalDatabase, *args: str) -> str:
    env = {**os.environ, **db.environment(), "GLUONS_DEV_ROLE_PASSWORDS": "1", "PYTHONPATH": str(api / "src")}
    result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=api, env=env,
                            check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _catalog(db: devdb.LocalDatabase) -> dict[str, set[tuple[str, ...]]]:
    engine = create_engine(db.migration_url)
    try:
        with engine.connect() as conn:
            return {name: {tuple(map(str, row)) for row in conn.execute(text(query))} for name, query in CATALOG.items()}
    finally:
        engine.dispose()


def _compare(label: str, left: dict, right: dict) -> list[str]:
    problems = []
    for name in CATALOG:
        if left[name] != right[name]:
            only_left, only_right = sorted(left[name] - right[name])[:5], sorted(right[name] - left[name])[:5]
            problems.append(f"{label}: {name} differ. Only in the first: {only_left}. Only in the second: {only_right}.")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="commit", required=True, help="the deployed commit to upgrade from")
    args = parser.parse_args()
    from gluons.db.models import TENANT_TABLES

    work = Path(tempfile.mkdtemp(prefix="gluons-upgrade-check-"))
    old_api = _extract_api(args.commit, work / "deployed")
    cluster = work / "pgdata"
    upgraded = devdb.start(cluster, database="upgraded")
    fresh = devdb.start(cluster, database="fresh")
    deployed = devdb.start(cluster, database="deployed")
    problems: list[str] = []

    _alembic(old_api, upgraded, "upgrade", "head")
    deployed_head = _alembic(old_api, upgraded, "current").split()[0]
    _alembic(NEW_API, upgraded, "upgrade", "head")
    _alembic(NEW_API, fresh, "upgrade", "head")
    heads = _alembic(NEW_API, fresh, "heads").splitlines()
    if len(heads) != 1:
        problems.append(f"Expected one Alembic head, found {heads}.")
    print(f"Upgraded {deployed_head} -> {heads[0].split()[0]}")

    after_upgrade = _catalog(upgraded)
    problems += _compare("Upgrade compared with a fresh install", after_upgrade, _catalog(fresh))
    secured = {row[0] for row in after_upgrade["row security"] if row[1:] == ("True", "True")}
    unsecured = sorted(set(TENANT_TABLES) - secured)
    if unsecured:
        problems.append(f"Tenant tables without forced row level security after the upgrade: {unsecured}.")
    app_grants = {row[0] for row in after_upgrade["grants"] if row[1] == "gluons_app"}
    ungranted = sorted(set(TENANT_TABLES) - app_grants)
    if ungranted:
        problems.append(f"Tenant tables the application role cannot use after the upgrade: {ungranted}.")

    _alembic(NEW_API, upgraded, "downgrade", deployed_head)
    _alembic(old_api, deployed, "upgrade", "head")
    problems += _compare("Downgrade compared with the deployed revision", _catalog(upgraded), _catalog(deployed))

    for problem in problems:
        print(problem)
    if not problems:
        print("The upgrade matches a fresh install, and the downgrade matches the deployed revision.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
