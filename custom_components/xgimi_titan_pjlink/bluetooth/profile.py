"""Captured protocol facts; no third-party implementation code is included.

Reference: mrmachine/esp32-remote, docs/xgimi-titan-noir-profile.md.
This feasibility build exposes the profile but never sends remote key reports.
"""

import re
import struct

HID_REPORT_MAP = bytes.fromhex(
    "05010906A10105070906A101850195087508150025FF190029FF8100C0"
    "050C0901A1018502950375101500269C0219002A9C028100C0C0"
)
PNP_ID = struct.pack("<BHHH", 0x02, 0x000D, 0x3843, 0x0003)
LOCAL_NAME = "HA Titan Remote"
_ADDRESS = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")


def normalize_address(value: str) -> str:
    """Validate a Bluetooth address without guessing another device's identity."""
    value = value.strip()
    if not _ADDRESS.fullmatch(value):
        raise ValueError("Enter six hexadecimal byte pairs separated by colons")
    return value.upper()


def redact_error(value: str) -> str:
    """Remove addresses, including BlueZ device paths, from error text."""
    value = _ADDRESS.sub("**REDACTED**", value)
    return re.sub(
        r"dev_(?:[0-9A-Fa-f]{2}_){5}[0-9A-Fa-f]{2}",
        "dev_REDACTED",
        value,
    )


def uuid16(value: int) -> str:
    """Expand a Bluetooth SIG UUID to the BlueZ representation."""
    return f"0000{value:04x}-0000-1000-8000-00805f9b34fb"
