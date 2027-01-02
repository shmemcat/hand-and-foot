"""Persistent debt settlement that preserves the most points before awarding bonuses."""
import copy
from .rules import FAMILY
from .achievement_events import record_round_end


def _new_review(game, side):
    players = [player for player in game["players"] if player["team"] == side["id"]]
    red_count = sum(len(player["redThrees"]) for player in players)
    debt = sum(abs(game["cards"][card_id]["value"]) for player in players for card_id in [*player["hand"], *player["foot"]])
    red_debt = red_count * FAMILY.red_three if red_count < 3 else 0
    breakdown = [{"name": player["name"], "handCount": len(player["hand"]), "footCount": len(player["foot"]),
                  "handPoints": sum(abs(game["cards"][i]["value"]) for i in player["hand"]),
                  "footPoints": sum(abs(game["cards"][i]["value"]) for i in player["foot"])} for player in players]
    return {"team": side["id"], "debt": debt + red_debt, "remaining": debt + red_debt,
            "redThreeDebt": red_debt, "usedPiles": [], "debtBreakdown": breakdown,
            "canceled": [], "redCredit": 0, "redThreeQualified": red_count >= 3,
            "broken": [], "confirmed": False, "revision": 0}


def upgrade_pending_reviews(game):
    """Re-settle unfinished legacy short-red reviews under the current rules."""
    if game["phase"] != "scoring":
        return
    for side in game["sides"]:
        review = game["scoring"]["sides"][side["id"]]
        if "redThreeDebt" in review:
            continue
        fresh = _new_review(game, side)
        if fresh["redThreeDebt"] and not review.get("redThreeQualified", False):
            # The old rules could spend short reds at five points and preserve
            # books. Replay this side's settlement from its unchanged cards.
            fresh["revision"] = review["revision"] + 1
            review.clear()
            review.update(fresh)
        else:
            review["redThreeDebt"] = 0


def prepare(game, went_out, reason):
    record_round_end(game)
    sides = [_new_review(game, side) for side in game["sides"]]
    game.update(phase="scoring", message=reason, ready=[], scoring={"reason": reason, "wentOut": went_out, "sides": sides})


def options(game, team):
    upgrade_pending_reviews(game)
    review = game["scoring"]["sides"][team]
    if review["confirmed"] or review["remaining"] <= 0:
        return []
    side = game["sides"][team]
    choices = []
    for meld in side["melds"]:
        if meld["id"] in review["usedPiles"]:
            continue
        cards = [game["cards"][i] for i in meld["cardIds"]]
        choices.append({"id": meld["id"], "label": f'{meld["rank"]} straight flush' if meld["kind"] == "run" else f'{meld["rank"]}’s · {"dirty book" if meld["dirty"] else "clean book"}' if meld["complete"] else f'{meld["rank"]}’s · unfinished pile',
                        "points": sum(card["value"] for card in cards), "bonusAtRisk": meld["bonus"], "cardIds": meld["cardIds"][:], "redThree": False})
    red_ids = [i for player in game["players"] if player["team"] == team for i in player["redThrees"]]
    red_id = f"reds:{team}"
    qualified = review.get("redThreeQualified", len(red_ids) >= 3)
    if red_ids and qualified and red_id not in review["usedPiles"]:
        choices.append({"id": red_id, "label": f'Red threes · {len(red_ids)} cards', "points": len(red_ids) * 5, "bonusAtRisk": len(red_ids) * FAMILY.red_three,
                        "cardIds": red_ids, "redThree": True})
    return choices


def _card_match_rank(value, needed):
    if value == needed:
        return (0, 0)
    if value < needed:
        return (1, needed - value)
    return (2, value - needed)


def _choice_cards(game, choice):
    return [(card_id, 5 if choice["redThree"] else game["cards"][card_id]["value"]) for card_id in choice["cardIds"]]


def _select_pile_cards(cards, remaining):
    """Spend cards from a pool by prioritizing exact point matches before splitting."""
    pool = list(cards)
    chosen = []
    left = remaining
    split_remainder = 0
    while left > 0 and pool:
        best_index = min(
            range(len(pool)),
            key=lambda index: (*_card_match_rank(pool[index][1], left), pool[index][0]),
        )
        card_id, value = pool.pop(best_index)
        payment = min(left, value)
        left -= payment
        if payment < value:
            split_remainder = value - payment
        chosen.append((card_id, payment))
    return chosen, left, split_remainder


def _plan_rank(game, choice_map, plan, covered, target):
    cost, ids = plan
    if covered < target:
        return (cost, len(ids), 0, 0, 0)
    cards = [card for pile_id in ids for card in _choice_cards(game, choice_map[pile_id])]
    chosen, _, split_remainder = _select_pile_cards(cards, target)
    return (cost, len(ids), int(split_remainder > 0), split_remainder, len(chosen))


def pay(game, team, pile_id):
    review = game["scoring"]["sides"][team]
    option = next((choice for choice in options(game, team) if choice["id"] == pile_id), None)
    if not option:
        raise ValueError("Choose an available pile while there is debt left to cover.")
    review["usedPiles"].append(pile_id)
    if option["bonusAtRisk"] and not option["redThree"]:
        review["broken"].append(pile_id)
    # Prioritize cards whose point values match the remaining debt before splitting
    # a larger card. A partly spent final card cannot retain its book bonus, but
    # its unspent points remain in the arithmetic total.
    chosen, _, _ = _select_pile_cards(_choice_cards(game, option), review["remaining"])
    for card_id, payment in chosen:
        review["remaining"] -= payment
        review["canceled"].append(card_id)
        if option["redThree"]:
            review["redCredit"] += payment
    review["revision"] += 1


def score_side(game, side, went_out):
    upgrade_pending_reviews(game)
    review = game["scoring"]["sides"][side["id"]]
    cards = sum(game["cards"][i]["value"] for meld in side["melds"] for i in meld["cardIds"])
    red_ids = [i for player in game["players"] if player["team"] == side["id"] for i in player["redThrees"]]
    retained = len([i for i in red_ids if i not in review["canceled"]])
    # Qualification is locked at round end. Spending a qualified red forfeits
    # the entire bonus, but cannot turn the remaining reds into penalties.
    # Older scoring records retain the original public card IDs as a fallback.
    qualified = review.get("redThreeQualified", len(red_ids) >= 3)
    red_broken = f'reds:{side["id"]}' in review["usedPiles"] or any(i in review["canceled"] for i in red_ids)
    # Only a pile that qualified at round end earns five-point card values.
    # Short piles remain committed cards: 300 debt each, with no raw value.
    cards += retained * 5 if qualified else 0
    red_points = (len(red_ids) * FAMILY.red_three if not red_broken else 0) if qualified else -len(red_ids) * FAMILY.red_three
    # Settlement covers the short-red penalty along with hand/foot debt. Keep
    # the result's categories separate so that penalty is deducted only once.
    hand_foot_debt = review["debt"] - review.get("redThreeDebt", 0)
    books = sum(meld["bonus"] for meld in side["melds"] if meld["id"] not in review["broken"])
    going_out = FAMILY.going_out_bonus if went_out else 0
    total = cards - hand_foot_debt + review["redCredit"] + books + red_points + going_out
    return {"team": side["id"], "cards": cards, "debt": hand_foot_debt, "redThrees": red_points,
            "redCredit": review["redCredit"], "books": books, "goingOut": going_out, "total": total,
            "canceled": review["canceled"][:], "lostBooks": len(review["broken"]), "broken": review["broken"][:],
            "uncovered": review["remaining"]}


def confirm(game, team):
    upgrade_pending_reviews(game)
    review = game["scoring"]["sides"][team]
    if review["confirmed"]:
        raise ValueError("Your side already confirmed its score.")
    if review["remaining"] > 0 and options(game, team):
        raise ValueError("Choose another pile to cover your remaining debt before confirming.")
    review["confirmed"] = True
    review["revision"] += 1
    if not all(side["confirmed"] for side in game["scoring"]["sides"]):
        return
    complete(game)


def complete(game):
    """Finish a review once every remaining side has confirmed."""
    scores = [score_side(game, side, game["scoring"]["wentOut"] == side["id"]) for side in game["sides"]]
    for score in scores:
        game["sides"][score["team"]]["score"] += score["total"]
    evidence = []
    for side, score in zip(game["sides"], scores):
        retained = [m for m in side["melds"] if m["id"] not in score["broken"]]
        evidence.append({
            "team": side["id"],
            "cleanBooks": sum(m["kind"] == "set" and m["complete"] and not m["dirty"] for m in retained),
            "dirtyBooks": sum(m["kind"] == "set" and m["complete"] and m["dirty"] for m in retained),
            "runs": sum(m["kind"] == "run" and m["complete"] for m in retained),
            "redThrees": score["redThrees"] // FAMILY.red_three if score["redThrees"] > 0 else 0,
        })
    game["history"].append({"round": game["round"], "reason": game["scoring"]["reason"], "scores": scores, "achievementData": evidence})
    best = max(side["score"] for side in game["sides"])
    game["phase"] = "finished" if best >= game["targetScore"] else "round_over"
    game["ready"] = []
    if game["phase"] == "finished":
        game["winners"] = [side["id"] for side in game["sides"] if side["score"] == best]


def auto_choice(game, team):
    choices = options(game, team)
    if not choices:
        return None
    remaining = game["scoring"]["sides"][team]["remaining"]
    free = [choice for choice in choices if choice["bonusAtRisk"] == 0]
    if free:
        def free_rank(choice):
            chosen, leftover, split_remainder = _select_pile_cards(_choice_cards(game, choice), remaining)
            return (int(split_remainder > 0), split_remainder, leftover, len(chosen), -choice["points"], choice["id"])
        return min(free, key=free_rank)["id"]
    target = min(remaining, sum(choice["points"] for choice in choices))
    choice_map = {choice["id"]: choice for choice in choices}
    # Ordinary card values minus debt are fixed regardless of payment order.
    # Compare all books, flushes, and qualified reds together to lose the least
    # bonus while covering the full debt (or all available table points), and
    # prefer plans whose card values match cleanly on equal bonus loss.
    plans = {0: (0, [])}
    for choice in choices:
        risk = choice["bonusAtRisk"]
        for covered, (cost, ids) in list(plans.items()):
            next_covered = min(target, covered + choice["points"])
            candidate = (cost + risk, [*ids, choice["id"]])
            existing = plans.get(next_covered)
            if existing is None or _plan_rank(game, choice_map, candidate, next_covered, target) < _plan_rank(game, choice_map, existing, next_covered, target):
                plans[next_covered] = candidate
    return plans[target][1][0]


def project_review(game, team):
    if game["phase"] != "scoring":
        return None
    upgrade_pending_reviews(game)
    review = game["scoring"]["sides"][team]
    return {
        **copy.deepcopy(review), "options": options(game, team),
        "score": score_side(game, game["sides"][team], game["scoring"]["wentOut"] == team),
        "confirmedSides": [side["team"] for side in game["scoring"]["sides"] if side["confirmed"]],
        "reason": game["scoring"]["reason"],
    }
