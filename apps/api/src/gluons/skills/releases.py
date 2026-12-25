"""The release decision for every skill, and the qualified review a regulated one needs.

`packages/skills/releases.yaml` says what each skill may do in this release and why. The skills refuse to
load when a decision is missing, contradicts the contract, or lets a regulated skill act without a written
review. The file never grants anything: a contract, a signed policy, approvals and provider evidence still do.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from gluons.config import get_settings

if TYPE_CHECKING:
    from gluons.skills.contract import SkillContract

Decision = Literal["acts", "reads_only", "next", "draft_only"]
FILE = "releases.yaml"


class SignOff(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewed_on: date
    scope: str = Field(min_length=10, max_length=500, description="Which uses, places and versions the review covers")
    record: str = Field(min_length=3, max_length=200, description="Reference of the private review document, without a name")
    skill_version: str


class Reviewer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(min_length=3, max_length=200)
    sign_off: SignOff | None = None


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid")
    row: str = Field(pattern=r"^S-[1-9]$")
    decision: Decision
    reason: str = Field(min_length=20, max_length=400)
    needs: list[str] = Field(min_length=1, max_length=6)
    record: str | None = None
    reviewer: Reviewer | None = None


class Releases(BaseModel):
    model_config = ConfigDict(extra="forbid")
    release: str
    decided_on: date
    skills: dict[str, Release]


def read(path: Path) -> Releases | None:
    """The decisions beside the skills. Only a developer's own skill folder may go without them."""
    if not path.is_file() and not get_settings().hosted:
        return None
    return Releases.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


@lru_cache
def get_releases() -> Releases | None:
    return read(Path(get_settings().skills_dir) / FILE)


def problems(releases: Releases, contracts: dict[str, SkillContract]) -> list[str]:
    found = [f"{slug} has no release decision" for slug in sorted(set(contracts) - set(releases.skills))]
    found += [f"{slug} has a release decision but no contract" for slug in sorted(set(releases.skills) - set(contracts))]
    for slug, release in releases.skills.items():
        contract = contracts.get(slug)
        if contract is None:
            continue
        found += [f"{slug} {text}" for text in _contradictions(release, contract)]
    return found


def _contradictions(release: Release, contract: SkillContract) -> list[str]:
    from gluons.actions import get_action

    acting = release.decision in ("acts", "reads_only")
    writes = [name for name in contract.actions if (spec := get_action(name)) is None or spec.is_write]
    found = []
    if acting is not (contract.execution_scope == "provider_actions"):
        found.append(f"is decided as {release.decision}, but its contract says {contract.execution_scope}")
    if release.decision == "reads_only" and writes:
        found.append("may only read, but its contract can write")
    if acting is not (release.record is not None):
        found.append("needs a promotion record exactly when it reaches another system")
    if contract.regulated and release.reviewer is None:
        found.append("is regulated and names no reviewer")
    if acting and release.reviewer is not None and not signed(release, contract.version):
        found.append("needs a written review of this version before it may act")
    return found


def signed(release: Release, version: str) -> bool:
    """A review covers the version it looked at. A new version needs a new look."""
    review = release.reviewer.sign_off if release.reviewer else None
    return review is not None and review.skill_version == version


def view(slug: str, version: str) -> dict[str, Any] | None:
    """What an owner sees. The private review reference stays out."""
    decisions = get_releases()
    release = decisions.skills.get(slug) if decisions else None
    if decisions is None or release is None:
        return None
    return {"release": decisions.release, "decision": release.decision, "reason": release.reason, "needs": release.needs,
            "review": {"needed_from": release.reviewer.role, "signed_off": signed(release, version)} if release.reviewer else None}
