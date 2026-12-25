"""Link, use and remove a verified Google subject. Callers supply a consumed intent and a verified token."""
from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from gluons import external_identity_intents, google_identity, identity, mail
from gluons.core import GluonsError, new_id, utcnow
from gluons.db.models import ExternalIdentityLink, OwnerPasskey, User
from gluons.db.session import public_tx, user_tx


def _invalid() -> GluonsError:
    return GluonsError("IDENTITY_LINK_INVALID", "The identity could not be linked or used. Review your sign-in options.", status=409)


def link(intent: external_identity_intents.ConsumedIntent, verified: google_identity.VerifiedIdentity, *, session_token: str) -> None:
    """Link only after a consumed linking intent and fresh provider verification."""
    if intent.purpose != "link" or not intent.user_id or not intent.session_id or verified.issuer != "https://accounts.google.com" or not verified.subject:
        raise _invalid()
    try:
        with public_tx() as session:
            current = external_identity_intents._link_session(session, session_token)
            if current.id != intent.session_id or current.user_id != intent.user_id:
                raise _invalid()
            session.execute(text("SELECT set_config('app.user_id', :user_id, true), set_config('app.identity_issuer', :issuer, true), "
                                 "set_config('app.identity_subject', :subject, true)"),
                            {"user_id": current.user_id, "issuer": verified.issuer, "subject": verified.subject})
            existing = session.scalar(select(ExternalIdentityLink).where(ExternalIdentityLink.issuer == verified.issuer,
                ExternalIdentityLink.subject == verified.subject).with_for_update())
            if existing is not None:
                if existing.user_id != current.user_id:
                    raise _invalid()
                existing.revoked_at = None
            else:
                session.add(ExternalIdentityLink(id=new_id("eil"), user_id=current.user_id,
                                               issuer=verified.issuer, subject=verified.subject))
            session.flush()
    except IntegrityError as exc:
        raise _invalid() from exc


def sign_in(verified: google_identity.VerifiedIdentity, *, ip: str | None = None, user_agent: str | None = None) -> identity.IssuedSession:
    """Sign in only to an explicitly linked active account; never match by email."""
    if verified.issuer != "https://accounts.google.com" or not verified.subject:
        raise _invalid()
    with public_tx() as session:
        session.execute(text("SELECT set_config('app.identity_issuer', :issuer, true), set_config('app.identity_subject', :subject, true)"),
                        {"issuer": verified.issuer, "subject": verified.subject})
        linked = session.scalar(select(ExternalIdentityLink).where(ExternalIdentityLink.issuer == verified.issuer,
            ExternalIdentityLink.subject == verified.subject))
        if linked is None or linked.revoked_at is not None:
            raise GluonsError("GOOGLE_NOT_LINKED", "That Google account is not linked to a Gluons account.", status=409)
        user = session.get(User, linked.user_id, with_for_update=True)
        if user is None or user.disabled_at is not None or user.email_verified_at is None:
            raise _invalid()
        session.execute(text("SELECT set_config('app.user_id', :user_id, true)"), {"user_id": user.id})
        linked = session.scalar(select(ExternalIdentityLink).where(ExternalIdentityLink.id == linked.id).with_for_update())
        if linked is None or linked.revoked_at is not None:
            raise _invalid()
        linked.last_authenticated_at = utcnow()
        return identity._create_session(session, user, ip, user_agent, authentication_method="google")


def linked(user_id: str) -> dict[str, str | None] | None:
    with user_tx(user_id) as session:
        row = session.scalar(select(ExternalIdentityLink).where(
            ExternalIdentityLink.user_id == user_id, ExternalIdentityLink.issuer == "https://accounts.google.com",
            ExternalIdentityLink.revoked_at.is_(None)))
        return None if row is None else {
            "linked_at": row.linked_at.isoformat(),
            "last_used_at": row.last_authenticated_at.isoformat() if row.last_authenticated_at else None}


def unlink(*, session_token: str) -> None:
    """Keep at least one other way in: a password, a passkey, or email codes that can reach the owner."""
    with public_tx() as session:
        current = external_identity_intents._link_session(session, session_token)
        user = session.get(User, current.user_id, with_for_update=True)
        if user is None or user.email_verified_at is None:
            raise _invalid()
        session.execute(text("SELECT set_config('app.user_id', :user_id, true)"), {"user_id": user.id})
        if not user.password_hash and not mail.recipient_allowed(user.email) and session.get(OwnerPasskey, user.id) is None:
            raise GluonsError("LAST_SIGN_IN_METHOD", "This is your only way to sign in. Add a passkey first.", status=409)
        row = session.scalar(select(ExternalIdentityLink).where(ExternalIdentityLink.user_id == user.id,
            ExternalIdentityLink.issuer == "https://accounts.google.com").with_for_update())
        if row is None or row.revoked_at is not None:
            raise _invalid()
        row.revoked_at = utcnow()
