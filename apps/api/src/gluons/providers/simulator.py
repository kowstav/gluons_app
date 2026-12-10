"""Registry of deterministic, offline provider simulators.

Connector modules register a simulator for their provider. A simulator never holds or accepts a
real credential and every receipt it produces carries the `simulator` environment label.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

SIMULATORS: dict[str, Callable[[], Any]] = {}


def register(provider_id: str, factory: Callable[[], Any]) -> None:
    SIMULATORS[provider_id] = factory


def supports(provider_id: str) -> bool:
    from gluons.connectors import load_all

    load_all()
    return provider_id in SIMULATORS
