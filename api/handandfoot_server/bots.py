"""Deterministic difficulty profiles using only a human's private projection.

Easy uses a greedy planner with basic clean-book and red-three care. Medium and
Hard compare bounded combinations of legal melds; Hard adds stronger wild
conservation, full clean-book protection, red-three holding with foot-top and
reachability awareness, and opponent-aware discards. No profile receives the
stock, another hand, or the concealed part of a foot.
"""
from collections import Counter, defaultdict
from .rules import RANKS, draw_count, meld_details

DIFFICULTIES = ("easy", "medium", "hard")
DEFAULT_DIFFICULTY = "medium"
MAX_MELD_GROUPS = 30
_RANK_VALUE = {
    "4": 5, "5": 5, "6": 5, "7": 5, "8": 5,
    "9": 10, "10": 10, "J": 10, "Q": 10, "K": 10, "A": 20, "2": 20,
}
_RANK_ORDER = {rank: idx for idx, rank in enumerate(RANKS)}


def validate_difficulty(value):
    if not isinstance(value, str) or value not in DIFFICULTIES:
        raise ValueError("Choose Easy, Medium, or Hard bots.")
    return value


def _context(view):
    player = next(p for p in view["players"] if p["id"] == view["viewerId"])
    return player, view["sides"][player["team"]]


def _seat_draw(view, player):
    if view["players"] and view["sides"]:
        return draw_count(view["sides"], player["team"])
    return view.get("drawCount", 2)


def _cycle_burn(view):
    return sum(_seat_draw(view, p) for p in view["players"])


def _other_seats_burn(view, player):
    return sum(_seat_draw(view, p) for p in view["players"] if p["id"] != player["id"])


def _urgent(view, player):
    if view["stockCount"] <= _cycle_burn(view):
        return True
    for p in view["players"]:
        if not p["inFoot"]:
            continue
        side = view["sides"][p["team"]]
        if side["clean"] and side["dirty"]:
            if p["team"] != player["team"] and p["handCount"] <= 3:
                return True
            if p["id"] != player["id"] and p["team"] == player["team"] and p["handCount"] <= 2:
                return True
        elif p["team"] != player["team"] and p["handCount"] <= 3 and (side["clean"] or side["dirty"]):
            # Opponent is in foot with one book type and a 6-card pile 1 card away from the other.
            need_clean = not side["clean"]
            if any(
                m["kind"] == "set" and not m["complete"] and len(m["cards"]) == 6
                and (not m["dirty"] if need_clean else True)
                for m in side["melds"]
            ):
                return True
    return False


def _imminent_end(view, player):
    other_burn = _other_seats_burn(view, player)
    if view["stockCount"] <= max(_seat_draw(view, player), other_burn - 1):
        return True
    return any(
        p["id"] != player["id"] and p["inFoot"] and p["handCount"] <= 1
        and view["sides"][p["team"]]["clean"] and view["sides"][p["team"]]["dirty"]
        for p in view["players"]
    )


def _red_danger(view, player):
    """True when holding unexposed red threes risks getting caught at round end."""
    if _urgent(view, player):
        return True
    if view["stockCount"] <= _cycle_burn(view) * 3:
        return True
    for p in view["players"]:
        if p["id"] == player["id"] or not p["inFoot"]:
            continue
        side = view["sides"][p["team"]]
        both = bool(side["clean"] and side["dirty"])
        either = bool(side["clean"] or side["dirty"])
        if p["team"] == player["team"]:
            if both and p["handCount"] <= 5:
                return True
        else:
            if (both and p["handCount"] <= 7) or (either and p["handCount"] <= 4) or p["handCount"] <= 3:
                return True
    return False


def _table_threat(view, player):
    """Public going-out threat level from 0 (early/safe) to 4 (imminent)."""
    if _imminent_end(view, player):
        return 4
    if _urgent(view, player):
        return 3
    if _red_danger(view, player):
        return 2
    if any(p["inFoot"] for p in view["players"] if p["id"] != player["id"]):
        return 1
    if view["stockCount"] <= _cycle_burn(view) * 4:
        return 1
    return 0


_ABLATE = {}  # Temporary ablation toggles (removed after tuning)


def _on(flag):
    return _ABLATE.get(flag, True)


def _should_hold_go_out(view, player, side, difficulty):
    """Hold back from going out on Hard when a partner carries heavy debt safely."""
    if not _on("hold_go_out") or difficulty != "hard" or not player["inFoot"]:
        return False
    teammates = [p for p in view["players"] if p["team"] == player["team"] and p["id"] != player["id"]]
    if not teammates:
        return False
    partner_heavy = any(
        p["footCount"] > 0 or (p["inFoot"] and p["handCount"] >= 8)
        for p in teammates
    )
    if not partner_heavy:
        return False
    if view["stockCount"] <= _cycle_burn(view) * 2:
        return False
    for p in view["players"]:
        if p["team"] == player["team"] or not p["inFoot"]:
            continue
        opp_side = view["sides"][p["team"]]
        if opp_side["clean"] and opp_side["dirty"] and p["handCount"] <= 5:
            return False
        if (opp_side["clean"] or opp_side["dirty"]) and p["handCount"] <= 3:
            return False
    return True


def choose_pile(view, difficulty=DEFAULT_DIFFICULTY):
    previews = view["footPreview"]
    if difficulty == "easy":
        def easy_score(card):
            if card["redThree"]:
                return 100
            if card["rank"] == "3":
                return 10
            return card["value"]

        return {"type": "choose", "pile": max(range(2), key=lambda i: sum(easy_score(c) for c in previews[i]))}

    if difficulty == "hard" and _on("choose_pile_v2"):
        opening = 50
        if view.get("viewerId") and view.get("players") and view.get("sides"):
            _, side = _context(view)
            opening = side["opening"]

        def hard_score(card):
            if card["redThree"]:
                return 112
            if card["rank"] == "Joker":
                return 78
            if card["rank"] == "2":
                return 48
            if card["rank"] == "3":
                return 18
            if card["rank"] == "A":
                return 28 if opening >= 120 else 24 if opening >= 90 else 20
            if card["value"] >= 10:
                return 14 if opening >= 120 else 12 if opening >= 90 else 10
            return card["value"]

        def hard_value(cards):
            same = cards[0]["rank"] == cards[-1]["rank"] and cards[0]["rank"] != "3"
            pair = (32 if (opening >= 90 and cards[0]["value"] >= 10) else 24) if same else 0
            return sum(hard_score(card) for card in cards) + pair

        return {"type": "choose", "pile": max(range(2), key=lambda i: hard_value(previews[i]))}

    def card_score(card):
        # Take visible threes into the hand where they can be held/replaced or
        # discarded immediately instead of trapping -300/-100 debt in the foot.
        if card["redThree"]:
            return 120
        if card["rank"] == "3":
            return 35
        return card["value"]

    def value(cards):
        pair = 20 if cards[0]["rank"] == cards[-1]["rank"] and cards[0]["rank"] != "3" else 0
        return sum(card_score(card) for card in cards) + pair

    return {"type": "choose", "pile": max(range(2), key=lambda i: value(previews[i]))}


def _simple_plan_melds(view):
    player, side = _context(view)
    hand = view["hand"][:]
    urgent = _urgent(view, player)
    has_clean = bool(side["clean"])
    has_dirty = bool(side["dirty"])
    remaining = {card["id"]: card for card in hand}
    groups = []

    def reserve_for(clean=None, dirty=None):
        if not player["inFoot"]:
            return 0
        c = has_clean if clean is None else clean
        d = has_dirty if dirty is None else dirty
        return 1 if (c and d) else 2

    def stage(cards, *, new_clean=False, new_dirty=False, **target):
        nonlocal has_clean, has_dirty
        next_clean = has_clean or new_clean
        next_dirty = has_dirty or new_dirty
        if not cards or len(groups) >= MAX_MELD_GROUPS or len(remaining) - len(cards) < reserve_for(next_clean, next_dirty):
            return False
        groups.append({"cardIds": [card["id"] for card in cards], **target})
        for card in cards:
            del remaining[card["id"]]
        has_clean, has_dirty = next_clean, next_dirty
        return True

    def add_wilds(cards, rank, existing=(), *, cap_seven=True):
        naturals = sum(card["rank"] == rank for card in [*existing, *cards])
        wild_count = len(existing) + len(cards) - naturals
        limit = naturals - wild_count - 1
        if cap_seven and len(existing) < 7:
            limit = min(7 - len(existing) - len(cards), limit)
        wilds = [card for card in remaining.values() if card["wild"] and card["rank"] != rank]
        return [*cards, *wilds[:max(0, limit)]]

    # Prefer completing existing open books, including the other teammate's lane.
    for meld in sorted(side["melds"], key=lambda m: (m["complete"], -len(m["cards"]))):
        if meld["kind"] != "set":
            continue
        if meld["complete"] and meld["rank"] == "2" and not urgent:
            continue
        naturals = [card for card in remaining.values() if card["rank"] == meld["rank"]]
        extras = naturals if meld["complete"] else naturals[:7 - len(meld["cards"])]
        protect_clean = not meld["complete"] and not meld["dirty"] and len(meld["cards"]) >= 5 and not urgent
        allow_wilds = (
            (not meld["complete"] and not protect_clean)
            or (meld["complete"] and meld["dirty"] and urgent)
        )
        if allow_wilds:
            extras = add_wilds(extras, meld["rank"], meld["cards"])
        if not meld["complete"] and player["inFoot"] and has_clean:
            # Allow dirtying an incomplete pile (even past 7 cards) when doing so
            # immediately completes a dirty book and leaves the single final discard.
            goes_out_as_is = (
                len(remaining) - len(extras) == 1
                and (has_dirty or (len(meld["cards"]) + len(extras) >= 7 and meld["dirty"]))
            )
            if not goes_out_as_is:
                for k in range(len(naturals), -1, -1):
                    candidate = add_wilds(naturals[:k], meld["rank"], meld["cards"], cap_seven=False)
                    if (len(candidate) > k
                            and len(meld["cards"]) + len(candidate) >= 7
                            and len(remaining) - len(candidate) == 1):
                        extras = candidate
                        break
        while extras:
            try:
                details = meld_details([*meld["cards"], *extras], "set", existing=meld)
            except ValueError:
                extras.pop()
                continue
            new_clean = details["complete"] and not details["dirty"]
            new_dirty = details["complete"] and details["dirty"]
            if len(remaining) - len(extras) >= reserve_for(has_clean or new_clean, has_dirty or new_dirty):
                stage(extras, new_clean=new_clean, new_dirty=new_dirty, meldId=meld["id"])
                break
            extras.pop()

    # Use natural runs when there is a complete same-suit sequence.
    for suit in ("clubs", "diamonds", "hearts", "spades"):
        by_rank = {card["rank"]: card for card in remaining.values() if card["suit"] == suit and card["rank"] in RANKS}
        run = []
        for rank in [*RANKS, None]:
            if rank in by_rank:
                run.append(by_rank[rank])
            else:
                if len(run) >= 7:
                    while len(run) >= 7 and len(remaining) - len(run) < reserve_for():
                        run.pop()
                    if len(run) >= 7:
                        stage(run, kind="run")
                run = []

    by_rank = defaultdict(list)
    for card in remaining.values():
        if card["rank"] in [*RANKS, "2"]:
            by_rank[card["rank"]].append(card)
    for rank, candidates in sorted(by_rank.items(), key=lambda item: (item[0] == "2", -len(item[1]), item[0])):
        if (rank == "2" and side["opened"] and not urgent and len(candidates) < 5
                and len(remaining) - len(candidates) > (1 if not player["inFoot"] else (1 if has_clean and has_dirty else 99))):
            continue
        naturals = [card for card in candidates if card["id"] in remaining]
        cards = naturals[:7] if (len(naturals) >= 5 and side["opened"] and not urgent) else add_wilds(naturals[:7], rank)
        if player["inFoot"] and has_clean:
            goes_out_as_is = (
                len(remaining) - len(cards) == 1
                and (has_dirty or (len(cards) >= 7 and len(cards) > min(len(naturals), 7)))
            )
            if not goes_out_as_is:
                candidate = add_wilds(naturals, rank, cap_seven=False)
                if len(candidate) == len(remaining):
                    trimmed_nat = candidate[1:]
                    nat_count = sum(c["rank"] == rank for c in trimmed_nat)
                    wild_count = len(trimmed_nat) - nat_count
                    if not has_dirty and wild_count > 0 and nat_count > wild_count and len(trimmed_nat) >= 7:
                        candidate = trimmed_nat
                    else:
                        candidate.pop()
                is_dirty = any(c["rank"] != rank for c in candidate)
                if (len(candidate) >= 7
                        and (has_dirty or is_dirty)
                        and len(remaining) - len(candidate) == 1):
                    cards = candidate
        while len(cards) >= 3:
            try:
                details = meld_details(cards)
            except ValueError:
                cards.pop()
                continue
            new_clean = details["complete"] and not details["dirty"]
            new_dirty = details["complete"] and details["dirty"]
            if len(remaining) - len(cards) >= reserve_for(has_clean or new_clean, has_dirty or new_dirty):
                stage(cards, new_clean=new_clean, new_dirty=new_dirty, kind="set")
                break
            cards.pop()
    if not side["opened"]:
        total = sum(card["value"] for group in groups for card in hand if card["id"] in group["cardIds"])
        if total < side["opening"]:
            return []
    return groups


def _potential(details, size, kind):
    if details["complete"]:
        return details["bonus"]
    if kind == "run":
        if size == 6:
            return 260
        if size == 5:
            return 115
        return max(0, size - 2) ** 2 * 12
    return size * size * (3 if details["dirty"] else 5)


def _eval_meld_group(side, player, difficulty, cards, *, target=None, kind="set",
                     pickup=None, urgent=False, finish=False, hand_rank_counts=None,
                     hand_size=0, has_open_dirty=False):
    existing = target["cards"] if target else []
    if pickup and target and len(existing) == 6 and any(c["id"] == pickup for c in cards):
        return None
    try:
        details = meld_details([*existing, *cards], kind, existing=target)
    except ValueError:
        return None
    clean = kind == "set" and details["complete"] and not details["dirty"]
    dirty = kind == "set" and details["complete"] and details["dirty"]
    points = sum(c["value"] for c in cards)
    newly_completed = details["complete"] and not (target and target["complete"])
    if finish and player["inFoot"]:
        # Every eligible in-foot finish plan ends the round immediately with 1
        # final discard (0 debt), so exact round-end gain is 1x card points plus
        # real completed book bonuses.
        bonus_delta = (details["bonus"] if details["complete"] else 0) - (
            target["bonus"] if target and target["complete"] else 0
        )
        quality = points + bonus_delta
    else:
        before = _potential(target, len(existing), kind) if target else 0
        bonus_delta = _potential(details, len(existing) + len(cards), kind) - before
        quality = points * 2 + len(cards) * 10 + bonus_delta
    # Avoid creating stranded 3-4 card runs unless required to legally open.
    if not target and kind == "run" and len(cards) < 5 and not (finish and player["inFoot"]):
        quality -= 160 if len(cards) == 3 else 195
    # A wildcard's flexibility matters until it newly completes a book or ends
    # the round. Never skip wild penalties on already-completed dirty books
    # during in-hand Pass 2 so open dirty piles beat closed dirty books.
    if not newly_completed and not urgent and not (finish and player["inFoot"]):
        if target and target["complete"]:
            extra = 35 if difficulty == "hard" else 25
        else:
            extra = 10 if difficulty == "hard" else 5
        quality -= sum(
            2 * c["value"] + extra
            for c in cards if c["wild"] and c["rank"] != details["rank"] and c["id"] != pickup
        )
        # Starting a small pile of 2s (<5 cards) burns scarce wildcards that
        # are much stronger finishing dirty books (especially with 0 dirty
        # books). Keep this active on opening turns too so a 2s pile is only
        # used when no better opening exists, or on the finish pass when it is
        # the only way to enter the foot or go out.
        if not target and kind == "set" and details["rank"] == "2" and len(cards) < 5 and not finish:
            per_two = (68 if not side["dirty"] else 52) if difficulty == "hard" else (68 if not side["dirty"] else 45)
            quality -= per_two * len(cards)
        # On Hard, discourage fragmenting wildcards into brand-new 3-4 card
        # dirty piles once opened when holding a full hand or already working
        # an open dirty pile.
        if (_on("wild_anti_frag") and difficulty == "hard" and side["opened"] and not finish and not target
                and kind == "set" and details["dirty"] and len(cards) <= 4
                and any(c["wild"] and c["rank"] != details["rank"] and c["id"] != pickup for c in cards)):
            if has_open_dirty:
                quality -= 55 if hand_size >= 6 else 40
            elif not player["inFoot"] and hand_size >= 6 and details["rank"] in ("4", "5", "6", "7", "8"):
                quality -= 38
    # Protect 6-card clean books and any incomplete clean pile (or new set)
    # that can already be sealed clean from hand whenever the round is not
    # urgent or going out in the foot (even after our side already has a
    # clean book), and guard strong clean prospects (4-5 cards).
    dirtied_clean_prospect = False
    if not (urgent or (finish and player["inFoot"])) and kind == "set" and details["dirty"]:
        if not target:
            nat_in_hand = (
                hand_rank_counts[details["rank"]]
                if hand_rank_counts is not None
                else sum(c["rank"] == details["rank"] for c in cards)
            )
            if nat_in_hand >= 6:
                dirtied_clean_prospect = True
                quality -= 620 if difficulty == "hard" else 480
            elif nat_in_hand == 5:
                dirtied_clean_prospect = True
                if not side["clean"]:
                    min_other = 5 if difficulty == "hard" else 4
                    other_clean = any(
                        m["kind"] == "set" and not m["dirty"] and len(m["cards"]) >= min_other
                        for m in side["melds"]
                    ) or (
                        hand_rank_counts is not None and any(
                            r != details["rank"] and r not in ("3", "Joker") and n >= 5
                            for r, n in hand_rank_counts.items()
                        )
                    )
                    if difficulty == "hard":
                        can_sac = other_clean and dirty and not side["dirty"] and not has_open_dirty
                        quality -= 100 if can_sac else 520
                    elif not (other_clean and dirty and not side["dirty"]):
                        quality -= 480
                elif difficulty == "hard" and _on("clean5_v2"):
                    if dirty and not side["dirty"] and not has_open_dirty:
                        quality -= 100 if player["inFoot"] else 260
                    else:
                        quality -= 380
        elif not target["complete"] and not target["dirty"]:
            if len(existing) == 6 or (
                hand_rank_counts is not None and len(existing) + hand_rank_counts[target["rank"]] >= 7
            ):
                dirtied_clean_prospect = True
                quality -= 620 if difficulty == "hard" else 480
            elif len(existing) == 5:
                dirtied_clean_prospect = True
                if not side["clean"]:
                    min_other = 5 if difficulty == "hard" else 4
                    other_clean = any(
                        m is not target and m["kind"] == "set" and not m["dirty"] and len(m["cards"]) >= min_other
                        for m in side["melds"]
                    )
                    if difficulty == "hard":
                        can_sac = other_clean and dirty and not side["dirty"] and not has_open_dirty
                        quality -= 100 if can_sac else 520
                    elif not (other_clean and dirty and not side["dirty"]):
                        quality -= 480
                elif difficulty == "hard" and _on("clean5_v2"):
                    if dirty and not side["dirty"] and not has_open_dirty:
                        quality -= 100 if player["inFoot"] else 260
                    else:
                        quality -= 380
            elif not side["clean"] and len(existing) == 4 and difficulty == "hard":
                other_clean = any(
                    m is not target and m["kind"] == "set" and not m["dirty"] and len(m["cards"]) >= 4
                    for m in side["melds"]
                )
                if not other_clean:
                    quality -= 350
    return points, quality, bool(clean), bool(dirty), dirtied_clean_prospect


def _meld_options(view, hand, difficulty, pickup, *, finish=False):
    """One bucket per destination, plus alternative new sets and natural runs.

    Run buckets bind exact physical cards first; set buckets use precomputed
    count templates and dynamically assign unused identical cards during beam
    expansion so distinct wilds and same-rank naturals never collide.
    """
    player, side = _context(view)
    urgent = _urgent(view, player)
    threat = _table_threat(view, player)
    team_size = sum(1 for p in view["players"] if p["team"] == player["team"])
    has_open_dirty = any(
        m["kind"] == "set" and not m["complete"] and m["dirty"] and len(m["cards"]) >= 4
        for m in side["melds"]
    )
    index = {card["id"]: i for i, card in enumerate(hand)}
    hand_rank_counts = Counter(card["rank"] for card in hand)
    hand_size = len(hand) - (1 if pickup else 0)
    buckets = []

    def eval_group(cards, *, target=None, kind="set"):
        return _eval_meld_group(
            side, player, difficulty, cards,
            target=target, kind=kind, pickup=pickup,
            urgent=urgent, finish=finish, hand_rank_counts=hand_rank_counts,
            hand_size=hand_size, has_open_dirty=has_open_dirty,
        )

    def run_bucket(selections, *, target=None):
        options = []
        seen = set()
        for cards in selections:
            mask = sum(1 << index[card["id"]] for card in cards)
            if not cards or mask in seen:
                continue
            seen.add(mask)
            evaluated = eval_group(cards, target=target, kind="run")
            if evaluated is None:
                continue
            points, quality, clean, dirty, dirtied_clean = evaluated
            group = {"cardIds": [c["id"] for c in cards]}
            group.update({"meldId": target["id"]} if target else {"kind": "run"})
            options.append((mask, group, points, quality, clean, dirty, dirtied_clean))
        if options:
            buckets.append(("run", options))

    pickup_card = next((c for c in hand if c["id"] == pickup), None) if pickup else None
    non_pickup_by_rank = defaultdict(list)
    for card in hand:
        if card["id"] != pickup:
            non_pickup_by_rank[card["rank"]].append(card)
    suit_run_buckets = Counter()

    def run_selections(existing=(), *, only_suit=None):
        suit = existing[0]["suit"] if existing else only_suit
        for candidate_suit in ([suit] if suit else ("clubs", "diamonds", "hearts", "spades")):
            by_rank = defaultdict(list)
            for c in hand:
                if c["suit"] == candidate_suit and c["rank"] in RANKS:
                    by_rank[c["rank"]].append(c)
            if not by_rank:
                continue
            sequences = []
            if existing:
                low = min(RANKS.index(c["rank"]) for c in existing)
                high = max(RANKS.index(c["rank"]) for c in existing)
                left, right = [], []
                for i in range(low - 1, -1, -1):
                    if RANKS[i] not in by_rank:
                        break
                    left.append(RANKS[i])
                for i in range(high + 1, len(RANKS)):
                    if RANKS[i] not in by_rank:
                        break
                    right.append(RANKS[i])
                for a in range(len(left) + 1):
                    for b in range(len(right) + 1):
                        if a or b:
                            sequences.append([*left[:a], *right[:b]])
            else:
                if difficulty == "hard" and not side["opened"] and _on("run_open_34"):
                    minimum = 3
                elif difficulty == "hard" and team_size >= 2 and threat == 0:
                    minimum = 5
                else:
                    minimum = 6
                for start in range(len(RANKS)):
                    seq = []
                    for rank in RANKS[start:]:
                        if rank not in by_rank:
                            break
                        seq.append(rank)
                        if len(seq) >= minimum:
                            # On Hard, require a 5-card run to be open on both ends
                            # once opened so we don't strand a one-ended stub.
                            if len(seq) == 5 and side["opened"] and (start == 0 or start + 5 == len(RANKS)):
                                continue
                            sequences.append(seq[:])
            if not sequences:
                continue
            bucket_ord = suit_run_buckets[candidate_suit]
            suit_run_buckets[candidate_suit] += 1
            suit_pickup = (
                pickup_card
                if (pickup_card and pickup_card["suit"] == candidate_suit
                    and pickup_card["rank"] in RANKS and len(existing) != 6)
                else None
            )
            for seq in sequences:
                hand_lists = [
                    [c for c in by_rank[r] if c["id"] != pickup]
                    for r in seq
                ]
                if any(not lst for lst in hand_lists) and suit_pickup is None:
                    continue
                max_hand = max((len(lst) for lst in hand_lists), default=0)
                layers = max(1, min(max_hand, bucket_ord + 1)) if max_hand else 1
                for layer in range(layers):
                    cards = [
                        lst[min(layer, len(lst) - 1)] if lst else suit_pickup
                        for lst in hand_lists
                    ]
                    yield cards
                    if suit_pickup is not None and suit_pickup["rank"] in seq:
                        p_idx = seq.index(suit_pickup["rank"])
                        if cards[p_idx]["id"] != suit_pickup["id"]:
                            with_pickup = cards[:]
                            with_pickup[p_idx] = suit_pickup
                            yield with_pickup

    # Consider runs before sets so the search can preserve their physical cards.
    for candidate_suit in ("clubs", "diamonds", "hearts", "spades"):
        run_bucket(run_selections(only_suit=candidate_suit))
    for target in side["melds"]:
        if target["kind"] == "run":
            run_bucket(run_selections(target["cards"]), target=target)

    def set_bucket(rank, target=None):
        existing = target["cards"] if target else []
        if difficulty == "hard" and target and target["complete"] and rank == "2" and not (urgent or finish):
            # Save 2s as wildcards rather than padding a completed book of 2s.
            nat_cards = []
        else:
            nat_cards = non_pickup_by_rank[rank]
        two_cards = [] if rank == "2" else non_pickup_by_rank["2"]
        jok_cards = non_pickup_by_rank["Joker"]

        pickup_role = None
        if pickup_card is not None and not (target and len(existing) == 6):
            if pickup_card["rank"] == rank:
                pickup_role = "nat"
            elif rank != "2" and pickup_card["rank"] == "2":
                pickup_role = "two"
            elif pickup_card["rank"] == "Joker":
                pickup_role = "jok"

        has_sibling_open = bool(
            target and not target["complete"] and any(
                m is not target and m["kind"] == "set" and not m["complete"] and m["rank"] == rank
                for m in side["melds"]
            )
        )
        old_naturals = sum(c["rank"] == rank for c in existing)
        old_wilds = len(existing) - old_naturals
        templates = []
        pickup_flags = (False, True) if pickup_role is not None else (False,)
        for use_pickup in pickup_flags:
            p_nat = 1 if (use_pickup and pickup_role == "nat") else 0
            p_two = 1 if (use_pickup and pickup_role == "two") else 0
            p_jok = 1 if (use_pickup and pickup_role == "jok") else 0
            p_wild = p_two + p_jok
            if has_sibling_open:
                max_n = min(len(nat_cards), max(0, 7 - len(existing) - p_nat))
            elif finish and player["inFoot"]:
                max_n = len(nat_cards)
            else:
                max_n = min(len(nat_cards), 7)
            for n in range(max_n + 1):
                total_n = n + p_nat
                limit = max(0, old_naturals + total_n - old_wilds - 1)
                if target and target["complete"]:
                    # A closed dirty book earns no new bonus. Save hand wildcards
                    # for clearing the hand or avoiding imminent debt, though a
                    # discarded wild is lost if passed up.
                    if not target["dirty"]:
                        limit = 0
                    elif not (urgent or finish):
                        limit = min(limit, p_wild)
                if finish and player["inFoot"]:
                    room = limit
                elif target and target["complete"] and target["dirty"]:
                    room = 3
                else:
                    room = max(0, 7 - len(existing) - total_n)
                limit = min(limit, room)
                if p_wild > limit:
                    continue
                rem_w = limit - p_wild
                for w2 in range(min(len(two_cards), rem_w) + 1):
                    for wj in range(min(len(jok_cards), rem_w - w2) + 1):
                        total_cards = total_n + p_wild + w2 + wj
                        if not total_cards or (not target and total_cards < 3):
                            continue
                        sample = nat_cards[:n] + two_cards[:w2] + jok_cards[:wj]
                        if use_pickup:
                            sample.append(pickup_card)
                        evaluated = eval_group(sample, target=target, kind="set")
                        if evaluated is None:
                            continue
                        points, quality, clean, dirty, dirtied_clean = evaluated
                        templates.append((n, w2, wj, use_pickup, points, quality, clean, dirty, dirtied_clean))
        if templates:
            nat_items = [(c["id"], 1 << index[c["id"]]) for c in nat_cards]
            two_items = [(c["id"], 1 << index[c["id"]]) for c in two_cards]
            jok_items = [(c["id"], 1 << index[c["id"]]) for c in jok_cards]
            p_item = (pickup_card["id"], 1 << index[pickup_card["id"]]) if pickup_role is not None else None
            target_spec = {"meldId": target["id"]} if target else {"kind": "set"}
            buckets.append(("set", target_spec, nat_items, two_items, jok_items, p_item, templates))

    for target in sorted(side["melds"], key=lambda m: (m["complete"], -len(m["cards"]))):
        if target["kind"] == "set":
            set_bucket(target["rank"], target)

    if difficulty == "hard" and _on("bucket_order"):
        def rank_key(rank):
            cnt = len(non_pickup_by_rank[rank]) + (1 if pickup_card and pickup_card["rank"] == rank else 0)
            return (rank == "2" and cnt < 5, -cnt, -_RANK_VALUE[rank], -_RANK_ORDER.get(rank, -1))
        new_ranks = sorted([*RANKS, "2"], key=rank_key)
    else:
        new_ranks = [*RANKS, "2"]
    for rank in new_ranks:
        set_bucket(rank)
    return buckets


def _search_plan_details(view, difficulty, pickup=None, *, finish=False, hold_go_out=False):
    player, side = _context(view)
    hand = view["hand"] + ([view["discard"]] if pickup else [])
    if not hand:
        return [], 0
    required = 1 << (len(hand) - 1) if pickup else 0
    # mask, groups, opening points, quality, clean book, dirty book, clean books added, clean prospects dirtied
    beam = [(0, [], 0, 0, bool(side["clean"]), bool(side["dirty"]), 0, 0)]
    width = 28 if difficulty == "hard" else 10
    threat = _table_threat(view, player)
    urgent = _urgent(view, player)
    hand_rank_counts = Counter(card["rank"] for card in hand)
    total_clean_prospects = (
        sum(1 for m in side["melds"] if m["kind"] == "set" and not m["complete"] and not m["dirty"] and len(m["cards"]) >= 5)
        + sum(1 for r, n in hand_rank_counts.items() if r not in ("3", "Joker") and n >= 5)
    )
    if difficulty != "hard" or threat >= 3 or finish or (player["inFoot"] and side["clean"] and side["dirty"]):
        idle_wild = 0
    elif threat == 2:
        idle_wild = 15
    else:
        idle_wild = 35

    def score(plan):
        mask, groups, points, quality, clean, dirty, _, clean_dirtied = plan
        remaining = len(hand) - mask.bit_count() + bool(pickup)
        if groups:
            if clean and not side["clean"]:
                quality += 180
            if dirty and not side["dirty"]:
                quality += 180
            if not side["opened"] and points >= side["opening"]:
                quality += 120
            if not player["inFoot"] and not pickup and view["phase"] == "play":
                if len(hand) == mask.bit_count():
                    quality += 180  # Playing into the foot preserves this turn.
                elif finish and remaining == 1:
                    quality += 90  # On Pass 2, discarding into the foot beats idle wilds.
            elif (player["inFoot"] and not hold_go_out and remaining == 1
                  and clean and dirty and (pickup or view["phase"] == "play")):
                quality += 900
            if (difficulty == "hard" and not urgent and not (finish and player["inFoot"])
                    and clean_dirtied > 0):
                if not side["clean"] and not clean and clean_dirtied >= total_clean_prospects:
                    quality -= 500 * clean_dirtied
                elif clean_dirtied >= 2:
                    quality -= 420 * (clean_dirtied - 1)
        if idle_wild:
            quality += sum(idle_wild for i, card in enumerate(hand) if not (mask & (1 << i)) and card["wild"])
        return quality

    def rank(plan):
        mask, _, points, _, _, _, _, _ = plan
        # Preserve opening/pickup candidates even when an attractive partial plan
        # cannot meet those mandatory constraints.
        return (not required or bool(mask & required), side["opened"] or points >= side["opening"], score(plan), points)

    for bucket in _meld_options(view, hand, difficulty, pickup, finish=finish):
        expanded = list(beam)
        if bucket[0] == "run":
            options = bucket[1]
            for mask, groups, points, quality, clean, dirty, clean_books, clean_dirtied in beam:
                if len(groups) >= MAX_MELD_GROUPS:
                    continue
                need_pickup_slot = bool(required and not (mask & required) and len(groups) == MAX_MELD_GROUPS - 1)
                for used, group, value, gain, new_clean, new_dirty, dirtied_clean in options:
                    if mask & used or (need_pickup_slot and not (used & required)):
                        continue
                    combined = mask | used
                    has_clean, has_dirty = clean or new_clean, dirty or new_dirty
                    remaining = len(hand) - combined.bit_count() + bool(pickup)
                    if player["inFoot"] and (
                        remaining < 1 or (remaining == 1 and (hold_go_out or not (has_clean and has_dirty)))
                    ):
                        continue
                    expanded.append((
                        combined, [*groups, group], points + value, quality + gain,
                        has_clean, has_dirty, clean_books + new_clean, clean_dirtied + dirtied_clean,
                    ))
        else:
            _, target_spec, nat_items, two_items, jok_items, p_item, templates = bucket
            for mask, groups, points, quality, clean, dirty, clean_books, clean_dirtied in beam:
                if len(groups) >= MAX_MELD_GROUPS:
                    continue
                need_pickup_slot = bool(required and not (mask & required) and len(groups) == MAX_MELD_GROUPS - 1)
                avail_nat = [item for item in nat_items if not (mask & item[1])]
                avail_two = [item for item in two_items if not (mask & item[1])]
                avail_jok = [item for item in jok_items if not (mask & item[1])]
                pickup_avail = p_item is not None and not (mask & required)
                n_avail, w2_avail, wj_avail = len(avail_nat), len(avail_two), len(avail_jok)
                for n, w2, wj, use_pickup, value, gain, new_clean, new_dirty, dirtied_clean in templates:
                    if n > n_avail or w2 > w2_avail or wj > wj_avail:
                        continue
                    if use_pickup:
                        if not pickup_avail:
                            continue
                    elif need_pickup_slot:
                        continue
                    used = 0
                    card_ids = []
                    for cid, bit in avail_nat[:n]:
                        used |= bit
                        card_ids.append(cid)
                    for cid, bit in avail_two[:w2]:
                        used |= bit
                        card_ids.append(cid)
                    for cid, bit in avail_jok[:wj]:
                        used |= bit
                        card_ids.append(cid)
                    if use_pickup:
                        used |= p_item[1]
                        card_ids.append(p_item[0])
                    combined = mask | used
                    has_clean, has_dirty = clean or new_clean, dirty or new_dirty
                    remaining = len(hand) - combined.bit_count() + bool(pickup)
                    if player["inFoot"] and (
                        remaining < 1 or (remaining == 1 and (hold_go_out or not (has_clean and has_dirty)))
                    ):
                        continue
                    group = {"cardIds": card_ids, **target_spec}
                    expanded.append((
                        combined, [*groups, group], points + value, quality + gain,
                        has_clean, has_dirty, clean_books + new_clean, clean_dirtied + dirtied_clean,
                    ))
        ordered = sorted(expanded, key=rank, reverse=True)
        unique = {}
        # When finishing in the foot, dirty wild-stuffing templates on an early
        # open pile can fill the beam and evict clean completions. Reserve slots
        # within width for the best clean-preserving and highest-clean-count states.
        if finish and player["inFoot"]:
            max_clean = max(p[6] for p in ordered)
            max_clean_slots = (3 if side["dirty"] else 2) if max_clean > 0 else 0
            clean_reserve = min((3 if not side["dirty"] else 0) + max_clean_slots, width // 2)
            primary = width - clean_reserve
        else:
            max_clean = 0
            max_clean_slots = 0
            primary = width
        stop = len(ordered)
        for idx, plan in enumerate(ordered):
            key = (plan[0], plan[4], plan[5], plan[7])
            if key not in unique:
                unique[key] = plan
                if len(unique) == primary:
                    stop = idx + 1
                    break
        if finish and player["inFoot"] and stop < len(ordered):
            tail = ordered[stop:]
            if not side["dirty"]:
                added = 0
                for plan in tail:
                    if plan[5]:
                        continue
                    key = (plan[0], plan[4], plan[5], plan[7])
                    if key not in unique:
                        unique[key] = plan
                        added += 1
                        if added == 3 or len(unique) == width:
                            break
            if max_clean_slots and len(unique) < width:
                added = 0
                for plan in tail:
                    if plan[6] < max_clean:
                        continue
                    key = (plan[0], plan[4], plan[5], plan[7])
                    if key not in unique:
                        unique[key] = plan
                        added += 1
                        if added == max_clean_slots or len(unique) == width:
                            break
            if len(unique) < width:
                for plan in tail:
                    key = (plan[0], plan[4], plan[5], plan[7])
                    if key not in unique:
                        unique[key] = plan
                        if len(unique) == width:
                            break
        # When unopened, reserve a few beam slots for highest raw opening points
        # so multi-pile 90/120 openings are not pruned before combining.
        if not side["opened"]:
            reserve_slots = 6 if difficulty == "hard" else 2
            extra = 0
            for plan in sorted(
                expanded,
                key=lambda p: (not required or bool(p[0] & required), p[2], score(p)),
                reverse=True,
            ):
                key = (plan[0], plan[4], plan[5], plan[7])
                if key not in unique:
                    unique[key] = plan
                    extra += 1
                    if extra == reserve_slots:
                        break
        beam = list(unique.values())

    def eligible(plan):
        mask, _, points, _, clean, dirty, _, _ = plan
        remaining = len(hand) - mask.bit_count() + bool(pickup)
        if required and not (mask & required):
            return False
        if not side["opened"] and points < side["opening"]:
            return False
        # The second pass may use a closed book only to reach the foot (by
        # playing or discarding out) or leave a legal going-out discard.
        return not finish or (
            remaining <= 1 and (not player["inFoot"] or (not hold_go_out and remaining == 1 and clean and dirty))
        )

    valid = [plan for plan in beam if eligible(plan)]
    if not valid:
        idle = sum(idle_wild for card in view["hand"] if card["wild"])
        return [], idle
    best = max(valid, key=rank)
    return best[1], score(best)


def _search_plan(view, difficulty, pickup=None, *, finish=False):
    return _search_plan_details(view, difficulty, pickup, finish=finish)[0]


def _can_finish_upgrade(view, player, side, *, extra_card=None):
    cards = (*view["hand"], extra_card) if extra_card is not None else view["hand"]
    if not any(c["wild"] for c in cards):
        return False
    if any(
        m["kind"] == "set" and (
            (m["complete"] and (m["dirty"] or m["rank"] == "2"))
            or (player["inFoot"] and not m["complete"] and len(m["cards"]) >= 3)
        )
        for m in side["melds"]
    ):
        return True
    if player["inFoot"]:
        counts = Counter(c["rank"] for c in cards if c["rank"] not in ("3", "Joker"))
        return any(n >= 5 for n in counts.values())
    # Allow a small 2s pile on the finish pass if it is the only way to enter the foot.
    if len(cards) <= 6 and sum(c["rank"] == "2" for c in cards) >= 3:
        return True
    return False


def _score_plan_groups(view, difficulty, groups, pickup=None, *, finish=True):
    """Score an existing meld plan under consistent pass terms (e.g. finish=True)."""
    player, side = _context(view)
    hand = view["hand"] + ([view["discard"]] if pickup else [])
    by_id = {card["id"]: card for card in hand}
    melds_by_id = {m["id"]: m for m in side["melds"]}
    urgent = _urgent(view, player)
    hand_rank_counts = Counter(card["rank"] for card in hand)
    hand_size = len(view["hand"])
    has_open_dirty = any(
        m["kind"] == "set" and not m["complete"] and m["dirty"] and len(m["cards"]) >= 4
        for m in side["melds"]
    )
    points = 0
    quality = 0
    clean = bool(side["clean"])
    dirty = bool(side["dirty"])
    used = 0
    for group in groups:
        target = melds_by_id[group["meldId"]] if "meldId" in group else None
        kind = target["kind"] if target else group["kind"]
        cards = [by_id[cid] for cid in group["cardIds"]]
        evaluated = _eval_meld_group(
            side, player, difficulty, cards,
            target=target, kind=kind, pickup=pickup,
            urgent=urgent, finish=finish, hand_rank_counts=hand_rank_counts,
            hand_size=hand_size, has_open_dirty=has_open_dirty,
        )
        if evaluated is None:
            return float("-inf")
        g_points, g_quality, g_clean, g_dirty, _ = evaluated
        points += g_points
        quality += g_quality
        clean = clean or g_clean
        dirty = dirty or g_dirty
        used += len(cards)
    remaining = len(hand) - used + bool(pickup)
    if groups:
        if clean and not side["clean"]:
            quality += 180
        if dirty and not side["dirty"]:
            quality += 180
        if not side["opened"] and points >= side["opening"]:
            quality += 120
        if not player["inFoot"] and not pickup and view["phase"] == "play":
            if used == len(hand):
                quality += 180
            elif finish and remaining == 1:
                quality += 90
        elif player["inFoot"] and remaining == 1 and clean and dirty and (pickup or view["phase"] == "play"):
            quality += 900
    return quality


def plan_melds(view, difficulty=DEFAULT_DIFFICULTY):
    validate_difficulty(difficulty)
    if difficulty == "easy":
        return _simple_plan_melds(view)
    player, side = _context(view)
    hold_go_out = _should_hold_go_out(view, player, side, difficulty)
    groups, base_score = _search_plan_details(view, difficulty, hold_go_out=hold_go_out)
    remaining = len(view["hand"]) - sum(len(g["cardIds"]) for g in groups)
    pass1_goes_out = player["inFoot"] and not hold_go_out and bool(groups) and remaining == 1
    if not hold_go_out and (pass1_goes_out or _can_finish_upgrade(view, player, side)):
        finish_groups, finish_score = _search_plan_details(view, difficulty, finish=True, hold_go_out=False)
        if finish_groups:
            if player["inFoot"]:
                if not pass1_goes_out or finish_score > _score_plan_groups(view, difficulty, groups, finish=True):
                    return finish_groups
            else:
                finish_remaining = len(view["hand"]) - sum(len(g["cardIds"]) for g in finish_groups)
                if finish_remaining <= remaining and finish_score > base_score:
                    return finish_groups
    return groups


def _decide_red_three(view, difficulty, player, side):
    """Decide whether to expose, replace, or hold red threes in hand.

    Returns a command when a red-three action (or opening meld before exposing)
    should execute now, or None to hold the red threes and continue normally.
    Replacing before melding ensures the free replacement card is available for
    this turn's melds whenever we choose not to hold.
    """
    hand = view["hand"]
    red = [card for card in hand if card["redThree"]]
    if not red:
        return None
    non_red = [card for card in hand if not card["redThree"]]
    exposed = sum(len(p["redThrees"]) for p in view["players"] if p["team"] == player["team"])
    reserve = 0 if not player["inFoot"] else 1 if side["clean"] and side["dirty"] else 2
    exposable = min(len(red), max(0, len(hand) - reserve))

    # 1. Open first if doing so immediately qualifies 3+ red threes on this turn.
    if difficulty != "easy" and not side["opened"] and exposed + len(red) >= 3:
        groups = plan_melds(view, difficulty)
        if groups:
            return {"type": "meld", "groups": groups}

    # 2. Expose immediately whenever our side is opened and reaches/extends 3+.
    may_expose = side["opened"] and exposable > 0 and (exposed >= 3 or exposed + exposable >= 3)
    if may_expose:
        if not player["inFoot"] and len(red) == len(hand):
            return {"type": "red_three", "cardIds": [c["id"] for c in red], "expose": True}
        return {"type": "red_three", "cardId": red[0]["id"], "expose": True}

    # 3. Foot-top combo (Hard): if opened, in hand, footTop is a red three,
    # and exposing hand reds + footTop reaches 3+, play into the foot on this
    # same turn so footTop can be exposed immediately with zero risk.
    foot_top_red = bool(not player["inFoot"] and view.get("footTop") and view["footTop"]["redThree"])
    if difficulty == "hard" and side["opened"] and foot_top_red and exposed + len(red) + 1 >= 3:
        if not non_red:
            return {"type": "red_three", "cardIds": [c["id"] for c in red], "expose": True}
        groups = plan_melds(view, difficulty)
        if groups:
            melded_ids = {cid for g in groups for cid in g["cardIds"]}
            if all(c["id"] in melded_ids for c in non_red):
                return {"type": "meld", "groups": groups}

    # 4. When the stock is empty, replacing a red three ends the round
    # immediately without melding or discarding; let plan_melds and normal
    # discard run first whenever any non-red card exists.
    if view["stockCount"] == 0 and non_red:
        return None
    # Replace immediately if no non-red card exists, round-end danger is near,
    # or fewer than 3 red threes remain reachable for our side.
    if not non_red or _red_danger(view, player):
        return {"type": "red_three", "cardId": red[0]["id"], "expose": False}

    other_exposed = sum(len(p["redThrees"]) for p in view["players"] if p["team"] != player["team"])
    replaced_seen = len({
        e["card"]["id"] for e in view.get("tableEvents", [])
        if e.get("kind") == "replace" and e.get("card") and e["card"].get("redThree")
    })
    total_reds = 2 * view.get("decks", len(view["players"]) + 1)
    if total_reds - other_exposed - replaced_seen < 3:
        return {"type": "red_three", "cardId": red[0]["id"], "expose": False}

    # 5. If we already hold 3+ combined reds and are only blocked by foot reserve,
    # hold them and discard a non-red so next turn's draw exposes all 3 for +915.
    if difficulty != "easy" and exposed + len(red) >= 3:
        return None

    # 6. Decide whether to hold unexposed red threes or replace now before melding.
    if difficulty == "easy":
        hold = len(red) >= 2 and len(non_red) >= 3 and not (player["inFoot"] and side["clean"] and side["dirty"])
    else:
        threat = _table_threat(view, player)
        if difficulty == "medium":
            if exposed + len(red) >= 2:
                hold = len(non_red) >= (3 if (player["inFoot"] and side["clean"] and side["dirty"]) else 2)
            elif threat == 0 and not player["inFoot"]:
                hold = side["opened"] and len(non_red) >= 6
            else:
                hold = False
        else:
            # Hard: weigh red-three holding against going-out threat, team size,
            # and post-meld non-red count so replacement cards participate in
            # this turn's melds when melding would drop us below hold threshold.
            team_size = sum(1 for p in view["players"] if p["team"] == player["team"])
            if exposed + len(red) >= 2 or (foot_top_red and len(red) == 1):
                min_non_red = 3 if (player["inFoot"] and side["clean"] and side["dirty"]) else 2
                hold = len(non_red) >= min_non_red
            elif threat == 0 and not player["inFoot"] and team_size >= 2:
                min_non_red = 5
                hold = side["opened"] and len(non_red) >= min_non_red
            else:
                min_non_red = 0
                hold = False
            if hold and side["opened"] and _on("red3_v2"):
                planned = plan_melds(view, difficulty)
                if planned:
                    melded_non_red = sum(len(g["cardIds"]) for g in planned)
                    if len(non_red) - melded_non_red < min_non_red:
                        hold = False

    if hold:
        return None
    return {"type": "red_three", "cardId": red[0]["id"], "expose": False}


def _extract_next_player_history(view, next_player):
    """Read public tableEvents for ranks next_player recently discarded or declined."""
    next_id = next_player["id"]
    next_team_ids = {p["id"] for p in view["players"] if p["team"] == next_player["team"]}
    next_discarded = set()
    team_discarded = set()
    next_declined = set()
    last_discard_rank = None
    for event in view.get("tableEvents", []):
        kind = event.get("kind")
        pid = event.get("playerId")
        card = event.get("card")
        if kind == "foot":
            if pid == next_id:
                next_discarded.clear()
                next_declined.clear()
            last_discard_rank = None
            continue
        if kind == "discard":
            if card and not event.get("faceDown") and card["rank"] not in ("3", "2", "Joker"):
                last_discard_rank = card["rank"]
                if pid == next_id:
                    next_discarded.add(card["rank"])
                elif pid in next_team_ids:
                    team_discarded.add(card["rank"])
            else:
                last_discard_rank = None
            continue
        if kind == "draw" and pid == next_id and last_discard_rank is not None:
            next_declined.add(last_discard_rank)
        last_discard_rank = None
    return next_discarded, team_discarded, next_declined


def _in_hand_flush_draw_bonus(cards):
    """Return discard-protection weights for 4+ card same-suit sequences in hand."""
    bonus = {}
    by_suit = defaultdict(set)
    for card in cards:
        if card["rank"] in RANKS:
            by_suit[card["suit"]].add(_RANK_ORDER[card["rank"]])
    for suit, indices in by_suit.items():
        if len(indices) < 4:
            continue
        ordered = sorted(indices)
        run = [ordered[0]]
        for idx in ordered[1:]:
            if idx == run[-1] + 1:
                run.append(idx)
            else:
                if len(run) >= 4:
                    weight = 65 if len(run) >= 6 else 50 if len(run) == 5 else 32
                    for pos in run:
                        bonus[(suit, RANKS[pos])] = weight
                run = [idx]
        if len(run) >= 4:
            weight = 65 if len(run) >= 6 else 50 if len(run) == 5 else 32
            for pos in run:
                bonus[(suit, RANKS[pos])] = weight
    return bonus


def decide(view, difficulty=DEFAULT_DIFFICULTY):
    validate_difficulty(difficulty)
    if view["phase"] == "choose":
        return choose_pile(view, difficulty)
    if view["phase"] == "draw":
        top = view.get("discard")
        if (difficulty != "easy" and not view.get("pickupDrawPending")
                and top and top["rank"] != "3"
                and view["stockCount"] >= 1):
            player, side = _context(view)
            hold_go_out = _should_hold_go_out(view, player, side, difficulty)
            groups, pickup_score = _search_plan_details(
                view, difficulty, pickup=top["id"], hold_go_out=hold_go_out
            )
            pass1_goes_out = player["inFoot"] and not hold_go_out and bool(groups) and (
                len(view["hand"]) + 1 - sum(len(g["cardIds"]) for g in groups) == 0
            )
            pickup_goes_out = pass1_goes_out
            if (player["inFoot"] and not hold_go_out
                    and (pass1_goes_out or _can_finish_upgrade(view, player, side, extra_card=top))):
                finish_groups, finish_score = _search_plan_details(
                    view, difficulty, pickup=top["id"], finish=True, hold_go_out=False
                )
                if finish_groups:
                    pickup_goes_out = True
                    if not pass1_goes_out:
                        groups, pickup_score = finish_groups, finish_score
                    else:
                        pass1_finish_score = _score_plan_groups(
                            view, difficulty, groups, pickup=top["id"], finish=True
                        )
                        if finish_score > pass1_finish_score:
                            groups, pickup_score = finish_groups, max(pickup_score, finish_score)
                        else:
                            pickup_score = max(pickup_score, pass1_finish_score)
            if groups:
                base_groups, base_score = _search_plan_details(view, difficulty, hold_go_out=hold_go_out)
                draw_count_val = view.get("drawCount", 2)
                if difficulty != "hard":
                    # Medium takes useful pickups eagerly, while rejecting pickups
                    # that only work by ruining a protected clean book.
                    if pickup_score - base_score >= -10:
                        return {"type": "pickup", "groups": groups}
                else:
                    if pickup_goes_out:
                        base_rem = len(view["hand"]) - sum(len(g["cardIds"]) for g in base_groups)
                        base_goes_out = player["inFoot"] and bool(base_groups) and base_rem == 1
                        if not base_goes_out or pickup_score >= _score_plan_groups(view, difficulty, base_groups, finish=True):
                            return {"type": "pickup", "groups": groups}
                    if not _on("pickup_v2"):
                        clearing = not player["inFoot"] or (side["clean"] and side["dirty"])
                        if _urgent(view, player) or (clearing and draw_count_val <= 2):
                            threshold = 1
                        else:
                            threshold = 35 + 40 * max(0, draw_count_val - 2)
                        if pickup_score - base_score >= threshold:
                            return {"type": "pickup", "groups": groups}
                        return {"type": "draw"}
                    melds_by_id = {m["id"]: m for m in side["melds"]}
                    hand_by_id = {c["id"]: c for c in view["hand"]}
                    all_by_id = {**hand_by_id, top["id"]: top}
                    used_ids = {cid for g in groups for cid in g["cardIds"]}
                    pickup_remaining = len(view["hand"]) + 1 - len(used_ids)
                    opens_side = not side["opened"]
                    completes_book = False
                    burns_hand_wild = False
                    only_closed_book = True
                    for g in groups:
                        target = melds_by_id[g["meldId"]] if "meldId" in g else None
                        if not (target and target["complete"]):
                            only_closed_book = False
                        g_cards = [all_by_id[cid] for cid in g["cardIds"]]
                        kind = target["kind"] if target else g["kind"]
                        details = meld_details([*(target["cards"] if target else []), *g_cards], kind, existing=target)
                        newly_done = details["complete"] and not (target and target["complete"])
                        if newly_done:
                            completes_book = True
                        elif any(c["wild"] and c["rank"] != details["rank"] and c["id"] != top["id"] for c in g_cards):
                            burns_hand_wild = True
                    urgent = _urgent(view, player)
                    near_foot = not player["inFoot"] and (len(view["hand"]) <= 5 or pickup_remaining <= 2)
                    clearing_foot = (
                        player["inFoot"] and side["clean"] and side["dirty"]
                        and not hold_go_out and (len(view["hand"]) <= 6 or pickup_remaining <= 3)
                    )
                    clearing = near_foot or clearing_foot
                    if urgent or opens_side or completes_book or (clearing and draw_count_val <= 2):
                        threshold = 1
                    elif not player["inFoot"] and draw_count_val <= 2:
                        threshold = 38
                    else:
                        threshold = 35 + 40 * max(0, draw_count_val - 2)
                    if not urgent and not opens_side and not completes_book:
                        if only_closed_book and not top["wild"] and not (clearing and draw_count_val <= 2):
                            threshold += 45
                        if burns_hand_wild and len(view["hand"]) >= 5 and not near_foot:
                            threshold += 55
                    if pickup_score - base_score >= threshold:
                        return {"type": "pickup", "groups": groups}
        return {"type": "draw"}

    player, side = _context(view)
    red_cmd = _decide_red_three(view, difficulty, player, side)
    if red_cmd is not None:
        return red_cmd

    groups = plan_melds(view, difficulty)
    if groups:
        return {"type": "meld", "groups": groups}

    discardable = [card for card in view["hand"] if not card["redThree"]]
    if not discardable:
        return {"type": "red_three", "cardId": view["hand"][0]["id"], "expose": False}

    counts = Counter(card["rank"] for card in discardable)
    public_counts = Counter()
    decks = view.get("decks", len(view["players"]) + 1)
    own_melds = side["melds"]
    useful = {m["rank"] for m in own_melds if m["kind"] == "set"}
    useful_weight = {}
    if difficulty == "hard":
        for m in own_melds:
            if m["kind"] != "set":
                continue
            if not m["complete"]:
                w = (75 if not m["dirty"] else 62) if len(m["cards"]) >= 5 else (45 if not m["dirty"] else 38)
            else:
                w = 16
            if w > useful_weight.get(m["rank"], 0):
                useful_weight[m["rank"]] = w
    seat = next(i for i, p in enumerate(view["players"]) if p["id"] == player["id"])
    next_player = view["players"][(seat + 1) % len(view["players"])]
    next_side = view["sides"][next_player["team"]]
    threat = _table_threat(view, player) if difficulty == "hard" else 0
    urgent = difficulty == "hard" and _urgent(view, player)
    imminent = difficulty == "hard" and _imminent_end(view, player)
    next_clearing = not next_player["inFoot"] or (next_side["clean"] and next_side["dirty"])
    next_discarded = set()
    team_discarded = set()
    next_declined = set()
    if difficulty == "hard":
        next_open_ranks = {
            m["rank"] for m in next_side["melds"]
            if m["kind"] == "set" and not m["complete"]
        } if next_player["team"] != player["team"] else set()
        for table_side in view["sides"]:
            for meld in table_side["melds"]:
                for meld_card in meld["cards"]:
                    if not meld_card["wild"] and meld_card["rank"] not in next_open_ranks:
                        public_counts[meld_card["rank"]] += 1
        if next_player["team"] != player["team"]:
            next_discarded, team_discarded, next_declined = _extract_next_player_history(view, next_player)

    open_run_targets = {}
    flush_draw_bonus = {}
    if difficulty == "hard":
        for m in own_melds:
            if m["kind"] == "run":
                positions = sorted(RANKS.index(c["rank"]) for c in m["cards"])
                suit = m["rank"]
                steps = ((1, 18),) if m["complete"] else ((1, 35), (2, 14))
                for delta, bonus in steps:
                    if positions[0] - delta >= 0:
                        key = (suit, RANKS[positions[0] - delta])
                        open_run_targets[key] = max(open_run_targets.get(key, 0), bonus)
                    if positions[-1] + delta < len(RANKS):
                        key = (suit, RANKS[positions[-1] + delta])
                        open_run_targets[key] = max(open_run_targets.get(key, 0), bonus)
        if not imminent and threat <= 1:
            flush_draw_bonus = _in_hand_flush_draw_bonus(discardable)

    def feed_penalty(card):
        if difficulty != "hard" or next_player["team"] == player["team"]:
            return 0
        if not _on("feed_v2"):
            if not next_side["opened"] or (not side["opened"] and not card["wild"] and not urgent):
                return 0
            penalty = 0
            for meld in next_side["melds"]:
                if len(meld["cards"]) == 6:
                    continue
                try:
                    meld_details([*meld["cards"], card], meld["kind"], existing=meld)
                except ValueError:
                    continue
                if not meld["complete"]:
                    if meld["kind"] == "run" or len(meld["cards"]) >= 5 or card["wild"]:
                        penalty = max(penalty, 24)
                elif next_clearing:
                    penalty = max(penalty, 24 if urgent else 12)
            return penalty
        if not next_side["opened"]:
            if next_player["handCount"] < 2:
                return 0
            if card["wild"]:
                return 60
            if card["rank"] == "A":
                return 8 if next_side["opening"] >= 90 else 6
            if card["value"] >= 10:
                return 4 if next_side["opening"] >= 90 else 3
            return 0
        penalty = 0
        for meld in next_side["melds"]:
            if len(meld["cards"]) == 6:
                continue  # The discard cannot be used as a seventh card.
            try:
                meld_details([*meld["cards"], card], meld["kind"], existing=meld)
            except ValueError:
                continue
            if not meld["complete"]:
                if meld["kind"] == "run" or card["wild"]:
                    penalty = max(penalty, 60)
                else:
                    n = len(meld["cards"])
                    if n == 5:
                        penalty = max(penalty, 52 if not meld["dirty"] else 44)
                    elif n == 4:
                        penalty = max(penalty, 36 if not meld["dirty"] else 28)
                    else:
                        penalty = max(penalty, 24 if not meld["dirty"] else 20)
            else:
                if card["wild"]:
                    penalty = max(penalty, 55)
                elif next_clearing:
                    penalty = max(penalty, 32 if urgent else 24)
                else:
                    penalty = max(penalty, 10)
        if not side["opened"] and not card["wild"] and not urgent:
            penalty = int(penalty * 0.65)
        return penalty

    def discard_value(card):
        if card["rank"] == "3":
            return 1000 - card["value"]
        if card["wild"]:
            # Never throw a 2 over a non-wild card; only shed a 50-point Joker
            # when the round is genuinely about to end and the next opponent
            # cannot pick it up into a visible meld or pair it from hand.
            if card["rank"] == "Joker" and imminent:
                penalty = feed_penalty(card)
                next_can_pair = (
                    next_player["team"] != player["team"]
                    and next_player["handCount"] >= 2
                    and view["stockCount"] > 0
                )
                if penalty or next_can_pair:
                    return -20 - penalty
                return card["value"]
            return -10000 - card["value"]
        penalty = feed_penalty(card)
        if imminent:
            return card["value"] - penalty
        if urgent:
            own_w = useful_weight.get(card["rank"], 0)
            own_open = (40 if own_w >= 60 else 22 if own_w >= 35 else 0)
            run_w = int(0.6 * open_run_targets.get((card["suit"], card["rank"]), 0))
            pair_w = 10 * (counts[card["rank"]] - 1) if counts[card["rank"]] >= 2 else 0
            return card["value"] - penalty - own_open - run_w - pair_w
        if difficulty != "hard":
            val_term = -card["value"] if (difficulty == "medium" and not side["opened"]) else card["value"]
            return val_term - 15 * counts[card["rank"]] - (30 if card["rank"] in useful else 0)
        # Before opening, keep high-point cards (Aces/10s) to hit 50/90/120 faster.
        if not side["opened"]:
            val_term = -card["value"] * ((2.0 if side["opening"] >= 120 else 1.4 if side["opening"] >= 90 else 1.0) if _on("early_val_curve") else (1.4 if side["opening"] >= 90 else 1.0))
        elif _on("early_val_curve") and threat == 0 and not player["inFoot"]:
            val_term = -0.25 * card["value"]
        elif _on("early_val_curve") and threat == 1 and not player["inFoot"]:
            val_term = 0.5 * card["value"]
        else:
            val_term = card["value"]
        value = val_term - 28 * counts[card["rank"]] - useful_weight.get(card["rank"], 0) - penalty
        value -= open_run_targets.get((card["suit"], card["rank"]), 0)
        if _on("early_val_curve"):
            value -= flush_draw_bonus.get((card["suit"], card["rank"]), 0)
        # Prefer discarding ranks the next opponent recently discarded/declined
        # or ranks depleted on the table, unless doing so feeds the opponent.
        if not penalty:
            if card["rank"] in next_discarded:
                value += 10
            elif card["rank"] in next_declined:
                value += 6
            elif card["rank"] in team_discarded:
                value += 4
            value += min(12.0, 1.2 * (public_counts[card["rank"]] * 7.0 / decks))
        return value

    return {"type": "discard", "cardId": max(discardable, key=discard_value)["id"]}
