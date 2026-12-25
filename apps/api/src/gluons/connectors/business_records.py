"""The one contract for a system that keeps a business's records: an ERP, a CRM or a point of sale.

ERPNext is the only one today. A second system joins by registering connectors for the same neutral
actions, never by adding actions of its own, so policies, approvals, receipts and skills stay as they are.
`tests/business_records.py` holds the behaviour every one of them must show. No other system is built
until a customer chooses it.
"""
from __future__ import annotations

from dataclasses import dataclass

from gluons.actions import get_action, get_connector
from gluons.providers import catalog


@dataclass(frozen=True)
class RecordAction:
    action: str
    is_write: bool
    promise: str


CONTRACT = (
    RecordAction("erp.order.create", True, "Save one draft order under Gluons' reference, find it again by that reference, and never make it twice."),
    RecordAction("erp.stock.read", False, "Read stock for named items at one location, twice, and say when it moved in between."),
)
METHODS = ("prepare", "execute", "lookup", "verify")
PROVIDERS = ("erpnext",)


def problems(provider: str) -> list[str]:
    """What stops `provider` from being offered as a system of record."""
    from gluons.connectors import load_all

    load_all()
    found = [] if catalog.get(provider) else [f"{provider} is not in the provider catalog"]
    for item in CONTRACT:
        spec, connector = get_action(item.action), get_connector(provider, item.action)
        if spec is None or spec.is_write is not item.is_write or spec.capability != "erp":
            found.append(f"{item.action} no longer means what the contract says")
        if connector is None:
            found.append(f"{provider} has no connector for {item.action}")
        else:
            found += [f"{provider} {item.action} lacks {name}" for name in METHODS if not callable(getattr(connector, name, None))]
    return found
