"""Bounded JPB chunk inventory and atomic publication of level files."""
from dataclasses import dataclass
import os
from pathlib import Path
import struct
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class Chunk:
    tag: str
    offset: int
    count: int
    size: int

    @property
    def payload(self):
        return self.offset + 16


def chunks(data):
    result = []
    offset = 0
    while offset < len(data):
        if offset + 16 > len(data):
            raise ValueError(f'Truncated J3D header at {offset:#x}')
        raw_tag, count, size = struct.unpack_from('<8sII', data, offset)
        if any(c < 32 or c > 126 for c in raw_tag):
            raise ValueError(f'Invalid J3D chunk tag at {offset:#x}')
        chunk = Chunk(raw_tag.decode('ascii').rstrip(), offset, count, size)
        if chunk.payload + size > len(data):
            raise ValueError(f'Truncated {chunk.tag} at {offset:#x}')
        result.append(chunk)
        offset = chunk.payload + size
    if (not result or result[0].tag != 'B3D_VER' or result[0].size
            or result[0].count not in {0x5105, 0x5205}):
        raise ValueError('Expected a supported Jedi Power Battles B3D_VER level')
    if sum(c.tag == 'JONCHUNK' for c in result) != 1:
        raise ValueError('Expected exactly one JONCHUNK')
    return tuple(result)


def write_level(path, data):
    """Create or replace the destination only after all bytes have been written."""
    path = Path(path)
    if path.suffix.lower() != '.j3d':
        raise ValueError('Choose a .j3d destination')
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
