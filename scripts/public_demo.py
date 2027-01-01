"""Put the labelled demo behind one public HTTPS address, so ChatGPT, Claude or Gemini can use Gluons as a plugin.

    python scripts/public_demo.py --cloudflared /path/to/cloudflared    a free temporary Cloudflare address
    python scripts/public_demo.py --url https://demo.example.com        your own tunnel, pointed at port 8790

Everything is fictional and every visitor gets a separate business. Connections are offline simulators, so no provider,
model or payment is contacted. The database and its keys are new each time and are deleted when this stops. While it
runs, anyone with the address can open the demo, and nothing else on this computer. Press Ctrl+C to turn it off.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "apps" / "web"
GATEWAY_PORT, API_PORT, WEB_PORT = 8790, 8791, 8792
TUNNEL_ADDRESS = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
LOOKUP = "https://cloudflare-dns.com/dns-query?type=A&name="
# A public demo never inherits a real account, key or database from the shell that starts it.
PASSED_ON = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "PYTHONPATH")


def public_origin(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.username:
        raise SystemExit("Give the public address as https://host, with nothing after it.")
    return f"https://{parts.netloc}"


def demo_environment(origin: str, data: Path) -> dict[str, str]:
    key = lambda: base64.b64encode(secrets.token_bytes(32)).decode()
    kept = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
    return kept | {
        "PYTHONUTF8": "1", "GLUONS_ENV": "demo", "GLUONS_DEMO_MODE": "true", "GLUONS_DEMO_PGDATA": str(data / "pg"),
        "GLUONS_DEMO_BIND": "127.0.0.1", "PORT": str(API_PORT), "GLUONS_PUBLIC_API_URL": origin, "GLUONS_PUBLIC_WEB_URL": origin,
        "GLUONS_ALLOWED_WEB_ORIGINS": origin, "GLUONS_TRUSTED_PROXY_HOPS": "1", "GLUONS_MAIL_TRANSPORT": "file",
        "GLUONS_MAIL_DIR": str(data / "mail"), "GLUONS_SIGNING_KEY_B64": key(), "GLUONS_VAULT_KEK_B64": key(),
    }


def build_web(node: str, npm: str) -> Path:
    env = {**os.environ, "NEXT_PUBLIC_SAME_ORIGIN_API": "true", "NEXT_PUBLIC_API_URL": f"http://127.0.0.1:{API_PORT}", "NEXT_TELEMETRY_DISABLED": "1"}
    subprocess.run([npm, "run", "build"], cwd=WEB, env=env, check=True, stdout=subprocess.DEVNULL)
    server = WEB / ".next" / "standalone"
    shutil.copytree(WEB / ".next" / "static", server / ".next" / "static", dirs_exist_ok=True)
    shutil.copytree(WEB / "public", server / "public", dirs_exist_ok=True)
    return server


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as answer:
            return answer.status == 200
    except OSError:
        return False


class Services:
    """The demo's own processes. Each has its own group, so stopping one also stops what it started."""

    def __init__(self, logs: Path) -> None:
        self.logs, self.running = logs, {}  # type: ignore[var-annotated]

    def start(self, name: str, command: list[str], env: dict[str, str], cwd: Path = ROOT, **options: object) -> subprocess.Popen:
        with (self.logs / f"{name}.log").open("ab") as log:
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, **options)
        self.running[name] = process
        return process

    def stopped(self) -> str | None:
        return next((name for name, process in self.running.items() if process.poll() is not None), None)

    def stop(self) -> None:
        for sign in (signal.SIGTERM, signal.SIGKILL):
            for process in self.running.values():
                try:
                    os.killpg(process.pid, sign)
                except (ProcessLookupError, PermissionError):
                    pass
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and any(p.poll() is None for p in self.running.values()):
                time.sleep(0.1)


def stop_database(data: Path) -> None:
    record = data / "pg" / "postmaster.pid"
    if not record.exists():
        return
    pid = int(record.read_text().splitlines()[0])
    os.kill(pid, signal.SIGINT)
    for _ in range(100):
        if not record.exists():
            return
        time.sleep(0.1)
    print("The demo's database is still stopping.", file=sys.stderr)


def tunnel_address(log: Path, services: Services) -> str:
    for _ in range(300):
        if found := TUNNEL_ADDRESS.search(log.read_text(errors="replace") if log.exists() else ""):
            return found.group()
        if services.stopped():
            break
        time.sleep(0.2)
    raise SystemExit(f"Cloudflare gave no address. See {log}")


def listed(host: str, lookup: str = LOOKUP) -> bool:
    """Whether the internet's address book has a name yet. This asks Cloudflare and not the network here, because a
    network that is asked too early remembers the "no" for a minute, and then nobody on it can open the demo."""
    try:
        with urllib.request.urlopen(urllib.request.Request(lookup + host, headers={"Accept": "application/dns-json"}), timeout=5) as answer:
            return bool(json.load(answer).get("Answer"))
    except (OSError, ValueError):
        return False


def wait_until_open(origin: str, services: Services, *, tries: int = 60, pause: float = 2) -> bool:
    """A new Cloudflare address takes a moment to exist. It is announced only once it opens from outside."""
    found = False
    for _ in range(tries):
        found = found or listed(urlsplit(origin).hostname or "")
        if found and answers(f"{origin}/health"):
            return True
        if services.stopped():
            return False
        time.sleep(pause)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--url", help="the https address your own tunnel gives this computer")
    how.add_argument("--cloudflared", help="path to Cloudflare's tunnel program, for a free temporary address")
    parser.add_argument("--skip-build", action="store_true", help="use the website from the last run")
    args = parser.parse_args()
    if os.name == "nt":
        raise SystemExit("Run this on a Mac or Linux. On Windows, use infra/demo/deploy.sh from Cloud Shell.")
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm or not (WEB / "node_modules").exists():
        raise SystemExit("Install Node and run npm ci --prefix apps/web first.")
    logs = ROOT / ".gluons-data" / "public-demo"
    logs.mkdir(parents=True, exist_ok=True)
    for old in logs.glob("*.log"):
        old.unlink()
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    server = WEB / ".next" / "standalone"
    if not args.skip_build:
        print("Building the website...", flush=True)
        server = build_web(node, npm)
    data, services = Path(tempfile.mkdtemp(prefix="gluons-demo-")), Services(logs)
    try:
        if args.cloudflared:
            services.start("tunnel", [args.cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{GATEWAY_PORT}"], dict(os.environ))
            origin = tunnel_address(logs / "tunnel.log", services)
        else:
            origin = public_origin(args.url)
        env = demo_environment(origin, data)
        services.start("api", [sys.executable, "-m", "gluons.demo_host"], env)
        services.start("web", [node, "server.js"], {**{k: env[k] for k in PASSED_ON if k in env}, "PORT": str(WEB_PORT), "HOSTNAME": "127.0.0.1"}, server)
        print("Starting the demo's own database...", flush=True)
        ready = (f"http://127.0.0.1:{API_PORT}/health", f"http://127.0.0.1:{WEB_PORT}/login")
        for _ in range(180):
            if name := services.stopped():
                raise SystemExit(f"The {name} stopped. See {logs / f'{name}.log'}")
            if all(map(answers, ready)):
                break
            time.sleep(1)
        else:
            raise SystemExit(f"The demo did not start in three minutes. See {logs}")

        import uvicorn
        from gluons import demo_gateway

        gateway = uvicorn.Server(uvicorn.Config(demo_gateway.create(f"http://127.0.0.1:{API_PORT}", f"http://127.0.0.1:{WEB_PORT}"),
                                                host="127.0.0.1", port=GATEWAY_PORT, log_level="warning", access_log=False, proxy_headers=False,
                                                server_header=False, date_header=False))
        thread = threading.Thread(target=gateway.run, daemon=True)
        thread.start()
        if args.cloudflared:
            print("Waiting for the new address to open...", flush=True)
            if not wait_until_open(origin, services) and not services.stopped():
                print(f"The address has not opened from here yet. It may need another minute. See {logs / 'tunnel.log'}", flush=True)
        print(f"\nGluons demo is on. Anyone with this address can open it until you stop it.\n"
              f"  Add to an assistant:  {origin}/mcp\n  On a phone:           {origin}/login\n  Chat preview:         {origin}/try\n"
              f"  How to add it:        docs/ASSISTANT_SETUP.md\n  Logs:                 {logs}\nPress Ctrl+C to turn it off.", flush=True)
        while thread.is_alive():
            if name := services.stopped():
                raise SystemExit(f"The {name} stopped, so the demo is off. See {logs / f'{name}.log'}")
            time.sleep(0.5)
        raise SystemExit(f"Port {GATEWAY_PORT} is in use, so the demo is off.")
    except KeyboardInterrupt:
        return 0
    finally:
        services.stop()
        stop_database(data)
        shutil.rmtree(data, ignore_errors=True)
        print("The demo is off and its data is deleted.")


if __name__ == "__main__":
    raise SystemExit(main())
