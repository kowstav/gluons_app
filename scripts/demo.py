"""One command for the investor demo: the local stack with the labelled Northline Tees workspace.

Runs the same local services as scripts/dev.py with GLUONS_DEMO_MODE on. Open the printed link,
tap "Open the Northline Tees demo", and type "@gluons build me an online tshirt store".
Everything is fictional: connections are offline simulators and no provider, model or payment is contacted.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main() -> int:
    os.environ["GLUONS_DEMO_MODE"] = "true"
    os.environ.setdefault("GLUONS_ENV", "local")
    print("Gluons demo: open http://localhost:3000/login and tap 'Open the Northline Tees demo'.")
    print("Phone-sized window recommended (393 x 852). Chat demo: http://localhost:3000/try")
    import dev

    sys.argv = [sys.argv[0], *sys.argv[1:]]
    return dev.main()


if __name__ == "__main__":
    raise SystemExit(main())
