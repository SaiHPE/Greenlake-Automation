"""Brocade Fabric OS (FOS) SSH client for SAN zoning — STRICTLY READ-ONLY.

Reads the live fabric to build the zoning report + plan. **This read-only client cannot write to a
switch.** Every command goes through `_guard`, which rejects shell metacharacters and anything
outside `ALLOWED_READ`, so there is no verb here that creates, deletes, commits or activates
zoning — not `alicreate`, not `cfgsave`, not `cfgenable`. The default deliverable of the zoning
step is the copy-paste *command set* (ADR 0012); opt-in, approval-gated Brocade FOS switch apply
lives in the separate `BrocadeZoneWriter` (`adapters/fabric/brocade_writer.py`, ADR 0033).

An additive write surface (`alicreate`/`zonecreate`/`cfgadd` + `cfgsave`) existed here in v0.14.0
and v0.15.0 and was removed. It worked — it created a zone on a live production fabric on
2026-08-31 — but no ADR or glossary entry ever authorised it, and only Brocade FOS was ever tested
while Cisco MDS needs entirely different verbs. Applying zoning is the SAN team's act, on their
schedule, in their dialect. See docs/adr/0012 and docs/validation/2026-08-31-rack13arcus-live-test.md.

The name-server reads (`nsshow` = local, `nscamshow` = fabric-wide) map an unzoned-but-online host
WWPN to its fabric — which the array cannot see, because FC name-server *queries* are zone-filtered
(soft zoning, FC-GS) while FLOGI/registration is not. `alishow` gives the array ports' existing
aliases. See ADR 0004.
"""

from __future__ import annotations

import time

import structlog

from alletra_onboard.adapters import command_log, device_trust
from alletra_onboard.domain.errors import BrocadeError, BrocadeRefused

try:
    import paramiko
except ImportError:  # pragma: no cover - bundled in the .exe
    paramiko = None

_log = structlog.get_logger(__name__)

ALLOWED_READ = (
    "cfgshow", "zoneshow", "alishow", "nsshow", "nscamshow", "nsallshow", "fabricshow", "switchshow",
    "cfgtransshow", "chassisshow", "firmwareshow",
)
# `;` stays forbidden everywhere: with no write verbs there is no command whose quoted argument
# legitimately contains one.
_FORBIDDEN_CHARS = set(";|&`$><\n\r")


class BrocadeClient:
    def __init__(
        self, host: str, username: str, password: str, port: int = 22,
        timeout: float = 20.0, exec_timeout: float = 60.0,
    ) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self.timeout = timeout
        self.exec_timeout = exec_timeout
        self._client = None

    # ------------------------------------------------------------------ lifecycle

    def connect(self) -> None:
        if paramiko is None:
            raise BrocadeError("SSH support (paramiko) is not available in this build.")
        # ADR 0026: trusted on first contact, pinned for the run. The pin is the key itself, so the
        # ssh-rsa key an old FOS offers pins like any other (LESSONS 43).
        try:
            client = device_trust.open_ssh(self.host, self.port, device="switch", username=self.username,
                                           password=self.password, timeout=self.timeout)
        except device_trust.DeviceTrustError as exc:
            raise BrocadeError(str(exc)) from exc
        except paramiko.AuthenticationException as exc:
            raise BrocadeError(f"Login failed for {self.username}@{self.host} — check the switch credentials.") from exc
        except Exception as exc:
            raise BrocadeError(
                f"Could not reach the switch at {self.host}:{self.port} ({type(exc).__name__})."
            ) from exc
        self._client = client

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except device_trust.SSH_ERRORS as exc:
                _log.debug("brocade_ssh_close_failed", host=self.host, error=str(exc))
            self._client = None

    def __enter__(self) -> BrocadeClient:
        self.connect()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ reads

    def read(self, command: str) -> str:
        self._guard(command)
        return self._exec(command)

    def cfgshow(self) -> str:
        return self.read("cfgshow")

    def alishow(self) -> str:
        return self.read("alishow")

    def nsshow(self) -> str:
        return self.read("nsshow")

    def nscamshow(self) -> str:
        return self.read("nscamshow")

    def fabricshow(self) -> str:
        return self.read("fabricshow")

    def cfgtransshow(self) -> str:
        return self.read("cfgtransshow")

    def chassisshow(self) -> str:
        return self.read("chassisshow")

    def firmwareshow(self) -> str:
        return self.read("firmwareshow")

    # ------------------------------------------------------------------ internals

    def _guard(self, command: str) -> None:
        if any(ch in command for ch in _FORBIDDEN_CHARS):
            raise BrocadeRefused("refused: command contains a forbidden shell metacharacter")
        parts = command.split()
        base = parts[0] if parts else ""
        if base not in ALLOWED_READ:
            raise BrocadeRefused(f"refused: '{base}' is not an allowed read-only command")
        if len(parts) > 1:
            raise BrocadeRefused(f"refused: '{base}' takes no arguments on this read-only client")

    def _exec(self, command: str) -> str:
        started = time.monotonic()
        try:
            status, out = self._exec_status(command)
        except BrocadeError as exc:
            command_log.record(target=self.host, transport="fos", command=command, started=started, ok=False,
                               result=str(exc), secrets=[self.password])
            raise
        command_log.record(target=self.host, transport="fos", command=command, started=started, ok=status == 0,
                           result=f"exit {status}", output=out, secrets=[self.password])
        return out

    def _exec_status(self, command: str) -> tuple[int, str]:
        """Run a command and return (exit_status, combined output) without allocating a PTY or writing stdin.

        Nothing is ever written to the channel's stdin. For reads (`BrocadeClient`), `_guard` restricts
        commands to `ALLOWED_READ` and any interactive FOS prompt would time out rather than commit
        (ADR 0012). Opt-in prompt-free writes (`BrocadeZoneWriter`, ADR 0033) inherit this transport."""
        if self._client is None:
            raise BrocadeError("not connected")
        try:
            transport = self._client.get_transport()
            if transport is None:
                raise BrocadeError("not connected")
            chan = transport.open_session()
            chan.settimeout(self.exec_timeout)
            chan.exec_command(command)
            buf = bytearray()
            deadline = time.monotonic() + self.exec_timeout
            while time.monotonic() < deadline:
                while chan.recv_ready():
                    buf.extend(chan.recv(65536))
                while chan.recv_stderr_ready():
                    buf.extend(chan.recv_stderr(65536))
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    break
                time.sleep(0.1)
            else:
                chan.close()
                raise BrocadeError(f"'{command}' did not complete within {self.exec_timeout:.0f}s")
            status = chan.recv_exit_status()
            chan.close()
        except BrocadeError:
            raise
        except Exception as exc:
            raise BrocadeError(f"running '{command}' failed: {type(exc).__name__}") from exc
        return status, buf.decode("utf-8", "replace")
