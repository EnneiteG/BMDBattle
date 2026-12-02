"""Resolve explicitly selected original texture files, without guessing versions.

The remaster's common MODEL/tga TGA can differ from a same-named PNG or a
model-local TGA. Prefer the TGA as the observed loader does; preserve hashes.
Consumer: docs/DROID_F_MATERIALS.md.
"""
import hashlib
from pathlib import Path

ATLAS_PREFIX = "bmd_a_"


def atlas_token(reference):
    stem, sep, suffix = reference.partition(".")
    token = stem.removeprefix(ATLAS_PREFIX)
    if (stem != token and len(token) == 20 and all(ch in "0123456789abcdef" for ch in token)
            and sep + suffix == ".bmp"):
        return token
    return None


def texture_records(mesh_data, folders, *, adjacent_atlases=None):
    """Resolve each slot separately; never substitute an unrelated image."""
    catalog = []
    for folder in dict.fromkeys(Path(f).resolve() for f in folders):
        files = {}
        if folder.is_dir():
            for path in folder.iterdir():
                if path.suffix.casefold() in ('.tga', '.png', '.bmp', '.sgi', '.rgb') and path.is_file():
                    files.setdefault(path.name.casefold(), []).append(path)
        catalog.append(files)
    result = []
    for material, stored_name in zip(mesh_data.material_names, mesh_data.material_textures):
        record = {'material': material, 'bmd_texture_name': stored_name}
        result.append(record)
        if not stored_name or Path(stored_name).name != stored_name or '\\' in stored_name:
            record['error'] = 'No external texture reference' if not stored_name else 'Unsupported texture name'
            continue
        stem = Path(stored_name).stem
        token = atlas_token(stored_name)
        names = [stem+ext for ext in ('.tga', '.png', '.bmp')] + [stored_name]
        candidates = next((files[name.casefold()] for files in catalog
                           for name in names if name.casefold() in files), [])
        if token and adjacent_atlases is not None:
            local = adjacent_atlases / (stem + ".tga")
            if local.is_file():
                candidates = [local]
        if len(candidates) == 1:
            selected = candidates[0]
            try:
                stamp = hashlib.sha256(selected.read_bytes()).hexdigest()
                if token and not stamp.startswith(token):
                    record['error'] = 'Generated texture differs from its stored content ID'
                else:
                    record.update(sha256=stamp, path=str(selected))
            except OSError as exc:
                record['error'] = str(exc)
        else:
            record['error'] = 'Ambiguous external image' if candidates else 'External image not found'
    return result


def resolve_textures(mesh_data, directory):
    records = texture_records(mesh_data, [directory])
    for record in records:
        if 'error' in record:
            raise ValueError(f"{record['material']}: {record['error']} in {directory}")
    return records
