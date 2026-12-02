"""Lossless no-change BMD serialization with typed fields and opaque byte spans.

This first write path keeps physical addresses, raw counters/index signs,
float32 UV words (including unused lanes), packed high bits and unknown data.
It does not relocate streams or regenerate collision normals. Bounded position
patches preserve all other bytes and refuse ID0/mixed-owner/normal-changing edits.
Consumers: docs/BMD_WRITER.md and docs/BMD_POSITION_TEST.md.
UV/RGB patches keep physical runtime corner slots, unused UV lanes/raw fourth
color bytes and collision requests; no authored-polygon remap. BMD_ATTRIBUTE_EXPORT.md.
"""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct

from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE


@dataclass(frozen=True)
class BinaryField:
    offset: int
    format: str
    values: tuple
    role: str

    @property
    def size(self):
        return struct.calcsize(self.format)

    def encode(self):
        return struct.pack(self.format, *self.values)


@dataclass(frozen=True)
class OpaqueSpan:
    offset: int
    data: bytes

    @property
    def size(self):
        return len(self.data)

    def encode(self):
        return self.data


@dataclass(frozen=True)
class FieldSpan:
    """One physical interval and every logical field covering it."""

    offset: int
    size: int
    views: tuple

    def encode(self):
        values = [f.encode()[self.offset-f.offset:self.offset-f.offset+self.size]
                  for f in self.views]
        if any(value != values[0] for value in values[1:]):
            raise ValueError(f'Conflicting aliased BMD views at 0x{self.offset:X}')
        return values[0]


class BMDDocument:
    """A complete physical partition, not a mesh-to-format approximation.

    Only no-change output is supported. Source bytes remain immutable and every
    reconstructed byte is compared before a destination can be opened.
    """
    def __init__(self, bmd):
        self.source_path = Path(bmd.filepath).resolve()
        self.source_bytes = bytes(bmd.data)
        self.source_sha256 = hashlib.sha256(self.source_bytes).hexdigest()
        self.corner_encoding = bmd.corner_encoding
        self.position_count_mode = bmd.position_count_mode
        self.node_count = len(bmd.submeshes)
        fields = []

        def add(offset, fmt, role):
            bmd._check_range(offset, struct.calcsize(fmt))
            fields.append(BinaryField(offset, fmt, struct.unpack_from(fmt, self.source_bytes, offset), role))

        add(0, '<I', 'payload_size')
        compact = bmd.corner_encoding == 'u8_uv8'
        for index, node in enumerate(bmd.submeshes):
            entry = PAYLOAD_BASE + ENTRY_SIZE*(index+1)
            prefix = f'node[{index}]'
            add(entry, '<32s', prefix+'.raw_name')
            add(entry+0x20, '<I', prefix+'.node_word')
            add(entry+0x24, '<3h', prefix+'.translation')
            add(entry+0x2C, '<7I', prefix+'.raw_counts_and_offsets')
            add(entry+0x48, '<32s', prefix+'.raw_texture_name')
            add(entry+0x68, '<10I', prefix+'.index_offset_and_raw_children')
            if not node.has_geometry():
                continue
            if node.position_count:
                positions = bmd.resource_offset(node.sect2_off, node.position_count*4)
                add(positions, '<'+str(node.position_count)+'I', prefix+'.packed_positions')
            # Validate the same bounded reads used by the importer. Physical
            # fifth attributes/reserved tails beyond these reads remain opaque.
            commands = bmd.get_commands(node)
            for command_index, command in enumerate(commands):
                tag = prefix+f'.command[{command_index}]'
                add(command.offset, '<4B' if compact else '<4h', tag+'.raw_indices')
                # Preserve the IEEE754 representation, not a Python float
                # conversion (NaN payloads / signed zero / unused fourth UV).
                add(command.uv_offset, '<16s' if command.opaque else '<8B' if compact else '<8I',
                    tag+('.opaque_uv' if command.opaque else '.uv_words'))
                count = 8 if command.opaque else len(command.indices)*4
                add(command.color_offset, '<'+str(count)+'B',
                    tag+('.opaque_colors' if command.opaque else '.raw_colors'))
        self.fields = tuple(sorted(fields, key=lambda field: (field.offset, field.size, field.role)))
        starts, ends = {}, {}
        for field in self.fields:
            starts.setdefault(field.offset, []).append(field)
            ends.setdefault(field.offset+field.size, []).append(field)
        bounds = sorted(starts.keys() | ends.keys() | {0, len(self.source_bytes)})
        pieces, active, aliases = [], {}, []
        for a, b in zip(bounds, bounds[1:]):
            for field in ends.get(a, ()):
                del active[field.role]
            for field in starts.get(a, ()):
                active[field.role] = field
            views = tuple(active.values())
            if not views:
                pieces.append(OpaqueSpan(a, self.source_bytes[a:b]))
            elif len(views) == 1 and views[0].offset == a and views[0].size == b-a:
                pieces.append(views[0])
            else:
                pieces.append(FieldSpan(a, b-a, views))
                if len(views) > 1:
                    aliases.append({'offset': a, 'size': b-a, 'roles': [f.role for f in views]})
        self.pieces, self.aliases = tuple(pieces), tuple(aliases)

    def require_unaliased_change(self, offset, encoded, role):
        """All other logical fields are frozen in these single-field patches."""
        end = offset + len(encoded)
        owners = [f for f in self.fields if f.offset < end and offset < f.offset+f.size]
        if not any(f.role == role and f.offset <= offset and end <= f.offset+f.size for f in owners):
            raise ValueError(f'BMD patch is outside its typed field: {role}')
        for field in owners:
            if field.role == role:
                continue
            lo, hi = max(offset, field.offset), min(end, field.offset+field.size)
            if encoded[lo-offset:hi-offset] != self.source_bytes[lo:hi]:
                raise ValueError(f'Conflicting aliased BMD bytes at 0x{lo:X}: {role} overlaps {field.role}')

    def uv_index_alias_nodes(self):
        """Packets that must not be detached from overlapping UV/index views."""
        return frozenset(int(role.split(']', 1)[0][5:]) for alias in self.aliases
                         if any(role.endswith('.uv_words') for role in alias['roles'])
                         and any(role.endswith('.raw_indices') for role in alias['roles'])
                         for role in alias['roles'] if role.startswith('node['))

    @classmethod
    def read(cls, filepath):
        return cls(BMDFile(filepath))

    def serialize(self):
        chunks, cursor = [], 0
        for piece in self.pieces:
            if piece.offset != cursor:
                raise ValueError('BMD physical partition has a gap or overlap')
            data = piece.encode()
            if len(data) != piece.size:
                raise ValueError('BMD field size changed')
            chunks.append(data)
            cursor += len(data)
        result = b''.join(chunks)
        if result != self.source_bytes:
            raise ValueError('This BMD writer supports byte-identical no-change serialization only')
        return result

    def report(self):
        result = self.serialize()
        typed = [p for p in self.pieces if not isinstance(p, OpaqueSpan)]
        opaque = [p for p in self.pieces if isinstance(p, OpaqueSpan)]
        return {'scope': 'No-change physical reconstruction. Typed fields reserialized; unknown spans and unused bytes retained, no relocation or mesh-edit encoding.',
                'source_path': str(self.source_path), 'source_sha256': self.source_sha256,
                'output_sha256': hashlib.sha256(result).hexdigest(), 'byte_identical': result == self.source_bytes,
                'size': len(result), 'nodes': self.node_count, 'corner_encoding': self.corner_encoding,
                'position_count_mode': self.position_count_mode, 'typed_fields': len(typed),
                'typed_bytes': sum(p.size for p in typed), 'opaque_bytes': sum(p.size for p in opaque),
                'opaque_spans': [{'offset': p.offset, 'size': p.size, 'sha256': hashlib.sha256(p.data).hexdigest()} for p in opaque],
                'aliases': list(self.aliases)}

    def write_new(self, destination):
        """Serialize/preflight before opening a new file; never overwrite a source."""
        path = Path(destination).resolve()
        if path == self.source_path:
            raise ValueError('Choose a new BMD output; the source is read-only')
        data = self.serialize()
        # Exclusive creation also protects differently spelled aliases, hard
        # links and unrelated existing outputs. No partial file on refusal.
        with path.open('xb') as handle:
            handle.write(data)
        return self.report()

    def with_positions(self, updates):
        """Patch integer packed XYZ, keyed by (source owner, own position index)."""
        return BMDPositionPatch(self, updates)

    def with_attributes(self, uv_updates=None, rgb_updates=None):
        """Separate converted/direct UV-float32 and RGB-u8 profile, not RGBA."""
        return BMDAttributePatch(self,{} if uv_updates is None else uv_updates,{} if rgb_updates is None else rgb_updates)


def packed_xyz(word):
    values = [(word >> shift) & 1023 for shift in (0, 10, 20)]
    return tuple(v-1024 if v >= 512 else v for v in values)


def _cross(a, b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def _normal(points):
    return _cross(tuple(b-a for a,b in zip(points[0],points[1])),
                  tuple(b-a for a,b in zip(points[0],points[2])))


class BMDPositionPatch:
    """Converted/direct position-only patch, with exact integer face checks.

    No topology or normal generation. Every affected command must have one
    source owner and retain both triangle normal directions/degeneracy exactly.
    This does not prove other gameplay consumers of geometry or a game load.
    """
    def __init__(self, document, updates):
        self.document = document
        original = document.serialize()
        bmd = BMDFile(document.source_path)
        if any(c.opaque for node in bmd.submeshes if node.has_geometry() for c in bmd.get_commands(node)):
            raise ValueError('An opaque BMD command blocks position patches')
        if bmd.data != original:
            raise ValueError('Position-patch source changed since the document was read')
        if bmd.corner_encoding != 'i16_uv32' or bmd.position_count_mode != 'direct':
            raise ValueError('Position patches currently require converted/direct BMD streams')
        result, changes, new_xyz = bytearray(original), [], {}
        for source, xyz in sorted(updates.items()):
            if (not isinstance(source, tuple) or len(source)!=2
                    or any(type(i) is not int for i in source)):
                raise ValueError('Position source must be (integer owner, integer own index)')
            owner, local = source
            if not 0 <= owner < len(bmd.submeshes):
                raise ValueError('Position owner outside BMD hierarchy')
            node = bmd.submeshes[owner]
            if not node.has_geometry() or not 0 <= local < node.position_count:
                raise ValueError('Own position index outside BMD source pool')
            if len(xyz)!=3 or any(type(v) is not int or not -512 <= v <= 511 for v in xyz):
                raise ValueError('Packed XYZ must be three integers in [-512,511]; no clamping')
            offset = bmd.resource_offset(node.sect2_off, node.position_count*4)+local*4
            old = struct.unpack_from('<I', original, offset)[0]
            word = (old & 0xC0000000) | sum((v & 1023) << shift for v,shift in zip(xyz,(0,10,20)))
            if word == old:
                continue
            if node.bone_id == 0:
                raise ValueError('ID0 collision candidate positions are outside the bounded patch profile')
            encoded = struct.pack('<I', word)
            document.require_unaliased_change(offset, encoded, f'node[{owner}].packed_positions')
            result[offset:offset+4] = encoded
            new_xyz[source] = tuple(xyz)
            changes.append({'owner':owner,'node':node.name,'node_word':node.node_type_bone,'position':local,
                            'offset':offset,'original_word':old,'patched_word':word,
                            'original_xyz':packed_xyz(old),'patched_xyz':tuple(xyz)})
        affected, triangles = [], 0
        for owner,pool in bmd.iter_position_pools():
            node = bmd.submeshes[owner]
            for ci,command in enumerate(bmd.get_commands(node)):
                if any(index >= len(pool) for index in command.indices):
                    raise ValueError('Out-of-pool command is outside the position patch profile')
                sources = [pool[index][0] for index in command.indices]
                if not any(s in new_xyz for s in sources):
                    continue
                owners = {s[0] for s in sources}
                if len(owners)!=1 or node.bone_id==0:
                    raise ValueError('Affected mixed-owner or ID0 command needs an explicit normal/collision writer')
                before = [packed_xyz(struct.unpack_from('<I',original,bmd.resource_offset(bmd.submeshes[o].sect2_off)+i*4)[0])
                          for o,i in sources]
                after = [new_xyz.get(s,p) for s,p in zip(sources,before)]
                slots = [(0,1,2)] + ([(2,1,3)] if command.is_quad else [])
                for slot in slots:
                    a,b = (_normal([points[k] for k in slot]) for points in (before,after))
                    if ((a==(0,0,0)) != (b==(0,0,0)) or _cross(a,b)!=(0,0,0)
                            or (a!=(0,0,0) and sum(x*y for x,y in zip(a,b))<=0)):
                        raise ValueError('Edited geometric normal direction/degeneracy needs a normal writer')
                    triangles += 1
                affected.append({'submesh':owner,'command':ci,'source_owner':next(iter(owners))})
        collision_guards=[]
        for owner,node in enumerate(bmd.submeshes):
            if node.bone_id!=0 or not node.has_geometry():
                continue
            # The observed BuildNodeVertexList path requests3*C4 positions,
            # including surplus bytes beyond a converted node's own pool.
            spans=[('positions_requested_3C4',bmd.resource_offset(node.sect2_off,node.C4*12),node.C4*12)]
            if node.sect3_off:
                spans.append(('normals_requested_C0',bmd.resource_offset(node.sect3_off,node.C0*4),node.C0*4))
            for role,start,size in spans:
                if result[start:start+size]!=original[start:start+size]:
                    raise ValueError('Position edit overlaps the ID0 collision request, including its3*C4 surplus reads')
                collision_guards.append({'owner':owner,'role':role,'offset':start,'size':size,
                                         'sha256':hashlib.sha256(original[start:start+size]).hexdigest(),'byte_identical':True})
        self.collision_guards=tuple(collision_guards)
        self.changes, self.affected_commands = tuple(changes), tuple(affected)
        self.normal_triangles_checked = triangles
        self._data = bytes(result)
        self._allowed_offsets = frozenset(c['offset']+i for c in changes for i in range(4))

    def serialize(self):
        original = self.document.serialize()
        if len(original)!=len(self._data) or any(a!=b and i not in self._allowed_offsets
                                                 for i,(a,b) in enumerate(zip(original,self._data))):
            raise ValueError('Position patch changed a non-position byte or file length')
        if any(struct.unpack_from('<I',self._data,c['offset'])[0]!=c['patched_word']
               or (c['original_word'] & 0xC0000000)!=(c['patched_word'] & 0xC0000000) for c in self.changes):
            raise ValueError('Position patch differs from its bounded high-bit-preserving plan')
        return self._data

    def report(self):
        result = self.serialize()
        return {'scope':'Converted/direct own-position patch only. Raw high bits and every non-position byte retained; ID0 unchanged, mixed-owner and normal-changing commands refused. No game-side load or universal collision equivalence claimed.',
                'source_path':str(self.document.source_path),'source_sha256':self.document.source_sha256,
                'output_sha256':hashlib.sha256(result).hexdigest(),'size':len(result),
                'byte_identical':result==self.document.source_bytes,
                'changed_positions':len(self.changes),'changed_bytes':sum(a!=b for a,b in zip(result,self.document.source_bytes)),
                'non_position_bytes_identical':True,'high_bits_preserved':True,
                'geometric_normal_triangles_checked':self.normal_triangles_checked,
                'collision_request_guards':list(self.collision_guards),
                'changes':list(self.changes),'affected_commands':list(self.affected_commands)}

    def write_new(self, destination):
        path = Path(destination).resolve()
        if path==self.document.source_path:
            raise ValueError('Choose a new BMD output; the source is read-only')
        data = self.serialize()
        with path.open('xb') as handle:
            handle.write(data)
        return self.report()


def attribute_corners(bmd):
    """Physical fixed-stride renderer slots, not authored fifth-attribute order.

    Indices identify commands; no UV inversion or color gamma conversion here.
    The last byte of each color record has no supported surface-alpha meaning.
    """
    if bmd.corner_encoding!='i16_uv32' or bmd.position_count_mode!='direct':
        raise ValueError('Attribute patches require converted/direct BMD streams')
    pools={i:pool for i,pool in bmd.iter_position_pools()}
    records={}
    for owner,node in enumerate(bmd.submeshes):
        if not node.has_geometry():continue
        for ci,command in enumerate(bmd.get_commands(node)):
            if command.opaque:
                raise ValueError('An opaque BMD command blocks UV/RGB patches')
            color = command.color_offset
            represented=set()
            if all(index<len(pools[owner]) for index in command.indices):
                for slots in [(0,1,2)]+([(2,1,3)] if command.is_quad else []):
                    if len({pools[owner][command.indices[k]][0] for k in slots})==3:represented.update(slots)
            tag=f'node[{owner}].command[{ci}]'
            for corner in range(len(command.indices)):
                uv=command.uv_offset+corner*8
                bmd._check_range(uv,8);bmd._check_range(color+corner*4,4)
                records[(owner,ci,corner)]={'uv_offset':uv,'rgb_offset':color+corner*4,
                    'uv_role':tag+'.uv_words','rgb_role':tag+'.raw_colors','represented':corner in represented}
    return records


class BMDAttributePatch:
    """UV/RGB only, with one logical typed-field owner and exact protected spans.

    UV values are finite float32 (tiling/outside0..1 allowed, no V flip/clamp).
    RGB values are three bytes; surface alpha/texture/materials stay separate.
    No geometry, normals, topology, headers, relocation or compact/grouped edits.
    """
    def __init__(self,document,uv_updates,rgb_updates):
        import math
        self.document=document;original=document.serialize();bmd=BMDFile(document.source_path)
        if bmd.data!=original:raise ValueError('Attribute-patch source changed since the document was read')
        records=attribute_corners(bmd);result=bytearray(original);changes=[]
        for kind,updates in (('uv',uv_updates),('rgb',rgb_updates)):
            if not isinstance(updates,dict):raise ValueError('Attribute updates must be keyed by physical command corners')
            if any(not isinstance(key,tuple) or len(key)!=3 or any(type(i) is not int for i in key) for key in updates):
                raise ValueError('Attribute source must be (integer node, command, corner)')
            for key,values in sorted(updates.items()):
                if key not in records:raise ValueError('Attribute corner outside the source command; unused triangle lanes cannot be edited')
                record=records[key]
                if not record['represented']:raise ValueError('Unrepresented/degenerate command corner is outside the attribute patch profile')
                if not isinstance(values,(tuple,list)):raise ValueError('Attribute value must contain only supported UV or RGB components')
                if kind=='uv':
                    if len(values)!=2 or any(type(v) not in (int,float) for v in values):
                        raise ValueError('UV must be two finite float32 values; no clamping')
                    try:encoded=struct.pack('<2f',*values)
                    except (OverflowError,struct.error):raise ValueError('UV exceeds finite float32 range; no clamping') from None
                    if any(not math.isfinite(v) for v in struct.unpack('<2f',encoded)):
                        raise ValueError('UV exceeds finite float32 range; no clamping')
                else:
                    if len(values)!=3 or any(type(v) is not int or not 0<=v<=255 for v in values):
                        raise ValueError('RGB must be three integer bytes in[0,255]; raw fourth-byte/alpha editing is unsupported')
                    encoded=bytes(values)
                offset=record[kind+'_offset'];old=original[offset:offset+len(encoded)]
                if old==encoded:continue
                role=record[kind+'_role']
                document.require_unaliased_change(offset, encoded, role)
                result[offset:offset+len(encoded)]=encoded
                changes.append({'kind':kind,'source':key,'offset':offset,'original_hex':old.hex(),'patched_hex':encoded.hex()})
        guards=[];normal_guards=[]
        for owner,node in enumerate(bmd.submeshes):
            if not node.has_geometry():continue
            if node.sect3_off:
                start=bmd.resource_offset(node.sect3_off,node.C0*4);size=node.C0*4
                if result[start:start+size]!=original[start:start+size]:
                    raise ValueError('Attribute edit overlaps preserved section3 normal words; normal export is unsupported')
                normal_guards.append({'owner':owner,'offset':start,'size':size,
                    'sha256':hashlib.sha256(original[start:start+size]).hexdigest(),'byte_identical':True})
            if node.bone_id!=0:continue
            spans=[('positions_requested_3C4',bmd.resource_offset(node.sect2_off,node.C4*12),node.C4*12)]
            if node.sect3_off:spans.append(('normals_requested_C0',bmd.resource_offset(node.sect3_off,node.C0*4),node.C0*4))
            for role,start,size in spans:
                if result[start:start+size]!=original[start:start+size]:
                    raise ValueError('Attribute edit overlaps the preserved ID0 collision request, including3*C4 surplus reads')
                guards.append({'owner':owner,'role':role,'offset':start,'size':size,
                    'sha256':hashlib.sha256(original[start:start+size]).hexdigest(),'byte_identical':True})
        self.changes=tuple(changes);self.collision_guards=tuple(guards);self.normal_guards=tuple(normal_guards);self._data=bytes(result)
        self._allowed_offsets=frozenset(c['offset']+i for c in changes for i in range(len(bytes.fromhex(c['patched_hex']))))

    def serialize(self):
        original=self.document.serialize()
        if len(original)!=len(self._data) or any(a!=b and i not in self._allowed_offsets for i,(a,b) in enumerate(zip(original,self._data))):
            raise ValueError('Attribute patch changed a non-attribute byte or file length')
        for c in self.changes:
            wanted=bytes.fromhex(c['patched_hex'])
            if self._data[c['offset']:c['offset']+len(wanted)]!=wanted:
                raise ValueError('Attribute patch differs from its bounded plan')
        return self._data

    def report(self):
        result=self.serialize()
        return {'scope':'Converted/direct physical renderer-corner UV-float32/RGB-u8 patch only. Fourth color bytes, unused triangle UV lanes, all geometry/normals/headers/materials and unknown spans retained. No authored remap, alias edit, alpha edit or modified game-render claim.',
            'source_path':str(self.document.source_path),'source_sha256':self.document.source_sha256,
            'output_sha256':hashlib.sha256(result).hexdigest(),'size':len(result),'byte_identical':result==self.document.source_bytes,
            'changed_uv_corners':sum(c['kind']=='uv' for c in self.changes),'changed_rgb_corners':sum(c['kind']=='rgb' for c in self.changes),
            'changed_bytes':sum(a!=b for a,b in zip(result,self.document.source_bytes)),
            'non_attribute_bytes_identical':True,'raw_color_fourth_bytes_preserved':True,'unused_triangle_uv_lanes_preserved':True,
            'collision_request_guards':list(self.collision_guards),'section3_normal_guards':list(self.normal_guards),'changes':list(self.changes)}

    def write_new(self,destination):
        path=Path(destination).resolve()
        if path==self.document.source_path:raise ValueError('Choose a new BMD output; the source is read-only')
        data=self.serialize()
        with path.open('xb') as handle:handle.write(data)
        return self.report()
