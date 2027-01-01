"""Provider connectors. Importing a module registers its actions with the gateway."""
from __future__ import annotations

import importlib
import pkgutil

_loaded = False


def load_all() -> None:
    global _loaded
    if _loaded:
        return
    for module in pkgutil.iter_modules(__path__):
        importlib.import_module(f"{__name__}.{module.name}")
    # Only now. Said any earlier, a second request on a server that has just started would use half the list.
    _loaded = True
