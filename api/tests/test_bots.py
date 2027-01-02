"""Strategy regressions validated against the authoritative game rules."""
import copy
import pytest
from handandfoot_server import bots, engine, scoring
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
    # Never commit only 2 exposed red threes (-600 debt). When forced (no non-red
    # discard) or on Easy, replace one; Medium/Hard hold all 3 safely by discarding
    # the 4 so next turn's draw lets them expose all 3 for +915.
    assert command["type"] != "red_three" or command["expose"] is False
    if has_books or difficulty == "easy":
        assert command["type"] == "red_three" and command["expose"] is False
    else:
        assert command["type"] == "discard"
        public = view(game)
        public["stockCount"] = 6
        urgent_cmd = bots.decide(public, difficulty)
        assert urgent_cmd["type"] == "red_three" and urgent_cmd["expose"] is False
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
def test_all_levels_preserve_six_card_clean_book_even_in_foot_with_existing_clean_book(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "9", dirty=True)
    target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "Joker") + take(game, "4") + take(game, "5")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "discard"
    result = engine.apply(game, 0, command)
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == target["id"])
    assert len(updated["cardIds"]) == 6 and not updated["dirty"]
    if difficulty == "hard":
        public = view(game)
        public["stockCount"] = 2
        urgent_cmd = bots.decide(public, "hard")
        assert urgent_cmd["type"] == "meld"


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_hold_two_red_threes_when_safe_and_replace_on_foot_entry_or_danger(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    reds = take(game, "3", 2, "hearts")
    game["players"][0]["hand"] = reds + take(game, "4") + take(game, "6") + take(game, "8")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "discard" and command["cardId"] not in reds
    engine.apply(game, 0, command)

    # Down to 1 non-red card in hand (blocking foot entry): replace a red three.
    game = rig()
    game["sides"][0]["opened"] = True
    reds = take(game, "3", 2, "hearts")
    game["players"][0]["hand"] = reds + take(game, "4")
    foot_cmd = bots.decide(view(game), difficulty)
    assert foot_cmd["type"] == "red_three" and foot_cmd["expose"] is False
    engine.apply(game, 0, foot_cmd)

    # Opponent threatening to go out: dump red threes immediately.
    game = rig()
    game["sides"][0]["opened"] = True
    reds = take(game, "3", 2, "hearts")
    game["players"][0]["hand"] = reds + take(game, "4") + take(game, "6") + take(game, "8")
    book(game, "A", team=1)
    book(game, "K", team=1, dirty=True)
    game["players"][1].update(inFoot=True, hand=take(game, "5", 3))
    danger_cmd = bots.decide(view(game), difficulty)
    assert danger_cmd["type"] == "red_three" and danger_cmd["expose"] is False
    engine.apply(game, 0, danger_cmd)


def test_hard_replaces_lone_unexposed_red_three_in_foot_but_holds_second_red():
    game = rig()
    game["sides"][0]["opened"] = True
    game["players"][0]["inFoot"] = True
    red = take(game, "3", 1, "hearts")
    game["players"][0]["hand"] = red + take(game, "4") + take(game, "6") + take(game, "8")
    command = bots.decide(view(game), "hard")
    assert command == {"type": "red_three", "cardId": red[0], "expose": False}
    engine.apply(game, 0, command)

    # With one red three already exposed by the team, holding a second in the foot is worthwhile.
    game = rig()
    game["sides"][0]["opened"] = True
    game["players"][0]["inFoot"] = True
    game["players"][3]["redThrees"] = take(game, "3", 1, "diamonds")
    red = take(game, "3", 1, "hearts")
    game["players"][0]["hand"] = red + take(game, "4") + take(game, "6") + take(game, "8")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "discard" and command["cardId"] not in red
    engine.apply(game, 0, command)


def test_hard_uses_visible_foot_top_red_three_to_qualify_three_reds_when_entering_foot():
    game = rig()
    game["sides"][0]["opened"] = True
    hand_reds = take(game, "3", 2, "hearts")
    foot_red = take(game, "3", 1, "diamonds")
    game["players"][0]["hand"] = hand_reds
    game["players"][0]["foot"] = foot_red + take(game, "4", 4) + take(game, "6", 4) + take(game, "8", 2)
    first = bots.decide(view(game), "hard")
    assert first["type"] == "red_three" and first["expose"] is True
    after_first = engine.apply(game, 0, first)
    assert after_first["players"][0]["inFoot"]
    second = bots.decide(view(after_first), "hard")
    assert second["type"] == "red_three" and second["expose"] is True
    after_second = engine.apply(after_first, 0, second)
    assert len(after_second["players"][0]["redThrees"]) == 3


def test_hard_replaces_red_threes_when_three_are_no_longer_reachable():
    game = rig(count=2, mode="individual")
    game["sides"][0]["opened"] = True
    # 2 players => 3 decks => 6 total red threes; opponent already exposed 4.
    game["players"][1]["redThrees"] = take(game, "3", 3, "hearts") + take(game, "3", 1, "diamonds")
    reds = take(game, "3", 2, "diamonds")
    game["players"][0]["hand"] = reds + take(game, "4") + take(game, "6") + take(game, "8")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "red_three" and command["expose"] is False
    engine.apply(game, 0, command)


def test_hard_saves_twos_instead_of_padding_a_completed_book_of_twos():
    game = rig()
    game["sides"][0]["opened"] = True
    closed_twos = pile(game, "2", 7)
    two = take(game, "2")
    game["players"][0]["hand"] = two + take(game, "4") + take(game, "6") + take(game, "8")
    command = bots.decide(view(game), "hard")
    assert command["type"] == "discard" and command["cardId"] != two[0]
    result = engine.apply(game, 0, command)
    assert set(result["sides"][0]["melds"][0]["cardIds"]) == set(closed_twos["cardIds"])


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_medium_and_hard_keep_high_cards_over_low_cards_before_opening(difficulty):
    game = rig()
    game["sides"][0]["score"] = 3500
    ace, four, seven = take(game, "A"), take(game, "4"), take(game, "7")
    game["players"][0]["hand"] = ace + four + seven
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "discard" and command["cardId"] != ace[0]
    engine.apply(game, 0, command)


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_split_more_than_thirty_staged_meld_groups_across_commands(difficulty):
    game = rig(count=6, mode="partnership")
    game["sides"][0]["opened"] = True
    ranks = ["4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
    hand = []
    # 31 open 6-card clean piles across 11 ranks (max 3 piles per rank = 21 cards <= 28 in 7 decks),
    # alternating suits by rank so no straight flush merges groups below 31.
    for i in range(31):
        rank_idx = i % len(ranks)
        rank = ranks[rank_idx]
        pile(game, rank, 6)
        suit = "clubs" if rank_idx % 2 == 0 else "diamonds"
        hand.extend(take(game, rank, 1, suit))
    hand.extend(take(game, "3", 1, "clubs"))
    game["players"][0]["hand"] = hand

    first = bots.decide(view(game), difficulty)
    assert first["type"] == "meld"
    assert 1 <= len(first["groups"]) <= 30
    after_first = engine.apply(game, 0, first)
    assert after_first["actor"] == 0 and after_first["phase"] == "play"

    second = bots.decide(view(after_first), difficulty)
    assert second["type"] == "meld"
    assert 1 <= len(second["groups"]) <= 30
    after_second = engine.apply(after_first, 0, second)
    assert sum(1 for m in after_second["sides"][0]["melds"] if m["complete"]) == 31


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_open_with_multiple_melds_using_distinct_identical_wilds(difficulty):
    game = rig()
    game["sides"][0]["score"] = 6000
    game["players"][0]["hand"] = take(game, "K", 2) + take(game, "Q", 2) + take(game, "Joker", 2) + take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    assert len(command["groups"]) == 2
    result = engine.apply(game, 0, command)
    assert result["sides"][0]["opened"]
    assert len(result["sides"][0]["melds"]) == 2


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_complete_duplicate_rank_books_with_distinct_same_rank_naturals(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    first_pile = pile(game, "K", 6)
    second_pile = pile(game, "K", 6)
    game["players"][0]["hand"] = take(game, "K", 2) + take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert len(by_id[first_pile["id"]]["cardIds"]) == 7 and by_id[first_pile["id"]]["complete"]
    assert len(by_id[second_pile["id"]]["cardIds"]) == 7 and by_id[second_pile["id"]]["complete"]


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("wild", ["2", "Joker"])
def test_bots_dirty_six_card_clean_pile_when_completing_dirty_book_goes_out_immediately(difficulty, wild):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    tail = take(game, "4")
    game["players"][0]["hand"] = take(game, wild) + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    updated = next(m for m in after_meld["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and updated["dirty"]
    assert after_meld["players"][0]["hand"] == tail
    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("wild", ["2", "Joker"])
def test_bots_dirty_six_card_clean_pile_with_natural_and_wild_to_go_out_immediately(difficulty, wild):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    tail = take(game, "4")
    game["players"][0]["hand"] = take(game, "A") + take(game, wild) + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    updated = next(m for m in after_meld["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and updated["dirty"] and len(updated["cardIds"]) == 8
    assert after_meld["players"][0]["hand"] == tail
    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"

    # When not going out immediately (extra card left in hand), seal A clean instead of dirtying it.
    non_finish = rig()
    non_finish["sides"][0]["opened"] = True
    book(non_finish, "Q")
    clean_target = pile(non_finish, "A", 6)
    non_finish["players"][0]["inFoot"] = True
    non_finish["players"][0]["hand"] = take(non_finish, "A") + take(non_finish, wild) + take(non_finish, "4") + take(non_finish, "5")
    cmd = bots.decide(view(non_finish), difficulty)
    assert cmd["type"] == "meld"
    res = engine.apply(non_finish, 0, cmd)
    sealed = next(m for m in res["sides"][0]["melds"] if m["id"] == clean_target["id"])
    assert sealed["complete"] and not sealed["dirty"] and len(sealed["cardIds"]) == 7


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("pile_size", [4, 5])
@pytest.mark.parametrize("books", [(True, True), (False, False)])
def test_bots_seal_incomplete_clean_pile_clean_instead_of_dumping_wilds(difficulty, pile_size, books):
    has_clean, has_dirty = books
    game = rig()
    game["sides"][0]["opened"] = True
    if has_clean:
        book(game, "Q")
    if has_dirty:
        book(game, "K", dirty=True)
    target = pile(game, "A", pile_size)
    game["players"][0]["inFoot"] = True
    jokers = take(game, "Joker", 2)
    game["players"][0]["hand"] = take(game, "A", 7 - pile_size) + jokers + take(game, "4") + take(game, "5")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and not updated["dirty"] and len(updated["cardIds"]) == 7
    assert set(jokers).issubset(result["players"][0]["hand"])


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("wild", ["2", "Joker"])
def test_bots_seal_five_card_clean_pile_clean_unless_dirtying_goes_out_immediately(difficulty, wild):
    # Not going out (extra card in hand): seal A clean instead of dirtying it for a needed dirty book.
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    target = pile(game, "A", 5)
    game["players"][0]["inFoot"] = True
    wild_card = take(game, wild)
    game["players"][0]["hand"] = take(game, "A", 2) + wild_card + take(game, "4") + take(game, "5")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and not updated["dirty"] and len(updated["cardIds"]) == 7
    assert wild_card[0] in result["players"][0]["hand"]

    # Going out immediately (1 final discard left): dirty A past 7 cards and win the round.
    finish = rig()
    finish["sides"][0]["opened"] = True
    book(finish, "Q")
    finish_target = pile(finish, "A", 5)
    finish["players"][0]["inFoot"] = True
    tail = take(finish, "4")
    finish["players"][0]["hand"] = take(finish, "A", 2) + take(finish, wild) + tail
    finish_cmd = bots.decide(view(finish), difficulty)
    assert finish_cmd["type"] == "meld"
    after_meld = engine.apply(finish, 0, finish_cmd)
    dirtied = next(m for m in after_meld["sides"][0]["melds"] if m["id"] == finish_target["id"])
    assert dirtied["complete"] and dirtied["dirty"] and len(dirtied["cardIds"]) == 8
    assert after_meld["players"][0]["hand"] == tail
    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_completes_six_card_straight_flush_with_hand_card_while_playing_duplicate_discard(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    run_pile = pile(game, ["4", "5", "6", "7", "8", "9"], 6, kind="run", suit="spades")
    set_pile = pile(game, "10", 4)
    tens = take(game, "10", 2, "spades")
    hand_ten, discard_ten = tens[0], tens[1]
    game["players"][0]["hand"] = [hand_ten] + take(game, "K", 2)
    game["discard"] = [discard_ten]
    game["phase"] = "draw"
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[run_pile["id"]]["complete"] and by_id[run_pile["id"]]["bonus"] == 1300
    assert hand_ten in by_id[run_pile["id"]]["cardIds"]
    assert discard_ten in by_id[set_pile["id"]]["cardIds"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_uses_duplicate_discard_on_five_card_run_while_hand_copy_completes_six_card_set(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    run_pile = pile(game, ["5", "6", "7", "8", "9"], 5, kind="run", suit="spades")
    set_pile = pile(game, "10", 6)
    tens = take(game, "10", 2, "spades")
    hand_ten, discard_ten = tens[0], tens[1]
    game["players"][0]["hand"] = [hand_ten] + take(game, "4") + take(game, "5")
    game["discard"] = [discard_ten]
    game["phase"] = "draw"
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert discard_ten in by_id[run_pile["id"]]["cardIds"] and len(by_id[run_pile["id"]]["cardIds"]) == 6
    assert hand_ten in by_id[set_pile["id"]]["cardIds"] and by_id[set_pile["id"]]["complete"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_bots_complete_duplicate_same_suit_open_runs_without_card_mask_collision(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    first_run = pile(game, ["4", "5", "6", "7", "8", "9"], 6, kind="run", suit="spades")
    second_run = pile(game, ["4", "5", "6", "7", "8", "9"], 6, kind="run", suit="spades")
    game["players"][0]["hand"] = take(game, "10", 2, "spades") + take(game, "K")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[first_run["id"]]["complete"] and by_id[first_run["id"]]["bonus"] == 1300
    assert by_id[second_run["id"]]["complete"] and by_id[second_run["id"]]["bonus"] == 1300


def _custom_book(game, rank, naturals, wilds=0, *, wild_rank="2", team=0):
    ids = take(game, rank, naturals) + (take(game, wild_rank, wilds) if wilds else [])
    details = meld_details([game["cards"][i] for i in ids], "set")
    meld = {"id": engine.uid(), "creator": str(team), "kind": "set", "cardIds": ids, **details}
    game["sides"][team]["melds"].append(meld)
    return meld


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize(
    "rank,pile_size,wild",
    [("A", 5, "2"), ("A", 4, "Joker"), ("A", 3, "2"), ("4", 3, "2"), ("2", 5, "Joker")],
)
def test_go_out_in_foot_completes_open_clean_pile_dirty_instead_of_splitting(difficulty, rank, pile_size, wild):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    _custom_book(game, "K", 4, 3)  # Full dirty book with no wild room.
    target = pile(game, rank, pile_size)
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    game["players"][0]["hand"] = take(game, rank, 7 - pile_size) + take(game, wild) + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    assert len(after_meld["sides"][0]["melds"]) == 3
    updated = next(m for m in after_meld["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and updated["dirty"] and len(updated["cardIds"]) == 8
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1100
    assert after_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("pile_size,wild", [(5, "2"), (6, "Joker")])
def test_go_out_in_foot_seals_open_clean_pile_and_dumps_wild_onto_completed_dirty_book(difficulty, pile_size, wild):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    dirty_book = _custom_book(game, "K", 5, 2)  # Completed dirty book with wild room.
    target = pile(game, "A", pile_size)
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    wild_card = take(game, wild)
    game["players"][0]["hand"] = take(game, "A", 7 - pile_size) + wild_card + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[target["id"]]["complete"] and not by_id[target["id"]]["dirty"]
    assert len(by_id[target["id"]]["cardIds"]) == 7
    assert wild_card[0] in by_id[dirty_book["id"]]["cardIds"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1300
    assert after_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_go_out_in_foot_seals_open_clean_pile_and_dumps_two_onto_completed_twos_book(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    twos_book = pile(game, "2", 7)
    _custom_book(game, "K", 4, 3)
    target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    two = take(game, "2")
    game["players"][0]["hand"] = take(game, "A") + two + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[target["id"]]["complete"] and not by_id[target["id"]]["dirty"]
    assert len(by_id[target["id"]]["cardIds"]) == 7
    assert two[0] in by_id[twos_book["id"]]["cardIds"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1300
    assert after_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_go_out_in_foot_extends_open_clean_pile_instead_of_splitting(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    _custom_book(game, "K", 4, 3)  # Full dirty book with no wild room.
    target = pile(game, "A", 5)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "A", 2)
    game["discard"] = take(game, "Joker")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    assert len(result["sides"][0]["melds"]) == 3
    updated = next(m for m in result["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and updated["dirty"] and len(updated["cardIds"]) == 8
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1100


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_go_out_in_foot_seals_open_clean_pile_and_dumps_hand_wild_onto_dirty_book(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    dirty_book = _custom_book(game, "K", 5, 2)
    target = pile(game, "A", 5)
    game["players"][0]["inFoot"] = True
    joker = take(game, "Joker")
    game["players"][0]["hand"] = take(game, "A") + joker
    game["discard"] = take(game, "A")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[target["id"]]["complete"] and not by_id[target["id"]]["dirty"]
    assert len(by_id[target["id"]]["cardIds"]) == 7
    assert joker[0] in by_id[dirty_book["id"]]["cardIds"]
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1300


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_go_out_in_foot_when_pass1_leaves_wild_behind_at_normal_draw(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    dirty_book = _custom_book(game, "K", 5, 2)
    clean_target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    two = take(game, "2")
    discard_k = take(game, "K")
    game["players"][0]["hand"] = take(game, "A") + two
    game["discard"] = discard_k
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[clean_target["id"]]["complete"] and not by_id[clean_target["id"]]["dirty"]
    assert len(by_id[clean_target["id"]]["cardIds"]) == 7
    assert two[0] in by_id[dirty_book["id"]]["cardIds"]
    assert discard_k[0] in by_id[dirty_book["id"]]["cardIds"]
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 800


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_go_out_in_foot_when_pass1_rejects_multi_wild_finish(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    dirty_book = _custom_book(game, "K", 5, 2)
    open_clean = pile(game, "A", 4)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "Joker", 3) + take(game, "Q")
    game["discard"] = take(game, "A")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[open_clean["id"]]["complete"] and by_id[open_clean["id"]]["dirty"]
    assert len(by_id[open_clean["id"]]["cardIds"]) + len(by_id[dirty_book["id"]]["cardIds"]) == 15
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1100


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_go_out_in_foot_at_catchup_draw_count(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    game["sides"][1]["score"] = 6000
    book(game, "Q")
    dirty_book = _custom_book(game, "K", 5, 2)
    book(game, "4")
    game["players"][0]["inFoot"] = True
    two = take(game, "2")
    game["players"][0]["hand"] = two
    game["discard"] = take(game, "4")
    assert view(game)["drawCount"] == 3
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert two[0] in by_id[dirty_book["id"]]["cardIds"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_go_out_in_foot_does_not_strand_wilds_with_full_dirty_book(difficulty):
    # With two 2s and two Jokers available, keep Jx5 clean (+500) by forming a
    # new [2, 2, Joker] set and adding [K, Joker] to the full dirty K book.
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    _custom_book(game, "K", 4, 3)
    open_clean = pile(game, "J", 5)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "J", 2) + take(game, "K") + take(game, "2") + take(game, "Joker", 2)
    game["discard"] = take(game, "2")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[open_clean["id"]]["complete"] and not by_id[open_clean["id"]]["dirty"]
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1300

    # With only one 2 and two Jokers, no new 2s set is legal, so Pass 2 must
    # dirty Jx5 past 7 cards to avoid stranding wilds when going out.
    game2 = rig()
    game2["phase"] = "draw"
    game2["sides"][0]["opened"] = True
    book(game2, "Q")
    _custom_book(game2, "K", 4, 3)
    open_clean2 = pile(game2, "J", 5)
    game2["players"][0]["inFoot"] = True
    game2["players"][0]["hand"] = take(game2, "J", 2) + take(game2, "K") + take(game2, "Joker", 2)
    game2["discard"] = take(game2, "2")
    cmd2 = bots.decide(view(game2), difficulty)
    assert cmd2["type"] == "pickup"
    res2 = engine.apply(game2, 0, cmd2)
    assert res2["players"][0]["hand"] == []
    assert res2["pickupDrawPending"]
    by_id2 = {m["id"]: m for m in res2["sides"][0]["melds"]}
    assert by_id2[open_clean2["id"]]["complete"] and by_id2[open_clean2["id"]]["dirty"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_play_phase_in_foot_checks_finish_pass_even_when_pass1_returns_partial_plan(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    _custom_book(game, "K", 5, 2)
    open_clean = pile(game, "J", 6)
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    game["players"][0]["hand"] = take(game, "7", 2) + take(game, "2", 2) + take(game, "Joker") + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[open_clean["id"]]["complete"] and by_id[open_clean["id"]]["dirty"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1100
    assert after_meld["players"][0]["hand"] == tail
    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_non_go_out_in_foot_still_preserves_open_clean_pile_and_saves_wilds(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    dirty_book = _custom_book(game, "K", 5, 2)
    clean_target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    two = take(game, "2")
    discard_k = take(game, "K")
    game["players"][0]["hand"] = take(game, "A") + two + take(game, "5")
    game["discard"] = discard_k
    v = view(game)
    assert bots._search_plan_details(v, difficulty, pickup=discard_k[0], finish=True)[0] == []
    command = bots.decide(v, difficulty)
    if command["type"] == "pickup":
        result = engine.apply(game, 0, command)
        by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
        assert by_id[clean_target["id"]]["complete"] and not by_id[clean_target["id"]]["dirty"]
        assert two[0] not in by_id[dirty_book["id"]]["cardIds"]
        assert two[0] in result["players"][0]["hand"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_hand_finish_preserves_open_clean_six_book_when_dumping_wild_onto_dirty_book(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    clean_target = pile(game, "A", 6)
    dirty_book = _custom_book(game, "K", 5, 2)
    foot = take(game, "8", 11)
    game["players"][0]["foot"] = foot
    joker = take(game, "Joker")
    game["players"][0]["hand"] = joker
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert not by_id[clean_target["id"]]["dirty"] and len(by_id[clean_target["id"]]["cardIds"]) == 6
    assert joker[0] in by_id[dirty_book["id"]]["cardIds"] and len(by_id[dirty_book["id"]]["cardIds"]) == 8
    assert result["players"][0]["inFoot"] and result["players"][0]["hand"] == foot and result["actor"] == 0


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_hand_finish_preserves_open_clean_six_book_when_dumping_two_onto_twos_book(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    clean_target = pile(game, "A", 6)
    twos_book = pile(game, "2", 7)
    two, tail = take(game, "2"), take(game, "4")
    game["players"][0]["hand"] = two + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert not by_id[clean_target["id"]]["dirty"] and len(by_id[clean_target["id"]]["cardIds"]) == 6
    assert two[0] in by_id[twos_book["id"]]["cardIds"] and len(by_id[twos_book["id"]]["cardIds"]) == 8
    assert result["players"][0]["hand"] == tail


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_hand_finish_preserves_open_clean_six_book_when_dirty_book_has_no_wild_room(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    clean_target = pile(game, "A", 6)
    _custom_book(game, "K", 4, 3)  # Full dirty book with zero wild room.
    joker, tail = take(game, "Joker"), take(game, "4")
    game["players"][0]["hand"] = joker + tail
    command = bots.decide(view(game), difficulty)
    assert command == {"type": "discard", "cardId": tail[0]}
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert not by_id[clean_target["id"]]["dirty"] and len(by_id[clean_target["id"]]["cardIds"]) == 6
    assert result["players"][0]["hand"] == joker


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_hand_finish_preserves_open_clean_five_book_when_dumping_wilds_onto_dirty_book(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    clean_target = pile(game, "A", 5)
    dirty_book = _custom_book(game, "K", 5, 2)
    foot = take(game, "8", 11)
    game["players"][0]["foot"] = foot
    wilds = take(game, "Joker") + take(game, "2")
    game["players"][0]["hand"] = wilds
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert not by_id[clean_target["id"]]["dirty"] and len(by_id[clean_target["id"]]["cardIds"]) == 5
    assert set(wilds).issubset(by_id[dirty_book["id"]]["cardIds"]) and len(by_id[dirty_book["id"]]["cardIds"]) == 9
    assert result["players"][0]["inFoot"] and result["players"][0]["hand"] == foot and result["actor"] == 0


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_play_phase_in_foot_extends_open_dirty_pile_past_seven_to_go_out(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    dirty_open = _custom_book(game, "A", 4, 1)
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    game["players"][0]["hand"] = (
        take(game, "7", 2) + take(game, "2", 2) + take(game, "A", 2) + take(game, "Joker") + tail
    )
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[dirty_open["id"]]["complete"] and by_id[dirty_open["id"]]["dirty"]
    assert len(by_id[dirty_open["id"]]["cardIds"]) == 9
    assert after_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("catchup", [False, True])
def test_pickup_in_foot_extends_open_dirty_pile_past_seven_to_go_out(difficulty, catchup):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    if catchup:
        game["sides"][1]["score"] = 6000
    book(game, "Q")
    book(game, "4")
    dirty_open = _custom_book(game, "A", 4, 1)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "A", 2) + take(game, "Joker")
    game["discard"] = take(game, "4")
    assert view(game)["drawCount"] == (3 if catchup else 2)
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[dirty_open["id"]]["complete"] and by_id[dirty_open["id"]]["dirty"]
    assert len(by_id[dirty_open["id"]]["cardIds"]) == 8


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pickup_in_foot_with_discarded_joker_extends_open_dirty_pile_without_stranding_pair(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    dirty_open = _custom_book(game, "A", 4, 1)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "7", 2) + take(game, "2", 2) + take(game, "A", 2)
    game["discard"] = take(game, "Joker")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[dirty_open["id"]]["complete"] and len(by_id[dirty_open["id"]]["cardIds"]) == 9
    assert any(m["rank"] == "7" and len(m["cardIds"]) == 3 for m in result["sides"][0]["melds"])


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_hand_finish_enters_foot_and_keeps_turn_when_pass1_returns_partial_plan(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    dirty_book = _custom_book(game, "K", 5, 2)
    foot = take(game, "8", 11)
    game["players"][0]["foot"] = foot
    game["players"][0]["hand"] = take(game, "7", 2) + take(game, "2", 2) + take(game, "Joker")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert len(by_id[dirty_book["id"]]["cardIds"]) == 9
    assert any(m["rank"] == "7" and len(m["cardIds"]) == 3 for m in result["sides"][0]["melds"])
    assert result["players"][0]["inFoot"] and result["players"][0]["hand"] == foot and result["actor"] == 0


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_hand_finish_upgrades_discard_foot_entry_to_keep_turn(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    clean_target = pile(game, "A", 6)
    dirty_book = _custom_book(game, "K", 5, 2)
    foot = take(game, "8", 11)
    game["players"][0]["foot"] = foot
    two = take(game, "2")
    game["players"][0]["hand"] = take(game, "A") + two
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[clean_target["id"]]["complete"] and not by_id[clean_target["id"]]["dirty"]
    assert two[0] in by_id[dirty_book["id"]]["cardIds"] and len(by_id[dirty_book["id"]]["cardIds"]) == 8
    assert result["players"][0]["inFoot"] and result["players"][0]["hand"] == foot and result["actor"] == 0


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("wilds", [("2", "Joker"), ("2", "2")])
def test_play_phase_in_foot_extends_six_card_clean_pile_with_multiple_wilds_to_go_out(difficulty, wilds):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    target = pile(game, "A", 6)
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    game["players"][0]["hand"] = take(game, wilds[0]) + take(game, wilds[1]) + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    updated = next(m for m in after_meld["sides"][0]["melds"] if m["id"] == target["id"])
    assert updated["complete"] and updated["dirty"] and len(updated["cardIds"]) == 8
    assert after_meld["players"][0]["hand"] == tail
    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"

    # Non-go-out hand keeps the 6-card clean pile protected.
    non_finish = rig()
    non_finish["sides"][0]["opened"] = True
    book(non_finish, "Q")
    protected = pile(non_finish, "A", 6)
    non_finish["players"][0]["inFoot"] = True
    non_finish["players"][0]["hand"] = take(non_finish, wilds[0]) + take(non_finish, wilds[1]) + take(non_finish, "5") + take(non_finish, "6")
    cmd = bots.decide(view(non_finish), difficulty)
    assert cmd["type"] == "discard"
    res = engine.apply(non_finish, 0, cmd)
    kept = next(m for m in res["sides"][0]["melds"] if m["id"] == protected["id"])
    assert not kept["dirty"] and len(kept["cardIds"]) == 6


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("catchup", [False, True])
def test_pickup_in_foot_extends_open_dirty_pile_with_natural_and_two_wilds_to_go_out(difficulty, catchup):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    if catchup:
        game["sides"][1]["score"] = 6000
    book(game, "Q")
    book(game, "4")
    dirty_open = _custom_book(game, "A", 4, 1)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "A") + take(game, "2") + take(game, "Joker")
    game["discard"] = take(game, "4")
    assert view(game)["drawCount"] == (3 if catchup else 2)
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[dirty_open["id"]]["complete"] and by_id[dirty_open["id"]]["dirty"]
    assert len(by_id[dirty_open["id"]]["cardIds"]) == 8


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("catchup", [False, True])
@pytest.mark.parametrize("pile_size,wilds", [(6, ("2", "Joker")), (5, ("2", "2", "Joker"))])
def test_pickup_in_foot_extends_open_clean_pile_with_multiple_wilds_to_go_out(difficulty, catchup, pile_size, wilds):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    if catchup:
        game["sides"][1]["score"] = 6000
    book(game, "Q")
    book(game, "4")
    clean_open = pile(game, "A", pile_size)
    game["players"][0]["inFoot"] = True
    hand = []
    for rank in wilds:
        hand.extend(take(game, rank))
    game["players"][0]["hand"] = hand
    game["discard"] = take(game, "4")
    assert view(game)["drawCount"] == (3 if catchup else 2)
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[clean_open["id"]]["complete"] and by_id[clean_open["id"]]["dirty"]
    assert len(by_id[clean_open["id"]]["cardIds"]) == 8


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("naturals,wilds", [(7, ("2",)), (6, ("2", "Joker"))])
def test_play_phase_in_foot_new_dirty_set_over_seven_cards_goes_out_immediately(difficulty, naturals, wilds):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    game["players"][0]["inFoot"] = True
    tail = take(game, "5")
    hand = take(game, "A", naturals)
    for rank in wilds:
        hand.extend(take(game, rank))
    game["players"][0]["hand"] = hand + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    ace_meld = next(m for m in after_meld["sides"][0]["melds"] if m["rank"] == "A")
    assert ace_meld["complete"] and ace_meld["dirty"] and len(ace_meld["cardIds"]) == 8
    assert after_meld["players"][0]["hand"] == tail
    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"

    # Without an immediate go-out, 7 Aces stay a clean book and save the wild.
    if naturals == 7:
        non_finish = rig()
        non_finish["sides"][0]["opened"] = True
        book(non_finish, "Q")
        non_finish["players"][0]["inFoot"] = True
        two = take(non_finish, "2")
        non_finish["players"][0]["hand"] = take(non_finish, "A", 7) + two + take(non_finish, "5") + take(non_finish, "6")
        cmd = bots.decide(view(non_finish), difficulty)
        assert cmd["type"] == "meld"
        res = engine.apply(non_finish, 0, cmd)
        clean_aces = next(m for m in res["sides"][0]["melds"] if m["rank"] == "A")
        assert clean_aces["complete"] and not clean_aces["dirty"] and len(clean_aces["cardIds"]) == 7
        assert two[0] in res["players"][0]["hand"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("catchup", [False, True])
def test_pickup_in_foot_new_dirty_set_over_seven_cards_goes_out_immediately(difficulty, catchup):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    if catchup:
        game["sides"][1]["score"] = 6000
    book(game, "Q")
    book(game, "4")
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "A", 6) + take(game, "2") + take(game, "Joker")
    game["discard"] = take(game, "4")
    assert view(game)["drawCount"] == (3 if catchup else 2)
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    ace_meld = next(m for m in result["sides"][0]["melds"] if m["rank"] == "A")
    assert ace_meld["complete"] and ace_meld["dirty"] and len(ace_meld["cardIds"]) == 8


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize(
    "second_rank,hand_cards,expected_discard",
    [("J", ["2", "2", "J"], "2"), ("5", ["2", "Joker", "5"], "2")],
)
def test_first_dirty_bonus_not_double_counted_in_play_go_out(difficulty, second_rank, hand_cards, expected_discard):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    ace_pile = pile(game, "A", 6)
    second_pile = pile(game, second_rank, 6)
    game["players"][0]["inFoot"] = True
    hand = []
    for rank in hand_cards:
        hand.extend(take(game, rank))
    game["players"][0]["hand"] = hand
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[ace_pile["id"]]["complete"] and by_id[ace_pile["id"]]["dirty"]
    assert by_id[second_pile["id"]]["complete"] and not by_id[second_pile["id"]]["dirty"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1300
    assert len(after_meld["players"][0]["hand"]) == 1
    assert game["cards"][after_meld["players"][0]["hand"][0]]["rank"] == expected_discard
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_first_dirty_bonus_not_double_counted_in_pickup_go_out(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "4")
    ace_pile = pile(game, "A", 6)
    pile(game, "J", 4)
    nine_dirty = _custom_book(game, "9", 4, 1)
    pile(game, "5", 5)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "A", 2) + take(game, "2", 3) + take(game, "J")
    game["discard"] = take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[ace_pile["id"]]["complete"] and not by_id[ace_pile["id"]]["dirty"]
    assert any(m["complete"] and m["dirty"] for m in result["sides"][0]["melds"])
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1800


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
@pytest.mark.parametrize("wild", ["Joker", "2"])
def test_in_hand_new_seven_card_clean_book_beats_dirty_six_plus_wild(difficulty, wild):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    wild_card = take(game, wild)
    game["players"][0]["hand"] = take(game, "5", 7) + wild_card + take(game, "9")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    result = engine.apply(game, 0, command)
    fives = next(m for m in result["sides"][0]["melds"] if m["rank"] == "5")
    assert fives["complete"] and not fives["dirty"] and len(fives["cardIds"]) == 7
    assert wild_card[0] in result["players"][0]["hand"]


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pass2_never_overwrites_strictly_better_pass1_play_go_out(difficulty):
    # Case 1: 4 open clean piles; Pass 1 seals 9, 5, A clean and dirties J for 2300 bonus.
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    pile(game, "A", 5)
    j_pile = pile(game, "J", 5)
    nine_pile = pile(game, "9", 6)
    five_pile = pile(game, "5", 6)
    game["players"][0]["inFoot"] = True
    tail = take(game, "8")
    game["players"][0]["hand"] = (
        take(game, "Joker") + take(game, "5") + take(game, "2")
        + take(game, "A", 2) + tail + take(game, "9")
    )
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[nine_pile["id"]]["complete"] and not by_id[nine_pile["id"]]["dirty"]
    assert by_id[five_pile["id"]]["complete"] and not by_id[five_pile["id"]]["dirty"]
    assert by_id[j_pile["id"]]["complete"] and by_id[j_pile["id"]]["dirty"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 2300
    assert after_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"

    # Case 2: Jx6 clean + Ax5 dirty; Pass 1 seals Jx8 clean + Ax7 dirty + [9,9,2] for 1300 bonus.
    game2 = rig()
    game2["sides"][0]["opened"] = True
    book(game2, "Q")
    a_dirty = _custom_book(game2, "A", 4, 1)
    j_clean = pile(game2, "J", 6)
    game2["players"][0]["inFoot"] = True
    tail2 = take(game2, "8")
    game2["players"][0]["hand"] = (
        tail2 + take(game2, "9", 2) + take(game2, "2", 2)
        + take(game2, "J", 2) + take(game2, "Joker")
    )
    cmd2 = bots.decide(view(game2), difficulty)
    assert cmd2["type"] == "meld"
    after2 = engine.apply(game2, 0, cmd2)
    by_id2 = {m["id"]: m for m in after2["sides"][0]["melds"]}
    assert by_id2[j_clean["id"]]["complete"] and not by_id2[j_clean["id"]]["dirty"]
    assert by_id2[a_dirty["id"]]["complete"] and by_id2[a_dirty["id"]]["dirty"]
    assert sum(m["bonus"] for m in after2["sides"][0]["melds"]) == 1300
    assert after2["players"][0]["hand"] == tail2
    finished2 = engine.apply(after2, 0, bots.decide(view(after2), difficulty))
    assert finished2["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_pass2_never_overwrites_strictly_better_pass1_pickup_go_out(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "4")
    a_dirty = _custom_book(game, "A", 4, 1)
    j_clean = pile(game, "J", 6)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "9", 2) + take(game, "2", 2) + take(game, "J", 2) + take(game, "Joker")
    game["discard"] = take(game, "4")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[j_clean["id"]]["complete"] and not by_id[j_clean["id"]]["dirty"]
    assert by_id[a_dirty["id"]]["complete"] and by_id[a_dirty["id"]]["dirty"]
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1800


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_empty_stock_with_red_three_melds_and_discards_before_replacing(difficulty):
    # With melds and a discardable card, meld A*7 first and then discard black 3.
    game = rig()
    game["sides"][0]["opened"] = True
    red = take(game, "3", 1, "hearts")
    black = take(game, "3", 1, "clubs")
    game["players"][0]["hand"] = red + take(game, "A", 7) + black
    game["discard"].extend(game["stock"])
    game["stock"] = []
    first = bots.decide(view(game), difficulty)
    assert first["type"] == "meld"
    after_meld = engine.apply(game, 0, first)
    assert after_meld["phase"] == "play"
    assert any(m["rank"] == "A" and m["complete"] and not m["dirty"] for m in after_meld["sides"][0]["melds"])
    second = bots.decide(view(after_meld), difficulty)
    assert second == {"type": "discard", "cardId": black[0]}
    after_discard = engine.apply(after_meld, 0, second)
    assert after_discard["phase"] != "scoring"

    # With no melds but a discardable card, discard black 3 instead of ending immediately.
    game2 = rig()
    game2["sides"][0]["opened"] = True
    red2 = take(game2, "3", 1, "hearts")
    black2 = take(game2, "3", 1, "clubs")
    game2["players"][0]["hand"] = red2 + black2
    game2["discard"].extend(game2["stock"])
    game2["stock"] = []
    cmd2 = bots.decide(view(game2), difficulty)
    assert cmd2 == {"type": "discard", "cardId": black2[0]}
    engine.apply(game2, 0, cmd2)

    # When only a red three remains after melding in foot, red_three(expose=False) still ends legally.
    game3 = rig()
    game3["sides"][0]["opened"] = True
    book(game3, "Q")
    book(game3, "K", dirty=True)
    game3["players"][0]["inFoot"] = True
    red3 = take(game3, "3", 1, "hearts")
    game3["players"][0]["hand"] = red3 + take(game3, "A", 7)
    game3["discard"].extend(game3["stock"])
    game3["stock"] = []
    m3 = bots.decide(view(game3), difficulty)
    assert m3["type"] == "meld"
    after3 = engine.apply(game3, 0, m3)
    assert after3["players"][0]["hand"] == red3
    end_cmd = bots.decide(view(after3), difficulty)
    assert end_cmd == {"type": "red_three", "cardId": red3[0], "expose": False}
    finished3 = engine.apply(after3, 0, end_cmd)
    assert finished3["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_in_foot_eight_naturals_plus_wild_trims_natural_to_go_out_dirty(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    game["players"][0]["inFoot"] = True
    aces = take(game, "A", 8)
    two = take(game, "2")
    game["players"][0]["hand"] = aces + two
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    ace_meld = next(m for m in after_meld["sides"][0]["melds"] if m["rank"] == "A")
    assert ace_meld["complete"] and ace_meld["dirty"] and len(ace_meld["cardIds"]) == 8
    assert len(after_meld["players"][0]["hand"]) == 1
    assert game["cards"][after_meld["players"][0]["hand"][0]]["rank"] == "A"
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


def test_easy_in_foot_eight_naturals_plus_wild_keeps_clean_book_when_dirty_already_exists():
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "K", dirty=True)
    game["players"][0]["inFoot"] = True
    aces = take(game, "A", 8)
    two = take(game, "2")
    game["players"][0]["hand"] = aces + two
    command = bots.decide(view(game), "easy")
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    ace_meld = next(m for m in after_meld["sides"][0]["melds"] if m["rank"] == "A")
    assert ace_meld["complete"] and not ace_meld["dirty"] and len(ace_meld["cardIds"]) == 8
    assert after_meld["players"][0]["hand"] == two
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), "easy"))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_foot_pickup_go_out_skips_incomplete_wild_penalties_to_preserve_clean_book(difficulty):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "4")
    _custom_book(game, "K", 4, 3)
    _custom_book(game, "7", 3, 1)
    pile(game, "A", 4)
    pile(game, "10", 3)
    nine_pile = pile(game, "9", 4)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "9", 3) + take(game, "Joker", 2)
    game["discard"] = take(game, "9")
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    result = engine.apply(game, 0, command)
    assert result["players"][0]["hand"] == []
    assert result["pickupDrawPending"]
    by_id = {m["id"]: m for m in result["sides"][0]["melds"]}
    assert by_id[nine_pile["id"]]["complete"] and not by_id[nine_pile["id"]]["dirty"]
    assert sum(m["bonus"] for m in result["sides"][0]["melds"]) == 1800


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_foot_play_go_out_skips_small_twos_penalty_to_preserve_clean_book(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    _custom_book(game, "K", 4, 3)
    eight_pile = pile(game, "8", 4)
    game["players"][0]["inFoot"] = True
    tail = take(game, "A")
    game["players"][0]["hand"] = take(game, "8", 3) + take(game, "2", 2) + take(game, "Joker") + tail
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[eight_pile["id"]]["complete"] and not by_id[eight_pile["id"]]["dirty"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1300
    assert after_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize(
    "first_rank,second_size,hand_ranks,expected_discard",
    [
        ("5", 6, ("Joker", "Joker", "5", "5", "2"), "5"),
        ("J", 5, ("Joker", "2", "K", "2", "J"), "K"),
    ],
)
def test_in_foot_beam_preserves_clean_completion_against_dirty_wild_stuffing(
    difficulty, first_rank, second_size, hand_ranks, expected_discard
):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    first_pile = pile(game, first_rank, 6)
    ace_pile = pile(game, "A", second_size)
    game["players"][0]["inFoot"] = True
    hand = []
    for rank in hand_ranks:
        hand.extend(take(game, rank))
    game["players"][0]["hand"] = hand
    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[first_pile["id"]]["complete"] and not by_id[first_pile["id"]]["dirty"]
    assert by_id[ace_pile["id"]]["complete"] and by_id[ace_pile["id"]]["dirty"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == 1300
    assert len(after_meld["players"][0]["hand"]) == 1
    assert game["cards"][after_meld["players"][0]["hand"][0]]["rank"] == expected_discard
    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_in_foot_pickup_go_out_uses_exact_round_end_bonus_delta(difficulty):
    # Repro from #803 (trial 441): completing K and A dirty books (+600) beats
    # completing 2s clean (+500) plus two incomplete piles (+0 bonus at round end).
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "7")
    _custom_book(game, "9", 5, 2)
    k_pile = pile(game, "K", 5)
    four_pile = pile(game, "4", 3)
    a_pile = pile(game, "A", 4)
    two_pile = pile(game, "2", 4)
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = take(game, "2", 3) + take(game, "Joker", 1)
    game["discard"] = take(game, "A", 1)

    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    after_pickup = engine.apply(game, 0, command)
    assert after_pickup["players"][0]["hand"] == []
    assert after_pickup["pickupDrawPending"]
    by_id = {m["id"]: m for m in after_pickup["sides"][0]["melds"]}
    assert by_id[k_pile["id"]]["complete"] and by_id[k_pile["id"]]["dirty"]
    assert by_id[a_pile["id"]]["complete"] and by_id[a_pile["id"]]["dirty"]
    assert not by_id[two_pile["id"]]["complete"]
    assert not by_id[four_pile["id"]]["complete"]
    assert sum(m["bonus"] for m in after_pickup["sides"][0]["melds"]) == 1400

    # Follow-up draw + final discard ends the round with the full +1400 book bonus.
    drawn_card = take(after_pickup, "4", 1)[0]
    after_pickup["stock"].append(drawn_card)
    after_draw = engine.apply(after_pickup, 0, bots.decide(view(after_pickup), difficulty))
    finished = engine.apply(after_draw, 0, bots.decide(view(after_draw), difficulty))
    assert finished["phase"] == "scoring"
    side_score = scoring.score_side(finished, finished["sides"][0], went_out=True)
    assert side_score["books"] == 1400


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize(
    "twos_on_table,six_card_ranks,hand_twos,expected_bonus,expected_total",
    [
        # 2x4 + 8x6 + 7x6 + 6x6 with ['2','2','2','4']: 3 dirty books (+900) beats 2x7 clean (+500).
        (4, ("8", "7", "6"), 3, 1700, 2200),
        # 8x6 + 7x6 + 6x6 with ['2']*7 + ['4']: 3 dirty books (+900) beats new 2x7 clean (+500).
        (0, ("8", "7", "6"), 7, 1700, 2200),
        # 2x5 + 8x6 + 7x6 with ['2','2','4']: 2 dirty books (+600) beats 2x7 clean (+500).
        (5, ("8", "7"), 2, 1400, 1870),
    ],
)
def test_in_foot_play_go_out_uses_exact_round_end_bonus_delta(
    difficulty, twos_on_table, six_card_ranks, hand_twos, expected_bonus, expected_total
):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    _custom_book(game, "K", 4, 3)
    two_pile = pile(game, "2", twos_on_table) if twos_on_table else None
    target_piles = [pile(game, rank, 6) for rank in six_card_ranks]
    game["players"][0]["inFoot"] = True
    tail = take(game, "4", 1)
    game["players"][0]["hand"] = take(game, "2", hand_twos) + tail

    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    for target in target_piles:
        assert by_id[target["id"]]["complete"] and by_id[target["id"]]["dirty"]
    if two_pile is not None:
        assert not by_id[two_pile["id"]]["complete"]
    assert sum(m["bonus"] for m in after_meld["sides"][0]["melds"]) == expected_bonus
    assert after_meld["players"][0]["hand"] == tail

    finished = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert finished["phase"] == "scoring"
    side_score = scoring.score_side(finished, finished["sides"][0], went_out=True)
    assert side_score["books"] == expected_bonus
    assert side_score["total"] == expected_total


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("four_pile_size", [3, 4, 5])
def test_zero_wild_in_foot_play_go_out_melds_ace_and_discards_four(difficulty, four_pile_size):
    # Zero-wild in-foot go-out must use exact round-end scoring instead of
    # future-turn _potential on the incomplete 4s pile (discards 4, not A).
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "K", dirty=True)
    ace_book = book(game, "A")
    four_pile = pile(game, "4", four_pile_size)
    game["players"][0]["inFoot"] = True
    ace = take(game, "A", 1)
    four = take(game, "4", 1)
    game["players"][0]["hand"] = ace + four

    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert ace[0] in by_id[ace_book["id"]]["cardIds"]
    assert len(by_id[four_pile["id"]]["cardIds"]) == four_pile_size
    assert after_meld["players"][0]["hand"] == four

    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": four[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_zero_wild_in_foot_play_go_out_completes_dirty_book_over_six_card_run(difficulty):
    game = rig()
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "K", dirty=True)
    for rank in ("4", "5", "6", "7", "9"):
        book(game, rank)
    eight_dirty = _custom_book(game, "8", 4, 2)
    game["players"][0]["inFoot"] = True
    tail = take(game, "10", 1, "clubs")
    game["players"][0]["hand"] = [
        take(game, r, 1, "spades")[0] for r in ("4", "5", "6", "7", "8", "9")
    ] + tail

    command = bots.decide(view(game), difficulty)
    assert command["type"] == "meld"
    after_meld = engine.apply(game, 0, command)
    by_id = {m["id"]: m for m in after_meld["sides"][0]["melds"]}
    assert by_id[eight_dirty["id"]]["complete"] and by_id[eight_dirty["id"]]["dirty"]
    assert not any(m["kind"] == "run" for m in after_meld["sides"][0]["melds"])
    assert after_meld["players"][0]["hand"] == tail

    discard = bots.decide(view(after_meld), difficulty)
    assert discard == {"type": "discard", "cardId": tail[0]}
    finished = engine.apply(after_meld, 0, discard)
    assert finished["phase"] == "scoring"
    side_score = scoring.score_side(finished, finished["sides"][0], went_out=True)
    assert side_score["books"] == 3600


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
@pytest.mark.parametrize("extra_incomplete_piles", [False, True])
def test_zero_wild_in_foot_pickup_go_out_completes_dirty_book_over_six_card_run(
    difficulty, extra_incomplete_piles
):
    game = rig()
    game["phase"] = "draw"
    game["sides"][0]["opened"] = True
    book(game, "Q")
    book(game, "K", dirty=True)
    for rank in ("4", "5", "6", "7", "9"):
        book(game, rank)
    eight_dirty = _custom_book(game, "8", 4, 2)
    extra_hand = []
    if extra_incomplete_piles:
        # Three 5-card incomplete piles make Pass 2's exact finish_score lower
        # than Pass 1's _potential-scaled pickup_score, guarding max(pickup_score, finish_score).
        for rank in ("10", "J", "A"):
            pile(game, rank, 5)
            extra_hand.extend(take(game, rank, 1, "clubs"))
    game["players"][0]["inFoot"] = True
    game["players"][0]["hand"] = [
        take(game, r, 1, "spades")[0] for r in ("4", "5", "6", "7", "8")
    ] + extra_hand
    game["discard"] = take(game, "9", 1, "spades")

    command = bots.decide(view(game), difficulty)
    assert command["type"] == "pickup"
    after_pickup = engine.apply(game, 0, command)
    assert after_pickup["players"][0]["hand"] == []
    assert after_pickup["pickupDrawPending"]
    by_id = {m["id"]: m for m in after_pickup["sides"][0]["melds"]}
    assert by_id[eight_dirty["id"]]["complete"] and by_id[eight_dirty["id"]]["dirty"]
    assert not any(m["kind"] == "run" for m in after_pickup["sides"][0]["melds"])
    assert sum(m["bonus"] for m in after_pickup["sides"][0]["melds"]) == 3600

    drawn_card = take(after_pickup, "4", 1)[0]
    after_pickup["stock"].append(drawn_card)
    after_draw = engine.apply(after_pickup, 0, bots.decide(view(after_pickup), difficulty))
    finished = engine.apply(after_draw, 0, bots.decide(view(after_draw), difficulty))
    assert finished["phase"] == "scoring"
    side_score = scoring.score_side(finished, finished["sides"][0], went_out=True)
    assert side_score["books"] == 3600


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_avoid_small_twos_pile_mid_round_except_for_foot_entry_or_going_out(difficulty):
    # Opened with 0 dirty books and extra cards: do NOT sink three 2s into a 3/7 pile of 2s.
    mid = rig()
    mid["sides"][0]["opened"] = True
    pile(mid, "Q", 3, dirty=True)
    pile(mid, "10", 6)
    pile(mid, "6", 3)
    pile(mid, "5", 3)
    mid["players"][0]["hand"] = take(mid, "2", 3) + take(mid, "4") + take(mid, "7")
    mid_cmd = bots.decide(view(mid), difficulty)
    if mid_cmd["type"] == "meld":
        res = engine.apply(mid, 0, mid_cmd)
        assert not any(m["rank"] == "2" for m in res["sides"][0]["melds"])

    # Unopened with another valid opening: do NOT tack on an extra 3/7 pile of 2s.
    opening = rig()
    opening["players"][0]["hand"] = take(opening, "10", 3) + take(opening, "8", 3) + take(opening, "2", 3) + take(opening, "4")
    open_cmd = bots.decide(view(opening), difficulty)
    assert open_cmd["type"] == "meld"
    open_res = engine.apply(opening, 0, open_cmd)
    assert not any(m["rank"] == "2" for m in open_res["sides"][0]["melds"])

    # Exception 1: [2, 2, 2, 4] in hand — playing the clean of 2s is the only way into the foot!
    foot = rig()
    foot["sides"][0]["opened"] = True
    foot["players"][0]["hand"] = take(foot, "2", 3) + take(foot, "4")
    foot["players"][0]["foot"] = take(foot, "6", 11)
    foot_cmd = bots.decide(view(foot), difficulty)
    assert foot_cmd["type"] == "meld"
    after_meld = engine.apply(foot, 0, foot_cmd)
    assert len(after_meld["players"][0]["hand"]) == 1
    after_discard = engine.apply(after_meld, 0, bots.decide(view(after_meld), difficulty))
    assert after_discard["players"][0]["inFoot"]

    # Exception 2: [2, 2, 2, 4] in foot with clean & dirty books — play the 2s to go out!
    out = rig()
    out["sides"][0]["opened"] = True
    out["players"][0]["inFoot"] = True
    book(out, "A")
    book(out, "K", dirty=True)
    tail = take(out, "4")
    out["players"][0]["hand"] = take(out, "2", 3) + tail
    out_cmd = bots.decide(view(out), difficulty)
    assert out_cmd["type"] == "meld"
    after_out_meld = engine.apply(out, 0, out_cmd)
    assert after_out_meld["players"][0]["hand"] == tail
    finished = engine.apply(after_out_meld, 0, bots.decide(view(after_out_meld), difficulty))
    assert finished["phase"] == "scoring"


def test_hard_holds_lone_red_three_early_until_approaching_foot_or_threat_rises():
    # Opened, nobody else in foot (threat 0), 5 non-red cards (~2+ turns from foot): hold!
    early = rig()
    early["sides"][0]["opened"] = True
    red = take(early, "3", 1, "hearts")
    early["players"][0]["hand"] = red + take(early, "4") + take(early, "6") + take(early, "8") + take(early, "10") + take(early, "Q")
    cmd_early = bots.decide(view(early), "hard")
    assert cmd_early["type"] == "discard" and cmd_early["cardId"] not in red
    engine.apply(early, 0, cmd_early)

    # Down to 4 non-red cards (approaching foot entry): replace before melding!
    near_foot = rig()
    near_foot["sides"][0]["opened"] = True
    red2 = take(near_foot, "3", 1, "hearts")
    near_foot["players"][0]["hand"] = red2 + take(near_foot, "4") + take(near_foot, "6") + take(near_foot, "8") + take(near_foot, "10")
    cmd_near = bots.decide(view(near_foot), "hard")
    assert cmd_near == {"type": "red_three", "cardId": red2[0], "expose": False}
    engine.apply(near_foot, 0, cmd_near)

    # Another player reaches their foot (threat rises from 0 to 1): replace lone red!
    threat = rig()
    threat["sides"][0]["opened"] = True
    threat["players"][1].update(inFoot=True, hand=take(threat, "5", 8))
    red3 = take(threat, "3", 1, "hearts")
    threat["players"][0]["hand"] = red3 + take(threat, "4") + take(threat, "6") + take(threat, "8") + take(threat, "10") + take(threat, "Q")
    cmd_threat = bots.decide(view(threat), "hard")
    assert cmd_threat == {"type": "red_three", "cardId": red3[0], "expose": False}
    engine.apply(threat, 0, cmd_threat)


@pytest.mark.parametrize("difficulty", bots.DIFFICULTIES)
def test_bots_preserve_five_and_six_naturals_in_hand_clean_instead_of_dirtying(difficulty):
    # Opened with 6 naturals + 1 wild in hand: lay down 6 clean and keep the wild.
    six = rig()
    six["sides"][0]["opened"] = True
    two = take(six, "2")
    six["players"][0]["hand"] = take(six, "7", 6) + two + take(six, "4") + take(six, "5")
    cmd = bots.decide(view(six), difficulty)
    assert cmd["type"] == "meld"
    res = engine.apply(six, 0, cmd)
    sevens = next(m for m in res["sides"][0]["melds"] if m["rank"] == "7")
    assert len(sevens["cardIds"]) == 6 and not sevens["dirty"]
    assert two[0] in res["players"][0]["hand"]

    # Opened with 5 naturals + 2 wilds and 0 clean books: keep the 5 naturals clean.
    five = rig()
    five["sides"][0]["opened"] = True
    twos = take(five, "2", 2)
    five["players"][0]["hand"] = take(five, "7", 5) + twos + take(five, "4") + take(five, "5")
    cmd5 = bots.decide(view(five), difficulty)
    assert cmd5["type"] == "meld"
    res5 = engine.apply(five, 0, cmd5)
    sevens5 = next(m for m in res5["sides"][0]["melds"] if m["rank"] == "7")
    assert len(sevens5["cardIds"]) == 5 and not sevens5["dirty"]
    assert set(twos).issubset(res5["players"][0]["hand"])

    if difficulty != "easy":
        # Unopened with 6 naturals + 1 wild + another opening set: open cleanly and save the wild.
        opening = rig()
        two_open = take(opening, "2")
        opening["players"][0]["hand"] = take(opening, "7", 6) + two_open + take(opening, "K", 3) + take(opening, "4")
        cmd_open = bots.decide(view(opening), difficulty)
        assert cmd_open["type"] == "meld"
        res_open = engine.apply(opening, 0, cmd_open)
        sevens_open = next(m for m in res_open["sides"][0]["melds"] if m["rank"] == "7")
        assert len(sevens_open["cardIds"]) == 6 and not sevens_open["dirty"]
        if difficulty == "hard":
            assert two_open[0] in res_open["players"][0]["hand"]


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
