"""Tiny in-memory FIT/ZIP fixture. Nothing is written to disk."""

from __future__ import annotations

import io
import struct
import zipfile

_CRC_TABLE = (
    0x0000,
    0xCC01,
    0xD801,
    0x1400,
    0xF001,
    0x3C00,
    0x2800,
    0xE401,
    0xA001,
    0x6C00,
    0x7800,
    0xB401,
    0x5000,
    0x9C01,
    0x8801,
    0x4400,
)


def _crc(data: bytes, crc: int = 0) -> int:
    for byte in data:
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[byte & 0xF]
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[(byte >> 4) & 0xF]
    return crc & 0xFFFF


def build_session_fit(
    *,
    sport: int = 1,
    timer_seconds: float = 1800.0,
    distance_m: float = 5000.0,
    avg_hr: int = 150,
    max_hr: int = 172,
    training_effect: float = 3.2,
) -> bytes:
    """One session message: sport, timer, distance, avg/max HR, training effect."""
    fields = (
        (5, 1, 0x00, struct.pack("<B", sport)),
        (8, 4, 0x86, struct.pack("<I", int(round(timer_seconds * 1000)))),
        (9, 4, 0x86, struct.pack("<I", int(round(distance_m * 100)))),
        (16, 1, 0x02, struct.pack("<B", avg_hr)),
        (17, 1, 0x02, struct.pack("<B", max_hr)),
        (24, 1, 0x02, struct.pack("<B", int(round(training_effect * 10)))),
    )
    definition = bytearray((0x40, 0x00, 0x00))
    definition += struct.pack("<HB", 18, len(fields))
    for field_num, size, base_type, _value in fields:
        definition += struct.pack("<BBB", field_num, size, base_type)
    data = bytearray((0x00,))
    for *_meta, value in fields:
        data += value
    records = bytes(definition) + bytes(data)
    header = bytearray(12)
    header[0] = 14
    header[1] = 0x10
    header[2:4] = struct.pack("<H", 2132)
    header[4:8] = struct.pack("<I", len(records))
    header[8:12] = b".FIT"
    body = bytes(header) + struct.pack("<H", _crc(bytes(header))) + records
    return body + struct.pack("<H", _crc(body))


def build_session_zip(
    *,
    sport: int = 1,
    timer_seconds: float = 1800.0,
    distance_m: float = 5000.0,
    avg_hr: int = 150,
    max_hr: int = 172,
    training_effect: float = 3.2,
) -> bytes:
    fit = build_session_fit(
        sport=sport,
        timer_seconds=timer_seconds,
        distance_m=distance_m,
        avg_hr=avg_hr,
        max_hr=max_hr,
        training_effect=training_effect,
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("notes.txt", "not a fit")
        archive.writestr("activity.fit", fit)
    return buffer.getvalue()
