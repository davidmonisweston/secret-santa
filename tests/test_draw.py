import random

import pytest

from secret_santa.draw import DrawError, make_loop, splice_in, splice_out, swap_candidates


def is_single_loop(loop):
    start = next(iter(loop))
    seen, cur = set(), start
    while cur not in seen:
        seen.add(cur)
        cur = loop[cur]
    return cur == start and seen == set(loop) and set(loop.values()) == set(loop)


@pytest.mark.parametrize("n", [3, 4, 7, 30, 200])
def test_loop_covers_everyone_once(n):
    loop = make_loop(range(n), rng=random.Random(n))
    assert is_single_loop(loop)
    assert all(g != r for g, r in loop.items())


def test_exclusions_respected_both_ways():
    ex = [(0, 1), (2, 3), (4, 0)]
    for seed in range(50):
        loop = make_loop(range(6), ex, rng=random.Random(seed))
        for a, b in ex:
            assert loop[a] != b and loop[b] != a
        assert is_single_loop(loop)


def test_tight_exclusions_use_search():
    # 0 can only give to 5 and only receive from 4: shuffles rarely hit this.
    ex = [(0, b) for b in (1, 2, 3)]
    loop = make_loop(range(6), ex, rng=random.Random(1))
    assert is_single_loop(loop)


def test_impossible_raises():
    with pytest.raises(DrawError):
        make_loop([1, 2])
    with pytest.raises(DrawError):
        make_loop([1, 2, 3], [(1, 2)])  # 1 must give to 3 and receive from 2... which is excluded


def test_splice_in_and_out():
    loop = {1: 2, 2: 3, 3: 1}
    new = splice_in(loop, 2, 9)
    assert new == {1: 2, 2: 9, 9: 3, 3: 1} and is_single_loop(new)
    out, santa = splice_out(new, 9)
    assert santa == 2 and out == loop


def test_swap_candidates_skip_bought_and_excluded():
    loop = {1: 2, 2: 3, 3: 4, 4: 1}
    assert swap_candidates(loop, 9, bought={1}) == [2, 3, 4]
    # 9 and 4 never match: 3 can't hand 4 over, and 4 can't buy for 9
    assert swap_candidates(loop, 9, bought=set(), exclusions=[(9, 4)]) == [1, 2]


def test_leaving_keeps_never_match_rules_by_moving_one_person():
    from secret_santa.draw import splice_out_keeping_rules
    loop = {0: 1, 1: 2, 2: 3, 3: 4, 4: 0}  # 1 leaves: 0 would take 2, but 0 and 2 are a couple
    for seed in range(30):
        new, changed = splice_out_keeping_rules(loop, 1, [(0, 2)], rng=random.Random(seed))
        assert is_single_loop(new) and set(new) == {0, 2, 3, 4}
        assert new[0] != 2 and new[2] != 0
        assert changed[0] == 0 and len(changed) == 3
        assert all(new[g] == loop[g] for g in new if g not in changed)


def test_leaving_never_moves_someone_who_has_bought():
    from secret_santa.draw import splice_out_keeping_rules
    loop = {0: 1, 1: 2, 2: 3, 3: 4, 4: 0}
    assert splice_out_keeping_rules(loop, 1, [(0, 2)], bought={2, 3, 4}) is None
    # 2 has bought, so 3 can't be moved (that would change 2's recipient); 4 can.
    new, changed = splice_out_keeping_rules(loop, 1, [(0, 2)], bought={2})
    assert changed == [0, 4, 3] and new == {0: 4, 4: 2, 2: 3, 3: 0}
