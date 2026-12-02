"""Bounded GQ12 policy for newly triangulated mono-owner render geometry.

Existing authored words are not assumed to be the output of this policy.
"""
from math import isqrt


def normal_word(points):
    """Exact nearest coupled signed10 word, with unsigned-word tie break."""
    origin, b, c = points
    u, v = (tuple(x-y for x, y in zip(p, origin)) for p in (b, c))
    d = tuple(u[(i+2)%3]*v[(i+1)%3] - u[(i+1)%3]*v[(i+2)%3] for i in range(3))
    n = sum(q*q for q in d)
    if not n:
        raise ValueError('Degenerate triangle has no generated normal')
    floors = []
    for q in d:
        square = (4096*q)**2
        magnitude = isqrt(square // n)
        floors.append(magnitude if q >= 0 else -magnitude - (magnitude*magnitude*n != square))

    def candidates(floor, carry):
        return range(max(-512, (floor-14-carry+7)//8), min(511, (floor+15-carry)//8)+1)

    def sign(value):
        return (value > 0) - (value < 0)

    best = best_q = None
    for x in candidates(floors[0], 0):
        cx = (x & 1023) >> 7
        for y in candidates(floors[1], cx):
            cy = (y & 1023) >> 7
            for z in candidates(floors[2], cy):
                word = (x & 1023) | ((y & 1023) << 10) | ((z & 1023) << 20)
                q = (8*x, 8*y+cx, 8*z+cy)
                if best is None:
                    best, best_q = word, q
                    continue
                a = sum(qi*qi-ri*ri for qi, ri in zip(q, best_q))
                b = sum((qi-ri)*di for qi, ri, di in zip(q, best_q, d))
                cost = (-sign(b) if not a else sign(a) if not b or sign(a) != sign(b)
                        else sign(a)*sign(a*a*n-(8192*b)**2))
                if cost < 0 or (cost == 0 and word < best):
                    best, best_q = word, q
    return best
