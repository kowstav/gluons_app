"""Every skill has one release decision, and no decision can promise more than the contract allows."""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from gluons.core import GluonsError, utcnow
from gluons.db.models import ActionReceipt, Automation, Run, SkillEvidence
from gluons.db.session import tenant_tx
from gluons.skills import catalog, releases
from gluons.skills.registry import get_registry
from helpers import drain, order_event

ROOT = Path(__file__).resolve().parents[3]
HEADINGS = re.findall(r"^## (.+)$", (ROOT / "docs/execution/skills/TEMPLATE.md").read_text(encoding="utf-8"), re.M)


def contracts():
    return {skill.contract.slug: skill.contract for skill in get_registry().all()}


def changed(slug, **values):
    current = releases.get_releases()
    return current.model_copy(update={"skills": {**current.skills, slug: current.skills[slug].model_copy(update=values)}})


def test_every_skill_has_one_decision_that_matches_its_contract():
    assert len(releases.get_releases().skills) == 45
    assert releases.problems(releases.get_releases(), contracts()) == []
    decided = {slug: release.decision for slug, release in releases.get_releases().skills.items()}
    assert [slug for slug, decision in decided.items() if decision == "acts"] == ["multichannel_order_entry"]
    assert [slug for slug, decision in decided.items() if decision == "reads_only"] == ["inventory_reorder"]
    assert {slug for slug, decision in decided.items() if decision == "next"} == {"ecommerce_returns", "outbound_shipping_management"}


@pytest.mark.parametrize("slug, values, problem", [
    ("ecommerce_returns", {"decision": "acts", "record": "docs/x.md"}, "its contract says draft_only"),
    ("multichannel_order_entry", {"decision": "draft_only", "record": None}, "its contract says provider_actions"),
    ("multichannel_order_entry", {"decision": "reads_only"}, "its contract can write"),
    ("multichannel_order_entry", {"record": None}, "needs a promotion record"),
    ("tax_return_preparation", {"reviewer": None}, "names no reviewer"),
])
def test_a_wrong_decision_is_refused(slug, values, problem):
    assert problem in "; ".join(releases.problems(changed(slug, **values), contracts()))


def test_a_missing_or_unknown_skill_is_refused():
    current = releases.get_releases()
    fewer = current.model_copy(update={"skills": {k: v for k, v in current.skills.items() if k != "shopping_guidance"}})
    assert releases.problems(fewer, contracts()) == ["shopping_guidance has no release decision"]
    more = current.model_copy(update={"skills": {**current.skills, "invented": current.skills["shopping_guidance"]}})
    assert releases.problems(more, contracts()) == ["invented has a release decision but no contract"]


def test_only_a_developers_own_folder_may_go_without_decisions(tmp_path, monkeypatch):
    assert releases.read(tmp_path / releases.FILE) is None
    monkeypatch.setattr(releases, "get_settings", lambda: SimpleNamespace(hosted=True))
    with pytest.raises(FileNotFoundError):
        releases.read(tmp_path / releases.FILE)


def test_a_regulated_skill_cannot_act_without_a_review_of_that_exact_version():
    acting = contracts()["tax_return_preparation"].model_copy(update={"execution_scope": "provider_actions"})
    known = {**contracts(), "tax_return_preparation": acting}
    review = releases.SignOff(reviewed_on=date(2027, 1, 5), scope="Document lists for one state", record="REV-1", skill_version="0.0.1")

    def verdict(sign_off):
        reviewer = releases.Reviewer(role="Licensed tax preparer", sign_off=sign_off)
        return "; ".join(releases.problems(changed("tax_return_preparation", decision="acts", record="docs/x.md", reviewer=reviewer), known))

    assert "written review of this version" in verdict(None)
    assert "written review of this version" in verdict(review)
    assert verdict(review.model_copy(update={"skill_version": acting.version})) == ""


def test_nobody_has_signed_and_the_catalog_says_so_without_the_private_reference():
    regulated = {slug for slug, contract in contracts().items() if contract.regulated}
    assert len(regulated) == 8
    for slug in regulated:
        assert catalog.get_skill(slug)["release"]["review"]["signed_off"] is False
    signed = releases.SignOff(reviewed_on=date(2027, 1, 5), scope="Document lists for one state", record="REV-1", skill_version="1.0.0")
    entry = changed("tax_return_preparation", reviewer=releases.Reviewer(role="Licensed tax preparer", sign_off=signed))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(releases, "get_releases", lambda: entry)
        shown = releases.view("tax_return_preparation", "1.0.0")
        assert shown["review"] == {"needed_from": "Licensed tax preparer", "signed_off": True} and "REV-1" not in str(shown)
        assert releases.view("tax_return_preparation", "1.0.1")["review"]["signed_off"] is False


@pytest.mark.parametrize("slug", ["multichannel_order_entry", "inventory_reorder"])
def test_a_promotion_record_answers_every_heading_and_names_real_tests(slug):
    release = releases.get_releases().skills[slug]
    text = (ROOT / release.record).read_text(encoding="utf-8")
    assert f"version `{contracts()[slug].version}`" in text.splitlines()[0]
    parts = dict(re.findall(r"^## (.+?)\n(.*?)(?=^## |\Z)", text, re.M | re.S))
    assert list(parts) == HEADINGS and all(body.strip() for body in parts.values())
    for file, test in re.findall(r"`(test_\w+\.py)::(\w+)`", text):
        assert f"def {test}(" in (ROOT / "apps/api/tests" / file).read_text(encoding="utf-8")
    assert re.search(r"\| Sandbox \| Not yet \|", text) and re.search(r"\| Live \| Not yet \|", text)


def evidence(slug, kind, passed=True, version=None):
    return SkillEvidence(id=f"test-{kind}-{passed}", skill_id=slug, version=version or contracts()[slug].version, kind=kind, passed=passed,
                         detail={}, recorded_by="test", recorded_at=utcnow())


def test_evidence_is_labelled_by_where_it_came_from():
    order = get_registry().loaded("multichannel_order_entry")

    def label(*rows):
        return catalog.capability_status(order, list(rows))["evidence_label"]

    slug = "multichannel_order_entry"
    assert label() == "none"
    assert label(evidence(slug, "eval_suite")) == "simulator"
    assert label(evidence(slug, "eval_suite"), evidence(slug, "sandbox_receipt")) == "sandbox"
    assert label(evidence(slug, "sandbox_receipt"), evidence(slug, "live_receipt")) == "live"
    assert label(evidence(slug, "live_receipt", version="0.9.0")) == "none"
    # Rows arrive newest first: a newer failure withdraws the older pass.
    assert label(evidence(slug, "sandbox_receipt", passed=False), evidence(slug, "sandbox_receipt")) == "none"


def test_saved_work_survives_only_an_upgrade_the_contract_vouches_for(world, erp, sandbox_erp, monkeypatch):
    """SK-01: a new version never silently takes over automations that were saved under an old one."""
    world.connect_erp(sandbox_erp)
    automation = world.supervised_automation()
    registry = get_registry()
    loaded = registry.loaded("multichannel_order_entry")

    def ship(**values):
        newer = replace(loaded, contract=loaded.contract.model_copy(update={"version": "2.0.0", **values}))
        monkeypatch.setitem(registry._skills, "multichannel_order_entry", newer)

    stranded = order_event(world, automation["id"], "mail-old")
    ship()
    with pytest.raises(GluonsError) as refused:
        registry.get("multichannel_order_entry", "1.0.0")
    assert refused.value.code == "NOT_FOUND"
    drain()
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Run, stranded["run_id"]).status not in ("waiting_approval", "completed")
        assert session.execute(select(ActionReceipt)).first() is None

    ship(replaces_versions=["1.0.0"])
    carried = order_event(world, automation["id"], "mail-new", "3 cases FISH-1")
    drain()
    with tenant_tx(world.tenant_id) as session:
        assert session.get(Run, carried["run_id"]).status == "waiting_approval"
        assert session.get(Automation, automation["id"]).skill_version == "1.0.0"  # What the owner saved is not rewritten.
