"""Static BMD geometry shared by Blender and OBJ, with binary provenance."""

from dataclasses import dataclass, field
import math
from pathlib import Path
from .parser import BMDFile
from .repeated_records import HALVES, describe


@dataclass
class MeshData:
    vertices: list = field(default_factory=list)
    faces: list = field(default_factory=list)
    face_uvs: list = field(default_factory=list)
    face_colors: list = field(default_factory=list)
    material_names: list = field(default_factory=list)
    material_textures: list = field(default_factory=list)
    face_material_indices: list = field(default_factory=list)
    vertex_sources: list = field(default_factory=list)
    face_sources: list = field(default_factory=list)
    submesh_names: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    omitted_faces: set = field(default_factory=set)
    decode_notes: list = field(default_factory=list)
    repeated_records: list = field(default_factory=list)


def build_mesh_data(bmd, submesh_indices=None, apply_transition_fix=None, use_hierarchy=True):
    if apply_transition_fix:
        raise ValueError("Transition remapping is obsolete: BMD offsets are payload-relative")
    selected = set(range(len(bmd.submeshes)) if submesh_indices is None else submesh_indices)
    if any(i < 0 or i >= len(bmd.submeshes) for i in selected):
        raise ValueError("Invalid submesh selection")
    mesh = MeshData(submesh_names=[sm.name for sm in bmd.submeshes], decode_notes=list(bmd.layout_notes))
    by_source = {}
    for sm_idx, pool in bmd.iter_position_pools(use_hierarchy):
        if sm_idx not in selected:
            continue
        sm = bmd.submeshes[sm_idx]
        local_to_global = []
        for source, position in pool:
            if source not in by_source:
                by_source[source] = len(mesh.vertices)
                mesh.vertices.append(position)
                mesh.vertex_sources.append(source)
            local_to_global.append(by_source[source])
        material = Path(sm.texture).stem if sm.texture else sm.name
        if material not in mesh.material_names:
            mesh.material_names.append(material)
            mesh.material_textures.append(sm.texture)
        material_index = mesh.material_names.index(material)
        commands = bmd.get_commands(sm)
        if commands:
            last = commands[-1]
            uv_end = last.uv_offset + (16 if last.opaque else 8 if bmd.corner_encoding == 'u8_uv8' else 32)
            color_end = last.color_offset + (8 if last.opaque else len(last.colors)*4)
            for role, stored, end in (('UV', sm.data_off, uv_end), ('RGBA', sm.post_off, color_end)):
                span = bmd.stream_spans.get(stored)
                if span is not None and end > bmd.resource_offset(stored)+span:
                    mesh.warnings.append(f"{sm.name}: {role} crosses next declared stream; attribution unresolved")
        for fi, command in enumerate(commands):
            if command.opaque:
                mesh.warnings.append(f"{sm.name} command {fi} at 0x{command.offset:X}: physically short opaque command; no geometry invented")
                mesh.omitted_faces.add((sm_idx, fi, 0))
                continue
            if any(i >= len(pool) for i in command.indices):
                mesh.warnings.append(f"{sm.name} face {fi} at 0x{command.offset:X}: index outside decoded pool {command.indices}")
                mesh.omitted_faces.update((sm_idx, fi, ti) for ti in range(2 if command.is_quad else 1))
                continue
            if any(not all(map(math.isfinite, uv)) for uv in command.uvs):
                mesh.warnings.append(f"{sm.name} face {fi} at 0x{command.uv_offset:X}: nonfinite active UV")
            slots = HALVES if command.is_quad else HALVES[:1]
            repeated = []
            for ti, corners in enumerate(slots):
                face = tuple(local_to_global[command.indices[i]] for i in corners)
                if len(set(face)) != 3:
                    mesh.warnings.append(f"{sm.name} face {fi}: degenerate triangle {ti}")
                    mesh.omitted_faces.add((sm_idx, fi, ti))
                    repeated.append(ti)
                    continue
                mesh.faces.append(face)
                mesh.face_uvs.append(tuple(command.uvs[i] for i in corners))
                mesh.face_colors.append(tuple(tuple(channel / 255.0 for channel in command.colors[i][:3]) + (1.0,) for i in corners))
                mesh.face_material_indices.append(material_index)
                mesh.face_sources.append((sm_idx, fi, ti))
            if repeated:
                points = tuple(pool[i][0] for i in command.indices)
                mesh.repeated_records.append(describe(bmd, sm_idx, fi, command, points, repeated))
    return mesh


def load_mesh_data(filepath):
    return build_mesh_data(BMDFile(filepath))
