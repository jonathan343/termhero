"""The .sng container (https://github.com/mdsitton/SngFileFormat).

Little-endian throughout:

    header     "SNGPKG" | u32 version (=1) | 16-byte xor mask
    metadata   u64 len | u64 count | count x (i32 keyLen, key, i32 valueLen, value)
    file index u64 len | u64 count | count x (u8 nameLen, name, u64 size, u64 offset)
    file data  u64 len | masked bytes   (offset is absolute from the start of the file)

File bytes are masked per file: byte i ^= mask[i % 16] ^ (i & 0xFF), with i
restarting at 0 for each file. The song.ini contents live in the metadata.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

MAGIC = b"SNGPKG"


class SngError(ValueError):
    pass


class SngPackage:
    def __init__(self, path: Path, read_index: bool = True) -> None:
        self.path = path
        self.metadata: dict[str, str] = {}
        self.files: dict[str, tuple[int, int]] = {}  # lowercase name -> (offset, size)
        with open(path, "rb") as f:
            head = f.read(26)
            if len(head) < 26 or head[:6] != MAGIC:
                raise SngError(f"{path.name}: not an .sng file")
            (version,) = struct.unpack_from("<I", head, 6)
            if version != 1:
                raise SngError(f"{path.name}: unsupported .sng version {version}")
            self.mask = np.frombuffer(head[10:26], dtype=np.uint8)

            meta_len, count = struct.unpack("<QQ", f.read(16))
            block = f.read(meta_len - 8)
            pos = 0
            for _ in range(count):
                (klen,) = struct.unpack_from("<i", block, pos)
                key = block[pos + 4 : pos + 4 + klen].decode("utf-8", "replace")
                pos += 4 + klen
                (vlen,) = struct.unpack_from("<i", block, pos)
                value = block[pos + 4 : pos + 4 + vlen].decode("utf-8", "replace")
                pos += 4 + vlen
                self.metadata[key.strip().lower()] = value.strip()
            if not read_index:
                return

            index_len, count = struct.unpack("<QQ", f.read(16))
            block = f.read(index_len - 8)
            pos = 0
            for _ in range(count):
                nlen = block[pos]
                name = block[pos + 1 : pos + 1 + nlen].decode("utf-8", "replace")
                size, offset = struct.unpack_from("<QQ", block, pos + 1 + nlen)
                pos += 1 + nlen + 16
                self.files[name.split("/")[-1].lower()] = (offset, size)

        # 256-byte repeating key: i ^ mask[i % 16] for i in 0..255.
        idx = np.arange(256)
        self._key = (idx ^ self.mask[idx & 15]).astype(np.uint8)

    def read(self, name: str) -> bytes:
        offset, size = self.files[name.lower()]
        with open(self.path, "rb") as f:
            f.seek(offset)
            raw = np.frombuffer(f.read(size), dtype=np.uint8)
        if len(raw) != size:
            raise SngError(f"{self.path.name}: truncated file {name}")
        return (raw ^ np.resize(self._key, size)).tobytes()


def write_sng(path: Path, metadata: dict[str, str], files: dict[str, bytes], mask: bytes = bytes(range(16))) -> None:
    """Write an .sng (used for tests and fixture generation)."""
    pairs = [(k, v) for k, v in metadata.items() if k and v]
    meta = b"".join(
        struct.pack("<i", len(k.encode())) + k.encode() + struct.pack("<i", len(v.encode())) + v.encode()
        for k, v in pairs
    )
    meta_block = struct.pack("<QQ", len(meta) + 8, len(pairs)) + meta
    names = list(files)
    index_entry_len = sum(1 + len(n.encode()) + 16 for n in names)
    data_start = 26 + len(meta_block) + 16 + index_entry_len + 8
    index = b""
    offset = data_start
    for n in names:
        index += bytes([len(n.encode())]) + n.encode() + struct.pack("<QQ", len(files[n]), offset)
        offset += len(files[n])
    key = np.array([i ^ mask[i & 15] for i in range(256)], dtype=np.uint8)
    data = b"".join(
        (np.frombuffer(files[n], dtype=np.uint8) ^ np.resize(key, len(files[n]))).tobytes() for n in names
    )
    with open(path, "wb") as f:
        f.write(MAGIC + struct.pack("<I", 1) + mask)
        f.write(meta_block)
        f.write(struct.pack("<QQ", index_entry_len + 8, len(names)) + index)
        f.write(struct.pack("<Q", len(data)) + data)
