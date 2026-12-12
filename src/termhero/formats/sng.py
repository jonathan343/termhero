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


MAX_SECTION = 1 << 20  # metadata and file index are small; refuse absurd declared sizes


class _Reader:
    """Bounds-checked little-endian reads over one section of the file."""

    def __init__(self, data: bytes, what: str) -> None:
        self.data, self.pos, self.what = data, 0, what

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise SngError(f"corrupt {self.what}")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def unpack(self, fmt: str) -> tuple:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))


class SngPackage:
    def __init__(self, path: Path, read_index: bool = True) -> None:
        self.path = path
        self.metadata: dict[str, str] = {}
        self.files: dict[str, tuple[int, int]] = {}  # lowercase name -> (offset, size)
        try:
            self._parse(read_index)
        except SngError as e:
            raise SngError(f"{path.name}: {e}") from None

    def _section(self, f, file_size: int, what: str, min_entry: int) -> tuple[_Reader, int]:
        head = f.read(16)
        if len(head) < 16:
            raise SngError(f"truncated {what}")
        length, count = struct.unpack("<QQ", head)
        body_len = length - 8  # the declared length includes the count field
        if body_len < 0 or body_len > MAX_SECTION or f.tell() + body_len > file_size:
            raise SngError(f"corrupt {what} length")
        if count * min_entry > body_len:
            raise SngError(f"corrupt {what} count")
        return _Reader(f.read(body_len), what), count

    def _parse(self, read_index: bool) -> None:
        file_size = self.path.stat().st_size
        with open(self.path, "rb") as f:
            head = f.read(26)
            if len(head) < 26 or head[:6] != MAGIC:
                raise SngError("not an .sng file")
            (version,) = struct.unpack_from("<I", head, 6)
            if version != 1:
                raise SngError(f"unsupported .sng version {version}")
            self.mask = np.frombuffer(head[10:26], dtype=np.uint8)

            meta, count = self._section(f, file_size, "metadata", min_entry=8)
            for _ in range(count):
                (klen,) = meta.unpack("<i")
                key = meta.take(klen).decode("utf-8", "replace")
                (vlen,) = meta.unpack("<i")
                value = meta.take(vlen).decode("utf-8", "replace")
                self.metadata[key.strip().lower()] = value.strip()
            if not read_index:
                return

            index, count = self._section(f, file_size, "file index", min_entry=17)
            entries = []
            for _ in range(count):
                (nlen,) = index.unpack("<B")
                name = index.take(nlen).decode("utf-8", "replace")
                entries.append((name, *index.unpack("<QQ")))

            # File contents must lie inside the declared file data section.
            head = f.read(8)
            if len(head) < 8:
                raise SngError("missing file data section")
            (data_len,) = struct.unpack("<Q", head)
            data_start = f.tell()
            if data_start + data_len > file_size:
                raise SngError("file data section extends past the end of the package")
            for name, size, offset in entries:
                if offset < data_start or offset + size > data_start + data_len:
                    raise SngError(f"file {name!r} lies outside the file data section")
                self.files[name.split("/")[-1].lower()] = (offset, size)

        # 256-byte repeating key: i ^ mask[i % 16] for i in 0..255.
        idx = np.arange(256)
        self._key = (idx ^ self.mask[idx & 15]).astype(np.uint8)

    def size(self, name: str) -> int:
        return self.files[name.lower()][1]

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
