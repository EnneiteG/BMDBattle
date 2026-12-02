"""Comparison of stored Blender float32 UVs, not of the raw BMD words."""
import struct


def same_uv(actual, original):
    # Floating-point equality rejects every NaN, even on an untouched mesh.
    # Packing Python floats may quiet a signaling NaN; the binary document,
    # not this Blender comparison, is authoritative for the original bytes.
    return struct.pack('<2f', *actual) == struct.pack('<2f', *original)
