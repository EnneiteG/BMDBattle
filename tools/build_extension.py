#!/usr/bin/env python3
"""Build the standalone extension ZIP; no Blender or laboratory dependency."""
from __future__ import annotations

import argparse
import ast
from io import BytesIO
from pathlib import Path
import re
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "BMDBattle"


def sources(directory):
    files = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if "__pycache__" in relative.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        if path.is_symlink():
            raise ValueError(f"Linked source is not allowed: {relative}")
        if not path.is_file():
            continue
        name = relative.as_posix()
        allowed_python = (
            name in {"__init__.py", "metadata.py"}
            or (len(relative.parts) > 1 and relative.parts[0] in
                {"blender", "bmd", "cad", "j3d", "vendor_fbx"} and path.suffix == ".py")
        )
        if not allowed_python and name not in {"blender_manifest.toml", "LICENSE.txt", "COPYING"}:
            raise ValueError(f"Unexpected extension file: {name}")
        data = path.read_bytes()
        if path.suffix == ".py":
            compile(data, name, "exec")
        files[name] = data
    return files


def validate(files):
    manifest = tomllib.loads(files["blender_manifest.toml"].decode("utf-8"))
    if (manifest.get("schema_version") != "1.0.0" or manifest.get("id") != "bmdbattle"
            or manifest.get("type") != "add-on"
            or manifest.get("license") != ["SPDX:GPL-3.0-or-later"]):
        raise ValueError("Unexpected extension identity or license")
    version = manifest.get("version", "")
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version):
        raise ValueError("Expected a release semantic version")
    metadata = {n.targets[0].id: ast.literal_eval(n.value)
                for n in ast.parse(files["metadata.py"]).body if isinstance(n, ast.Assign)}
    if (version != ".".join(map(str, metadata["ADDON_VERSION"]))
            or manifest.get("name") != metadata["ADDON_NAME"]
            or manifest.get("maintainer") != metadata["ADDON_AUTHOR"]):
        raise ValueError("Manifest and metadata disagree")
    permissions = manifest.get("permissions", {})
    reason = permissions.get("files", "")
    if (set(permissions) != {"files"} or not isinstance(reason, str)
            or not 1 <= len(reason) <= 64 or reason.endswith(".")
            or "wheels" in manifest or "build" in manifest):
        raise ValueError("Unexpected file permission or bundled dependency declaration")
    if ("__init__.py" not in files or "COPYING" not in files
            or b"GPL-3.0-or-later" not in files.get("LICENSE.txt", b"")):
        raise ValueError("Missing entry point or license")
    return manifest


def build(source=SOURCE, output=ROOT / "dist"):
    files = sources(source)
    manifest = validate(files)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"bmdbattle-{manifest['version']}.zip"
    if archive.exists():
        try:
            with zipfile.ZipFile(archive) as z:
                names = z.namelist()
                identical = (len(names) == len(files) and set(names) == set(files)
                             and all(z.read(n) == data for n, data in files.items()))
        except zipfile.BadZipFile:
            identical = False
        if not identical:
            raise FileExistsError("Existing version differs; preserve it and select a new version")
        return archive
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            z.writestr(info, data)
    with archive.open("xb") as handle:
        handle.write(buffer.getvalue())
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    print(build(output=args.output))


if __name__ == "__main__":
    main()
