from dataclasses import replace

import pytest

from gluons import tasks
from gluons.authz import Role
from gluons.core import GluonsError, utcnow
from gluons.db.models import Notification
from gluons.db.session import tenant_tx


def test_notification_cursor_is_stable_at_equal_timestamps_and_respects_recipient_role(world):
    at = utcnow()
    with tenant_tx(world.tenant_id, world.owner.user_id) as db:
        db.add_all([
            Notification(id=f"ntf_feed_{index:03}", tenant_id=world.tenant_id, kind="feed_test", title="Recorded update",
                         created_at=at)
            for index in range(102)
        ])
        db.add(Notification(id="ntf_owner_only", tenant_id=world.tenant_id, kind="feed_test", title="Owner alert",
                            recipient_role=Role.OWNER, created_at=at))
    viewer = replace(world.owner, role=Role.VIEWER)
    first = tasks.notification_page(viewer)
    assert len(first["notifications"]) == 100
    assert first["next_cursor"] == "ntf_feed_002"
    with tenant_tx(world.tenant_id, world.owner.user_id) as db:
        db.add(Notification(id="ntf_new", tenant_id=world.tenant_id, kind="feed_test", title="Newer update",
                            created_at=utcnow()))
    second = tasks.notification_page(viewer, before=first["next_cursor"])
    assert [row["id"] for row in second["notifications"]] == ["ntf_feed_001", "ntf_feed_000"]
    assert second["next_cursor"] is None
    with pytest.raises(GluonsError) as denied:
        tasks.notification_page(viewer, before="ntf_owner_only")
    assert denied.value.status == 404
