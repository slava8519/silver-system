"""Identify the same directory across macOS volume renumbering."""
from __future__ import annotations

import errno
import hashlib
import os
import stat
import struct
import sys
from functools import lru_cache
from pathlib import Path
from typing import Callable, cast


@lru_cache(maxsize=1)
def _volume_query() -> Callable[..., int]:
    import ctypes

    query = ctypes.CDLL(None, use_errno=True).fgetattrlist
    query.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint]
    return cast(Callable[..., int], query)


def volume_uuid(location: Path, info: os.stat_result) -> bytes | None:
    """Query Darwin's volume UUID on the directory itself, without spawning diskutil."""
    if sys.platform != "darwin":
        return None
    import ctypes

    # sys/attr.h: struct attrlist, ATTR_BIT_MAP_COUNT, ATTR_VOL_INFO | ATTR_VOL_UUID.
    attributes = struct.pack("=HH5I", 5, 0, 0, 0x80000000 | 0x00040000, 0, 0, 0)
    result = ctypes.create_string_buffer(4 + 16)  # uint32_t length followed by uuid_t
    fd = os.open(location, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError("stale_profile")
        if _volume_query()(fd, attributes, result, len(result), 0):
            code = ctypes.get_errno()
            if code in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS}:
                return None
            raise OSError(code, os.strerror(code))
    finally:
        os.close(fd)
    length, uuid = struct.unpack("=I16s", result.raw)
    if length == 4:  # Only the length word, no volume attribute.
        return None
    if length != len(result):
        raise ValueError("invalid_vault")
    return uuid if any(uuid) else None


def _directory(root: Path) -> tuple[Path, os.stat_result]:
    location = root.resolve(strict=True)
    info = location.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("invalid_vault")
    return location, info


def _digest(location: Path, device: str, inode: int) -> str:
    data = os.fsencode(location) + f":{device}:{inode}".encode("ascii")
    return hashlib.sha256(data).hexdigest()


def vault_key(root: Path) -> str:
    location, info = _directory(root)
    uuid = volume_uuid(location, info)
    device = f"uuid={uuid.hex()}" if uuid else str(info.st_dev)
    return _digest(location, device, info.st_ino)


def legacy_device_matches(root: Path, stored: str, previous_device: int | None) -> bool:
    """For reviewed upgrades only. Never accept a device hint in an active session."""
    location, info = _directory(root)
    if not volume_uuid(location, info):
        return False
    device = info.st_dev if previous_device is None else previous_device
    return type(device) is int and device >= 0 and stored == _digest(location, str(device), info.st_ino)
