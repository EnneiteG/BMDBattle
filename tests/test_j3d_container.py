"""Container framing and atomic publication, using synthetic chunks."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from BMDBattle.j3d.container import chunks, write_level


def block(tag, count, data=b''):
    return struct.pack('<8sII', tag, count, len(data)) + data


class ContainerTests(unittest.TestCase):
    def test_inventory_uses_chunk_boundaries(self):
        data = (block(b'B3D_VER ', 0x5205) + block(b'UNKNOWN ', 42, b'JONCHUNK')
                + block(b'JONCHUNK', 0))
        observed = [(c.tag, c.count, c.payload, c.size) for c in chunks(data)]
        self.assertEqual(observed, [('B3D_VER', 0x5205, 16, 0), ('UNKNOWN', 42, 32, 8),
                                    ('JONCHUNK', 0, 56, 0)])
        for invalid in [data[:-1], data + b'!', data[16:], data + block(b'JONCHUNK', 0)]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                chunks(invalid)

    def test_concurrent_replacements_publish_complete_files(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / 'new.j3d'
            target.write_bytes(b'old export')
            payloads = (b'a' * 32768, b'b' * 65536)
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(write_level, target, payload) for payload in payloads]
                for future in futures:
                    future.result()
            self.assertIn(target.read_bytes(), payloads)
            self.assertEqual(list(target.parent.iterdir()), [target])
