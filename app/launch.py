"""Container entry point: runs the bundled Typesense next to the web app.

If either process exits, the other is stopped and this exits too, so Docker's restart
policy brings both back. Typesense only listens inside the container."""
import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.request

PORT = "8108"
INDEX_DIR = os.environ.get("SPARK_INDEX_DIR", "/index/typesense")
READY_TIMEOUT = 300  # seconds; a large index takes a while to load

_procs: list[subprocess.Popen] = []
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never proxy localhost


def _start(cmd: list[str]) -> subprocess.Popen:
    p = subprocess.Popen(cmd)
    _procs.append(p)
    return p


def _stop_all() -> None:
    for p in reversed(_procs):  # web server first, then search
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=12)
            except subprocess.TimeoutExpired:
                p.kill()


def _on_signal(*_):
    raise SystemExit(0)  # the finally block in main() does the cleanup


def _wait_ready(server: subprocess.Popen) -> None:
    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SystemExit(f"[spark] Typesense exited during startup (code {server.returncode})")
        try:
            with _local.open(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                if b"true" in r.read():
                    return
        except OSError:
            pass
        time.sleep(0.5)
    raise SystemExit("[spark] Typesense did not become ready in time")


def main() -> int:
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    # A fresh key on every start, shared only through the environment (not the process list)
    os.environ.setdefault("TYPESENSE_API_KEY", secrets.token_hex(32))
    os.environ["TYPESENSE_HOST"] = "127.0.0.1"
    os.environ["TYPESENSE_PORT"] = PORT
    os.makedirs(INDEX_DIR, exist_ok=True)
    try:
        server = _start(["typesense-server", f"--data-dir={INDEX_DIR}",
                         "--api-address=127.0.0.1", f"--api-port={PORT}",
                         # fixed address: the container's IP can change between restarts
                         "--peering-address=127.0.0.1"])
        _wait_ready(server)
        startup = _start([sys.executable, "-m", "app.startup"])
        if startup.wait() != 0:
            return startup.returncode
        web = _start([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"])
        while server.poll() is None and web.poll() is None:
            time.sleep(1)
        print(f"[spark] {'Typesense' if server.poll() is not None else 'web server'} stopped; shutting down")
        return 1
    finally:
        _stop_all()


if __name__ == "__main__":
    sys.exit(main())
