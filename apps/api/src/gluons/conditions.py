"""A small, closed condition language for catalog data.

Archetype disqualifiers and question-chain branches are data written in YAML. They are
evaluated here, never with `eval`, so a catalog file can only compare known facts.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Op = Literal["eq", "ne", "in", "not_in", "gte", "lte", "contains", "not_contains", "exists"]
FIELD_PATTERN = r"^[a-z][a-z0-9_]*$"


class Condition(BaseModel):
    """Exactly one of: a field comparison, `all`, `any` or `not`."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)

    field: str | None = Field(default=None, pattern=FIELD_PATTERN)
    op: Op | None = None
    value: Any = None
    all: list[Condition] | None = Field(default=None, min_length=1)
    any: list[Condition] | None = Field(default=None, min_length=1)
    not_: Condition | None = Field(default=None, alias="not")

    @model_validator(mode="after")
    def _one_form(self) -> Condition:
        forms = [self.field is not None, self.all is not None, self.any is not None, self.not_ is not None]
        if sum(forms) != 1:
            raise ValueError("A condition needs exactly one of field, all, any or not.")
        if self.field is not None:
            if self.op is None:
                raise ValueError(f"Condition on {self.field} has no op.")
            if self.op in ("in", "not_in") and not isinstance(self.value, list):
                raise ValueError(f"{self.op} on {self.field} needs a list value.")
            if self.op in ("gte", "lte") and (isinstance(self.value, bool) or not isinstance(self.value, int | float)):
                raise ValueError(f"{self.op} on {self.field} needs a number.")
            if self.op == "exists" and not isinstance(self.value, bool):
                raise ValueError(f"exists on {self.field} needs true or false.")
        elif self.op is not None or self.value is not None:
            raise ValueError("op and value belong to a field comparison.")
        return self

    def evaluate(self, facts: dict[str, Any]) -> bool:
        if self.all is not None:
            return all(item.evaluate(facts) for item in self.all)
        if self.any is not None:
            return any(item.evaluate(facts) for item in self.any)
        if self.not_ is not None:
            return not self.not_.evaluate(facts)
        assert self.field is not None
        present = self.field in facts and facts[self.field] is not None
        actual = facts.get(self.field)
        if self.op == "exists":
            return present is self.value
        if self.op == "ne":
            return not present or actual != self.value
        if self.op == "not_in":
            return not present or actual not in self.value
        if self.op == "not_contains":
            return not present or not isinstance(actual, list) or self.value not in actual
        if not present:
            return False
        if self.op == "eq":
            return bool(actual == self.value)
        if self.op == "in":
            return actual in self.value
        if self.op == "contains":
            return isinstance(actual, list) and self.value in actual
        if isinstance(actual, bool) or not isinstance(actual, int | float):
            return False
        return actual >= self.value if self.op == "gte" else actual <= self.value

    def fields(self) -> set[str]:
        if self.field is not None:
            return {self.field}
        children = self.all or self.any or ([self.not_] if self.not_ is not None else [])
        found: set[str] = set()
        for child in children:
            found |= child.fields()
        return found
