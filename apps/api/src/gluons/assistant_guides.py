"""Versioned Gluons instructions for connected assistants."""
from __future__ import annotations

from typing import Literal, get_args

from gluons.authz import Principal
from gluons.config import REPO_ROOT
from gluons.core import fingerprint, not_found

GuideId = Literal["first_request", "start_business", "delegate_workflow", "run_and_combine", "monitor_and_recover"]


def read(principal: Principal, guide_id: GuideId) -> dict[str, str]:
    principal.require("skills:read")
    if guide_id not in get_args(GuideId):
        raise not_found("Assistant guide")
    instructions = (REPO_ROOT / "packages" / "assistant_guides" / f"{guide_id}.md").read_text(encoding="utf-8")
    return {"guide_id": guide_id, "revision": fingerprint(instructions), "instructions": instructions}
