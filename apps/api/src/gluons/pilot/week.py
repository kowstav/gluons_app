"""Plays the invented week through Gluons' own intake, matching, approvals, gateway and readback.

What is simulated: the clock, the mailbox, the ERP, the owner. What is real: every line of product
code between an email being readable and an order being verified, on a real PostgreSQL database.
"""
from __future__ import annotations

import logging
import os
import shutil
import socket
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select, update

from gluons.config import get_settings
from gluons.core import GluonsError
from gluons.pilot import model_plan, recovery, scenario
from gluons.pilot.clock import SimClock
from gluons.pilot.erp import ErpSimulator
from gluons.pilot.mailbox import ACCESS_TOKEN, Mailbox
from gluons.pilot.model_door import ModelDoor
from gluons.pilot.people import Owner

logger = logging.getLogger("gluons.pilot")
ENVIRONMENTS = {"local", "test"}
ENDLESS_STEPS = 150  # An order needs about 15 steps, twice that after a correction.
PROXIES = ("http_proxy", "https_proxy", "all_proxy")


class OutsideCall(RuntimeError):
    """The simulation tried to reach something beyond this machine."""


@contextmanager
def loopback_only(blocked: list[str]) -> Iterator[Callable[[], AbstractContextManager[None]]]:
    """No simulated run may reach a real service, whatever a connector or handler tries.

    Proxy settings go too, because a proxy on this machine would look like a local call.
    Yields the way to lift the guard for one call. Only the model door uses it, and only in a live week."""
    original = socket.getaddrinfo
    proxies = {name: os.environ.pop(name) for name in list(os.environ) if name.lower() in PROXIES}

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else host
        if name not in (None, "", "localhost", "127.0.0.1", "::1"):
            blocked.append(str(name))
            raise OutsideCall(f"The simulated pilot does not contact {name}.")
        return original(host, *args, **kwargs)

    @contextmanager
    def lifted() -> Iterator[None]:
        socket.getaddrinfo = original
        os.environ.update(proxies)
        try:
            yield
        finally:
            for name in proxies:
                os.environ.pop(name, None)
            socket.getaddrinfo = guarded

    socket.getaddrinfo = guarded
    try:
        yield lifted
    finally:
        socket.getaddrinfo = original
        os.environ.update(proxies)


@dataclass
class Week:
    """Everything a finished run leaves behind for scoring. The database stays open until `close`."""

    scenario: scenario.Scenario
    clock: SimClock
    mailbox: Mailbox
    erp: ErpSimulator
    owner: Owner
    tenant_id: str
    automation_id: str
    connections: dict[str, str]
    door: ModelDoor
    arrivals: dict[str, datetime] = field(default_factory=dict)
    incidents: list[dict[str, Any]] = field(default_factory=list)
    blocked_calls: list[str] = field(default_factory=list)
    endless: list[str] = field(default_factory=list)
    until: datetime | None = None
    seconds: float = 0.0

    def message_for(self, reference: str | None) -> scenario.Message | None:
        """Finds the email behind a Gluons run or stored message from the provider's message id."""
        provider_id = (reference or "").rsplit(":", 1)[-1]
        return next((m for m in self.scenario.messages if not m.redelivery_of and self.mailbox.provider_id(m) == provider_id), None)


def _business(week_scenario: scenario.Scenario, erp: ErpSimulator, mailbox: Mailbox) -> tuple[Any, str, dict[str, str]]:
    """Creates the business through the functions sign-up and setup use. Returns the owner, task and accounts."""
    from gluons import identity, policy, vault
    from gluons.connections import gmail_sync
    from gluons.connections.google import READ_SCOPE
    from gluons.core import new_id, utcnow
    from gluons.db.models import CatalogItem, Connection, Customer, Membership, Organization, User
    from gluons.db.session import public_tx, tenant_tx
    from gluons.runtime import lifecycle

    facts = week_scenario.business
    password = new_id("simulated")
    people = {}
    for part in ("owner", "operator"):
        identity.register(facts[part]["email"], password, facts[part]["name"])
        with public_tx() as session:
            session.execute(update(User).where(User.email == facts[part]["email"]).values(email_verified_at=utcnow()))
            people[part] = session.scalar(select(User.id).where(User.email == facts[part]["email"]))
    tenant_id = identity.create_organization(people["owner"], facts["name"], industry=facts["industry"], country=facts["country"])
    signed_in = identity.login(facts["owner"]["email"], password)
    owner = identity.principal_for_user(people["owner"], tenant_id, signed_in.session_id)
    with tenant_tx(tenant_id, people["owner"]) as session:
        session.get(Organization, tenant_id).timezone = facts["timezone"]
        session.add(Membership(id=new_id("mem"), tenant_id=tenant_id, user_id=people["operator"], role="operator"))
        session.add_all(CatalogItem(id=new_id("cat"), tenant_id=tenant_id, sku=item["sku"], name=item["name"], unit=item["unit"],
                                    aliases=item["aliases"], unit_price_minor=item["price"], in_stock=item["stock"]) for item in facts["catalog"])
        session.add_all(Customer(id=new_id("cus"), tenant_id=tenant_id, name=row["name"], emails=[row["email"]], phones=[],
                                 alias_map=row.get("aliases", {})) for row in facts["customers"].values())
        # Consent screens are the one thing left out: no Google account exists to consent with.
        common = {"tenant_id": tenant_id, "environment": "simulator", "account_confirmed_at": utcnow(), "created_by": people["owner"]}
        email = Connection(id=new_id("con"), provider="gmail", external_account_id="simulated-mailbox", account_display=mailbox.address,
                           metadata_json={"account_email": mailbox.address}, granted_scopes=[READ_SCOPE],
                           credential_ref=vault.store(session, tenant_id, "gmail", {"access_token": ACCESS_TOKEN}), **common)
        erp_account = Connection(id=new_id("con"), provider="erpnext", external_account_id=erp.account_id, account_display=erp.ACCOUNT,
                                 metadata_json={"base_url": erp.base_url}, granted_scopes=[],
                                 credential_ref=vault.store(session, tenant_id, "erpnext", erp.key), **common)
        session.add_all([email, erp_account])
        accounts = {"email": email.id, "erp": erp_account.id}
    task = lifecycle.create(owner, skill_id="multichannel_order_entry", name="Email orders (simulated)",
                            config={"connections": {"erp": accounts["erp"]}, "currency": facts["currency"]})
    with tenant_tx(tenant_id, people["owner"]) as session:
        proposed = policy.propose(session, owner, task["id"], {"mode": "supervised", "allowed_actions": ["erp.order.create"]})
        policy.sign(session, owner, proposed.id)
    current = lifecycle.get(owner, task["id"])
    lifecycle.activate(owner, task["id"], "supervised", current["version"])
    gmail_sync.configure(owner, accounts["email"], task["id"], labels=[facts["order_label"]])
    return owner, task["id"], accounts


def _point_at_simulators(mailbox: Mailbox, erp: ErpSimulator) -> Callable[[], None]:
    """Gives mail intake the test double as its transport, and lets account setup reach the ERP simulator.

    The worker's own jobs stay as they are, so what they do in an outage is the product's doing. Setup insists on
    HTTPS and turns simulators away, so its address and identity check are replaced too. Returns the undo."""
    from gluons.connections import erpnext, gmail_sync, google

    saved = [(module, name, getattr(module, name)) for module, name in (
        (gmail_sync, "sync_connection"), (gmail_sync, "ingest_or_hold"), (gmail_sync, "maintain"),
        (google, "identity"), (erpnext, "target"), (erpnext, "identity"))]
    for module, name, original in saved[:3]:
        setattr(module, name, partial(original, transport=mailbox.transport))
    google.identity = lambda *args, **kwargs: {"sub": "simulated-mailbox", "email": mailbox.address}
    erpnext.target = lambda: (erp.base_url, "simulator")
    erpnext.identity = lambda site, credentials: erp.identify(credentials)

    def undo() -> None:
        for module, name, original in saved:
            setattr(module, name, original)

    return undo


class _Player:
    def __init__(self, week: Week, stop: datetime) -> None:
        self.week, self.stop = week, stop
        self.zone: ZoneInfo = week.scenario.zone
        self.worker_id = "simulated-worker-1"
        self.mail = sorted(week.scenario.messages, key=lambda m: m.arrives)
        self.events = [{**row, "when": week.scenario.at(row["at"])} for row in week.scenario.schedule["events"]]

    def _looks(self, day: datetime) -> list[datetime]:
        checks = self.week.scenario.schedule["owner_checks"]["weekend" if day.weekday() >= 5 else "weekday"]
        return [day.replace(hour=int(c[:2]), minute=int(c[3:])) for c in checks]

    def _timeline(self) -> list[tuple[datetime, int, str, Any]]:
        """Every moment something happens. At the same moment: incidents, then mail, then polling, then the owner."""
        start, poll = self.week.scenario.at(self.week.scenario.schedule["week"]["starts"]), self.week.scenario.schedule["poll_minutes"]
        moments = [(e["when"], 0, "event", e) for e in self.events] + [(m.arrives, 1, "mail", m) for m in self.mail]
        moment = start
        while moment <= self.stop:
            moments.append((moment, 2, "poll", None))
            moment += timedelta(minutes=poll["day"] if 6 <= moment.hour < 21 else poll["night"])
        day = start
        while day <= self.stop:
            moments += [(look, 3, "owner", None) for look in self._looks(day)]
            day += timedelta(days=1)
        return sorted((row for row in moments if start <= row[0] <= self.stop), key=lambda row: row[:2])

    def play(self) -> None:
        for when, _, kind, detail in self._timeline():
            self._work_until(when)
            self.week.clock.jump(when)
            if kind == "event":
                getattr(self, f"_{detail['do']}")(detail)
            elif kind == "mail":
                self.week.mailbox.deliver(detail, when)
                self.week.arrivals.setdefault(detail.redelivery_of or detail.id, when)
            elif kind == "poll":
                self._tick()
            else:
                self.week.owner.look(self.week.clock.now)
                self._work()
        self._work_until(self.stop + timedelta(minutes=1))

    def _tick(self) -> None:
        from gluons.runtime import worker

        worker.scheduler_tick()
        self._work()

    def _work(self) -> None:
        from gluons.runtime import worker

        while worker.run_once(self.worker_id):
            self._stop_endless_runs()

    def _stop_endless_runs(self) -> None:
        """A run that keeps waking itself would stop the week. It is taken off the queue, reported and never hidden."""
        from gluons.db.models import Job, Run
        from gluons.db.session import system_tx, tenant_tx

        with tenant_tx(self.week.tenant_id) as session:
            endless = session.execute(select(Run.id, Run.source_event_id).where(Run.status == "running", Run.attempts > ENDLESS_STEPS)).all()
        for run_id, source_event_id in endless:
            message = self.week.message_for(source_event_id)
            if message.id in self.week.endless:
                continue
            with system_tx() as session:
                session.execute(update(Job).where(Job.dedupe_key == f"run.advance:{run_id}", Job.status.in_(("queued", "leased")))
                                .values(status="dead", last_error="Stopped by the simulation: it never ended."))
            self.week.endless.append(message.id)
            self.week.owner.by_hand(self.week.clock.now(), message.id, "the run never ended")

    def _work_until(self, when: datetime) -> None:
        """Runs retries at the moments their backoff asks for, not at the next poll."""
        from gluons.db.models import Job
        from gluons.db.session import system_tx

        while True:
            with system_tx() as session:
                due = session.scalar(select(Job.run_at).where(Job.status == "queued").order_by(Job.run_at).limit(1))
            if due is None or due >= when:
                return
            self.week.clock.jump(due)
            self._work()

    # ---- What goes wrong, by the names used in schedule.yaml
    def _log(self, event: dict[str, Any], result: str = "done") -> None:
        self.week.incidents.append({"at": event["when"].isoformat(), "what": event["what"], "result": result})

    def _lose_next_erp_reply(self, event: dict) -> None:
        self.week.erp.lose_next_reply()
        self._log(event)

    def _erp_down(self, event: dict) -> None:
        self.week.erp.stop()
        self._log(event)

    def _erp_up(self, event: dict) -> None:
        self.week.erp.start()
        self._log(event)

    def _revoke_erp_key(self, event: dict) -> None:
        self.week.erp.change_key()
        self._log(event)

    def _replace_erp_key(self, event: dict) -> None:
        result = recovery.replace_erp_key(self.week.owner, self.week.connections["erp"], self.week.erp.key, self.week.clock.now)
        self._log(event, result)
        self._work()

    def _mail_down(self, event: dict) -> None:
        self.week.mailbox.available = False
        self._log(event)

    def _mail_up(self, event: dict) -> None:
        self.week.mailbox.available = True
        self._log(event)

    def _model_down(self, event: dict) -> None:
        self.week.door.available = False
        self._log(event)

    def _model_up(self, event: dict) -> None:
        self.week.door.available = True
        self._log(event)

    def _control(self, event: dict, name: str) -> None:
        from gluons.runtime import lifecycle

        owner = self.week.owner
        current = lifecycle.get(owner.principal, self.week.automation_id)
        owner.note(self.week.clock.now(), "pause_or_resume", None, name)
        try:
            getattr(lifecycle, name)(owner.principal, self.week.automation_id, current["version"])
        except GluonsError as refusal:
            missing = "; ".join(item["detail"] for item in refusal.details.get("missing", []))
            self._log(event, f"Gluons refused: {refusal.message} {missing}".strip())
            return
        self._log(event)

    def _pause(self, event: dict) -> None:
        self._control(event, "pause")

    def _resume(self, event: dict) -> None:
        self._control(event, "resume")

    def _replace_worker(self, event: dict) -> None:
        """The old worker dies holding whatever was due. Its lease has to run out before anyone else may take it."""
        from gluons import queue
        from gluons.runtime import worker

        worker.scheduler_tick()
        abandoned = queue.claim(self.worker_id, limit=50, lease_seconds=get_settings().worker_lease_seconds)
        self.worker_id = "simulated-worker-2"
        self._log(event, f"The old worker held {len(abandoned)} jobs when it stopped.")

    def _expire_mail_history(self, event: dict) -> None:
        self.week.mailbox.expire_history()
        self._log(event)


@contextmanager
def disposable_database(folder: Path, *, rehearsal: bool = False) -> Iterator[Any]:
    """A PostgreSQL cluster of its own, deleted afterwards. It never touches a development or hosted database."""
    from gluons import devdb
    from gluons.db.session import reset_engines

    saved = dict(os.environ)
    db = devdb.start(folder / "postgres", database="gluons_simulated_pilot")
    os.environ.update({**db.environment(), "GLUONS_ENV": "test", "GLUONS_MAIL_DIR": str(folder / "outbox"), "GLUONS_MAIL_TRANSPORT": "file",
                       "GLUONS_RATE_LIMITS_ENABLED": "false", "GLUONS_PUBSUB_EVENTS_TOPIC": "",
                       **({"GLUONS_GOOGLE_GENAI_PROJECT": "rehearsal-only"} if rehearsal else {})})
    get_settings.cache_clear()
    reset_engines()
    try:
        devdb.migrate(db)
        yield db
    finally:
        reset_engines()
        os.environ.clear()
        os.environ.update(saved)
        get_settings.cache_clear()
        db.server.cleanup()


@contextmanager
def simulate(*, days: int = 7, data: Path = scenario.DATA, plan: model_plan.Plan | None = None, live_model: bool = False) -> Iterator[Week]:
    """Plays the first `days` days and yields the finished week with its database still open.

    With a `plan`, a model reads the mail beside the fixed rules: a stand-in, or with `live_model` the real provider,
    which receives the invented emails and charges for it."""
    if get_settings().env not in ENVIRONMENTS:
        raise RuntimeError("The simulated pilot runs on a developer machine or in CI only.")
    from gluons.db import session as _session  # noqa: F401 - loads modules the clock must reach
    from gluons.runtime import worker  # noqa: F401

    story = scenario.load(data)
    if live_model:
        if plan is None:
            raise RuntimeError("A real model needs a plan with its price, its evaluation and a spending limit.")
        cost = model_plan.most_it_can_cost(story, plan)
        problems = plan.problems() + ([] if cost["fits_the_limit"] else [f"The week could cost {cost['most_it_can_cost_usd']} USD, over the limit."])
        if problems:
            raise RuntimeError("Nothing was sent. " + " ".join(problems))
    folder = Path(tempfile.mkdtemp(prefix="gluons-pilot-"))
    begins = story.at(story.schedule["week"]["starts"])
    ends = story.at(story.schedule["week"]["ends"])
    stop = ends if days >= 7 else begins + timedelta(days=days, hours=6)
    erp, mailbox = ErpSimulator(folder), Mailbox(story.business["mailbox"])
    blocked: list[str] = []
    try:
        with disposable_database(folder, rehearsal=plan is not None and not live_model) as db, loopback_only(blocked) as outside:
            clock = SimClock(db.migration_url)
            door = ModelDoor(outside, live=live_model, stand_in=None if live_model or plan is None else httpx.MockTransport(model_plan.stand_in))
            forget = model_plan.rehearse() if door.stand_in else None
            undo, close = _point_at_simulators(mailbox, erp), door.install()
            try:
                clock.install()
                clock.jump(begins - timedelta(hours=12))
                erp.start()
                principal, automation_id, accounts = _business(story, erp, mailbox)
                if plan is not None:
                    model_plan.register(principal.tenant_id, plan, rehearsal=not live_model)
                owner = Owner(principal, story, lambda reference: None)
                week = Week(story, clock, mailbox, erp, owner, principal.tenant_id, automation_id, accounts, door, blocked_calls=blocked, until=stop)
                owner.message_for = week.message_for
                started = time.monotonic()
                _Player(week, stop).play()
                week.seconds = round(time.monotonic() - started, 1)
                yield week
            finally:
                close()
                undo()
                if forget is not None:
                    forget()
                clock.restore()
    finally:
        erp.stop()
        shutil.rmtree(folder, ignore_errors=True)

