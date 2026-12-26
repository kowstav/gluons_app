"""Plays many businesses sending orders at once, on this machine only, and says how long people and orders waited.

    python scripts/load_test.py                         # 10 businesses, 20 orders each, 4 workers
    python scripts/load_test.py --businesses 50 --orders 40 --workers 8 --out load.json

It starts a throwaway PostgreSQL cluster and the labelled ERP simulator, contacts nothing else and deletes both. The
numbers describe this computer and a simulator, so they show how the queue behaves under load, not how fast a hosted
Gluons is. It exits with 1 when an order is lost, written twice, or slower than the targets in docs/runbooks/TARGETS.md.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {"question_p95_seconds": 60, "record_p95_seconds": 60, "page_p95_ms": 500}


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, -(-95 * len(ordered) // 100) - 1)]


def _summary(values: list[float], digits: int = 2) -> dict[str, float]:
    return {"median": round(statistics.median(values), digits), "p95": round(_p95(values), digits), "longest": round(max(values), digits)}


def _serve(app, port: int):
    import httpx
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        try:
            httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
            return server, f"http://127.0.0.1:{port}"
        except httpx.TransportError:
            time.sleep(0.05)
    raise RuntimeError("the simulator did not start")


def play(businesses: int, orders: int, workers: int, base: str, port: int) -> dict:
    import httpx
    from gluons import approvals
    from gluons.api.app import app
    from gluons.core import utcnow
    from gluons.db.models import ActionReceipt, Approval, Job, Run
    from gluons.db.session import system_tx, tenant_tx
    from gluons.runtime import lifecycle, worker
    from helpers import PASSWORD, World
    from sqlalchemy import func, select

    worlds = []
    for number in range(businesses):
        world = World.create(f"Load {number}")
        world.connect_erp(base)
        worlds.append((world, world.supervised_automation()["id"]))
    tomorrow = utcnow().date() + timedelta(days=3)
    stop = threading.Event()

    def work(name: str) -> None:
        while not stop.is_set():
            if worker.run_once(name) == 0:
                time.sleep(0.05)

    def send(job) -> tuple[str, str]:
        (world, automation), number = job
        day = tomorrow + timedelta(days=number // 40)
        return world.tenant_id, lifecycle.submit_event(world.tenant_id, automation, source="email", source_event_id=f"load-{number}", payload={
            "text": f"{number % 40 + 1} cases FISH-1\nDeliver {day.isoformat()}", "sender": "orders@harbor-bistro.com", "channel": "email"})["run_id"]

    def count(model, *where) -> int:
        with system_tx() as session:
            return session.scalar(select(func.count()).select_from(model).where(*where)) or 0

    def wait_for(done, limit: float) -> None:
        end = time.monotonic() + limit
        while not done() and time.monotonic() < end:
            time.sleep(0.1)

    total = businesses * orders
    limit = max(60, total * 0.5)
    threads = [threading.Thread(target=work, args=(f"load-{number}",), daemon=True) for number in range(workers)]
    [thread.start() for thread in threads]
    ages: list[float] = []
    began = time.monotonic()
    # Orders arrive in turn from every business, as they would, not one business after another.
    jobs = [(world, number) for number in range(orders) for world in worlds]
    with ThreadPoolExecutor(8) as pool:
        sent = list(pool.map(send, jobs))

    def asked() -> bool:
        with system_tx() as session:
            oldest = session.scalar(select(func.min(Job.run_at)).where(Job.status == "queued", Job.run_at <= utcnow()))
        if oldest is not None:
            ages.append((utcnow() - oldest).total_seconds())
        return count(Approval, Approval.status == "pending") >= total

    wait_for(asked, limit)
    asked_after = time.monotonic() - began
    # Pages, while the queue is still warm.
    server, url = _serve(app, port)
    pages: list[float] = []

    def browse(world) -> None:
        with httpx.Client(base_url=url, timeout=30) as client:
            token = client.post("/v1/auth/login", json={"email": world.email, "password": PASSWORD}).json()["csrf_token"]
            client.post(f"/v1/organizations/{world.tenant_id}/select", headers={"X-CSRF-Token": token, "Origin": "http://localhost:3000"})
            for path in ("/v1/approvals?status=pending", "/v1/automations", "/v1/notifications") * 5:
                start = time.monotonic()
                client.get(path).raise_for_status()
                pages.append((time.monotonic() - start) * 1000)

    def decide(world) -> None:
        with tenant_tx(world.tenant_id, world.user_id) as session:
            waiting = list(session.scalars(select(Approval.id).where(Approval.status == "pending")))
        for approval in waiting:
            with tenant_tx(world.tenant_id, world.user_id) as session:
                approvals.decide(session, world.owner, approval, "approve")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(browse, [world for world, _ in worlds]))
        list(pool.map(decide, [world for world, _ in worlds]))
    wait_for(lambda: count(Run, Run.status.in_(("completed", "failed", "reconciliation_required"))) >= total, limit)
    stop.set()
    [thread.join(timeout=10) for thread in threads]
    server.should_exit = True

    questions, records = [], []
    with system_tx() as session:
        for run, approval, receipt in session.execute(select(Run, Approval, ActionReceipt).outerjoin(Approval, Approval.run_id == Run.id)
                                                      .outerjoin(ActionReceipt, ActionReceipt.run_id == Run.id)):
            if approval is not None:
                questions.append((approval.created_at - run.created_at).total_seconds())
            if receipt is not None and receipt.verified_at and approval is not None and approval.decided_at:
                records.append((receipt.verified_at - approval.decided_at).total_seconds())
        states = dict(session.execute(select(Run.status, func.count()).group_by(Run.status)).all())
    written = [row["po_no"] for row in httpx.get(f"{base}/__sim/orders", timeout=30).json()["orders"]]
    dead = count(Job, Job.status == "dead")
    assert len({run for _, run in sent}) == total
    return {"businesses": businesses, "orders": total, "workers": workers, "run_states": states, "dead_jobs": dead,
            "orders_in_erp": len(written), "written_twice": len(written) - len(set(written)),
            "seconds_until_every_question_was_asked": round(asked_after, 1),
            "orders_read_per_minute": round(total / asked_after * 60), "question_seconds": _summary(questions), "record_seconds": _summary(records),
            "oldest_waiting_job_seconds": round(max(ages, default=0), 1), "page_ms": _summary(pages, 0)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Load test on this machine, with a simulated ERP.")
    parser.add_argument("--businesses", type=int, default=10)
    parser.add_argument("--orders", type=int, default=20, help="orders per business")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    logging.basicConfig(level=logging.CRITICAL)
    folder = Path(tempfile.mkdtemp(prefix="gluons-load-"))
    sys.path[:0] = [str(ROOT / "apps/api/tests"), str(ROOT / "apps/sandbox_erp")]

    from gluons import devdb

    database = devdb.start(folder / "pg", database="gluons_load")
    os.environ.update(database.environment())
    os.environ.update({"GLUONS_ENV": "test", "GLUONS_MAIL_DIR": str(folder / "mail"), "GLUONS_RATE_LIMITS_ENABLED": "false",
                       "SANDBOX_ERP_DB": str(folder / "erp.sqlite3")})
    try:
        devdb.migrate(database)
        from sandbox_erp import app as erp

        server, base = _serve(erp, options.port + 1)
        result = play(options.businesses, options.orders, options.workers, base, options.port)
        server.should_exit = True
    finally:
        from gluons.db.session import reset_engines

        reset_engines()
        shutil.rmtree(folder, ignore_errors=True)
    total = result["orders"]
    misses = [text for wrong, text in (
        (result["run_states"] != {"completed": total}, "not every order was completed"), (result["dead_jobs"], "a job gave up"),
        (result["orders_in_erp"] != total, "the ERP doesn't hold every order once"), (result["written_twice"], "an order was written twice"),
        (result["question_seconds"]["p95"] > TARGETS["question_p95_seconds"], "questions came too late"),
        (result["record_seconds"]["p95"] > TARGETS["record_p95_seconds"], "records came too late"),
        (result["page_ms"]["p95"] > TARGETS["page_p95_ms"], "pages were too slow")) if wrong]
    result = {"evidence": "simulator, one local machine", **result, "targets": TARGETS, "passed": not misses, "missed": misses}
    text = json.dumps(result, indent=1)
    print(text)
    if options.out:
        options.out.write_text(text + "\n", encoding="utf-8")
    return 1 if misses else 0


if __name__ == "__main__":
    sys.exit(main())
