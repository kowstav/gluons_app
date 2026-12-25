"""Runs the labelled ERP simulator (`apps/sandbox_erp`) as its own process with its own records.

An outage stops the process, and a new key restarts it, so Gluons meets a refused connection and
a refused key rather than a pretend error.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from gluons.config import REPO_ROOT
from gluons.core import GluonsError, fingerprint


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ErpSimulator:
    ACCOUNT = "gluons-orders@erp-simulator.example"

    def __init__(self, folder: Path) -> None:
        self._database = folder / "erp.sqlite3"
        self._log = folder / "erp.log"
        self._port = _free_port()
        self._process: subprocess.Popen | None = None
        self._generation = 1
        self.base_url = f"http://127.0.0.1:{self._port}"

    @property
    def key(self) -> dict[str, str]:
        return {"api_key": f"simulated-key-{self._generation}", "api_secret": f"simulated-secret-{self._generation}"}

    @property
    def account_id(self) -> str:
        return fingerprint({"site": self.base_url, "user": self.ACCOUNT, "environment": "simulator"})

    def identify(self, credentials: dict[str, str]) -> str:
        """Asks the simulator who this key belongs to, as account setup asks a real ERPNext."""
        reply = httpx.get(f"{self.base_url}/api/method/frappe.auth.get_logged_user", timeout=5,
                          headers={"Authorization": f"token {credentials['api_key']}:{credentials['api_secret']}"})
        if reply.status_code != 200:
            raise GluonsError("CONNECTION_REAUTH_REQUIRED", "The ERP simulator refused the key.", status=409)
        return self.ACCOUNT

    def start(self) -> None:
        env = {**os.environ, "SANDBOX_ERP_DB": str(self._database), "SANDBOX_ERP_API_KEY": self.key["api_key"],
               "SANDBOX_ERP_API_SECRET": self.key["api_secret"]}
        with self._log.open("ab") as log:
            self._process = subprocess.Popen(  # noqa: S603 - fixed argv, loopback only
                [sys.executable, "-m", "uvicorn", "sandbox_erp:app", "--host", "127.0.0.1", "--port", str(self._port), "--log-level", "warning"],
                cwd=REPO_ROOT / "apps" / "sandbox_erp", env=env, stdout=log, stderr=log)
        for _ in range(200):
            try:
                if httpx.get(f"{self.base_url}/health", timeout=1).json().get("simulator") is True:
                    return
            except httpx.TransportError:
                time.sleep(0.05)
        raise RuntimeError(f"The ERP simulator did not start. See {self._log}.")

    def stop(self) -> None:
        if self._process is not None:
            self._process.terminate()
            self._process.wait(timeout=10)
            self._process = None

    def change_key(self) -> None:
        """The old key stops working at once. The records stay."""
        self.stop()
        self._generation += 1
        self.start()

    def lose_next_reply(self) -> None:
        httpx.post(f"{self.base_url}/__sim/fault", json={"drop_response_next": True}, timeout=5).raise_for_status()

    def records(self) -> list[dict[str, Any]]:
        """Read past Gluons, straight from the simulator's own store."""
        return httpx.get(f"{self.base_url}/__sim/orders", timeout=5).json()["orders"]
