"""Loads `packages/question_chains/*.yaml` and checks every reference before serving a chain."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from gluons.archetypes.catalog import ArchetypeCatalog, DomainConstraints
from gluons.config import REPO_ROOT
from gluons.core import not_found
from gluons.question_chains.chain import ANSWER, ChainError, Question, QuestionChain

CHAINS_DIR = REPO_ROOT / "packages" / "question_chains"
DISCOVERY_CHAIN_ID = "new_user_discovery"
# Launch plan columns a chain may fill. Everything else goes to plan state.
PLAN_FIELDS = frozenset({"product_category", "fulfillment_model", "budget_usd", "country"})


class ChainCatalog:
    def __init__(self, chains: dict[str, QuestionChain]) -> None:
        self._items = chains

    def __len__(self) -> int:
        return len(self._items)

    def ids(self) -> list[str]:
        return sorted(self._items)

    @property
    def discovery(self) -> QuestionChain:
        return self._items[DISCOVERY_CHAIN_ID]

    def get(self, chain_id: str) -> QuestionChain:
        chain = self._items.get(chain_id)
        if chain is None:
            raise not_found("Question chain")
        return chain

    def shared_facts(self) -> dict[str, bool]:
        """Discovery answers given on every path, so archetype chains may branch on them."""
        discovery = self.discovery
        return {q.field: discovery.readable(q) for q in discovery.questions if q.when is None}


def _target_problems(chain: QuestionChain, question: Question, target: str, value: Any) -> list[str]:
    from gluons.archetypes.recommender import DiscoveryProfile
    from gluons.launch import FULFILLMENT_MODELS
    from gluons.providers import catalog as providers
    from gluons.setup_guidance import SETUP_AREAS

    where = f"{question.id} -> {target}"
    prefix, name = target.split(".", 1)
    if prefix == "profile":
        if chain.stage != "discovery":
            return [f"{where}: only discovery questions fill the discovery profile"]
        return [] if name in DiscoveryProfile.model_fields else [f"{where}: unknown profile field"]
    if prefix == "plan":
        if name not in PLAN_FIELDS:
            return [f"{where}: unknown launch plan field"]
        if name == "fulfillment_model" and value != ANSWER and value not in FULFILLMENT_MODELS:
            return [f"{where}: fulfillment model must be one of {sorted(FULFILLMENT_MODELS)}"]
        return []
    if prefix == "guardrails":
        if name not in DomainConstraints.model_fields:
            return [f"{where}: unknown guardrail"]
        if value == ANSWER and question.input_type not in {"number", "boolean"}:
            return [f"{where}: only a number or yes/no answer can set a guardrail directly"]
        samples: list[Any] = [value]
        if value == ANSWER:
            samples = [question.min, question.max] if question.input_type == "number" else [True, False]
        for sample in samples:
            try:
                DomainConstraints.model_validate({name: sample})
            except ValidationError:
                return [f"{where}: value {sample!r} is outside the guardrail's allowed range"]
        return []
    if prefix == "providers":
        if name not in SETUP_AREAS:
            return [f"{where}: unknown setup area"]
        slugs = question.static_choice_ids() if value == ANSWER else [value]
        problems = []
        for slug in slugs:
            info = providers.get(slug) if isinstance(slug, str) else None
            if info is None or name not in info.areas:
                problems.append(f"{where}: {slug!r} is not a provider for {name}")
        return problems
    return []


def check_references(chain: QuestionChain, catalog: ChainCatalog | None, archetypes: ArchetypeCatalog) -> list[str]:
    problems: list[str] = []
    if chain.stage == "discovery":
        if chain.chain_id != DISCOVERY_CHAIN_ID:
            problems.append(f"the only discovery chain is {DISCOVERY_CHAIN_ID}")
        if not any(q.selects_archetype for q in chain.questions):
            problems.append("discovery never selects an archetype")
        problems.extend(chain.check_conditions({}))
    else:
        archetype = archetypes.find(chain.chain_id)
        if archetype is None:
            problems.append(f"no archetype {chain.chain_id} for this chain")
        elif archetype.question_chain_id != chain.chain_id:
            problems.append(f"archetype {archetype.id} points at chain {archetype.question_chain_id}")
        if catalog is not None:
            shared = catalog.shared_facts()
            discovery_fields = set(catalog.discovery.by_field())
            problems.extend(f"{q.id}: field {q.field} is already a discovery answer"
                            for q in chain.questions if q.field in discovery_fields)
            problems.extend(chain.check_conditions(shared))
    for question in chain.questions:
        for target, value in question.sets_plan_fields.items():
            problems.extend(_target_problems(chain, question, target, value))
        for choice in question.choices:
            for target, value in choice.sets_plan_fields.items():
                problems.extend(_target_problems(chain, question, target, value))
    return problems


def load(directory: Path = CHAINS_DIR, *, archetypes: ArchetypeCatalog) -> ChainCatalog:
    chains: dict[str, QuestionChain] = {}
    problems: list[str] = []
    for path in sorted(directory.glob("*.yaml")):
        if path.name == "schema.yaml":
            continue
        try:
            chain = QuestionChain.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        except (ValidationError, yaml.YAMLError) as exc:
            problems.append(f"{path.name}: {exc}")
            continue
        if path.stem != chain.chain_id:
            problems.append(f"{path.name}: file name must match chain_id {chain.chain_id}")
        chains[chain.chain_id] = chain
    if DISCOVERY_CHAIN_ID not in chains:
        problems.append(f"{DISCOVERY_CHAIN_ID}.yaml is missing")
        raise ChainError("Question chains are invalid:\n" + "\n".join(problems))
    catalog = ChainCatalog(chains)
    for chain in chains.values():
        problems.extend(f"{chain.chain_id}.yaml: {p}" for p in check_references(chain, catalog, archetypes))
    problems.extend(f"archetype {archetype_id} has no question chain"
                    for archetype_id in archetypes.ids() if archetype_id not in chains)
    if problems:
        raise ChainError("Question chains are invalid:\n" + "\n".join(problems))
    return catalog


def json_schema() -> dict[str, Any]:
    """The schema committed as `schema.yaml`. A test keeps the file in step with the models."""
    schema = QuestionChain.model_json_schema(by_alias=True)
    schema["$id"] = "https://gluons.app/schemas/question_chain.json"
    schema["title"] = "Gluons question chain"
    return schema


@lru_cache
def get_chains() -> ChainCatalog:
    from gluons.archetypes.catalog import get_catalog

    return load(archetypes=get_catalog())
