"""The table in docs/SUPPORTED.md, built from the code so it can't promise more than the product does.

    python -c "from gluons.providers.support_table import table; print(table())"
"""
from __future__ import annotations

from gluons.providers import catalog


def _actions() -> dict[str, list[str]]:
    from gluons.actions import _CONNECTORS, all_actions
    from gluons.connectors import load_all

    load_all()
    found: dict[str, list[str]] = {}
    for provider, action in sorted(_CONNECTORS):
        # Written, not described: a reader can look the name up in a permission.
        if not action.startswith("proof."):
            found.setdefault(provider, []).append(f"{'' if all_actions()[action].is_write else 'reads '}`{action}`")
    return found


def _account(entry: catalog.ProviderInfo) -> str:
    from gluons.connections.keyed import KEYED

    if entry.id in catalog.NATIVE_PROVIDERS:
        return "Yes, once this deployment has the app's settings"
    if entry.id in KEYED:
        return "Only where the deployment lists it in `GLUONS_KEYED_PROVIDERS`"
    if entry.kind == "bridge":
        return "Events only, through Zapier"
    return "No"


def table() -> str:
    actions = _actions()
    lines = ["| Service | Where | Real account | Actions behind a permission | Practice simulator |", "| --- | --- | --- | --- | --- |"]
    for entry in catalog.PROVIDERS.values():
        if entry.kind == "recommendation_only":
            continue
        place = "India" if entry.regions == ("IN",) else "Wherever the service works" if entry.regions == ("global",) else ", ".join(entry.regions)
        simulated = "Yes" if catalog.simulator_available(entry.id) or entry.id == "erpnext" else "No"
        lines.append(f"| {entry.display_name} | {place} | {_account(entry)} | {', '.join(actions.get(entry.id, [])) or 'None'} | {simulated} |")
    return "\n".join(lines)


def named_only() -> str:
    """Tools a plan may name. Gluons can't act on them."""
    return ", ".join(entry.display_name for entry in catalog.PROVIDERS.values() if entry.kind == "recommendation_only")
