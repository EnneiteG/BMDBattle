"""Repack exact, resolved 8-bit texture pixels into periodically padded tiles."""
from hashlib import sha256
from struct import pack, unpack_from
from ..bmd.materials import ATLAS_PREFIX, atlas_token


_FOOTER = bytes(8) + b"TRUEVISION-XFILE.\0"


def _texture_bytes(material):
    images = [node.image for node in material.node_tree.nodes
              if node.type == "TEX_IMAGE" and node.image] if material.node_tree else []
    if len(images) != 1 or not images[0].packed_file or images[0].colorspace_settings.name != "Non-Color":
        raise ValueError("Atlas requires one resolved, packed numerical image per material")
    image = images[0]
    data = bytes(image.packed_file.data)
    if sha256(data).hexdigest() != material.get("bmd_texture_sha256"):
        raise ValueError("Atlas packed image differs from the imported texture")
    return image, data


def _texture(material):
    image, data = _texture_bytes(material)
    if len(data) < 18:
        raise ValueError("Atlas requires a native true-colour TGA")
    ident, palette, encoding = data[:3]
    width,height,bpp,descriptor = unpack_from("<HHBB",data,12)
    channels = bpp//8
    if (palette or encoding != 2 or bpp not in (24,32) or descriptor & 0xD0
            or descriptor & 15 != (8 if bpp==32 else 0)
            or not width or not height or tuple(image.size) != (width,height)
            or len(data)<18+ident+width*height*channels):
        raise ValueError("Atlas requires a supported uncompressed true-colour TGA")
    rows = []
    for y in range(height):
        scan = y if descriptor & 32 else height-1-y
        start = 18+ident+scan*width*channels
        raw = data[start:start+width*channels]
        rows.append(raw if bpp==32 else b"".join(raw[i:i+3]+b"\xff" for i in range(0,len(raw),3)))
    return width,height,rows


def _material_sources(mesh, textures):
    wanted = dict.fromkeys(textures)
    for mat in mesh.materials:
        if mat is None:
            continue
        name = mat.get("bmd_texture_name")
        if name in wanted:
            hint = mat.get("bmd_texture_sha256")
            if wanted[name] is not None and wanted[name].get("bmd_texture_sha256") != hint:
                raise ValueError("Atlas texture name resolves to several different images")
            wanted[name] = mat
    if any(mat is None for mat in wanted.values()):
        raise ValueError("Atlas requires unambiguous resolved textures")
    return wanted


def sidecar(mesh, reference):
    """Re-emit a previously generated atlas alongside the next BMD."""
    token = atlas_token(reference)
    if token is None:
        return None
    material = _material_sources(mesh, [reference])[reference]
    _, data = _texture_bytes(material)
    if not sha256(data).hexdigest().startswith(token):
        raise ValueError("Generated atlas bytes do not match its texture reference")
    return reference[:-4] + ".tga", data


def build(mesh, textures, faces, *, original):
    """Return filename and TGA bytes along with faces remapped without resampling."""
    wanted = _material_sources(mesh, sorted(textures, key=lambda name: (name != original, name)))
    return pack_tiles({name: _texture(material) for name, material in wanted.items()}, faces)


def pack_tiles(sources, faces):
    """Pack top-to-bottom BGRA rows, retaining texel centers and periodic borders."""
    pad=16
    tiles={}
    width=height=0
    for name,(w,h,rows) in sources.items():
        tiles[name] = (width+pad,w,h,rows)
        width += w + 2*pad
        height = max(height,h+2*pad)
    width,height = (1 << (n-1).bit_length() for n in (width,height))
    if max(width,height)>4096:
        raise ValueError("Atlas would exceed its supported resolution")
    rgba=bytearray(4*width*height)
    for x,w,h,rows in tiles.values():
        for y in range(h+2*pad):
            line=rows[(y-pad)%h]
            row=b"".join(line[4*(i%w):4*(i%w)+4] for i in range(-pad,w+pad))
            offset=(width*(height-1-y)+x-pad)*4
            rgba[offset:offset+len(row)]=row
    data = pack("<BBB9xHHBB",0,0,2,width,height,32,8)+rgba+_FOOTER
    name = ATLAS_PREFIX+sha256(data).hexdigest()[:20]
    remapped=[]
    for texture,row in faces:
        x,w,h,_=tiles[texture]
        corners=[]
        for t,(u,v),rgb in row:
            if not (0 <= u <= 1 and 0 <= v <= 1):
                raise ValueError("Atlas refuses UVs tiled outside the unit square")
            uv=unpack_from("<2f",pack("<2f",(x+u*w)/width,(pad+v*h)/height))
            corners.append((t,uv,rgb))
        remapped.append((name+".bmp",tuple(corners)))
    return name+".tga",bytes(data),remapped
