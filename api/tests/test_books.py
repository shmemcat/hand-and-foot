import copy
import pytest
from handandfoot_server import bots, engine
from handandfoot_server.rules import meld_details
from test_engine import rig, take, book


@pytest.mark.parametrize("rank", ["9", "2"])
def test_completed_books_accept_additions_and_another_pile_of_the_same_rank(rank):
    game = rig()
    target = book(game, rank)
    game["sides"][0]["opened"] = True
    additions = take(game, rank, 4)
    tail = take(game, "4")
    game["players"][0]["hand"] = additions + tail
    result = engine.apply(game, 0, {"type": "meld", "groups": [
        {"meldId": target["id"], "cardIds": additions[:1]},
        {"cardIds": additions[1:]},
    ]})
    completed, opened = result["sides"][0]["melds"]
    assert len(completed["cardIds"]) == 8
    assert completed["complete"] and completed["bonus"] == 500
    assert len(opened["cardIds"]) == 3 and not opened["complete"]
    assert result["players"][0]["hand"] == tail
    engine.assert_conservation(result)


def test_a_larger_dirty_book_keeps_its_bonus_and_natural_majority():
    game = rig()
    target = book(game, "9", dirty=True)
    game["sides"][0]["opened"] = True
    natural = take(game, "9")
    wild = take(game, "2")
    tail = take(game, "4")
    game["players"][0]["hand"] = natural + wild + tail
    before = copy.deepcopy(game)
    with pytest.raises(ValueError, match="outnumber"):
        engine.apply(game, 0, {"type": "meld", "groups": [{"meldId": target["id"], "cardIds": wild}]})
    assert game == before
    result = engine.apply(game, 0, {"type": "meld", "groups": [{"meldId": target["id"], "cardIds": natural + wild}]})
    completed = result["sides"][0]["melds"][0]
    assert len(completed["cardIds"]) == 9
    assert completed["complete"] and completed["dirty"] and completed["bonus"] == 300


@pytest.mark.parametrize("rank,wild_rank", [("9", "2"), ("9", "Joker"), ("2", "Joker")])
def test_completed_clean_books_reject_wild_additions_atomically(rank, wild_rank):
    game = rig()
    target = book(game, rank)
    game["sides"][0]["opened"] = True
    natural = take(game, rank)
    wild = take(game, wild_rank)
    game["players"][0]["hand"] = natural + wild + take(game, "4")
    before = copy.deepcopy(game)
    # A legal addition earlier in the same command must also be rolled back.
    with pytest.raises(ValueError, match="completed clean book only accepts matching natural"):
        engine.apply(game, 0, {"type": "meld", "groups": [
            {"meldId": target["id"], "cardIds": natural},
            {"meldId": target["id"], "cardIds": wild},
        ]})
    assert game == before
    assert target["bonus"] == 500 and not target["dirty"]
    engine.assert_conservation(game)


def test_an_open_clean_pile_can_close_dirty_but_cannot_be_dirtied_after_closing():
    game = rig()
    ids = take(game, "9", 6)
    target = {"id": "six", "creator": "0", "kind": "set", "cardIds": ids,
              **meld_details([game["cards"][i] for i in ids])}
    game["sides"][0].update(opened=True, melds=[target])
    natural, wild, tail = take(game, "9"), take(game, "Joker"), take(game, "4")
    game["players"][0]["hand"] = natural + wild + tail
    before = copy.deepcopy(game)
    with pytest.raises(ValueError, match="completed clean book"):
        engine.apply(game, 0, {"type": "meld", "groups": [
            {"meldId": "six", "cardIds": natural},
            {"meldId": "six", "cardIds": wild},
        ]})
    assert game == before
    result = engine.apply(game, 0, {"type": "meld", "groups": [
        {"meldId": "six", "cardIds": natural + wild},
    ]})
    completed = result["sides"][0]["melds"][0]
    assert completed["complete"] and completed["dirty"] and completed["bonus"] == 300
    engine.assert_conservation(result)


@pytest.mark.parametrize("wild_rank", ["2", "Joker"])
def test_completed_dirty_books_accept_another_wild_with_a_natural_majority(wild_rank):
    game = rig()
    ids = take(game, "9", 5) + take(game, "2", 2)
    target = {"id": "dirty", "creator": "0", "kind": "set", "cardIds": ids,
              **meld_details([game["cards"][i] for i in ids])}
    game["sides"][0].update(opened=True, melds=[target])
    wild = take(game, wild_rank)
    game["players"][0]["hand"] = wild + take(game, "4")
    result = engine.apply(game, 0, {"type": "meld", "groups": [
        {"meldId": "dirty", "cardIds": wild},
    ]})
    completed = result["sides"][0]["melds"][0]
    assert len(completed["cardIds"]) == 8 and completed["dirty"] and completed["bonus"] == 300
    engine.assert_conservation(result)


@pytest.mark.parametrize("dirty,suit", [(False, "clubs"), (True, "hearts")])
def test_book_cover_swaps_an_equivalent_card_from_stock_without_touching_private_cards(dirty, suit):
    game = rig()
    ids = take(game, "9", 4, suit)
    ids += take(game, "2", 3) if dirty else take(game, "9", 3, "spades")
    target = {"id": "cover", "creator": "0", "kind": "set", "cardIds": ids, **meld_details([game["cards"][i] for i in ids])}
    game["sides"][0]["melds"] = [target]
    game["players"][0]["hand"] = take(game, "9", 1, "diamonds")
    before_players = copy.deepcopy(game["players"])
    before_stock_count = len(game["stock"])
    before_values = sum(game["cards"][i]["value"] for i in ids)
    original = copy.deepcopy(game)
    view = engine.project(game, "0")
    assert game == original
    cover = view["sides"][0]["melds"][0]["cards"][-1]
    assert (cover["suit"] in {"hearts", "diamonds"}) == (not dirty)
    engine.arrange_book_covers(game)
    assert target["cardIds"][-1] == cover["id"]
    assert game["players"] == before_players
    assert len(game["stock"]) == before_stock_count
    assert sum(game["cards"][i]["value"] for i in target["cardIds"]) == before_values
    engine.assert_conservation(game)
    normalized = copy.deepcopy(game)
    engine.arrange_book_covers(game)
    assert game == normalized


def test_cover_can_come_from_another_public_matching_pile_without_changing_a_straight():
    game = rig()
    ids = take(game, "9", 4, "clubs") + take(game, "9", 3, "spades")
    target = {"id": "clean", "creator": "0", "kind": "set", "cardIds": ids, **meld_details([game["cards"][i] for i in ids])}
    donor_ids = take(game, "9", 3, "diamonds")
    donor = {"id": "donor", "creator": "0", "kind": "set", "cardIds": donor_ids, **meld_details([game["cards"][i] for i in donor_ids])}
    run_ids = [take(game, rank, suit="hearts")[0] for rank in ("8", "9", "10")]
    run = {"id": "run", "creator": "0", "kind": "run", "cardIds": run_ids[:], **meld_details([game["cards"][i] for i in run_ids], "run")}
    game["sides"][0]["melds"] = [target, donor, run]
    # All other red nines are private, so the open pile is the only donor.
    reds = [i for i in game["stock"] if game["cards"][i]["rank"] == "9" and game["cards"][i]["suit"] in {"hearts", "diamonds"}]
    game["players"][1]["hand"] = reds
    game["stock"] = [i for i in game["stock"] if i not in reds]
    engine.arrange_book_covers(game)
    assert game["cards"][target["cardIds"][-1]]["suit"] == "diamonds"
    assert len(donor["cardIds"]) == 3
    assert run["cardIds"] == run_ids
    assert game["players"][1]["hand"] == reds
    engine.assert_conservation(game)


@pytest.mark.parametrize("rank", ["9", "2"])
def test_bot_adds_to_a_completed_clean_book_without_dirtying_it(rank):
    game = rig()
    target = book(game, rank)
    game["sides"][0]["opened"] = True
    natural = take(game, rank)
    game["players"][0]["hand"] = natural + take(game, "Joker") + take(game, "4")
    view = engine.project(game, "0") | {"viewerId": "0"}
    groups = bots.plan_melds(view)
    assert groups[0] == {"meldId": target["id"], "cardIds": natural}
    result = engine.apply(game, 0, {"type": "meld", "groups": groups})
    assert result["sides"][0]["melds"][0]["bonus"] == 500


@pytest.mark.parametrize("existing_ranks,add_count", [
    (["2", "2", "2"], 4),
    (["2", "2", "2", "Joker"], 5),
    (["2", "2", "2", "2", "Joker", "Joker", "Joker"], 8),
    (["2", "2", "2", "2", "2", "2", "2"], 8),
])
def test_twos_meld_rejects_natural_cards_and_keeps_its_rank(existing_ranks, add_count):
    game = rig()
    ids = []
    for rank in existing_ranks:
        ids.extend(take(game, rank))
    target = {"id": "twos", "creator": "0", "kind": "set", "cardIds": ids,
              **meld_details([game["cards"][i] for i in ids])}
    assert target["rank"] == "2"
    game["sides"][0].update(opened=True, melds=[target])
    fives = take(game, "5", add_count)
    tail = take(game, "4")
    game["players"][0]["hand"] = fives + tail
    before = copy.deepcopy(game)
    with pytest.raises(ValueError, match="same rank"):
        engine.apply(game, 0, {"type": "meld", "groups": [{"meldId": "twos", "cardIds": fives}]})
    assert game == before
    assert game["sides"][0]["melds"][0]["rank"] == "2"
    engine.assert_conservation(game)


def test_open_twos_pile_still_accepts_twos_and_jokers_and_bots_do_not_mutate_rank():
    game = rig()
    ids = take(game, "2", 3)
    target = {"id": "twos", "creator": "0", "kind": "set", "cardIds": ids,
              **meld_details([game["cards"][i] for i in ids])}
    game["sides"][0].update(opened=True, melds=[target])
    two, joker, tail = take(game, "2"), take(game, "Joker"), take(game, "4")
    game["players"][0]["hand"] = two + joker + tail
    extended = engine.apply(game, 0, {"type": "meld", "groups": [{"meldId": "twos", "cardIds": two + joker}]})
    meld = extended["sides"][0]["melds"][0]
    assert meld["rank"] == "2" and meld["dirty"] and len(meld["cardIds"]) == 5

    for difficulty in bots.DIFFICULTIES:
        bot_game = rig()
        bot_ids = take(bot_game, "2", 3)
        bot_target = {"id": "twos", "creator": "0", "kind": "set", "cardIds": bot_ids,
                      **meld_details([bot_game["cards"][i] for i in bot_ids])}
        bot_game["sides"][0].update(opened=True, melds=[bot_target])
        bot_game["players"][0]["hand"] = take(bot_game, "5", 4) + take(bot_game, "4")
        view = engine.project(bot_game, "0") | {"viewerId": "0"}
        groups = bots.plan_melds(view, difficulty)
        assert groups and all(group.get("meldId") != "twos" for group in groups)
        after = engine.apply(bot_game, 0, {"type": "meld", "groups": groups})
        by_id = {m["id"]: m for m in after["sides"][0]["melds"]}
        assert by_id["twos"]["rank"] == "2" and len(by_id["twos"]["cardIds"]) == 3
