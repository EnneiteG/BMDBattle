"""OBJ writer using the same decoded triangles and UVs as Blender."""

from pathlib import Path
from .geometry import build_mesh_data


def export_obj(bmd, output_path, submesh_indices=None, apply_transition_fix=None,
               use_hierarchy=True, skip_structural_proxies=False):
    selected = list(range(len(bmd.submeshes))) if submesh_indices is None else list(submesh_indices)
    if skip_structural_proxies:
        raise ValueError('Automatic proxy filtering is unproven (fed_door lock is rendered). Select submesh indices explicitly.')
    mesh = build_mesh_data(bmd, selected, apply_transition_fix, use_hierarchy)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        handle.write(f"# BMDBattle payload-relative decode: {bmd.filename}\nmtllib {output.with_suffix('.mtl').name}\n")
        for note in mesh.decode_notes:
            handle.write(f"# NOTE: {note}\n")
        for warning in mesh.warnings:
            handle.write(f"# WARNING: {warning}\n")
        for x, y, z in mesh.vertices:
            handle.write(f"v {x:.9f} {y:.9f} {z:.9f}\n")
        for uvs in mesh.face_uvs:
            for u, v in uvs:
                handle.write(f"vt {u:.9f} {v:.9f}\n")
        previous = None
        for i, (face, source, material) in enumerate(zip(mesh.faces, mesh.face_sources, mesh.face_material_indices)):
            if (source[0], material) != previous:
                handle.write(f"g {mesh.submesh_names[source[0]]}\nusemtl {mesh.material_names[material]}\n")
                previous = (source[0], material)
            handle.write("f " + " ".join(f"{vertex + 1}/{i * 3 + corner + 1}" for corner, vertex in enumerate(face)) + "\n")
    with output.with_suffix('.mtl').open('w', encoding='utf-8') as handle:
        for name, texture in zip(mesh.material_names, mesh.material_textures):
            handle.write(f"newmtl {name}\nKd 0.8 0.8 0.8\n")
            if texture:
                handle.write(f"map_Kd {texture}\n")
    return len(mesh.vertices), len(mesh.faces)
