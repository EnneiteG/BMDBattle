"""Provenance-based scratch prefix planning; paired DFS checks, not a game proof."""

from dataclasses import dataclass

from .grouped_codec import Command, Packet, require


@dataclass(frozen=True)
class OwnedWord:
    token: tuple  # (owner node, old local index); new IDs must not reuse old IDs
    word: int


@dataclass(frozen=True)
class BoundCommand:
    corners: tuple  # ((owner token, negative), ...) in physical corner order
    uv: bytes
    rgba: bytes


@dataclass(frozen=True)
class BoundPacket:
    positions: tuple  # OwnedWord in final own-position order
    commands: tuple   # full BoundCommand list, not a sparse override
    s3: bytes
    rgba_tail: bytes = b''


@dataclass(frozen=True)
class PrefixPlan:
    edits: dict
    providers_before: dict
    providers_after: dict
    pools: dict


def source_bindings(document):
    """Project numeric source slots onto owner tokens, without merging XYZ."""
    bound, prefixes, pool = {}, {}, ()
    for i in document.order:
        p = document.packets[i]
        require(p.prefix <= len(pool), f'node {i}: unavailable source prefix')
        own = tuple(OwnedWord((i, j), w) for j, w in enumerate(p.positions))
        prefixes[i] = pool[:p.prefix]
        pool = prefixes[i]+tuple(w.token for w in own)
        cmds = tuple(BoundCommand(tuple((pool[abs(v)], v < 0) for v in c.indices), c.uv, c.rgba)
                     for c in p.commands)
        bound[i] = BoundPacket(own, cmds, p.s3, p.rgba_tail)
    return bound, prefixes


def _providers(order, packets, bindings):
    """Last-writer induction over 3*C4 writes. Treat spill as non-geometry."""
    live, required = {}, {}
    for i in order:
        p = packets[i]
        b = bindings[i]
        if not p.commands:
            continue
        for j in range(3*p.c4):
            # A short physical window can read the next stream. Even if that
            # word is numerically equal, it is not a geometrical token.
            live[p.prefix+j] = (i, b.positions[j].token if j < len(b.positions) else None)
        deps = set()
        for cmd, expected in zip(p.commands, b.commands):
            for slot, (token, _) in zip(cmd.indices, expected.corners):
                provider, supplied = live.get(abs(slot), (None, None))
                require(supplied == token, f'node {i}: wrong scratch producer for {token}')
                if provider != i:
                    deps.add(provider)
        required[i] = frozenset(deps)
    return required


def _closure(graph, node):
    pending, result = list(graph[node]), set()
    while pending:
        cur = pending.pop()
        if cur not in result:
            result.add(cur)
            pending.extend(graph[cur])
    return result


def _read_clobberers(packets, bindings):
    """List other writers whose full scratch footprint can reach an inherited lane."""
    ranges = {i: range(p.prefix, p.prefix + 3*p.c4) for i, p in packets.items() if p.commands}
    readers = {}
    for i, packet in packets.items():
        pairs = {(abs(slot), token) for raw, cmd in zip(packet.commands, bindings[i].commands, strict=True)
                 for slot, (token, _) in zip(raw.indices, cmd.corners, strict=True) if token[0] != i}
        for slot, token in pairs:
            readers[i, token] = {writer for writer, slots in ranges.items()
                                 if writer not in (i, token[0]) and slot in slots}
    return readers


def compile_prefixes(document, changes, *, forwarded=None, preserve_direct_interference=False,
                     ordered_direct=False):
    """Build numeric packets from provenance edits, checking all downstream reads.

    The guarantee is conditional: current-traversal DFS and any subsequence
    satisfying the OLD producer prerequisites, no interleaving/reset assumed.
    Full renderer coverage, opaque consumers and pose-dependent normals are
    not inferred here. The caller supplies S3 and packed words deliberately.
    """
    source, prefixes = source_bindings(document)
    require(changes.keys() <= source.keys(), 'unknown owner in edit')
    require(not changes.keys() & document.locked, 'opaque packet cannot be edited')
    targets = source | changes
    survivors = set()
    for i, pkt in targets.items():
        require(pkt.commands or not pkt.positions, f'node {i}: dormant position producer is unsupported')
        for owned in pkt.positions:
            t = owned.token
            require(type(t) is tuple and len(t) == 2 and all(type(v) is int for v in t)
                    and t[0] == i and t[1] >= 0 and t not in survivors,
                    f'node {i}: foreign, invalid or duplicated position token')
            survivors.add(t)

    required_prefixes = {}
    if forwarded:
        # Carry only lanes needed by an actual later command (or by a
        # protected packet whose reads cannot all be decoded).
        future = set()
        for i in reversed(document.order):
            future.update(t for c in targets[i].commands for t, _ in c.corners)
            future.update(forwarded.get(i, ()))
            if i in document.locked:
                future.update(prefixes[i])
            future.difference_update(w.token for w in targets[i].positions)
            required_prefixes[i] = frozenset(future)

    packets, pools = {}, {}
    pool = ()
    for i in document.order:
        pkt = targets[i]
        baseline = document.packets[i]
        if not pkt.commands:
            packets[i] = type(baseline)((), 0, (), pkt.s3, pkt.rgba_tail)
            continue
        previous = {t: j for j, t in enumerate(pool)}
        # Keep the surviving old abstract prefix; permit newly referenced
        # inherited tokens only if physically present in the previous pool.
        needed = set(required_prefixes[i]) if forwarded else {t for t in prefixes[i] if t in survivors}
        for c in pkt.commands:
            for token, negative in c.corners:
                require(token in survivors and type(negative) is bool, f'node {i}: invalid/deleted corner token {token}')
                if token[0] != i:
                    needed.add(token)
        require(needed <= previous.keys(), f'node {i}: inherited tokens no longer in the ordered prefix')
        prefix = max((previous[t]+1 for t in needed), default=0)
        if forwarded:
            prefix = max(prefix, min(baseline.prefix, len(pool)))
            require(prefix <= baseline.prefix+1, f'node {i}: forwarding needs more than one additional prefix slot')
            growth = prefix-baseline.prefix
            read_later = any(t[0] == i for j, required in required_prefixes.items()
                             if j != i for t in required)
            node = document.bmd.submeshes[i]
            ordinary = node.bone_id and node.node_type_bone & ~0xfff == 0x1000
            if (ordinary and i not in changes and i not in document.locked and not read_later
                    and 0 < growth < len(pkt.positions)):
                # For a leaf writer no later command observes own order.
                # Shift a run into its former numeric slots if this reduces
                # the number of old records to rewrite.
                positions = pkt.positions
                inherited = pool[:prefix]

                def score(own):
                    slots = {t: j for j, t in enumerate(inherited+tuple(w.token for w in own))}
                    counts = [sum(abs(v) != slots[t] for v, (t, _) in zip(raw.indices, c.corners))
                              for raw, c in zip(baseline.commands, pkt.commands)]
                    return sum(bool(n) for n in counts), sum(counts)

                variants = (positions[growth:end]+positions[:growth]+positions[end:]
                            for end in range(growth+1, len(positions)+1))
                best = min((positions, *variants), key=score)
                pkt = targets[i] = BoundPacket(best, pkt.commands, pkt.s3, pkt.rgba_tail)
        if i in document.locked:
            require(pool[:prefix] == prefixes[i],
                    f'node {i}: opaque prefix position identities or slots changed')
        pool = pools[i] = pool[:prefix]+tuple(x.token for x in pkt.positions)
        slots = {t: j for j, t in enumerate(pool)}
        commands = []
        for c in pkt.commands:
            signed = []
            for token, negative in c.corners:
                idx = slots[token]
                require(not negative or idx != 0, f'node {i}: cannot encode negative zero')
                signed.append(-idx if negative else idx)
            commands.append(Command(tuple(signed), c.uv, c.rgba))
        packets[i] = type(baseline)(tuple(x.word for x in pkt.positions), prefix,
                                       tuple(commands), pkt.s3, pkt.rgba_tail)
        document.codec.encode(packets[i])
    before = _providers(document.order, document.packets, source)
    after = _providers(document.order, packets, targets)
    require(all(_closure(after, i) <= _closure(before, i) for i in after),
            'new producer prerequisite would invalidate a previously admissible traversal')
    if preserve_direct_interference:
        old_clobberers = _read_clobberers(document.packets, source)
        rank = {node: i for i, node in enumerate(document.order)}
        for read, writers in _read_clobberers(packets, targets).items():
            new_writers = writers-old_clobberers.get(read, set())
            if ordered_direct:
                # The DFS queue is traversed in append order. The exact
                # producer must still run before the reader by _providers;
                # a preceding speculative write cannot survive that producer.
                new_writers = {writer for writer in new_writers if rank[writer] >= rank[read[1][0]]}
            require(read in old_clobberers and not new_writers,
                    f'direct growth introduces a new inherited read or overlapping scratch writer: '
                    f'{read}, {sorted(new_writers)}')
    used = {t for p in targets.values() for c in p.commands for t, _ in c.corners}
    old_words = {w.token: w.word for p in source.values() for w in p.positions}
    words = {w.token: w.word for p in targets.values() for w in p.positions}
    for i in sorted(document.locked):
        require(all(words.get(t) == old_words[t] for t in prefixes[i]),
                f'node {i}: opaque prefix position words changed')
        # Do not infer which prefix or spill lanes the short record reads.
        # Keep the identity of every overlapping logical write, including
        # earlier writes not visible to the ordinary faces in DFS.
        for producer in document.order[:document.order.index(i)]:
            old = document.packets[producer]
            new = packets[producer]

            def written(packet, binding):
                return tuple((packet.prefix+j, w.token) for j, w in enumerate(binding.positions)
                             if packet.prefix+j < len(prefixes[i]))

            require(written(old, source[producer]) == written(new, targets[producer]),
                    f'node {i}: opaque prefix producer identities changed at node {producer}')
    for i, p in source.items():
        if i in document.locked:
            continue
        node = document.bmd.submeshes[i]
        reads = {t for c in p.commands for t, _ in c.corners}
        if node.bone_id and node.node_type_bone & ~0xFFF == 0x1000:
            if i not in changes:
                require(all(words.get(t) == old_words[t] for t in reads),
                        f'node {i}: inherited movement requires explicit normal/pose review')
            continue
        require(targets[i] == p and all(words.get(t) == old_words[t] for t in reads),
                f'node {i}: protected packet or inherited words changed')
    require(all(w.token in used or old_words.get(w.token) == w.word
                for p in targets.values() for w in p.positions),
            'added or moved loose point is not representable')
    edits = {i: p for i, p in packets.items() if p != document.packets[i]}
    return PrefixPlan(edits, before, after, pools)
