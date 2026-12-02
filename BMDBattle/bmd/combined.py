"""Combine two independently validated, nonoverlapping fixed-size BMD patches."""
import hashlib


class CombinedPatch:
    def __init__(self, positions, attributes):
        self.document = positions.document
        if attributes.document is not self.document:
            raise ValueError('BMD patches must refer to the same source')
        data = bytearray(positions.serialize())
        attrs = attributes.serialize()
        occupied = {i for c in positions.changes for i in range(c['offset'], c['offset'] + 4)}
        # A position alias must not corrupt any preserved section 3 word.
        for guard in attributes.normal_guards:
            a = guard['offset']
            if data[a:a+guard['size']] != self.document.source_bytes[a:a+guard['size']]:
                raise ValueError('Position edit overlaps preserved section 3')
        for c in attributes.changes:
            a = c['offset']
            b = a + len(bytes.fromhex(c['patched_hex']))
            if occupied.intersection(range(a,b)):
                raise ValueError('Position and corner edits overlap in the source')
            data[a:b] = attrs[a:b]
        self.data = bytes(data)
        self.summary = dict(changed_positions=len(positions.changes),
            changed_uv_corners=sum(c['kind']=='uv' for c in attributes.changes),
            changed_rgb_corners=sum(c['kind']=='rgb' for c in attributes.changes))

    def serialize(self):
        return self.data

    def report(self):
        return dict(self.summary, size=len(self.data), source_sha256=self.document.source_sha256,
                    output_sha256=hashlib.sha256(self.data).hexdigest(),
                    changed_bytes=sum(x!=y for x,y in zip(self.data,self.document.source_bytes)),
                    byte_identical=self.data==self.document.source_bytes)
