"""The gate between a prepared store and a public one.

1. The owner fixes a manifest: exactly which verified drafts go live, on which sales channel, how orders
   ship and what they decided about tax. The content comes from the drafts' own receipts.
2. Gluons checks the store against it, now: settings, payment setup, each product, and one paid test order.
3. The owner approves that exact manifest in Gluons Web. Nothing is approved while a check fails.
4. Only then may a plan-bound publication run, and only for a product in the manifest, unchanged.

Changing the manifest, the plan, the store or its confirmation cancels all of it. A check counts for 24
hours. Nothing here says that tax is right, that the merchant passed identity checks, or that money
settles: Gluons reports what the store shows and what the owner decided.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from gluons import approvals, audit
from gluons.actions import ProviderError
from gluons.authz import Principal
from gluons.commerce import service, shopify
from gluons.commerce.readiness import CONNECTION_MAX_AGE, plan_action_context
from gluons.core import GluonsError, conflict, count, fingerprint, new_id, not_found, utcnow
from gluons.db.models import ActionReceipt, Approval, ApprovalDecision, Connection, LaunchEvidence, LaunchPlan
from gluons.db.session import tenant_tx

DRAFT, PUBLISH = "shopify.product.create_draft", "shopify.product.publish"
APPROVAL_KIND = "launch_go_live"
FULFILMENT_PROVIDERS = {"own_shipping": ("shippo", "shiprocket"), "supplier_ships": ("printful", "printify", "cjdropshipping")}
NOTICE = ("This shows the store's settings, one test order and your own decisions. It is not tax advice, an identity check "
          "or proof that live payments settle.")


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_receipt_ids: list[str] = Field(min_length=1, max_length=50)
    publication_id: str = Field(pattern=r"^gid://shopify/Publication/[0-9]+$")
    fulfilment: Literal["own_shipping", "supplier_ships"]
    fulfilment_connection_id: str = Field(min_length=3, max_length=40)
    collects_tax: bool = Field(description="Whether the owner decided this store collects sales tax or VAT")
    tax_decided_with: str = Field(min_length=2, max_length=200, pattern=r"^[^\r\n]+$",
                                  description="Who helped the owner decide, or 'owner' when nobody did")

    @model_validator(mode="after")
    def unique(self) -> Manifest:
        if len(set(self.draft_receipt_ids)) != len(self.draft_receipt_ids):
            raise ValueError("Name each draft once.")
        return self


def _plan(session: Session, plan_id: str, *, lock: bool = True) -> tuple[LaunchPlan, Connection]:
    plan = session.get(LaunchPlan, plan_id, with_for_update=lock)
    if plan is None:
        raise not_found("Business launch plan")
    connection = session.get(Connection, plan.state.get("store_connection_id") or "")
    if plan.branch_status in ("PAUSED", "CANCELLED") or connection is None:
        raise GluonsError("PLAN_NOT_RUNNABLE", "The plan must be running and bound to a store.", status=409)
    if connection.disconnected_at or connection.status != "connected" or not connection.account_confirmed_at:
        raise GluonsError("CONNECTION_REQUIRED", "Reconnect and confirm the store first.", status=409)
    return plan, connection


def _latest(session: Session, plan: LaunchPlan, kind: str) -> LaunchEvidence | None:
    return session.scalar(select(LaunchEvidence).where(LaunchEvidence.plan_id == plan.id, LaunchEvidence.kind == kind)
                          .order_by(LaunchEvidence.recorded_at.desc(), LaunchEvidence.id.desc()).limit(1))


def current_manifest(session: Session, plan: LaunchPlan, connection: Connection | None) -> dict[str, Any] | None:
    """The manifest, unless the plan or the store changed since the owner fixed it."""
    row = _latest(session, plan, "launch_manifest")
    if row is None or connection is None or row.detail.get("context") != plan_action_context(plan, connection):
        return None
    return {**row.detail, "evidence_id": row.id, "recorded_at": row.recorded_at}


def set_manifest(principal: Principal, plan_id: str, manifest: Manifest) -> dict[str, Any]:
    principal.require("launch:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        plan, connection = _plan(session, plan_id)
        items = []
        for receipt_id in manifest.draft_receipt_ids:
            receipt = session.get(ActionReceipt, receipt_id)
            # A store that was removed and installed again is the same store under a new connection.
            made_by = session.get(Connection, receipt.connection_id or "") if receipt else None
            if (receipt is None or made_by is None or receipt_id not in plan.state.get("staged_product_receipts", []) or receipt.action != DRAFT
                    or not receipt.verified or made_by.external_account_id != connection.external_account_id
                    or receipt.environment != connection.environment):
                raise GluonsError("INSUFFICIENT_EVIDENCE", "Each product needs a verified draft made for this plan and store.", status=409)
            items.append({"product_id": receipt.provider_object_id, "title": receipt.expected["title"], "vendor": receipt.expected["vendor"],
                          "description": receipt.expected.get("description_text", ""), "draft_receipt_id": receipt.id})
        shipper = session.get(Connection, manifest.fulfilment_connection_id)
        if shipper is None or shipper.provider not in FULFILMENT_PROVIDERS[manifest.fulfilment]:
            raise not_found("Shipping or supplier connection")
        content = {"items": sorted(items, key=lambda item: item["product_id"]), "publication_id": manifest.publication_id,
                   "fulfilment": manifest.fulfilment, "fulfilment_connection_id": shipper.id, "collects_tax": manifest.collects_tax,
                   "tax_decided_with": manifest.tax_decided_with, "store_connection_id": connection.id,
                   "environment": connection.environment, "context": plan_action_context(plan, connection)}
        content["hash"] = fingerprint(content)
        existing = current_manifest(session, plan, connection)
        if existing is None or existing["hash"] != content["hash"]:
            _void_approvals(session, plan)
            session.add(LaunchEvidence(id=new_id("lev"), tenant_id=principal.tenant_id, plan_id=plan.id, stage=plan.stage, kind="launch_manifest",
                                       is_test=connection.environment != "production", source="gluons", detail=content))
            audit.record(session, tenant_id=principal.tenant_id, category="business_launch", event_type="launch.manifest_set", actor=principal,
                         resource_type="launch_plan", resource_id=plan.id, data={"manifest": content["hash"], "products": len(items)})
        return {"plan_id": plan.id, "manifest": {k: v for k, v in content.items() if k != "context"}, "notice": NOTICE}


def _void_approvals(session: Session, plan: LaunchPlan) -> None:
    """A new manifest needs a new decision, even when an older one is still waiting."""
    for approval in session.scalars(select(Approval).where(Approval.kind == APPROVAL_KIND, Approval.status.in_(("pending", "approved")),
                                                           Approval.records_after_preview["plan_id"].as_string() == plan.id).with_for_update()):
        approval.status = "cancelled"
        approval.version += 1


def check(principal: Principal, plan_id: str, *, test_order_id: str) -> dict[str, Any]:
    """Read the store now and compare it with the manifest. Records what was seen, pass or fail."""
    principal.require("launch:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        plan, connection = _plan(session, plan_id)
        manifest = current_manifest(session, plan, connection)
        if manifest is None:
            raise conflict("Choose the exact products to launch first.")
        try:
            token = shopify.get_credential(session, principal.tenant_id, connection)["access_token"]
        except ProviderError as exc:
            raise service._provider_failure(exc) from exc
        shop, scopes = connection.metadata_json["shop"], set(connection.granted_scopes)
    # Provider reads stay outside the transaction. The manifest hash is checked again before anything is stored.
    try:
        account = shopify.identity(shop, token)
        granted = scopes & set(account["scopes"])
        needed = {"read_products", "read_publications", "write_publications", "read_orders", "read_shopify_payments_accounts"}
        if needed - granted:
            raise GluonsError("SCOPE_INSUFFICIENT", "The store no longer grants: " + ", ".join(sorted(needed - granted)) + ".", status=409)
        payments = shopify.payment_status(shop, token)
        selling = shopify.selling_setup(shop, token)
        products = shopify.launch_products(shop, token, [item["product_id"] for item in manifest["items"]])
        order = shopify.checkout_evidence(shop, token, test_order_id)
    except ProviderError as exc:
        raise service._provider_failure(exc) from exc
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        plan, connection = _plan(session, plan_id)
        current = current_manifest(session, plan, connection)
        if current is None or current["hash"] != manifest["hash"] or account["id"] != connection.external_account_id:
            raise GluonsError("READINESS_CHANGED", "The plan or store changed during the check. Try again.", status=409)
        results = {
            "catalog_drafts": _catalog_problems(manifest, products),
            "payment_eligibility": [] if payments.get("setup_completed") else ["Finish payment setup in Shopify."],
            "tax_and_shipping": _setting_problems(plan, manifest, selling, order),
            "test_checkout": _order_problems(manifest, order, selling),
        }
        session.add(LaunchEvidence(
            id=new_id("lev"), tenant_id=principal.tenant_id, plan_id=plan.id, stage=plan.stage, kind="go_live_check",
            is_test=connection.environment != "production", source="shopify", detail={
                "manifest": manifest["hash"], "environment": connection.environment, "problems": results, "test_order": order,
                "selling_setup": selling, "payments": payments["status"]}))
        session.flush()
        return {"plan_id": plan.id, "problems": results, "passed": not any(results.values()), "test_order": order, "selling_setup": selling,
                "environment": connection.environment, "notice": NOTICE}


def _same(left: Any, right: Any) -> bool:
    return " ".join(str(left or "").split()) == " ".join(str(right or "").split())


def _catalog_problems(manifest: dict[str, Any], products: dict[str, dict]) -> list[str]:
    problems = []
    for item in manifest["items"]:
        found = products.get(item["product_id"])
        if found is None:
            problems.append(f"{item['title']} is no longer in the store.")
        elif not all(_same(found.get(name), item[name]) for name in ("title", "vendor", "description")):
            problems.append(f"{item['title']} changed in Shopify since you reviewed it.")
        elif found.get("status") != "ACTIVE":
            problems.append(f"Set {item['title']} to Active in Shopify. Gluons never does that by itself.")
    return problems


def _number(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _setting_problems(plan: LaunchPlan, manifest: dict[str, Any], selling: dict[str, Any], order: dict[str, Any]) -> list[str]:
    problems = []
    if selling["setup_required"]:
        problems.append("Shopify says this store's setup is not finished.")
    if not plan.country:
        problems.append("Say which country this plan sells in.")
    elif plan.country not in selling["ships_to"]:
        problems.append(f"The store has no shipping to {plan.country}.")
    if not order["has_shipping"]:
        problems.append("The test order had no shipping method.")
    tax = _number(order["tax"])
    if tax is None or tax < 0:
        problems.append("The test order does not show its tax.")
    elif manifest["collects_tax"] and tax == 0:
        problems.append("You decided to collect tax, but the test order charged none.")
    elif not manifest["collects_tax"] and tax > 0:
        problems.append("You decided not to collect tax, but the test order charged some.")
    return problems


def _order_problems(manifest: dict[str, Any], order: dict[str, Any], selling: dict[str, Any]) -> list[str]:
    problems = []
    if not order["is_test"]:
        problems.append("Use a test order. A real customer's order is not a rehearsal.")
    if not order["paid"]:
        problems.append("The test order is not paid, or was cancelled or refunded.")
    placed = _time(order["created_at"])
    if placed is None or placed < manifest["recorded_at"]:
        problems.append("Place the test order after choosing the products to launch.")
    total = _number(order["total"])
    if total is None or total <= 0 or order["currency"] != selling["currency"]:
        problems.append("The test order's total or currency does not fit this store.")
    known = {item["product_id"] for item in manifest["items"]}
    if not order["complete"] or not order["product_ids"] or not set(order["product_ids"]) <= known:
        problems.append("The test order must hold only products from this launch.")
    return problems


def _time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return parsed if parsed is not None and parsed.tzinfo else None


def _fresh_check(session: Session, plan: LaunchPlan, manifest: dict[str, Any], now: datetime) -> LaunchEvidence | None:
    row = _latest(session, plan, "go_live_check")
    if row is None or row.detail.get("manifest") != manifest["hash"] or not now - CONNECTION_MAX_AGE <= row.recorded_at <= now:
        return None
    return row


def _shipping_problem(session: Session, manifest: dict[str, Any]) -> str | None:
    shipper = session.get(Connection, manifest["fulfilment_connection_id"])
    if shipper is None or shipper.disconnected_at or shipper.status != "connected" or not shipper.account_confirmed_at:
        return "Reconnect and confirm the account that ships these orders."
    if shipper.environment != manifest["environment"]:
        return "The store and the shipping account must both be real, or both be for testing."
    return None


def _brief(plan: LaunchPlan, manifest: dict[str, Any]) -> dict[str, Any]:
    return {"plan_id": plan.id, "manifest": manifest["hash"], "environment": manifest["environment"], "publication_id": manifest["publication_id"],
            "products": [{k: item[k] for k in ("product_id", "title", "vendor", "description")} for item in manifest["items"]],
            "fulfilment": manifest["fulfilment"], "collects_tax": manifest["collects_tax"], "tax_decided_with": manifest["tax_decided_with"]}


def request_approval(principal: Principal, plan_id: str) -> dict[str, Any]:
    principal.require("launch:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        plan, connection = _plan(session, plan_id)
        manifest = current_manifest(session, plan, connection)
        checked = _fresh_check(session, plan, manifest, utcnow()) if manifest else None
        if manifest is None or checked is None:
            raise conflict("Check the store against the chosen products first. A check counts for 24 hours.")
        problems = [text for found in checked.detail["problems"].values() for text in found]
        problems += [text for text in (_shipping_problem(session, manifest),) if text]
        if problems:
            raise GluonsError("LAUNCH_NOT_READY", "Fix these first: " + " ".join(problems), status=409)
        brief = _brief(plan, manifest)
        for old in session.scalars(select(Approval).where(Approval.payload_hash == fingerprint(brief), Approval.status == "pending",
                                                          Approval.expires_at <= utcnow()).with_for_update()):
            old.status = "expired"
            old.version += 1
        session.flush()
        approval = approvals.request_approval(
            session, tenant_id=principal.tenant_id, kind=APPROVAL_KIND, action="business_launch.go_live", risk_tier="R3",
            title=f"Approve publishing {count(len(manifest['items']), 'product')}", summary=NOTICE, payload_hash=fingerprint(brief),
            records_after_preview=brief, required_role="owner", requested_by=principal.actor_id, connection_id=connection.id,
            source_evidence=[{"check": checked.id, "manifest": manifest["evidence_id"]}])
        return {"plan_id": plan.id, "approval_id": approval.id, "status": approval.status, "brief": brief}


def approved(session: Session, plan: LaunchPlan, manifest: dict[str, Any]) -> Approval | None:
    """The owner's own decision, made in Gluons Web, for exactly this manifest. It has no end date, because
    publishing also needs a passing check from the last 24 hours and an approval of its own."""
    approval = session.scalar(select(Approval).where(
        Approval.kind == APPROVAL_KIND, Approval.payload_hash == fingerprint(_brief(plan, manifest)), Approval.status == "approved")
        .order_by(Approval.created_at.desc()).limit(1))
    if approval is None:
        return None
    decision = session.scalar(select(ApprovalDecision).where(
        ApprovalDecision.approval_id == approval.id, ApprovalDecision.role == "owner", ApprovalDecision.via == "web",
        ApprovalDecision.decision == "approve"))
    return approval if decision is not None else None


def assert_may_publish(session: Session, plan: LaunchPlan, connection: Connection, payload: dict[str, Any]) -> None:
    """Called before a plan-bound publication reaches the gateway, which still asks for its own approval.

    A real store always needs the whole gate. A test store may publish loose products until its plan has a
    manifest, so an owner can try things out."""
    manifest = current_manifest(session, plan, connection)
    if manifest is None:
        if connection.environment == "production" or _latest(session, plan, "launch_manifest") is not None:
            raise GluonsError("GO_LIVE_NOT_APPROVED", "Choose, check and approve the exact products before publishing.", status=409)
        return
    item = next((row for row in manifest["items"] if row["product_id"] == payload.get("product_id")), None)
    if item is None or payload.get("publication_id") != manifest["publication_id"]:
        raise GluonsError("NOT_IN_MANIFEST", "This product or sales channel is not part of the approved launch.", status=409)
    if any(not _same(payload.get(f"expected_{name}"), item[name]) for name in ("title", "vendor", "description")):
        raise GluonsError("NOT_IN_MANIFEST", "The product details differ from the approved launch.", status=409)
    checked = _fresh_check(session, plan, manifest, utcnow())
    if checked is None or any(checked.detail["problems"].values()) or _shipping_problem(session, manifest):
        raise GluonsError("LAUNCH_NOT_READY", "The last passing store check is missing or older than 24 hours. Check again.", status=409)
    if approved(session, plan, manifest) is None:
        raise GluonsError("GO_LIVE_NOT_APPROVED", "The owner has not approved this exact launch in Gluons Web.", status=409)


def assert_not_bypassed(session: Session, connection: Connection) -> None:
    """Leaving out the plan must not be a way around its gate. Once the owner approved the launch, adding a
    product later needs only that publication's own approval."""
    for plan in session.scalars(select(LaunchPlan).where(LaunchPlan.state["store_connection_id"].as_string() == connection.id,
                                                         LaunchPlan.branch_status != "CANCELLED")):
        manifest = current_manifest(session, plan, connection)
        gated = connection.environment == "production" or _latest(session, plan, "launch_manifest") is not None
        if gated and (manifest is None or approved(session, plan, manifest) is None):
            raise GluonsError("GO_LIVE_NOT_APPROVED", "This store belongs to a launch plan the owner has not approved yet.", status=409)


def project(session: Session, plan: LaunchPlan, connection: Connection | None, published: list[dict[str, Any]], now: datetime) -> dict[str, dict[str, Any]]:
    """Which launch checks currently hold. Used by the one readiness view that web, API and assistants share."""
    manifest = current_manifest(session, plan, connection)
    if manifest is None:
        return {}
    environment = {"environment": manifest["environment"]}
    checked = _fresh_check(session, plan, manifest, now)
    found: dict[str, dict[str, Any]] = {}
    if checked is not None:
        for name, problems in checked.detail["problems"].items():
            found[name] = {**environment, "status": "blocked" if problems else "verified", "source": "shopify", "evidence_id": checked.id,
                           "observed_at": checked.recorded_at.isoformat(), "next_action": " ".join(problems) or None,
                           "recheck_after_seconds": int(CONNECTION_MAX_AGE.total_seconds())}
    shipping = _shipping_problem(session, manifest)
    found["operations_and_fulfillment"] = {**environment, "status": "blocked" if shipping else "verified", "source": "gluons",
                                           "observed_at": manifest["recorded_at"].isoformat(), "next_action": shipping}
    approval = approved(session, plan, manifest)
    if approval is not None:
        found["publication_approval"] = {**environment, "status": "verified", "source": "gluons", "next_action": None,
                                         "observed_at": (approval.decided_at or approval.created_at).isoformat()}
    done = {row["resource_id"] for row in published if row["action"] == PUBLISH}
    waiting = [item["title"] for item in manifest["items"] if item["product_id"] not in done]
    if approval is not None and not waiting:
        found["publication"] = {**environment, "status": "verified", "source": "shopify", "next_action": None,
                                "observed_at": max(row["observed_at"] for row in published if row["action"] == PUBLISH)}
    return found
