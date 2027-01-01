"""The real Gluons API on a throwaway database, for the Apple app's tests and for running the app locally.

    .venv/bin/python apps/apple/scripts/test_server.py --port 8000 --data .pgdata/apple

A second port (--control) seeds businesses for tests. Records come from the real order workflow against the labelled
ERP simulator, so the app reads what production code wrote. Nothing external is contacted, and it listens on this
machine only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "apps" / "sandbox_erp"), str(ROOT / "apps" / "api" / "tests")]


def _serve(app: Any, port: int) -> threading.Thread:
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise SystemExit(f"Port {port} is not free.")
        time.sleep(0.02)
    return thread


def _seed(erp: Any, erp_url: str) -> dict[str, Any]:
    """One owner with a ready order, an unclear order, an unanswered write, a stopped job and a second, empty business."""
    from gluons import events, identity, queue
    from gluons.actions import ProviderError
    from gluons.connectors.erpnext import ErpOrderConnector
    from gluons.core import utcnow
    from gluons.db.models import Approval, Incident, Job, Organization, Run
    from gluons.db.session import tenant_tx
    from gluons.runtime import engine, worker
    from helpers import PASSWORD, World, drain, order_event
    from sqlalchemy import select, update
    from test_order_vertical import approve, pending_approval, run_row

    world = World.create("Harbor Foods")
    second = identity.create_organization(world.user_id, "Second Business")
    world.connect_erp(erp_url)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        session.execute(update(Organization).where(Organization.id == world.tenant_id).values(timezone="America/Los_Angeles", country="US"))
    task = world.supervised_automation()["id"]

    done = order_event(world, task, "done", "1 case FISH-1")["run_id"]
    drain()
    approve(world, pending_approval(world, done).id)
    drain()

    def unreachable(*args: Any, **kwargs: Any) -> None:
        raise ProviderError("ambiguous", "timed out")

    lost = order_event(world, task, "lost", "3 cases FISH-1")["run_id"]
    drain()
    erp.fault(drop_response_next=True)
    approve(world, pending_approval(world, lost).id)
    # Gluons looks for the order again after two seconds. On a slow computer that falls inside this drain, so the ERP is already out of reach.
    with patch.object(ErpOrderConnector, "lookup", unreachable):
        drain()
        for _ in range(engine.MAX_STEP_ATTEMPTS + 1):
            if run_row(world, lost).status != "reconciliation_required":
                engine.advance(world.tenant_id, lost, "test")
        # Those turns were taken by hand, so the one the queue still holds is left over. On a slow computer it comes due further down,
        # when the ERP answers again, and the order settles by itself.
        with tenant_tx(world.tenant_id) as session:
            session.execute(update(Job).where(Job.dedupe_key == f"run.advance:{lost}", Job.status == "queued").values(status="done", finished_at=utcnow()))

    def fails(job: Any, worker_id: str) -> None:
        raise RuntimeError("stopped for a test")

    with patch.dict(worker.HANDLERS, {"gmail.ingest": fails}):
        with tenant_tx(world.tenant_id) as session:
            queue.enqueue(session, "gmail.ingest", {"connection_id": "con_x", "message_id": "m1"}, tenant_id=world.tenant_id, max_attempts=1)
        drain()

    for event, text in (("ready", "2 cases FISH-1\n1 bag rice"), ("second", "4 cases FISH-1"), ("unclear", "2 tins of oil\n1 bag rice")):
        order_event(world, task, event, text)
    drain()
    with tenant_tx(world.tenant_id) as session:
        for title in ("Blank price went up 9%", "Blank price went up 9%"):
            events.notify(session, world.tenant_id, kind="cost_drift", title=title, severity="action", body="Test data", link="/live")
        approvals = {row.kind: row.id for row in session.scalars(select(Approval).where(Approval.status == "pending").order_by(Approval.created_at.desc()))}
        incidents = [row.kind for row in session.scalars(select(Incident).where(Incident.status == "open"))]
        waiting = session.scalar(select(Run.status).where(Run.id == lost))
    if waiting != "reconciliation_required" or set(approvals) < {"review"}:
        raise RuntimeError(f"The seed no longer produces what the app tests need: {waiting}, {approvals}")
    return {"email": world.email, "password": PASSWORD, "organization": world.tenant_id, "second_organization": second, "automation": task,
            "finished_run": done, "lost_run": lost, "approvals": approvals, "open_incidents": incidents}


def _seed_pictures(erp: Any, erp_url: str) -> dict[str, Any]:
    """The practice business in the App Store pictures: a week with nothing wrong in it, one order to approve and one to read."""
    from gluons.core import utcnow
    from gluons.db.models import Approval, Notification, Organization
    from gluons.db.session import tenant_tx
    from helpers import PASSWORD, World, drain, order_event
    from sqlalchemy import select, update
    from test_order_vertical import approve, pending_approval

    world = World.create("Harbor Foods")
    world.connect_erp(erp_url)
    with tenant_tx(world.tenant_id, world.user_id) as session:
        session.execute(update(Organization).where(Organization.id == world.tenant_id).values(timezone="America/Los_Angeles", country="US"))
    task = world.supervised_automation()["id"]
    for number, text in enumerate(("2 cases FISH-1", "3 bags rice", "1 case FISH-1\n4 bags rice", "5 cases FISH-1")):
        done = order_event(world, task, f"order-{4101 + number}", text)["run_id"]
        drain()
        approve(world, pending_approval(world, done).id)
        drain()
    order_event(world, task, "order-4105", "2 tins of oil\n1 bag rice")
    order_event(world, task, "order-4106", "2 cases FISH-1\n1 bag rice")
    drain()
    with tenant_tx(world.tenant_id) as session:
        waiting = {row.kind: row.id for row in session.scalars(select(Approval).where(Approval.status == "pending"))}
        # The finished orders' requests were answered above, so only the two that wait are still unread.
        session.execute(update(Notification).where(Notification.link.not_in([f"/approvals/{row}" for row in waiting.values()])).values(
            acknowledged_at=utcnow(), acknowledged_by=world.user_id, read_at=utcnow()))
    if set(waiting) != {"action", "review"}:
        raise RuntimeError(f"The pictures need one order to approve and one to read: {waiting}")
    return {"email": world.email, "password": PASSWORD, "organization": world.tenant_id, "automation": task, "finished_run": done, "approvals": waiting}


def _control(erp: Any, erp_url: str, mail_dir: Path, push_dir: Path) -> Any:
    from fastapi import FastAPI
    from gluons import push
    from helpers import World, drain

    app = FastAPI()
    # One worker serves every test business, and an ERP fault hits whoever writes next. So seeding takes turns.
    turn = threading.Lock()

    @app.post("/world")
    def world() -> dict[str, Any]:
        with turn:
            return _seed(erp, erp_url)

    @app.post("/picture-world")
    def pictures() -> dict[str, Any]:
        with turn:
            return _seed_pictures(erp, erp_url)

    @app.post("/empty-world")
    def empty() -> dict[str, Any]:
        from helpers import PASSWORD

        created = World.create("Quiet Business")
        return {"email": created.email, "password": PASSWORD, "organization": created.tenant_id}

    @app.post("/new-person")
    def person() -> dict[str, str]:
        from helpers import PASSWORD, make_user

        return {"email": make_user()[1], "password": PASSWORD}

    @app.post("/drain")
    def run_worker() -> dict[str, int]:
        with turn:
            return {"jobs": drain(), "pushed": push.deliver()}

    @app.get("/erp-orders")
    def orders() -> dict[str, int]:
        return {"count": len(erp.orders())}

    @app.get("/email-code")
    def email_code(to: str) -> dict[str, str | None]:
        found = [json.loads(path.read_text()) for path in mail_dir.glob("*.json")]
        mine = sorted((item for item in found if item["to"] == to), key=lambda item: item["at"])
        match = re.search(r"\b\d{8}\b", mine[-1]["body"]) if mine else None
        return {"code": match.group() if match else None}

    @app.get("/pushed")
    def pushed(organization: str) -> dict[str, list[Any]]:
        sent = [json.loads(path.read_text()) for path in push_dir.glob("*.apns")]
        return {"alerts": [item for item in sent if item["gluons"]["organization_id"] == organization]}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--control", type=int, default=8009)
    parser.add_argument("--erp", type=int, default=8019)
    parser.add_argument("--data", type=Path, default=ROOT / ".pgdata" / "apple")
    parser.add_argument("--demo", action="store_true", help="offer the labelled demo business on the sign-in screen")
    args = parser.parse_args()
    data = args.data.resolve()
    from gluons import devdb

    # scripts/test.sh ends this with a plain kill. Leaving through SystemExit stops the database too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    db = devdb.start(data / "postgres", cleanup_mode="stop")
    files = data / "files"
    os.environ.update(db.environment())
    os.environ.update({"GLUONS_ENV": "test", "GLUONS_RATE_LIMITS_ENABLED": "false", "GLUONS_MAIL_DIR": str(files / "mail"),
                       "GLUONS_PUSH_TRANSPORT": "file", "GLUONS_PUSH_DIR": str(files / "push"), "GLUONS_DEMO_MODE": "true" if args.demo else "false",
                       "SANDBOX_ERP_DB": str(files / "erp.sqlite3")})
    files.mkdir(parents=True, exist_ok=True)
    devdb.migrate(db)
    from conftest import Erp
    from gluons.api.app import app
    from sandbox_erp import app as erp_app

    erp_url = f"http://127.0.0.1:{args.erp}"
    _serve(erp_app, args.erp)
    erp = Erp(erp_url)
    erp.reset()
    _serve(_control(erp, erp_url, files / "mail", files / "push"), args.control)
    print(f"READY api=http://localhost:{args.port} control=http://127.0.0.1:{args.control}", flush=True)  # noqa: T201
    api = _serve(app, args.port)
    try:
        while api.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
