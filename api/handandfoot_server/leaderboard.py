"""Rank completed, server-owned account wins using current Cards profiles."""
from collections import Counter
import copy
from datetime import datetime, timezone
import re
import threading
import time
from flask import current_app, has_app_context
from .models import AchievementUnlock, DeletedAccount, MatchResult, db
from .result_categories import RESULT_CATEGORIES, result_category

LEADERBOARD_CACHE_TTL = 15.0
_CACHE_INIT_LOCK = threading.Lock()


def _cache_state(target):
    state = target.extensions.get("leaderboard_cache_state")
    if state is not None:
        return state
    with _CACHE_INIT_LOCK:
        state = target.extensions.get("leaderboard_cache_state")
        if state is None:
            cache = target.extensions.setdefault("leaderboard_cache", {})
            cache_lock = target.extensions.setdefault("leaderboard_cache_lock", threading.Lock())
            state = {"cache": cache, "lock": cache_lock, "generation": 0}
            target.extensions["leaderboard_cache_state"] = state
        return state


def invalidate_leaderboard_cache(app=None):
    target = app
    if target is None and has_app_context():
        target = current_app._get_current_object()
    if target is None:
        return
    state = _cache_state(target)
    with state["lock"]:
        state["generation"] += 1
        state["cache"].clear()


def _cache_context():
    if not has_app_context():
        return 0.0, None
    app = current_app._get_current_object()
    default_ttl = 0.0 if app.testing else LEADERBOARD_CACHE_TTL
    ttl = float(app.config.get("LEADERBOARD_CACHE_TTL", default_ttl))
    if ttl <= 0:
        return 0.0, None
    return ttl, _cache_state(app)


def standings(category, accounts):
    if category != "achievements" and category not in RESULT_CATEGORIES:
        raise ValueError("Choose Easy, Medium, Hard, or Multiplayer.")
    empty = {"monthly": [], "all_time": []}
    if accounts is None:
        return empty
    now_utc = datetime.now(timezone.utc)
    ttl, state = _cache_context()
    cache_key = (category, now_utc.year, now_utc.month, id(accounts))
    generation = None
    if state is not None:
        now_mono = time.monotonic()
        with state["lock"]:
            entry = state["cache"].get(cache_key)
            if entry is not None and entry[0] > now_mono:
                return copy.deepcopy(entry[1])
            generation = state["generation"]
    if category == "achievements":
        result = {"monthly": [], "all_time": achievement_rankings(accounts)}
    else:
        month = now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
        monthly, all_time = Counter(), Counter()
        deleted = {row.user_id for row in DeletedAccount.query.all()}
        for row in MatchResult.query.yield_per(200):
            data = row.payload
            if result_category(data) != category:
                continue
            winners = set()
            for player in data["players"]:
                key = player.get("key")
                match = re.fullmatch(r"account:([1-9][0-9]{0,18})", key) if isinstance(key, str) else None
                if not match or player["team"] not in data["winners"]:
                    continue
                uid = int(match[1])
                if uid >= 2**63 or uid in deleted or player.get("accountId", uid) != uid:
                    continue
                winners.add(uid)
            all_time.update(winners)
            if row.completed_at >= month:
                monthly.update(winners)
        # Release the DB transaction and connection before making synchronous HTTP calls.
        db.session.close()
        profiles = accounts.public_profiles(list(all_time)) if all_time else {}
        deleted = {row.user_id for row in DeletedAccount.query.all()}
        db.session.close()

        def ranked(counts):
            visible = [(profiles[uid], wins) for uid, wins in counts.items()
                       if uid in profiles and profiles[uid].email_verified and uid not in deleted]
            visible.sort(key=lambda item: (-item[1], item[0].username.lower(), item[0].id))
            return [{"rank": rank, "username": user.username, "profile_icon": user.profile_icon, "games_won": wins}
                    for rank, (user, wins) in enumerate(visible[:10], 1)]

        result = {"monthly": ranked(monthly), "all_time": ranked(all_time)}

    if state is not None:
        expires_at = time.monotonic() + ttl
        with state["lock"]:
            if state["generation"] == generation:
                state["cache"][cache_key] = (expires_at, copy.deepcopy(result))
    return result


def achievement_rankings(accounts):
    from collections import defaultdict
    from .achievements import achievement_count, summarize

    if accounts is None:
        return []
    results, unlocks = defaultdict(list), defaultdict(set)
    deleted = {row.user_id for row in DeletedAccount.query.all()}
    for row in MatchResult.query.order_by(MatchResult.completed_at, MatchResult.id).yield_per(200):
        seen = set()
        for player in row.payload["players"]:
            key = player.get("key")
            match = re.fullmatch(r"account:([1-9][0-9]{0,18})", key) if isinstance(key, str) else None
            if not match:
                continue
            uid = int(match[1])
            if uid >= 2**63 or uid in deleted or uid in seen or player.get("accountId", uid) != uid:
                continue
            seen.add(uid)
            results[uid].append((row.payload, player))
    for row in AchievementUnlock.query.all():
        if row.user_id not in deleted:
            unlocks[row.user_id].add(row.achievement_id)
    counts = {uid: achievement_count(summarize(results[uid], unlocks[uid])) for uid in results.keys() | unlocks.keys()}
    profile_ids = [uid for uid, count in counts.items() if count > 0]
    # Release the DB transaction and connection before making synchronous HTTP calls.
    db.session.close()
    profiles = accounts.public_profiles(profile_ids) if profile_ids else {}
    deleted = {row.user_id for row in DeletedAccount.query.all()}
    db.session.close()
    visible = [(profiles[uid], count) for uid, count in counts.items()
               if count > 0 and uid in profiles and profiles[uid].email_verified and uid not in deleted]
    visible.sort(key=lambda item: (-item[1], item[0].username.lower(), item[0].id))
    return [{"rank": i + 1, "username": p.username, "profile_icon": p.profile_icon, "achievement_count": count}
            for i, (p, count) in enumerate(visible[:10])]
