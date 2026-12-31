"""Container entrypoint for the public demo: embedded PostgreSQL, migrations, skills, worker, API.

Used only by infra/demo. The database lives on the instance's in-memory disk, so every new
instance starts empty and each visitor builds a fresh fictional business. Nothing is kept.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    if os.environ.get("GLUONS_ENV") != "demo":
        raise SystemExit("demo_host runs only with GLUONS_ENV=demo")
    from gluons import devdb

    db = devdb.start(Path(os.environ.get("GLUONS_DEMO_PGDATA") or tempfile.mkdtemp(prefix="gluons-pg-")))
    os.environ.update(db.environment())
    devdb.migrate(db)
    subprocess.run([sys.executable, "-m", "gluons.cli", "skills-sync"], check=True)  # noqa: S603 - fixed argv
    worker = subprocess.Popen([sys.executable, "-m", "gluons.cli", "worker"])  # noqa: S603 - fixed argv
    try:
        import uvicorn

        # A container answers on every address. scripts/public_demo.py keeps it to the computer it runs on.
        uvicorn.run("gluons.api.app:app", host=os.environ.get("GLUONS_DEMO_BIND", "0.0.0.0"), port=int(os.environ.get("PORT", "8080")),  # noqa: S104 - container
                    access_log=False, proxy_headers=True, forwarded_allow_ips="*")
        return 0
    finally:
        worker.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
