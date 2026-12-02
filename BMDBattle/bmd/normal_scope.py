"""Verify when the PC draw path can carry a rebuilt, render-only S3 stream."""
from struct import unpack_from

from .parser import ENTRY_SIZE, PAYLOAD_BASE


def _entry(i):
    return PAYLOAD_BASE + (i + 1) * ENTRY_SIZE


def _windows(model, node):
    def span(field, size):
        begin = PAYLOAD_BASE + getattr(node, field)
        if size and (begin % 4 or not _entry(len(model.submeshes)) <= begin <= begin + size <= len(model.data)):
            raise ValueError(f"{field} window is outside the converted model")
        return begin, begin + size

    indices = span("idx_off", 8 * node.C0)
    colors = sum(12 if unpack_from("<h", model.data, k + 6)[0] == 32767 else 16
                 for k in range(*indices, 8))
    # Texture initialization reads the fourth colour byte independently of arity.
    if node.texture:
        colors = max(colors, 4)
    return {
        "positions": span("sect2_off", 12 * node.C4),
        "normals": span("sect3_off", 4 * node.C0),
        "uv": span("data_off", 32 * node.C0),
        "colors": span("post_off", colors),
        "indices": indices,
    }


def require_render_only_normals(before, after, edited):
    """Protect the first packet and the full physical read windows of all ID0 nodes.

    BuildSolids selects exactly ID0. The converted and compact draw routines
    resolve S3 but don't load the words. A fresh, non-aliased S3 stream on an
    ordinary non-ID0 packet therefore doesn't alter the protected readers.
    This is not a claim about a posed face normal or collision equivalence.
    """
    for model in (before, after):
        count = len(model.submeshes)
        if ((model.corner_encoding, model.position_count_mode) != ("i16_uv32", "direct")
                or tuple(model.node_order())[:1] != (0,) or len(model.parent_by_index) != count - 1
                or any(n.child_count > 5 for n in model.submeshes)):
            raise ValueError("the converted PC traversal is not a single supported tree")
    if (len(before.submeshes) != len(after.submeshes)
            or before.parent_by_index != after.parent_by_index):
        raise ValueError("node table or hierarchy changed")
    first_geometry = next(i for i, n in enumerate(before.submeshes) if n.C0)
    readers = {0, first_geometry} | {i for i, n in enumerate(before.submeshes) if not n.bone_id}
    if edited in readers or not after.submeshes[edited].bone_id:
        raise ValueError("the rebuilt packet is a protected first packet or ID0 reader")

    old_windows = [_windows(before, n) for n in before.submeshes]
    new_windows = [_windows(after, n) for n in after.submeshes]
    start, end = new_windows[edited]["normals"]
    if not len(before.data) <= start < end:
        raise ValueError("the rebuilt S3 stream is not in fresh storage")
    for i, windows in enumerate(new_windows):
        for role, (lo, hi) in windows.items():
            if (i, role) != (edited, "normals") and max(start, lo) < min(end, hi):
                raise ValueError(f"rebuilt S3 aliases the {role} stream of packet {i}")
    for i in readers:
        start_entry = _entry(i)
        if (before.data[start_entry:start_entry + ENTRY_SIZE] != after.data[start_entry:start_entry + ENTRY_SIZE]
                or old_windows[i] != new_windows[i]
                or any(before.data[a:b] != after.data[a:b] for a, b in old_windows[i].values())):
            raise ValueError("a protected packet or physical read window changed")

    entry = _entry(edited)
    mutable = {0, 1, 2, 3}
    for lo, hi in ((0x2c, 0x34), (0x38, 0x48), (0x48, 0x68), (0x68, 0x6c)):
        mutable.update(range(entry + lo, entry + hi))
    if any(a != b and i not in mutable for i, (a, b) in enumerate(zip(before.data, after.data))):
        raise ValueError("transport changed old bytes outside the rebuilt packet")
