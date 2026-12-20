"""Strategy regressions validated against the authoritative game rules."""
import copy
import pytest
from handandfoot_server import bots, engine
from handandfoot_server.rules import meld_details
from test_engine import book, chosen, fresh, rig, take


def view(game, seat=0):
    return engine.project(game, str(seat)) | {"viewerId": str(seat)}


def pile(game, rank, count, *, dirty=False, kind="set", suit=None, team=0):
    ids = take(game, rank, count, suit) if kind == "set" else [take(game, r, suit=suit)[0] for r in rank]
    if dirty:
        ids += take(game, "Joker")
    details = meld_details([game["cards"][i] for i in ids], kind)
    meld = {"id": engine.uid(), "creator": str(team), "kind": kind, "cardIds": ids, **details}
    game["sides"][team]["melds"].append(meld)
    return meld


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_play_into_the_foot_without_wasting_the_turn(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    game["players"][0]["hand"] = take(game, "K", 3)
    foot = take(game, "4", 11)
    game["players"][0]["foot"] = foot
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == foot
    assert result["players"][0]["inFoot"] and result["actor"] == 0


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_can_open_using_multiple_melds_then_must_draw(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["score"] = 3001
    game["discard"] = take(game, "A")
    game["players"][0]["hand"] = take(game, "A", 2) + take(game, "K", 3) + take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    assert sum(game["cards"][i]["value"] for group in command["groups"] for i in group["cardIds"]) == 90
    result = engine.apply(game, 0, command)
    assert result["pickupDrawPending"] and result["sides"][0]["opened"]
    followup = bots.decide(view(result), difficulty)
    assert followup == {"type": "draw"}
    drawn = engine.apply(result, 0, followup)
    assert len(drawn["stock"]) == len(game["stock"]) - 1


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_discard_cannot_be_the_seventh_card_even_with_other_cards_in_the_draft(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    pile(game, "A", 6)
    game["players"][0]["hand"] = take(game, "A") + take(game, "4")
    game["discard"] = take(game, "A")
    game["phase"] = "draw"
    assert bots.decide(view(game), difficulty) == {"type": "draw"}


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("suit", ["hearts", "clubs"])
def test_threes_are_never_picked_up(difficulty, suit):
    game = rig()
    game["phase"] = "draw"
    game["discard"] = take(game, "3", suit=suit)
    game["players"][0]["hand"] = take(game, "K", 3)
    assert bots.decide(view(game), difficulty) == {"type": "draw"}


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("wild", ["2", "Joker"])
def test_bots_pick_up_a_useful_discarded_wild_even_with_another_wild_in_hand(difficulty, wild):
    game = rig()
    game["phase"] = "draw"
    game["discard"] = take(game, wild)
    game["players"][0]["hand"] = take(game, "A", 2) + take(game, wild) + take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["pickupDrawPending"]
    assert result["sides"][0]["opened"]


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("in_foot", [False, True])
def test_bots_replace_a_lone_red_three_instead_of_discarding_it(difficulty, in_foot):
    game = rig()
    game["sides"][0]["opened"] = True
    game["players"][0]["inFoot"] = in_foot
    book(game, "A")
    book(game, "K", dirty=True)
    red = take(game, "3", suit="hearts")[0]
    game["players"][0]["hand"] = [red]
    command = bots.decide(view(game), difficulty)
    assert command == {"type": "red_three", "cardId": red, "expose": False}
    result = engine.apply(game, 0, command)
    assert result["phase"] == "play"


def test_easy_draws_even_when_a_useful_discard_is_available():
    game = rig()
    game["phase"] = "draw"
    game["discard"] = take(game, "A")
    game["players"][0]["hand"] = take(game, "A", 2) + take(game, "4")
    assert bots.decide(view(game), "easy") == {"type": "draw"}


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("has_books", [False, True])
def test_red_qualification_counts_only_reds_that_can_legally_be_exposed(difficulty, has_books):
    game = rig()
    game["sides"][0]["opened"] = True
    game["players"][0]["inFoot"] = True
    if has_books:
        book(game, "A")
        book(game, "K", dirty=True)
    game["players"][0]["hand"] = take(game, "3", 3, "hearts")
    if not has_books:
        game["players"][0]["hand"] += take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "red_three" and command["expose"] is False
    engine.apply(game, 0, command)


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_new_clean_and_dirty_books_allow_one_final_discard_in_the_same_plan(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    game["players"][0]["inFoot"] = True
    tail = take(game, "4")
    game["players"][0]["hand"] = take(game, "A", 7) + take(game, "K", 4) + take(game, "Joker", 3) + tail
    result = engine.apply(game, 0, bots.decide(view(game), difficulty))
    assert result["players"][0]["hand"] == tail
    assert engine.can_go_out(result, result["players"][0])
    result = engine.apply(result, 0, bots.decide(view(result), difficulty))
    assert result["phase"] == "scoring"


def test_hard_preserves_a_six_card_clean_prospect_until_the_round_is_urgent():
    game = rig()
    game["sides"][0]["opened"] = True
    target = pile(game, "A", 6)
    game["players"][0]["hand"] = take(game, "Joker") + take(game, "4")
    assert bots.decide(view(game), "hard")["type"] == "discard"
    # Public stock exhaustion changes the choice: bank the bonus now.
    public = view(game)
    public["stockCount"] = 2
    command = bots.decide(public, "hard")
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    assert result["sides"][0]["melds"][0]["id"] == target["id"]
    assert result["sides"][0]["melds"][0]["complete"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_wilds_can_be_played_on_a_completed_dirty_book_to_go_out(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "A")
    pile(game, "K", 6, dirty=True)
    game["players"][0]["inFoot"] = True
    tail = take(game, "4")
    game["players"][0]["hand"] = take(game, "Joker") + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == tail


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("rank", ["2", "Joker"])
def test_wilds_are_saved_instead_of_added_to_a_closed_dirty_book(difficulty, rank):
    game = rig()
    game["sides"][0]["opened"] = True
    closed = pile(game, "A", 6, dirty=True)
    wild = take(game, rank)
    game["players"][0]["hand"] = wild + take(game, "4") + take(game, "5") + take(game, "6")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "discard" and command["cardId"] not in wild
    result = engine.apply(game, 0, command)
    assert set(wild).issubset(result["players"][0]["hand"])
    assert set(result["sides"][0]["melds"][0]["cardIds"]) == set(closed["cardIds"])


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("rank", ["2", "Joker"])
@pytest.mark.parametrize("existing", [False, True])
def test_wilds_help_new_or_unfinished_books_before_closed_books(difficulty, rank, existing):
    game = rig()
    game["sides"][0]["opened"] = True
    closed = pile(game, "A", 6, dirty=True)
    if existing:
        target = pile(game, "K", 5, dirty=True)
        naturals = []
    else:
        target = None
        naturals = take(game, "K", 2)
    wild = take(game, rank)
    game["players"][0]["hand"] = naturals + wild + take(game, "4") + take(game, "5")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    assert set(result["sides"][0]["melds"][0]["cardIds"]) == set(closed["cardIds"])
    used = next(m for m in result["sides"][0]["melds"] if m["rank"] == "K")
    assert set(wild).issubset(used["cardIds"])
    if target:
        assert used["id"] == target["id"] and used["complete"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("discard_into_foot", [False, True])
def test_closed_dirty_books_may_take_wilds_to_reach_the_foot(difficulty, discard_into_foot):
    game = rig()
    game["sides"][0]["opened"] = True
    pile(game, "A", 6, dirty=True)
    foot = take(game, "8", 11)
    game["players"][0]["foot"] = foot
    tail = take(game, "4") if discard_into_foot else []
    game["players"][0]["hand"] = take(game, "Joker") + tail
    result = engine.apply(game, 0, bots.decide(view(game), difficulty))
    if tail:
        assert result["players"][0]["hand"] == tail
        result = engine.apply(result, 0, bots.decide(view(result), difficulty))
        assert result["actor"] != 0
    else:
        assert result["actor"] == 0
    assert result["players"][0]["inFoot"] and result["players"][0]["hand"] == foot


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("threat", ["stock", "opponent"])
def test_wilds_may_reduce_debt_on_closed_books_when_the_round_is_ending(difficulty, threat):
    game = rig()
    game["sides"][0]["opened"] = True
    pile(game, "Q", 6, dirty=True)
    wild = take(game, "Joker")
    game["players"][0]["hand"] = wild + take(game, "4") + take(game, "5") + take(game, "6")
    if threat == "stock":
        game["discard"] = game["stock"][:-2]
        game["stock"] = game["stock"][-2:]
    else:
        book(game, "A", team=1)
        book(game, "K", team=1, dirty=True)
        game["players"][1].update(inFoot=True, hand=take(game, "8"))
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    assert set(wild).issubset(result["sides"][0]["melds"][0]["cardIds"])


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_existing_natural_run_can_be_extended_at_both_ends(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    pile(game, ["5", "6", "7", "8", "9"], 5, kind="run", suit="hearts")
    game["players"][0]["hand"] = take(game, "4", suit="hearts") + take(game, "10", suit="hearts") + take(game, "K")
    command = bots.decide(view(game), difficulty)
    result = engine.apply(game, 0, command)
    assert result["sides"][0]["melds"][0]["complete"]
    assert result["sides"][0]["melds"][0]["bonus"] == 1300


def test_hard_avoids_feeding_the_next_opponents_visible_pile():
    game = rig()
    game["sides"][0]["opened"] = game["sides"][1]["opened"] = True
    pile(game, "K", 5, team=1)
    king, four = take(game, "K"), take(game, "4")
    game["players"][0]["hand"] = king + four
    assert bots.decide(view(game), "medium")["cardId"] == king[0]
    assert bots.decide(view(game), "hard")["cardId"] == four[0]
    engine.apply(game, 0, bots.decide(view(game), "hard"))


def test_hard_sheds_high_debt_when_an_opponent_can_go_out():
    game = rig()
    book(game, "A", team=1)
    book(game, "K", team=1, dirty=True)
    game["sides"][1]["opened"] = True
    game["players"][1].update(hand=take(game, "4"), inFoot=True)
    joker = take(game, "Joker")
    game["players"][0]["hand"] = joker + take(game, "5")
    assert bots.decide(view(game), "hard")["cardId"] == joker[0]


@pytest.mark.parametrize("hand_queens", [0, 1])
def test_hard_picks_up_discard_to_advance_or_complete_needed_clean_book(hand_queens):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "9", dirty=True)
    target = pile(game, "Q", 5)
    game["discard"] = take(game, "Q")
    game["players"][0]["hand"] = take(game, "Q", hand_queens) + take(game, "5") + take(game, "7")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == target["id"])
    assert len(updated["cardIds"]) == 6 + hand_queens
    assert not updated["dirty"]
    assert updated["complete"] == bool(hand_queens)


@pytest.mark.parametrize("wild", ["2", "Joker"])
def test_hard_picks_up_discarded_wild_for_dirty_pile_without_ruining_clean_prospect(wild):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    pile(game, "Q", 5)
    game["discard"] = take(game, wild)
    game["players"][0]["hand"] = take(game, "5") + take(game, "7")
    assert bots.decide(view(game), "hard") == {"type": "draw"}

    dirty_target = pile(game, "6", 3, dirty=True)
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == dirty_target["id"])
    assert len(updated["cardIds"]) == 5


@pytest.mark.parametrize("rank", ["4", "9"])
def test_hard_picks_up_playable_discard_on_completed_book_to_reach_foot_or_go_out(rank):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, rank)
    game["discard"] = take(game, rank)
    game["players"][0]["hand"] = take(game, "5") + take(game, "7")
    # Still in hand: take the playable discard to avoid hand bloat on the way to the foot.
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert len(result["sides"][0]["melds"][0]["cardIds"]) == 8

    # In foot without both required books: draw from the stack instead of padding a closed book.
    game["players"][0]["inFoot"] = True
    assert bots.decide(view(game), "hard") == {"type": "draw"}

    # Urgent round end still banks the guaranteed points.
    public = view(game)
    public["stockCount"] = 2
    assert bots.decide(public, "hard")["type"] == "pickup"

    # Once both clean and dirty books are complete in the foot, pick up again to avoid hand bloat.
    book(game, "K", dirty=True)
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    engine.apply(game, 0, command)


def test_hard_weighs_catchup_draw_against_small_discard_pickup():
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    game["sides"][1]["score"] = 6000
    pile(game, "4", 2, dirty=True)
    game["discard"] = take(game, "4")
    game["players"][0]["hand"] = take(game, "5") + take(game, "7")
    assert view(game)["drawCount"] == 3
    assert bots.decide(view(game), "hard") == {"type": "draw"}

    pile(game, "Q", 5)
    game["discard"].extend(take(game, "Q"))
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    engine.apply(game, 0, command)


@pytest.mark.parametrize("in_foot", [False, True])
def test_hard_picks_up_to_clear_hand_into_foot_or_go_out(in_foot):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "9", dirty=True)
    game["players"][0]["inFoot"] = in_foot
    game["players"][0]["hand"] = take(game, "Q")
    game["discard"] = take(game, "Q")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]


def test_choose_pile_takes_visible_red_three_into_hand_instead_of_trapping_in_foot():
    game = fresh()
    public = view(game, 0)
    public["footPreview"] = [
        [
            {"id": "r3", "rank": "3", "suit": "hearts", "value": -300, "wild": False, "redThree": True},
            {"id": "c4", "rank": "4", "suit": "clubs", "value": 5, "wild": False, "redThree": False},
        ],
        [
            {"id": "c5", "rank": "5", "suit": "clubs", "value": 5, "wild": False, "redThree": False},
            {"id": "c6", "rank": "6", "suit": "clubs", "value": 5, "wild": False, "redThree": False},
        ],
    ]
    assert bots.choose_pile(public) == {"type": "choose", "pile": 0}


def test_hard_keeps_pair_of_aces_over_singleton_or_two_card_flush_stub():
    game = rig()
    aces = take(game, "A", 2)
    four = take(game, "4", 1, "spades")
    game["players"][0]["hand"] = aces + four
    assert bots.decide(view(game), "hard")["cardId"] == four[0]

    five = take(game, "5", 1, "spades")
    game["players"][0]["hand"] = four + five + aces
    assert bots.decide(view(game), "hard")["cardId"] in (four[0], five[0])


def test_hard_avoids_feeding_next_opponents_ace_pile_or_completed_book():
    game = rig()
    game["sides"][0]["opened"] = game["sides"][1]["opened"] = True
    pile(game, "A", 5, team=1)
    ace, four = take(game, "A"), take(game, "4")
    game["players"][0]["hand"] = ace + four
    assert bots.decide(view(game), "hard")["cardId"] == four[0]

    game = rig()
    game["sides"][0]["opened"] = game["sides"][1]["opened"] = True
    book(game, "K", team=1)
    king, four = take(game, "K"), take(game, "4")
    game["players"][0]["hand"] = king + four
    assert bots.decide(view(game), "hard")["cardId"] == four[0]


@pytest.mark.parametrize("wild", ["2", "Joker"])
def test_hard_picks_up_discarded_wild_onto_completed_dirty_book(wild):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    target = pile(game, "9", 6, dirty=True)
    game["discard"] = take(game, wild)
    game["players"][0]["hand"] = take(game, "5") + take(game, "7")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == target["id"])
    assert len(updated["cardIds"]) == 8


def test_hard_completes_needed_dirty_book_when_another_clean_prospect_remains():
    game = rig()
    game["sides"][0]["opened"] = True
    pile(game, "Q", 5)
    pile(game, "K", 5)
    game["players"][0]["hand"] = take(game, "Joker") + take(game, "2") + take(game, "4")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    assert any(m["complete"] and m["dirty"] for m in result["sides"][0]["melds"])
    assert any(not m["dirty"] and len(m["cardIds"]) == 5 for m in result["sides"][0]["melds"])


def test_hard_sheds_debt_when_partner_is_about_to_go_out():
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "A", team=0)
    book(game, "K", team=0, dirty=True)
    game["players"][3].update(hand=take(game, "4"), inFoot=True)
    joker = take(game, "Joker")
    game["players"][0]["hand"] = joker + take(game, "5")
    assert bots.decide(view(game), "hard")["cardId"] == joker[0]


def test_hard_never_discards_a_two_over_non_wilds_even_with_large_hand_or_urgent_table():
    # Large unmelded hand where every non-wild has heavy pair/opponent penalties.
    game = rig()
    game["sides"][0]["score"] = 6000
    game["sides"][1]["opened"] = True
    for rank in ("4", "5", "6", "7"):
        pile(game, rank, 5, team=1)
    two = take(game, "2")
    game["players"][0]["hand"] = two + take(game, "4", 4) + take(game, "5", 4) + take(game, "6", 4) + take(game, "7", 4)
    cmd = bots.decide(view(game), "hard")
    assert cmd["type"] == "discard" and cmd["cardId"] != two[0]

    # Urgent table (opponent at 2 cards in foot, not yet 1-card imminent): keep both 2 and Joker.
    game = rig()
    game["sides"][1]["opened"] = True
    book(game, "A", team=1)
    book(game, "K", team=1, dirty=True)
    game["players"][1].update(hand=take(game, "4", 2), inFoot=True)
    two, joker, five = take(game, "2"), take(game, "Joker"), take(game, "5")
    game["players"][0]["hand"] = two + joker + five
    assert bots.decide(view(game), "hard")["cardId"] == five[0]

    # Even with an opponent at 1 card in foot (imminent end), keep a 2 over a non-wild.
    game["players"][1]["hand"] = take(game, "4", 1)
    game["players"][0]["hand"] = two + five
    assert bots.decide(view(game), "hard")["cardId"] == five[0]


def test_hard_avoids_feeding_joker_or_high_card_to_urgent_or_imminent_opponent():
    # Imminent end: next opponent has 1 card in foot AND an open pile that can pick up a Joker.
    game = rig()
    game["sides"][1]["opened"] = True
    book(game, "A", team=1)
    book(game, "K", team=1, dirty=True)
    pile(game, "Q", 4, team=1)
    game["players"][1].update(hand=take(game, "4"), inFoot=True)
    joker, five = take(game, "Joker"), take(game, "5")
    game["players"][0]["hand"] = joker + five
    assert bots.decide(view(game), "hard")["cardId"] == five[0]

    # Imminent end: next opponent has a 5-natural/2-wild dirty book that can legally accept a Joker.
    game = rig()
    game["sides"][1]["opened"] = True
    book(game, "A", team=1)
    pile(game, "K", 6, dirty=True, team=1)
    game["players"][1].update(hand=take(game, "4"), inFoot=True)
    joker, five = take(game, "Joker"), take(game, "5")
    game["players"][0]["hand"] = joker + five
    assert bots.decide(view(game), "hard")["cardId"] == five[0]

    # Urgent end: next opponent has 2 cards in foot AND a visible Ace book; discard safe 4 over Ace.
    game = rig()
    game["sides"][1]["opened"] = True
    book(game, "A", team=1)
    book(game, "K", team=1, dirty=True)
    game["players"][1].update(hand=take(game, "4", 2), inFoot=True)
    ace, four = take(game, "A"), take(game, "4")
    game["players"][0]["hand"] = ace + four
    assert bots.decide(view(game), "hard")["cardId"] == four[0]


def test_hard_pickup_does_not_award_foot_preserve_bonus_on_hand_emptying_pickup():
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    game["sides"][1]["score"] = 6000
    book(game, "4")
    game["players"][0]["inFoot"] = False
    game["players"][0]["hand"] = take(game, "4")
    game["discard"] = take(game, "4")
    assert view(game)["drawCount"] == 3
    assert bots.decide(view(game), "hard") == {"type": "draw"}


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_all_levels_are_deterministic_private_and_do_not_mutate_the_view(difficulty):
    game = chosen(fresh())
    seat = game["actor"]
    public = view(game, seat)
    before = copy.deepcopy(public)
    command = bots.decide(public, difficulty)
    assert public == before
    other = copy.deepcopy(game)
    other["stock"].reverse()
    for p in other["players"]:
        if p["id"] != str(seat):
            p["hand"].reverse()
        p["foot"][1:] = reversed(p["foot"][1:])
    assert command == bots.decide(view(other, seat), difficulty)
    engine.apply(game, seat, command)


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("count,mode", [(n, "individual") for n in range(2, 7)] + [(4, "partnership"), (6, "partnership")])
def test_every_difficulty_completes_legal_seeded_rounds(difficulty, count, mode):
    game = fresh(count, mode, seed=17)
    for _ in range(2500):
        if game["phase"] == "scoring":
            engine.assert_conservation(game)
            return
        seat = next(i for i, p in enumerate(game["players"]) if not p["chosen"]) if game["phase"] == "choose" else game["actor"]
        game = engine.apply(game, seat, bots.decide(view(game, seat), difficulty))
    pytest.fail("Round did not terminate")
