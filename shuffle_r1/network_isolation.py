"""Fail-closed network isolation checks for the local Shuffle-R1 Ray cluster."""
from __future__ import annotations

import fcntl
from pathlib import Path
import socket
import struct
from typing import Iterable

LOOPBACK_ADDRESS = "127.0.0.1"
_LOOPBACK_INTERFACE = "lo"
_IFF_UP = 0x1
_SIOCGIFFLAGS = 0x8913
_SIOCSIFFLAGS = 0x8914


def validate_loopback_only(interfaces: Iterable[str]) -> str:
    """Reject a namespace that could expose Ray listeners outside loopback."""
    observed = frozenset(interfaces)
    if observed != {_LOOPBACK_INTERFACE}:
        names = ", ".join(sorted(observed)) or "<none>"
        raise RuntimeError(
            "Shuffle-R1 Ray requires a loopback-only network namespace; "
            f"observed interfaces: {names}"
        )
    return LOOPBACK_ADDRESS


def _visible_interfaces(sys_class_net: Path = Path("/sys/class/net")) -> frozenset[str]:
    try:
        return frozenset(entry.name for entry in sys_class_net.iterdir())
    except OSError as exc:
        raise RuntimeError("Cannot verify the network namespace before starting Ray") from exc


def _enable_loopback() -> None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
            request = struct.pack("256s", _LOOPBACK_INTERFACE.encode("ascii"))
            response = fcntl.ioctl(control.fileno(), _SIOCGIFFLAGS, request)
            flags = struct.unpack("16sH", response[:18])[1]
            if not flags & _IFF_UP:
                request = struct.pack("16sH", _LOOPBACK_INTERFACE.encode("ascii"), flags | _IFF_UP)
                fcntl.ioctl(control.fileno(), _SIOCSIFFLAGS, request)
    except OSError as exc:
        raise RuntimeError("Cannot enable loopback inside the isolated network namespace") from exc


def require_loopback_only() -> str:
    """Verify the namespace boundary and return Ray's only permitted node address."""
    address = validate_loopback_only(_visible_interfaces())
    _enable_loopback()
    return address
