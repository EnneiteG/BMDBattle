"""Check original PC resource bindings only when a quad has two possible RGB orders."""
from hashlib import md5, sha256
from struct import unpack_from
from zipfile import BadZipFile, ZipFile


def excludes_powerup_donor(document):
    source = document.source_path
    if (source.suffix.lower() != '.bmd' or source.parent.name.lower() != 'model'
            or source.parent.parent.name.lower() != 'res'):
        return False
    root = source.parents[2]
    try:
        image = (root / 'game.exe').read_bytes()
        # Qualifies the loader and the PE file offsets below, never a mesh.
        if sha256(image).hexdigest() != '88932504124d58315030c4ce8d03b5b6ac02ab57e90bb84a8bc7d1f0ce1ae05f':
            return False
        # loadPowerupModels: 17 string pointers in .data, strings in .rdata.
        bonus = set()
        for pointer in unpack_from('<17Q', image, 0x4CBC80 - 0x1A00):
            start = pointer - 0x140000000 - 0x1400
            name = image[start:image.index(b'\0', start)].lower()
            if name:
                bonus.add(b'res\\model\\' + name + b'.bmd')
        # Distribution manifest: path[1024] + ASCII MD5[32] per record.
        # Check the imported bytes and reject aliases of any bound payload.
        catalogs = list(root.glob('goggame-*.hashdb'))
        if len(catalogs) != 1:
            return False
        catalog, = catalogs
        with ZipFile(catalog) as archive:
            data = archive.read(catalog.name)
        if len(data) < 12:
            return False
        header, version, count = unpack_from('<3I', data)
        if (header, version) != (12, 1) or len(data) != header + count * 1056:
            return False
        key = b'res\\model\\' + source.name.encode('utf-8').lower()
        needed = bonus | {key}
        hashes = {}
        for offset in range(header, len(data), 1056):
            path = data[offset:offset+1024].split(b'\0', 1)[0].lower()
            if path in needed:
                if path in hashes:
                    return False
                hashes[path] = data[offset+1024:offset+1056]
        original = md5(document.source_bytes, usedforsecurity=False).hexdigest().encode('ascii')
        return (hashes.keys() == needed and hashes[key] == original
                and all(hashes[path] != original for path in bonus))
    except (OSError, KeyError, BadZipFile):
        return False
