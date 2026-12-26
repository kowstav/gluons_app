"""Tenant-scoped business notes; retrieval is data and never grants tool authority."""
from __future__ import annotations

from sqlalchemy import or_, select

from gluons import audit
from gluons.authz import Principal
from gluons.core import forbidden, new_id, not_found, utcnow, validation_failed
from gluons.db.models import AuditEvent, KnowledgeDocument, User
from gluons.db.session import tenant_tx
from gluons.runtime.state import check_version


def _serialize(row: KnowledgeDocument) -> dict:
    return {"id": row.id, "title": row.title, "body": row.body, "kind": row.kind,
            "source": row.source, "version": row.version, "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(),
            "audience": row.audience,
            "trust": "untrusted_business_data"}


def _may_publish(principal: Principal, audience: list[str]) -> None:
    if set(audience) - {"voice"}:
        raise validation_failed("Unsupported document audience.")
    if audience and (principal.kind != "user" or not principal.can("policies:sign")):
        raise forbidden("Only the owner can publish business knowledge to callers.")


def _check(title: str, body: str, kind: str = "note") -> None:
    if not title.strip() or not body.strip() or len(title) > 300 or len(body) > 100_000 or len(kind) > 40:
        raise validation_failed("Provide a title and document text within the size limits.")


def add_document(principal: Principal, *, title: str, body: str, kind: str = "note", source: str | None = None, audience: list[str] | None = None) -> dict:
    principal.require("knowledge:write")
    audience = audience or []
    _may_publish(principal, audience)
    _check(title, body, kind)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = KnowledgeDocument(id=new_id("knw"), tenant_id=principal.tenant_id, title=title.strip(),
                                body=body, kind=kind, source=source, audience=audience, created_by=principal.actor_id)
        session.add(row)
        session.flush()
        audit.record(session, tenant_id=principal.tenant_id, category="data", event_type="knowledge.created",
                     actor=principal, resource_type="knowledge_document", resource_id=row.id, data={"kind": kind})
        return _serialize(row)


def _open(session, principal: Principal, document_id: str, expected_version: int) -> KnowledgeDocument:
    row = session.get(KnowledgeDocument, document_id, with_for_update=True)
    if row is None or row.status != "active":
        raise not_found("Document")
    _may_publish(principal, row.audience)  # What callers hear changes only by the owner's hand.
    check_version(row.version, expected_version)
    return row


def change_document(principal: Principal, document_id: str, *, title: str, body: str, source: str | None, expected_version: int) -> dict:
    principal.require("knowledge:write")
    _check(title, body)
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _open(session, principal, document_id, expected_version)
        row.title, row.body, row.source, row.updated_at = title.strip(), body, source, utcnow()
        row.version += 1
        audit.record(session, tenant_id=principal.tenant_id, category="data", event_type="knowledge.changed", actor=principal,
                     resource_type="knowledge_document", resource_id=row.id, data={"version": row.version})
        return _serialize(row)


def remove_document(principal: Principal, document_id: str, *, expected_version: int) -> dict:
    """The text goes at once. That it existed, and who removed it, stays in the history."""
    principal.require("knowledge:write")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        row = _open(session, principal, document_id, expected_version)
        row.status, row.body, row.source, row.updated_at = "removed", "", None, utcnow()
        row.version += 1
        audit.record(session, tenant_id=principal.tenant_id, category="data", event_type="knowledge.removed", actor=principal,
                     resource_type="knowledge_document", resource_id=row.id, data={"version": row.version})
        return {"id": row.id, "status": "removed"}


def history(principal: Principal, document_id: str) -> list[dict]:
    principal.require("knowledge:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        if session.get(KnowledgeDocument, document_id) is None:
            raise not_found("Document")
        rows = session.execute(select(AuditEvent, User.display_name).outerjoin(User, User.id == AuditEvent.actor_id).where(
            AuditEvent.resource_type == "knowledge_document", AuditEvent.resource_id == document_id).order_by(AuditEvent.seq)).all()
        return [{"what": event.event_type.removeprefix("knowledge."), "version": event.data.get("version", 1), "at": event.created_at.isoformat(),
                 "by": name or "An assistant"} for event, name in rows]


def list_documents(principal: Principal) -> list[dict]:
    principal.require("knowledge:read")
    with tenant_tx(principal.tenant_id, principal.user_id) as session:
        return [_serialize(row) for row in session.execute(select(KnowledgeDocument).where(
            KnowledgeDocument.status == "active").order_by(KnowledgeDocument.created_at.desc()).limit(200)).scalars()]


def search(tenant_id: str, query: str, *, limit: int = 5, audience: str | None = None) -> list[dict]:
    """Internal worker retrieval. Callers derive tenant_id from a verified task or principal."""
    terms = [t for t in query.split()[:8] if len(t) >= 2]
    if not terms:
        return []
    with tenant_tx(tenant_id) as session:
        matches = [
            or_(
                KnowledgeDocument.title.icontains(t, autoescape=True),
                KnowledgeDocument.body.icontains(t, autoescape=True),
            )
            for t in terms
        ]
        query = select(KnowledgeDocument).where(KnowledgeDocument.status == "active", or_(*matches))
        if audience is not None:
            query = query.where(KnowledgeDocument.audience.contains([audience]))
        rows = session.execute(query.order_by(KnowledgeDocument.updated_at.desc()).limit(max(1, min(limit, 20)))).scalars()
        return [_serialize(row) for row in rows]
