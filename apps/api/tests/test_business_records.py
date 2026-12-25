"""ERPNext against the shared contract, on the labelled sandbox ERP. Not evidence about a customer's own system."""
from __future__ import annotations

import pytest

from business_records import CHECKS, Desk, System
from gluons.connectors import business_records

SYSTEMS = {"erpnext": System(
    "erpnext", connect=lambda world, erp: world.connect_erp(erp.base), orders=lambda erp: erp.orders(),
    fault=lambda erp, **kwargs: erp.fault(**kwargs),
    stock=lambda erp, counts: erp.bins(*[{"item_code": sku, "warehouse": "Warehouse", "actual_qty": count} for sku, count in counts.items()]))}


def test_every_system_of_record_is_checked_and_none_is_promised_early():
    assert set(SYSTEMS) == set(business_records.PROVIDERS) == {"erpnext"}
    assert business_records.problems("erpnext") == []
    assert len(business_records.problems("notion")) == 2


@pytest.mark.parametrize("check", CHECKS, ids=lambda check: check.__name__)
@pytest.mark.parametrize("provider", business_records.PROVIDERS)
def test_a_system_of_record_keeps_the_contract(world, erp, provider, check):
    check(Desk(world, erp, SYSTEMS[provider]))
