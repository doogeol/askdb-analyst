"""The dashboard grid engine (design-dash-grid §2, §8): hand-made cases, settle step by step, seeded fuzz."""
import copy
import random

import pytest

from askdb import dash_fs, dash_layout as L

HARD = {"minW": 2, "minH": 2, "maxW": 12, "maxH": 24}


def card(i, w=6, h=3):
    return {"id": i, "w": w, "h": h}


def rects(items):
    return {i: list(r) for i, r in items.items()}


def test_overlaps_and_reading_order_and_valid():
    assert L.overlaps([0, 0, 4, 2], [3, 1, 4, 2]) and not L.overlaps([0, 0, 4, 2], [4, 0, 4, 2])
    assert not L.overlaps([0, 0, 4, 2], [0, 2, 4, 2])
    assert L.reading_order({"b": [0, 0, 2, 2], "a": [0, 0, 2, 2], "c": [0, 2, 2, 2], "d": [4, 0, 2, 2]}) == ["a", "b", "d", "c"]
    assert L.reading_order({"b": [0, 0, 2, 2], "a": [2, 0, 2, 2], "c": [0, 2, 2, 2]}) == ["b", "a", "c"]
    assert L.valid({"a": [0, 0, 6, 2], "b": [6, 0, 6, 24]})
    assert not L.valid({"a": [0, 0, 6, 2], "b": [5, 1, 6, 2]})  # overlap
    for bad in ([0, 0, 1, 2], [0, 0, 2, 1], [0, 0, 13, 2], [11, 0, 2, 2], [-1, 0, 2, 2], [0, -1, 2, 2], [0, 0, 2, 25],
                [0, 999, 2, 2]):
        assert not L.valid({"a": bad})
    assert L.valid({"a": [10, 998, 2, 2]})


def test_the_legacy_tables():
    assert [L.legacy_w(w) for w in range(2, 13)] == [3, 3, 4, 6, 6, 8, 8, 8, 12, 12, 12]
    assert [L.legacy_h(h) for h in (2, 3, 4, 5, 6, 11, 12, 13, 24)] == [1, 2, 2, 3, 3, 6, 6, 6, 6]
    assert [L.fit_rows(p) for p in (0, 40, 41, 96, 208)] == [1, 1, 2, 2, 4]
    assert L.fit_rows(96) == 2 and 2 * 56 - 16 == 96  # n rows are 56n - 16 px


def test_flow_pack_is_css_grid_sparse_row_flow():
    # a tall card beside short ones
    packed = L.flow_pack(list("abcd"), {"a": [6, 1], "b": [6, 3], "c": [6, 1], "d": [12, 1]})
    assert packed == {"a": [0, 0, 6, 1], "b": [6, 0, 6, 3], "c": [0, 1, 6, 1], "d": [0, 3, 12, 1]}
    # a 12 after a 3, and the cursor never goes back to the hole beside the first card
    packed = L.flow_pack(list("abc"), {"a": [3, 1], "b": [12, 1], "c": [3, 1]})
    assert packed == {"a": [0, 0, 3, 1], "b": [0, 1, 12, 1], "c": [0, 2, 3, 1]}
    # widths that wrap; w is cut to 12
    packed = L.flow_pack(list("abc"), {"a": [8, 2], "b": [8, 2], "c": [20, 1]})
    assert packed == {"a": [0, 0, 8, 2], "b": [0, 2, 8, 2], "c": [0, 4, 12, 1]}
    assert L.flow_pack([], {}) == {}


def test_first_free_goes_into_a_hole_else_to_the_bottom():
    items = {"a": [0, 0, 6, 2], "b": [6, 0, 6, 4]}
    assert L.first_free(items, 6, 2) == [0, 2]
    assert L.first_free(items, 3, 2) == [0, 2]
    assert L.first_free({"a": [0, 0, 12, 2]}, 12, 2) == [0, 2]
    assert L.first_free({}, 12, 5) == [0, 0]
    assert L.first_free({"a": [3, 0, 6, 2]}, 3, 2) == [0, 0]
    assert items == {"a": [0, 0, 6, 2], "b": [6, 0, 6, 4]}


def test_sweep_has_three_modes():
    items = {"a": [0, 0, 6, 2], "b": [0, 1, 6, 2]}
    assert L.sweep(items, None, False) == {"a": [0, 0, 6, 2], "b": [0, 2, 6, 2]}
    assert L.sweep(items, "b", False) == {"a": [0, 0, 6, 2], "b": [0, 2, 6, 2]}  # a's top is above b's: b goes under
    tie = {"a": [0, 0, 6, 2], "b": [0, 0, 6, 2]}
    assert L.sweep(tie, None, False) == {"a": [0, 0, 6, 2], "b": [0, 2, 6, 2]}
    assert L.sweep(tie, "b", False) == {"a": [0, 2, 6, 2], "b": [0, 0, 6, 2]}  # first wins a tie
    assert L.sweep(items, "b", True) == {"a": [0, 3, 6, 2], "b": [0, 1, 6, 2]}  # pinned: it never moves
    assert items == {"a": [0, 0, 6, 2], "b": [0, 1, 6, 2]}
    chain = {"a": [0, 0, 6, 4], "b": [0, 1, 6, 2], "c": [0, 2, 6, 2]}
    assert L.sweep(chain, None, False) == {"a": [0, 0, 6, 4], "b": [0, 4, 6, 2], "c": [0, 6, 6, 2]}


def test_compact_moves_up_only():
    items = {"a": [0, 0, 6, 2], "b": [0, 5, 6, 2], "c": [6, 7, 6, 2], "d": [3, 9, 6, 2]}
    assert L.compact(items) == {"a": [0, 0, 6, 2], "b": [0, 2, 6, 2], "c": [6, 0, 6, 2], "d": [3, 4, 6, 2]}
    assert L.compact({}) == {}
    assert items["b"] == [0, 5, 6, 2]


def test_move_to_clamps_and_sweeps():
    items = {"a": [0, 0, 6, 2], "b": [6, 0, 6, 2], "c": [0, 2, 12, 2]}
    moved = L.move_to(items, "a", 99, -5, False)  # clamped to the right edge and the top; a wins the tie with b
    assert moved == {"a": [6, 0, 6, 2], "b": [6, 2, 6, 2], "c": [0, 4, 12, 2]}
    far = L.move_to({"a": [0, 0, 4, 3]}, "a", 0, 5000, False)
    assert far["a"] == [0, 997, 4, 3]
    assert L.move_to({"a": [0, 5, 4, 3]}, "a", 0, 5, True)["a"] == [0, 0, 4, 3]  # the moved card compacts too
    assert items["a"] == [0, 0, 6, 2]


def test_resize_each_handle_at_both_clamps():
    items = {"a": [4, 4, 4, 4]}
    cases = {"e": ((100, 0), (-100, 0), [4, 4, 8, 4], [4, 4, 2, 4]),
             "w": ((-100, 0), (100, 0), [0, 4, 8, 4], [6, 4, 2, 4]),
             "s": ((0, 100), (0, -100), [4, 4, 4, 24], [4, 4, 4, 2]),
             "n": ((0, -100), (0, 100), [4, 0, 4, 8], [4, 6, 4, 2])}
    for handle, (grow, shrink, big, small) in cases.items():
        assert L.resize_from(items, "a", handle, *grow, HARD, False)["a"] == big, handle
        assert L.resize_from(items, "a", handle, *shrink, HARD, False)["a"] == small, handle
    assert L.resize_from(items, "a", "ne", 100, -100, HARD, False)["a"] == [4, 0, 8, 8]
    assert L.resize_from(items, "a", "nw", -100, -100, HARD, False)["a"] == [0, 0, 8, 8]
    assert L.resize_from(items, "a", "se", 100, 100, HARD, False)["a"] == [4, 4, 8, 24]
    assert L.resize_from(items, "a", "sw", 100, -100, HARD, False)["a"] == [6, 4, 2, 2]
    kind = {"minW": 3, "minH": 4, "maxW": 6, "maxH": 5}
    assert L.resize_from(items, "a", "se", 100, 100, kind, False)["a"] == [4, 4, 6, 5]
    assert L.resize_from(items, "a", "se", -100, -100, kind, False)["a"] == [4, 4, 3, 4]
    assert items == {"a": [4, 4, 4, 4]}


def test_resize_pins_the_resized_card_and_pushes_the_rest_down():
    items = {"a": [0, 0, 6, 2], "b": [0, 2, 6, 2]}
    out = L.resize_from(items, "a", "s", 0, 2, HARD, False)
    assert out == {"a": [0, 0, 6, 4], "b": [0, 4, 6, 2]}
    assert L.resize_from(out, "a", "s", 0, -2, HARD, True) == {"a": [0, 0, 6, 2], "b": [0, 2, 6, 2]}


def test_auto_arrange_flows_then_compacts():
    sizes = {"a": [6, 4], "b": [6, 2], "c": [12, 2]}
    flowed = L.auto_arrange({}, list("abc"), sizes, False)
    assert flowed == {"a": [0, 0, 6, 4], "b": [6, 0, 6, 2], "c": [0, 4, 12, 2]}
    # the cursor never goes back: b lands under c, and nothing above it is free to compact into
    assert L.auto_arrange({}, list("acb"), sizes, False) == {"a": [0, 0, 6, 4], "c": [0, 4, 12, 2], "b": [0, 6, 6, 2]}
    holes = L.auto_arrange({}, list("abc"), {"a": [6, 4], "b": [6, 2], "c": [6, 2]}, True)
    assert holes == {"a": [0, 0, 6, 4], "b": [6, 0, 6, 2], "c": [6, 2, 6, 2]}


# --- settle, step by step --------------------------------------------------------------------------------------

def block(items, compact=True, **extra):
    return {"version": 1, "cols": 12, "compact": compact, "items": items} | extra


def test_settle_step_0_the_block_is_usable_or_it_is_absent():
    cards = [card("a", 6, 2), card("b", 6, 2)]
    kept = {"a": [0, 0, 6, 4], "b": [6, 0, 6, 4]}
    assert L.settle(cards, block(kept))["items"] == kept
    for junk in (None, 5, "x", [], {}, {"items": kept}, block(kept, version=True),
                 block(kept, version=2), block(kept, cols=6), block(kept, cols=12.5),
                 {"version": 1, "cols": 12, "items": [1]}):
        out = L.settle(cards, junk)
        assert out["compact"] is False and out["changed"] and out["items"] == {"a": [0, 0, 6, 4], "b": [6, 0, 6, 4]}
    assert L.settle(cards, {"version": 1, "cols": 12, "items": kept})["compact"] is True  # no key: true
    assert L.settle(cards, block(kept, compact="yes"))["compact"] is True
    assert L.settle(cards, block(kept, compact=False))["compact"] is False


def test_settle_step_0_drops_entries_that_are_not_rects():
    cards = [card("a", 6, 2), card("b", 6, 2), card("c", 6, 2)]
    junk = {"a": [0, 0, 6, 4], "b": [0, 0, 6.0, 4], "c": [True, 0, 6, 4]}
    out = L.settle(cards, block(junk))
    assert out["items"]["a"] == [0, 0, 6, 4] and out["changed"]
    for bad in ([0, 0, 6], [0, 0, 6, 4, 1], [-1, 0, 6, 4], [0, 0, 0, 4], [8, 0, 6, 4], [0, -1, 6, 4], [0, 0, 6, 0],
                [0, 998, 6, 4], "ab", None, {}):
        out = L.settle([card("a", 6, 2)], block({"a": bad}))
        assert out["items"] == {"a": [0, 0, 6, 4]}  # no usable entry: the flow of the legacy size


def test_settle_step_1_drops_the_items_of_removed_cards_and_compacts():
    cards = [card("a", 6, 2), card("c", 6, 2)]
    out = L.settle(cards, block({"a": [0, 0, 6, 4], "b": [0, 4, 12, 4], "c": [0, 8, 6, 4]}))
    assert out["changed"] and out["items"] == {"a": [0, 0, 6, 4], "c": [0, 4, 6, 4]}
    out = L.settle(cards, block({"a": [0, 0, 6, 4], "b": [0, 4, 12, 4], "c": [0, 8, 6, 4]}, compact=False))
    assert out["items"] == {"a": [0, 0, 6, 4], "c": [0, 8, 6, 4]}


def test_settle_step_2_no_item_is_the_css_grid_flow_in_doubled_rows_never_compacted():
    cards = [card("a", 6, 1), card("b", 6, 3), card("c", 6, 1), card("d", 12, 1)]
    out = L.settle(cards, None)
    assert out["items"] == {"a": [0, 0, 6, 2], "b": [6, 0, 6, 6], "c": [0, 2, 6, 2], "d": [0, 6, 12, 2]}
    assert out["compact"] is False and out["changed"] and out["order"] == ["a", "b", "c", "d"]
    assert out["legacy"] == {"a": [6, 1], "b": [6, 3], "c": [6, 1], "d": [12, 1]}
    # a card with a bad legacy pair counts as 6 x 3 legacy rows; a usable block with no items keeps its flag
    out = L.settle([card("a", 5, 9), card("b", None, None)], block({}, compact=True))
    assert out["items"] == {"a": [0, 0, 6, 6], "b": [6, 0, 6, 6]} and out["compact"] is True
    assert L.settle([], None)["items"] == {}


def test_settle_step_3_the_old_app_resized_a_card_per_dimension():
    items = {"a": [0, 0, 6, 4], "b": [6, 0, 6, 4]}
    out = L.settle([card("a", 12, 2), card("b", 6, 2)], block(items, compact=False))
    assert out["items"]["a"] == [0, 0, 12, 4] and out["items"]["b"] == [6, 4, 6, 4] and out["changed"]  # then step 7
    out = L.settle([card("a", 6, 5), card("b", 3, 2)], block(items, compact=False))
    assert out["items"]["a"] == [0, 0, 6, 10] and out["items"]["b"] == [6, 0, 3, 4]  # only h / only w taken
    out = L.settle([card("a", 6, 2), card("b", 3, 2)], block({"a": [0, 0, 5, 3], "b": [8, 0, 4, 4]}))
    assert out["items"]["a"] == [0, 0, 5, 3] and out["items"]["b"] == [8, 0, 3, 4]  # equal after legacy: kept; x pulled in
    out = L.settle([card("a", 6, 2), card("b", 12, 2)], block({"a": [0, 0, 5, 3], "b": [8, 0, 4, 4]}))
    assert out["items"]["b"][0] + out["items"]["b"][2] <= 12
    # the unknown type: a card without a valid pair is not judged
    assert L.settle([card("a", 7, 99)], block({"a": [0, 0, 5, 3]}))["items"] == {"a": [0, 0, 5, 3]}
    # trust skips it
    assert L.settle([card("a", 12, 2)], block({"a": [0, 0, 6, 4]}), trust=True)["items"] == {"a": [0, 0, 6, 4]}


def test_settle_step_4_the_old_app_reordered_everything_flows_again():
    items = {"a": [0, 0, 6, 2], "b": [6, 0, 6, 2], "c": [0, 2, 12, 2]}
    out = L.settle([card("c", 12, 1), card("a", 6, 1), card("b", 6, 1)], block(items))
    assert out["items"] == {"c": [0, 0, 12, 2], "a": [0, 2, 6, 2], "b": [6, 2, 6, 2]} and out["changed"]
    assert out["order"] == ["c", "a", "b"]
    # the same order, no change; a new card in the middle does not count as a reorder
    assert not L.settle([card("a", 6, 1), card("b", 6, 1), card("c", 12, 1)], block(items))["changed"]
    out = L.settle([card("a", 6, 1), card("n", 12, 1), card("b", 6, 1), card("c", 12, 1)], block(items))
    assert out["items"]["a"] == [0, 0, 6, 2] and out["items"]["n"] == [0, 4, 12, 2]
    # trust skips it
    assert L.settle([card("c", 12, 1), card("a", 6, 1), card("b", 6, 1)], block(items), trust=True)["items"] == items


def test_settle_step_5_a_new_card_goes_to_the_first_free_cell_at_its_legacy_size():
    items = {"a": [0, 0, 6, 2], "b": [6, 0, 6, 4]}
    out = L.settle([card("a", 6, 1), card("b", 6, 2), card("n", 6, 2), card("m", 3, 1)], block(items, compact=False))
    assert out["items"]["n"] == [0, 2, 6, 4] and out["items"]["m"] == [6, 4, 3, 2] and out["changed"]
    assert L.settle([card("a", 6, 1), card("b", 6, 2), card("x", None, None)], block(items))["items"]["x"] == [0, 2, 6, 6]


def test_settle_step_6_clamps_into_the_hard_limits():
    out = L.settle([card("a", 3, 1), card("b", 3, 1)], block({"a": [0, 0, 1, 1], "b": [3, 0, 12, 1]}, compact=False))
    assert out["items"]["a"] == [0, 0, 2, 2]  # w 1 -> 2, h 1 -> 2 (then legacy is 3 x 1, as it was)
    assert out["items"]["b"][0] + out["items"]["b"][2] <= 12 and out["changed"]
    out = L.settle([card("a", 12, 6)], block({"a": [0, 0, 12, 30]}, compact=False))
    assert out["items"] == {"a": [0, 0, 12, 24]}
    out = L.settle([card("a", 12, 1)], block({"a": [0, 999, 12, 1]}, compact=False))  # 1 row high: clamped to 2, pulled up
    assert out["items"] == {"a": [0, 998, 12, 2]}
    out = L.settle([card("a", 12, 6)], block({"a": [0, 990, 12, 24]}, compact=False))  # y + h > 1000: not a usable entry
    assert out["items"] == {"a": [0, 0, 12, 12]}


def test_settle_step_7_collisions_sweep_down_then_compaction_when_on():
    cards = [card("a", 6, 2), card("b", 6, 2), card("c", 6, 2)]
    items = {"a": [0, 0, 6, 4], "b": [0, 2, 6, 4], "c": [0, 20, 6, 4]}
    out = L.settle(cards, block(items, compact=False))
    assert out["items"] == {"a": [0, 0, 6, 4], "b": [0, 4, 6, 4], "c": [0, 20, 6, 4]} and out["changed"]
    out = L.settle(cards, block(items, compact=True))
    assert out["items"] == {"a": [0, 0, 6, 4], "b": [0, 4, 6, 4], "c": [0, 8, 6, 4]}


def test_settle_step_8_out_is_ordered_and_a_valid_layout_is_kept_verbatim():
    items = {"a": [0, 0, 5, 3], "b": [5, 0, 7, 2], "c": [0, 7, 2, 2]}
    cards = [card("a", 6, 2), card("b", 8, 1), card("c", 3, 1)]
    out = L.settle(cards, block(items, compact=True))
    assert out["items"] == items and not out["changed"] and out["order"] == ["a", "b", "c"]
    assert out["legacy"] == {"a": [6, 2], "b": [8, 1], "c": [3, 1]}  # c stays at y 7: nothing compacted unless changed
    assert list(out["items"]) == out["order"]
    twice = L.settle(cards, block(out["items"], out["compact"]))
    assert twice["items"] == out["items"] and not twice["changed"]


def test_settle_never_changes_its_input():
    cards, blk = [card("a", 12, 2), card("b", 3, 1)], block({"a": [0, 0, 6, 4], "z": [0, 4, 6, 4]})
    before = copy.deepcopy((cards, blk))
    L.settle(cards, blk)
    assert (cards, blk) == before


# --- seeded fuzz -------------------------------------------------------------------------------------------------

def sizes(rng, n):
    return [[rng.randint(2, 12), rng.randint(2, 24)] for _ in range(n)]


def random_items(rng, n):
    ids = [f"d{k:03d}" for k in range(n)]
    rng.shuffle(ids)
    packed = L.flow_pack(ids, {i: s for i, s in zip(ids, sizes(rng, n))})
    return L.compact(packed) if rng.random() < 0.5 else packed


def junk(rng, ids):
    value = lambda: rng.choice([None, True, False, -3, 0, 1, 7, 13, 1.5, "x", [], {}, 2000])  # noqa: E731
    rect = lambda: [rng.choice([0, 1, 5, 11, 12, 13, -1, 2.0, True, 999, 1001]) for _ in range(rng.choice([3, 4, 4, 4, 5]))]  # noqa: E731
    pool = ids + ["zz1", "zz2"]
    return rng.choice([None, 5, "x", [], {}, {"version": 1}, {"version": 1, "cols": 12, "items": rng.choice([None, [], 4])},
                       {"version": 1, "cols": 12, "compact": value(),
                        "items": {i: (rect() if rng.random() < 0.8 else value()) for i in pool if rng.random() < 0.8}}])


def check_items(items, ids):
    assert sorted(items) == sorted(ids)
    assert L.valid(items), items


def test_fuzz_settle_holds_the_invariants_and_is_idempotent():
    rng = random.Random(20260715)
    for case in range(2000):
        n = rng.randint(1, 24)
        ids = [f"d{k:03d}" for k in range(n)]
        cards = [{"id": i, "w": rng.choice([3, 4, 6, 8, 12, 12, 5, None, 3.0, True]),
                  "h": rng.choice([1, 2, 3, 4, 5, 6, 6, 0, 7, None, "2"])} for i in ids]
        rng.shuffle(cards)
        if case % 3 == 0:
            items = random_items(rng, n)
            blk = block({i: list(items[i]) for i in items}, rng.choice([True, False]))
        else:
            blk = junk(rng, ids)
        before = copy.deepcopy((cards, blk))
        out = L.settle(cards, blk, trust=rng.random() < 0.2)
        assert (cards, blk) == before
        check_items(out["items"], ids)
        assert out["order"] == L.reading_order(out["items"]) and list(out["items"]) == out["order"]
        assert sorted(out["legacy"]) == sorted(ids)
        assert all(L.legacy_w(out["items"][i][2]) == w and L.legacy_h(out["items"][i][3]) == h
                   for i, (w, h) in out["legacy"].items())
        # what it wrote, settled with the cards as the file would now hold them, is the same
        again = [{"id": i, "w": out["legacy"][i][0], "h": out["legacy"][i][1]} for i in out["order"]]
        second = L.settle(again, {"version": 1, "cols": 12, "compact": out["compact"], "items": out["items"]})
        assert second["items"] == out["items"] and not second["changed"] and second["compact"] == out["compact"], case


def test_fuzz_a_valid_layout_sent_by_the_client_is_stored_verbatim():
    rng = random.Random(7)
    for _ in range(300):
        items = random_items(rng, rng.randint(1, 24))
        order = L.reading_order(items)
        cards = [{"id": i, "w": L.legacy_w(items[i][2]), "h": L.legacy_h(items[i][3])} for i in order]
        out = L.settle(cards, block(items, rng.choice([True, False])), trust=True)
        assert out["items"] == items and not out["changed"]


def test_fuzz_moves_resizes_and_arranging_keep_the_layout_valid():
    rng = random.Random(99)
    for _ in range(2000):
        n = rng.randint(1, 24)
        items = random_items(rng, n)
        ids = sorted(items)
        before = copy.deepcopy(items)
        flag = rng.random() < 0.5
        who = rng.choice(ids)
        w0, h0 = items[who][2:]
        moved = L.move_to(items, who, rng.randint(-3, 15), rng.randint(-3, 60), flag)
        check_items(moved, ids)
        assert moved[who][2:] == [w0, h0] and all(moved[i][2:] == items[i][2:] for i in ids)
        limits = {"minW": rng.randint(2, w0), "maxW": rng.randint(w0, 12), "minH": rng.randint(2, h0),
                  "maxH": rng.randint(h0, 24)}
        handle = rng.choice(["n", "s", "e", "w", "ne", "nw", "se", "sw"])
        sized = L.resize_from(items, who, handle, rng.randint(-14, 14), rng.randint(-30, 30), limits, flag)
        check_items(sized, ids)
        x, y, w, h = sized[who]
        assert limits["minW"] <= w <= limits["maxW"] and limits["minH"] <= h <= limits["maxH"]
        assert all(sized[i][2:] == items[i][2:] for i in ids if i != who)
        order = ids[:]
        rng.shuffle(order)
        sz = {i: [rng.randint(2, 14), rng.randint(2, 24)] for i in ids}
        arranged = L.auto_arrange(items, order, sz, flag)
        assert sorted(arranged) == ids and L.valid({i: [r[0], r[1], r[2], r[3]] for i, r in arranged.items()})
        swept = L.sweep(items, rng.choice([None, who]), rng.random() < 0.5)
        check_items(swept, ids)
        assert all(swept[i][1] >= items[i][1] and swept[i][0] == items[i][0] for i in ids)
        assert items == before


def test_the_module_matches_the_dash_fs_defaults():
    # a new card of every kind starts at (w, 2h) of dash_fs.SIZES: that is the size the engine gives a card with no rect
    for kind, (w, h) in dash_fs.SIZES.items():
        out = L.settle([card("a", w, h)], None)
        assert out["items"]["a"][2:] == [w, 2 * h], kind
    assert L.DEFAULT == (6, 6) and L.WIDTHS == dash_fs.WIDTHS


def test_fit_rows_is_integer_arithmetic():
    for px in range(0, 2000, 7):
        assert L.fit_rows(px) == max(1, -(-(px + 16) // 56))
    with pytest.raises(TypeError):
        L.fit_rows(None)
