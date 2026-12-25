"""Invitations and approval limits as an owner meets them, against real tenant RLS."""
from __future__ import annotations

import pytest

from gluons import approvals, identity
from gluons.core import GluonsError, fingerprint, new_id
from gluons.db.session import tenant_tx
from helpers import World, add_member, make_user
from test_core_identity import last_mail, token_in


def _member_id(world, user_id: str) -> str:
    return next(m["id"] for m in identity.list_members(world.owner) if m["user_id"] == user_id)


def _approval(world, tier: str) -> str:
    with tenant_tx(world.tenant_id, world.user_id) as session:
        return approvals.request_approval(session, tenant_id=world.tenant_id, action="test.message.send", risk_tier=tier,
                                          title="Synthetic approval", payload_hash=fingerprint({"tier": tier}), requested_by=world.user_id).id


def test_a_new_invitation_replaces_the_earlier_one(world):
    user_id, email = make_user()
    identity.invite_member(world.owner, email, "admin")
    stale = token_in(last_mail(email))
    identity.invite_member(world.owner, email, "viewer")
    fresh = token_in(last_mail(email))
    assert [i["role"] for i in identity.list_invitations(world.owner)] == ["viewer"]
    with pytest.raises(GluonsError, match="invalid or has expired"):
        identity.accept_invitation(user_id, world.tenant_id, stale)
    identity.accept_invitation(user_id, world.tenant_id, fresh)
    assert identity.principal_for_user(user_id, world.tenant_id).role == "viewer"


def test_replacing_never_touches_another_business_or_an_owner_only_invitation(world):
    email = f"{new_id('u')}@example.com"
    other = World.create("Other Team")
    identity.invite_member(other.owner, email, "viewer")
    identity.invite_member(world.owner, email, "approver")
    admin = add_member(world.tenant_id, make_user()[0], "admin")
    identity.invite_member(admin, email, "viewer")
    assert sorted(i["role"] for i in identity.list_invitations(world.owner)) == ["approver", "viewer"]
    assert len(identity.list_invitations(other.owner)) == 1


def test_an_active_member_is_not_invited_again(world):
    user_id, email = make_user()
    add_member(world.tenant_id, user_id, "viewer")
    with pytest.raises(GluonsError, match="already on your team"):
        identity.invite_member(world.owner, email, "operator")


def test_invitations_end_with_the_authority_that_sent_them(world):
    removed_id, _ = make_user()
    demoted_id, _ = make_user()
    removed = add_member(world.tenant_id, removed_id, "admin")
    demoted = add_member(world.tenant_id, demoted_id, "owner")
    guest_id, guest_email = make_user()
    identity.invite_member(removed, guest_email, "operator")
    token = token_in(last_mail(guest_email))
    kept = f"{new_id('u')}@example.com"
    identity.invite_member(demoted, kept, "viewer")
    identity.invite_member(demoted, f"{new_id('u')}@example.com", "approver")
    identity.remove_member(world.owner, _member_id(world, removed_id))
    # An admin may still invite viewers, but only an owner may hand out approval authority.
    identity.change_member_role(world.owner, _member_id(world, demoted_id), "admin")
    assert [i["email"] for i in identity.list_invitations(world.owner)] == [kept]
    with pytest.raises(GluonsError, match="invalid or has expired"):
        identity.accept_invitation(guest_id, world.tenant_id, token)


def test_an_approval_limit_applies_at_once_and_lifting_it_restores_authority(world):
    approver_id, _ = make_user()
    add_member(world.tenant_id, approver_id, "approver")
    member = _member_id(world, approver_id)
    identity.set_approval_limit(world.owner, member, "R1")

    def decide(approval_id: str):
        principal = identity.principal_for_user(approver_id, world.tenant_id)
        with tenant_tx(world.tenant_id, approver_id) as session:
            return approvals.decide(session, principal, approval_id, "approve").status

    message = _approval(world, "R2")
    with pytest.raises(GluonsError, match="above your approval limit"):
        decide(message)
    assert decide(_approval(world, "R1")) == "approved"
    identity.set_approval_limit(world.owner, member, None)
    assert decide(message) == "approved"
