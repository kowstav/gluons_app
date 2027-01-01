"""The list of connectors on a server that has just started, when several requests arrive before it is complete."""
from __future__ import annotations

import subprocess
import sys

import pytest

# A new process each time, because the connectors load once and other tests have loaded them already.
START = """
import importlib, sys, threading, time
from gluons import connectors
from gluons.actions import all_actions

real = importlib.import_module
def slow(name, *rest):
    if name.startswith("gluons.connectors."):
        time.sleep(0.01)
    return real(name, *rest)
importlib.import_module = slow
"""
TOGETHER = START + """
seen, ready = [], threading.Barrier(6)
def request(number):
    ready.wait()
    time.sleep(number * 0.03)
    connectors.load_all()
    seen.append(len(all_actions()))
threads = [threading.Thread(target=request, args=(number,)) for number in range(6)]
[t.start() for t in threads]; [t.join(60) for t in threads]
assert len(seen) == 6 and set(seen) == {len(all_actions())} and seen[0] > 20, seen
"""
AFTER_A_FAILURE = START + """
def broken(name, *rest):
    if name == "gluons.connectors.shopify":
        raise ImportError("stopped for a test")
    return real(name, *rest)
importlib.import_module = broken
try:
    connectors.load_all()
except ImportError:
    pass
else:
    raise AssertionError("the failure was hidden")
importlib.import_module = real
connectors.load_all()
assert any(name.startswith("shopify.") for name in all_actions()), sorted(all_actions())[:20]
"""


@pytest.mark.parametrize("script", [TOGETHER, AFTER_A_FAILURE], ids=["several requests at once", "after a failed start"])
def test_every_request_sees_the_whole_list(script):
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, done.stderr[-600:]
