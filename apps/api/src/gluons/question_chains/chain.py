"""Question chain schema and the pure functions that move a cursor through one.

Nothing here touches the database. Given a chain and the answers so far, the next
question, the remaining estimate and any triggered risk callouts are all determined.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gluons.conditions import FIELD_PATTERN, Condition

ANSWER = "$answer"
InputType = Literal["single_choice", "multi_choice", "text", "number", "boolean"]
Stage = Literal["discovery", "archetype_deep_dive"]
DynamicChoices = Literal["recommendations", "archetypes"]
Severity = Literal["info", "warning", "critical"]
ChoiceId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")]
TARGET_PREFIXES = ("profile", "plan", "preferences", "guardrails", "providers")
TARGET_PATTERN = re.compile(r"^(profile|plan|preferences|guardrails|providers)\.[a-z][a-z0-9_]*$")
CHOICE_TYPES = frozenset({"single_choice", "multi_choice"})
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TargetValue = str | int | float | bool | list[str] | None


class ChainError(ValueError):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _check_targets(targets: dict[str, Any], where: str, *, allow_answer: bool) -> None:
    for target, value in targets.items():
        if not TARGET_PATTERN.match(target):
            raise ValueError(f"{where}: {target} is not a supported plan field")
        if value == ANSWER and not allow_answer:
            raise ValueError(f"{where}: only a question may copy its answer into {target}")


class Choice(Strict):
    id: ChoiceId
    label: Annotated[str, Field(min_length=1, max_length=120)]
    description: Annotated[str, Field(max_length=400)] | None = None
    badge: Annotated[str, Field(max_length=40)] | None = None
    sets_plan_fields: dict[str, TargetValue] = Field(default_factory=dict, max_length=8)

    @model_validator(mode="after")
    def _targets(self) -> Choice:
        _check_targets(self.sets_plan_fields, f"choice {self.id}", allow_answer=False)
        return self

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "description": self.description, "badge": self.badge}


class RiskCallout(Strict):
    """A warning shown the moment an answer makes it relevant, before the answer is saved."""

    id: Slug
    when: Condition
    severity: Severity
    title: Annotated[str, Field(min_length=3, max_length=120)]
    message: Annotated[str, Field(min_length=10, max_length=900)]
    requires_acknowledgement: bool = True

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "severity": self.severity, "title": self.title, "message": self.message,
                "requires_acknowledgement": self.requires_acknowledgement}


class Question(Strict):
    id: Annotated[str, Field(pattern=r"^q_[a-z0-9_]{2,60}$")]
    field: Annotated[str, Field(pattern=FIELD_PATTERN, max_length=64)]
    prompt: Annotated[str, Field(min_length=5, max_length=500)]
    help: Annotated[str, Field(max_length=600)] | None = None
    input_type: InputType
    choices: list[Choice] = Field(default_factory=list, max_length=20)
    dynamic_choices: DynamicChoices | None = None
    selects_archetype: bool = False
    min_selected: int = Field(default=1, ge=1, le=20)
    max_selected: int | None = Field(default=None, ge=1, le=20)
    min: float | None = None
    max: float | None = None
    integer: bool = True
    unit: Annotated[str, Field(max_length=30)] | None = None
    max_length: int = Field(default=200, ge=1, le=1000)
    format: Literal["country_code"] | None = None
    suggest_from: Literal["passport_country"] | None = None
    when: Condition | None = None
    risk_callouts: list[RiskCallout] = Field(default_factory=list, max_length=6)
    sets_plan_fields: dict[str, TargetValue] = Field(default_factory=dict, max_length=8)

    @model_validator(mode="after")
    def _shape(self) -> Question:
        where = f"question {self.id}"
        choice_type = self.input_type in CHOICE_TYPES
        if choice_type and not self.choices and self.dynamic_choices is None:
            raise ValueError(f"{where}: a choice question needs choices")
        if not choice_type and (self.choices or self.dynamic_choices):
            raise ValueError(f"{where}: only choice questions carry choices")
        if self.dynamic_choices is not None and self.input_type != "single_choice":
            raise ValueError(f"{where}: dynamic choices are single choice")
        if self.selects_archetype and self.dynamic_choices is None:
            raise ValueError(f"{where}: only an archetype picker selects an archetype")
        ids = [choice.id for choice in self.choices]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{where}: choice ids repeat")
        if self.input_type == "multi_choice":
            if any(choice.sets_plan_fields for choice in self.choices):
                raise ValueError(f"{where}: multi-choice options cannot set plan fields; copy the answer instead")
            if self.max_selected is not None and self.max_selected < self.min_selected:
                raise ValueError(f"{where}: max_selected is below min_selected")
        if self.input_type != "number" and (self.min is not None or self.max is not None):
            raise ValueError(f"{where}: only number questions have bounds")
        if self.input_type == "number" and (self.min is None or self.max is None or self.min > self.max):
            raise ValueError(f"{where}: number questions need min <= max")
        if (self.format or self.suggest_from) and self.input_type != "text":
            raise ValueError(f"{where}: format and suggestions apply to text questions")
        if self.format == "country_code" and self.max_length != 2:
            raise ValueError(f"{where}: a country code is two letters, so max_length must be 2")
        _check_targets(self.sets_plan_fields, where, allow_answer=True)
        return self

    def static_choice_ids(self) -> list[str]:
        return [choice.id for choice in self.choices]

    def choice(self, choice_id: str) -> Choice | None:
        return next((choice for choice in self.choices if choice.id == choice_id), None)

    def validate_answer(self, value: Any, allowed: list[str]) -> Any:
        """Returns the normalized answer, or raises ChainError with a message safe to show the owner."""
        if self.input_type == "single_choice":
            if not isinstance(value, str) or value not in allowed:
                raise ChainError("Choose one of the listed options.")
            return value
        if self.input_type == "multi_choice":
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ChainError("Choose one or more of the listed options.")
            if len(set(value)) != len(value) or any(item not in allowed for item in value):
                raise ChainError("Choose each listed option at most once.")
            # Keep the chain's order, so the first listed option stays the primary one.
            chosen = [item for item in allowed if item in value]
            upper = self.max_selected or len(allowed)
            if not self.min_selected <= len(chosen) <= upper:
                raise ChainError(f"Choose between {self.min_selected} and {upper} options.")
            return chosen
        if self.input_type == "boolean":
            if not isinstance(value, bool):
                raise ChainError("Answer yes or no.")
            return value
        if self.input_type == "number":
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ChainError("Enter a number.")
            if self.integer and (not float(value).is_integer()):
                raise ChainError("Enter a whole number.")
            assert self.min is not None and self.max is not None
            if not self.min <= value <= self.max:
                raise ChainError(f"Enter a number from {self._number(self.min)} to {self._number(self.max)}.")
            return int(value) if self.integer else float(value)
        if not isinstance(value, str):
            raise ChainError("Enter a short text answer.")
        from gluons.passport import SENSITIVE_MARKERS

        text = " ".join(value.split())
        if CONTROL.search(value) or SENSITIVE_MARKERS.search(text):
            raise ChainError("Leave out passwords, keys, account numbers and identifiers. Describe the business instead.")
        if self.format == "country_code":
            text = text.upper()
            if not re.fullmatch(r"[A-Z]{2}", text):
                raise ChainError("Enter a two-letter country code, such as US, GB, DE or IN.")
        if not 1 <= len(text) <= self.max_length:
            raise ChainError(f"Enter between 1 and {self.max_length} characters.")
        return text

    @staticmethod
    def _number(value: float) -> str:
        return str(int(value)) if float(value).is_integer() else str(value)

    def targets(self, value: Any) -> dict[str, Any]:
        """Plan fields this answer sets. A chosen option's fields win over the question's."""
        resolved = {target: (value if raw == ANSWER else raw) for target, raw in self.sets_plan_fields.items()}
        if self.input_type == "single_choice" and isinstance(value, str):
            choice = self.choice(value)
            if choice is not None:
                resolved.update(choice.sets_plan_fields)
        return resolved

    def triggered(self, facts: dict[str, Any]) -> list[RiskCallout]:
        return [callout for callout in self.risk_callouts if callout.when.evaluate(facts)]


class QuestionChain(Strict):
    chain_id: Slug
    version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    stage: Stage
    title: Annotated[str, Field(min_length=3, max_length=120)]
    summary: Annotated[str, Field(min_length=10, max_length=600)]
    questions: list[Question] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def _order(self) -> QuestionChain:
        ids = [question.id for question in self.questions]
        fields = [question.field for question in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("question ids repeat")
        if len(fields) != len(set(fields)):
            raise ValueError("question fields repeat")
        if self.stage == "archetype_deep_dive" and any(q.dynamic_choices for q in self.questions):
            raise ValueError("archetype chains use fixed choices")
        return self

    def question(self, question_id: str) -> Question | None:
        return next((question for question in self.questions if question.id == question_id), None)

    def by_field(self) -> dict[str, Question]:
        return {question.field: question for question in self.questions}

    def readable(self, question: Question) -> bool:
        """Free text never steers a chain. A closed-format text answer, such as a country code, may."""
        return question.input_type != "text" or question.format is not None

    def check_conditions(self, external: dict[str, bool]) -> list[str]:
        """A branch may only read an earlier answer (or a shared discovery fact) that is not free text."""
        problems: list[str] = []
        known: dict[str, bool] = dict(external)
        for question in self.questions:
            readable = {name for name, ok in known.items() if ok}
            if question.when is not None:
                problems.extend(f"{question.id}: condition reads {name}, which is not an earlier non-text answer"
                                for name in sorted(question.when.fields() - readable))
            own = readable | ({question.field} if self.readable(question) else set())
            for callout in question.risk_callouts:
                problems.extend(f"{question.id}: callout {callout.id} reads {name}, which is not available"
                                for name in sorted(callout.when.fields() - own))
            known[question.field] = self.readable(question)
        return problems

    def next_question(self, facts: dict[str, Any], answered: set[str]) -> Question | None:
        for question in self.questions:
            if question.id in answered:
                continue
            if question.when is None or question.when.evaluate(facts):
                return question
        return None

    def remaining_estimate(self, facts: dict[str, Any], answered: set[str]) -> int:
        """Questions still likely to be asked: applicable now, or waiting on an answer not yet given."""
        count = 0
        for question in self.questions:
            if question.id in answered:
                continue
            if question.when is None or question.when.evaluate(facts) or question.when.fields() - facts.keys():
                count += 1
        return count
