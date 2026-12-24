"""The draw: one big loop so everyone gives once and receives once, and nobody
ends up in a cosy two-person swap. Pure functions over participant ids."""
import random
import time


class DrawError(Exception):
    pass


def _blocked(exclusions):
    blocked = set()
    for a, b in exclusions:
        blocked.add((a, b))
        blocked.add((b, a))
    return blocked


def ok(giver, recipient, blocked):
    return giver != recipient and (giver, recipient) not in blocked


def make_loop(ids, exclusions=(), rng=None, time_limit=3.0):
    """Return {giver: recipient} forming a single cycle through every id."""
    rng = rng or random.SystemRandom()
    ids = list(ids)
    if len(ids) < 3:
        raise DrawError("The elves need at least three people to draw names.")
    blocked = _blocked(exclusions)

    # Exclusions are usually rare, so a shuffled circle nearly always works.
    for _ in range(5000):
        rng.shuffle(ids)
        if all(ok(ids[i], ids[(i + 1) % len(ids)], blocked) for i in range(len(ids))):
            return {ids[i]: ids[(i + 1) % len(ids)] for i in range(len(ids))}

    # Heavily constrained: randomised depth-first search for a Hamiltonian cycle.
    deadline = time.monotonic() + time_limit
    start = ids[0]
    path, seen = [start], {start}

    def extend():
        if time.monotonic() > deadline:
            raise DrawError("The exclusions are too tight to find a fair draw.")
        if len(path) == len(ids):
            return ok(path[-1], start, blocked)
        options = [i for i in ids if i not in seen and ok(path[-1], i, blocked)]
        rng.shuffle(options)
        for nxt in options:
            path.append(nxt)
            seen.add(nxt)
            if extend():
                return True
            path.pop()
            seen.discard(nxt)
        return False

    if not extend():
        raise DrawError("The exclusions are too tight: there's no way to pair everyone.")
    return {path[i]: path[(i + 1) % len(path)] for i in range(len(path))}


def swap_candidates(loop, latecomer, bought, exclusions=()):
    """Givers who could hand their recipient to the latecomer and buy for the
    latecomer instead: they haven't bought yet, and neither new link is excluded."""
    blocked = _blocked(exclusions)
    return [
        giver
        for giver, recipient in loop.items()
        if giver not in bought
        and giver != latecomer
        and ok(giver, latecomer, blocked)
        and ok(latecomer, recipient, blocked)
    ]


def splice_in(loop, giver, latecomer):
    """giver -> R becomes giver -> latecomer -> R."""
    loop = dict(loop)
    loop[latecomer] = loop[giver]
    loop[giver] = latecomer
    return loop


def splice_out(loop, leaver):
    """S -> leaver -> R becomes S -> R. Returns (new loop, S)."""
    loop = dict(loop)
    recipient = loop.pop(leaver)
    santa = next(g for g, r in loop.items() if r == leaver)
    loop[santa] = recipient
    return loop, santa


def splice_out_keeping_rules(loop, leaver, exclusions=(), bought=(), rng=None):
    """Like splice_out, but if the leaver's Santa S mustn't buy for the leaver's
    recipient R, move someone else Y into the gap: S -> Y -> R, and Y's old
    Santa P takes Y's old recipient Z. Y and P change who they buy for, so
    neither may have bought yet. Returns (new loop, givers whose recipient
    changed), or None if no such move keeps every rule."""
    blocked = _blocked(exclusions)
    new, santa = splice_out(loop, leaver)
    recipient = new[santa]
    if ok(santa, recipient, blocked):
        return new, [santa]
    santa_of = {r: g for g, r in new.items()}
    others = [y for y in new if y not in (santa, recipient) and y not in bought]
    (rng or random.SystemRandom()).shuffle(others)
    for y in others:
        p, z = santa_of[y], new[y]
        if p not in bought and ok(santa, y, blocked) and ok(y, recipient, blocked) and ok(p, z, blocked):
            moved = dict(new)
            moved[santa], moved[y], moved[p] = y, recipient, z
            return moved, [santa, y, p]
    return None
