"""End-to-end check: does the client trust a proxy's substituted certificate?

A TLS-inspecting proxy terminates the client's TLS itself and re-originates it
upstream. The client only sees a certificate signed by a CA the proxy installed
in the OS trust store. With the bundled Mozilla roots the handshake fails; with
the OS store it succeeds. This harness proves both halves:

  direct      no HTTPS_PROXY: the request cannot reach the fake host at all
  untrusted   proxy in use, CA absent from the store: handshake is rejected
  trusted     same proxy, CA added to the store: the request is answered

The CA is added to the *current user* root store only (`certutil -addstore
-user Root`) and removed in a finally block, then its absence is re-read. Nothing
is installed system-wide and nothing needs elevation.

This is opt-in (`python tests/proxy_tls.py`) because it touches the certificate
store; the default test run does not include it.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "target" / "release" / "pickle.exe"
if not BIN.is_file():
    BIN = ROOT / "target" / "release" / "pickle"
if not BIN.is_file():
    BIN = ROOT / "target" / "debug" / "pickle.exe"
if not BIN.is_file():
    BIN = ROOT / "target" / "debug" / "pickle"

HOST = "upstream.test"
SUBJECT_CA = "pickle-cli-test-ca"

PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
              "http_proxy", "https_proxy", "all_proxy", "no_proxy")


def make_certs(work: Path) -> tuple[Path, Path, Path]:
    """Create a CA and a leaf certificate for HOST, signed by that CA."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    import datetime as dt

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, SUBJECT_CA)])
    now = dt.datetime.now(dt.timezone.utc)
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = work / "ca.pem"
    leaf_path = work / "leaf.pem"
    key_path = work / "leaf.key"
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    leaf_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    # certutil wants a .crt; PEM is accepted but the extension must be one it
    # recognises.
    (work / "ca.crt").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return ca_path, leaf_path, key_path


class TerminatingProxy:
    """A CONNECT proxy that terminates TLS with the leaf certificate."""

    def __init__(self, leaf: Path, key: Path) -> None:
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(str(leaf), str(key))
        self.ctx.set_alpn_protocols(["http/1.1"])
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.events: list[str] = []
        self.tls_ok = 0
        self._stop = threading.Event()

    def start(self) -> "TerminatingProxy":
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(15)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            if not line.upper().startswith("CONNECT"):
                self.events.append(f"not-connect:{line[:40]}")
                return
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            try:
                tls = self.ctx.wrap_socket(conn, server_side=True)
            except ssl.SSLError as err:
                self.events.append(f"tls-rejected:{err.reason}")
                return
            try:
                request = b""
                tls.settimeout(15)
                while b"\r\n\r\n" not in request:
                    chunk = tls.recv(4096)
                    if not chunk:
                        break
                    request += chunk
                self.events.append(
                    "tls-ok:" + request.split(b"\r\n", 1)[0].decode("latin-1")[:40]
                )
                self.tls_ok += 1
                body = b'{"rooms":[],"ok":true}'
                tls.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n\r\n" + body
                )
            finally:
                try:
                    tls.close()
                except OSError:
                    pass
        except (OSError, ssl.SSLError) as err:
            self.events.append(f"error:{type(err).__name__}")
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass


def write_state(base: str, work: Path) -> Path:
    path = work / "state.json"
    path.write_text(
        json.dumps(
            {
                "env": "prod",
                "api_base": base,
                "device_id": "proxy-tls-device",
                "session": None,
                "pending_phone_code": None,
                "bootstrap": None,
            }
        ),
        encoding="utf-8",
    )
    return path


def clean_env(**over: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in PROXY_VARS}
    env["PICKLE_CLI_STATE"] = str(over.pop("state"))
    env.update(over)
    return env


def run_cli(args: list[str], env: dict[str, str]) -> tuple[int, str]:
    proc = subprocess.run(
        [str(BIN), *args], capture_output=True, text=True, encoding="utf-8", env=env
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def certutil(*args: str) -> tuple[int, str]:
    """Run certutil and return (exit code, output).

    certutil writes in the console code page, not UTF-8, so the bytes are
    decoded leniently. Only the exit code and the subject name matter here.
    """
    proc = subprocess.run(
        ["certutil", *args], capture_output=True
    )
    raw = (proc.stdout or b"") + (proc.stderr or b"")
    return proc.returncode, raw.decode("utf-8", errors="replace")


def ca_installed() -> bool:
    code, out = certutil("-user", "-store", "Root", SUBJECT_CA)
    return code == 0 and SUBJECT_CA in out


def install_ca(crt: Path) -> tuple[bool, str]:
    """Install the CA, retrying once.

    The store occasionally refuses an immediate add right after a delete, so a
    single retry avoids a flaky failure. The output is returned so a real failure
    can be reported instead of guessed at.
    """
    for attempt in range(2):
        code, out = certutil("-addstore", "-user", "Root", str(crt))
        if code == 0 and ca_installed():
            return True, ""
        if attempt == 0:
            time.sleep(0.6)
    return False, out.strip()[-300:]


def remove_ca() -> bool:
    code, _ = certutil("-delstore", "-user", "Root", SUBJECT_CA)
    return code == 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if not BIN.is_file():
        print(f"missing binary: {BIN}", file=sys.stderr)
        return 1
    if sys.platform != "win32":
        # The trust store is read through certutil, which only exists on Windows.
        # Saying so is better than failing on a platform this check does not cover.
        print(f"{'skip':<12}{'ok  '}certutil trust-store install is Windows-only")
        return 0
    try:
        import cryptography  # noqa: F401
    except ImportError:
        print("missing dependency: pip install cryptography", file=sys.stderr)
        return 1
    if ca_installed():
        print(f"refusing to start: {SUBJECT_CA} is already in the store", file=sys.stderr)
        return 1

    work = Path(tempfile.mkdtemp(prefix="pickle-proxy-tls-"))
    ca_pem, leaf, key = make_certs(work)
    proxy = TerminatingProxy(leaf, key).start()
    base = f"https://{HOST}:8443"
    state = write_state(base, work)

    problems: list[str] = []
    installed = False
    try:
        # 1. Direct, no proxy: the fake host cannot be reached, so the request
        #    never reaches TLS. This proves the proxy is what carried it later.
        code, out = run_cli(["raw", "api/sync"], clean_env(state=state))
        ok = code != 0 and proxy.tls_ok == 0
        print(f"{'direct':<12}{'ok  ' if ok else 'FAIL'}{out.splitlines()[0][:70] if out else ''}")
        if not ok:
            problems.append("direct: request reached a host that should be unreachable")

        # 2. Proxy in use, CA not in the store: the handshake must be refused.
        before = proxy.tls_ok
        code, out = run_cli(
            ["raw", "api/sync"],
            clean_env(state=state, HTTPS_PROXY=f"http://127.0.0.1:{proxy.port}"),
        )
        rejected = proxy.tls_ok == before
        ok = code != 0 and rejected
        print(f"{'untrusted':<12}{'ok  ' if ok else 'FAIL'}{out.splitlines()[0][:70] if out else ''}")
        if not ok:
            problems.append(f"untrusted: expected a refusal, got exit {code}")

        # 3. Same proxy, CA added to the current user's root store.
        ok_install, why = install_ca(work / "ca.crt")
        installed = ok_install
        if not ok_install:
            problems.append(f"trusted: could not install the CA: {why}")
        if installed:
            # crls and stores are cached per process, so each run is a new one;
            # give the store a moment to flush to disk.
            time.sleep(0.3)
            before = proxy.tls_ok
            code, out = run_cli(
                ["raw", "api/sync"],
                clean_env(state=state, HTTPS_PROXY=f"http://127.0.0.1:{proxy.port}"),
            )
            accepted = proxy.tls_ok == before + 1
            ok = code == 0 and accepted and '"ok":true' in out.replace(" ", "")
            print(f"{'trusted':<12}{'ok  ' if ok else 'FAIL'}{out.splitlines()[0][:70] if out else ''}")
            if not ok:
                problems.append(
                    f"trusted: expected success through the proxy, got exit {code}"
                )
    finally:
        # Remove unconditionally: an add that returned non-zero may still have
        # written the certificate, and leaving a test CA in the store would be
        # worse than any test result.
        if installed or ca_installed():
            remove_ca()
            time.sleep(0.2)
        gone = not ca_installed()
        print(f"{'cleanup':<12}{'ok  ' if gone else 'FAIL'}test CA removed from the store")
        if not gone:
            problems.append("cleanup: the test CA is still installed")
        proxy.stop()
        print(f"{'proxy log':<12}{len(proxy.events)} event(s): {proxy.events[:4]}")

    if problems:
        print("\nFAIL\n" + "\n".join(f"  - {p}" for p in problems), file=sys.stderr)
        return 1
    print("\nproxy TLS OK (3 cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
