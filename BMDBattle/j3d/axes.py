"""Level display frame; game coordinates use Y for elevation."""
SCALE = 0.01


def to_blender(position):
    x, y, z = position
    return -x * SCALE, z * SCALE, y * SCALE


def from_blender(position):
    x, y, z = position
    return -x / SCALE, z / SCALE, y / SCALE
