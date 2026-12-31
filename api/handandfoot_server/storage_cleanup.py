"""Retire detailed room state without deleting durable scores or achievements."""

import copy
import time

from .models import MatchResult, Receipt, Room, db

RETENTION_SECONDS = 24 * 60 * 60
CLEANUP_INTERVAL_SECONDS = 60 * 60
ABANDONED_LOBBY_SECONDS = 120
ABANDONED_PRACTICE_SECONDS = 7 * 24 * 60 * 60
ABANDONED_ACCOUNT_PRACTICE_SECONDS = 30 * 24 * 60 * 60


def mark_terminal(data, now=None):
    now = time.time() if now is None else now
    if data["status"] == "closed":
        data.setdefault("_closed_at", now)
    game = data.get("game")
    if (
        game
        and game["phase"] == "finished"
        and data.get("_finished_game") != game["matchId"]
    ):
        data.update(_finished_game=game["matchId"], _finished_at=now)


def compact(data):
    game = data.get("game")
    roster = game["players"] if game else data["players"]
    people = []
    for index, person in enumerate(roster):
        people.append(
            {
                key: person.get(key)
                for key in (
                    "id",
                    "key",
                    "accountId",
                    "name",
                    "profileIcon",
                    "cardBack",
                    "bot",
                    "lastSeen",
                    "away",
                )
            }
            | {"lobbySeat": index}
        )
    result = {
        key: data[key]
        for key in (
            "code",
            "capacity",
            "scoringMode",
            "playMode",
            "targetScore",
            "revision",
            "hostId",
            "token",
        )
    }
    result.update(
        _storage_pruned=True,
        _closed_at=data.get("_closed_at", data.get("_finished_at")),
        status="closed",
        closedReason=data.get("closedReason")
        or ("completed" if game and game["phase"] == "finished" else None),
        botDifficulty=data.get("botDifficulty", "medium"),
        players=people,
        game=None,
        removed=data.get("removed", {}),
        final_game=(
            {
                "id": game["matchId"],
                "scores": [side["score"] for side in game["sides"]],
                "winners": game.get("winners", []),
            }
            if game
            else data.get("final_game")
        ),
    )
    return result


def cleanup_closed_games(subscriptions, now=None, *, limit=200):
    now = time.time() if now is None else now
    cutoff = now - RETENTION_SECONDS
    connected = {code for code, _ in subscriptions.values()}
    compacted, receipts = 0, 0
    rows = Room.query.filter(
        Room.payload["_storage_pruned"].as_boolean().is_not(True)
    ).all()
    for row in rows:
        data = row.payload
        game = data.get("game")
        finished = bool(game and game["phase"] == "finished")
        abandoned_lobby = data["status"] == "lobby" and not game
        if abandoned_lobby:
            if row.code in connected:
                continue
            last_seen = max(
                [row.updated_at or 0, *((p.get("lastSeen") or 0) for p in data.get("players", []))]
            )
            if last_seen > now - ABANDONED_LOBBY_SECONDS:
                continue
            expired = copy.deepcopy(data)
            expired.update(status="closed", closedReason="empty")
            mark_terminal(expired, now)
            row.payload = compact(expired)
            receipts += Receipt.query.filter_by(code=row.code).delete(
                synchronize_session=False
            )
            compacted += 1
            if compacted >= limit:
                break
            continue
        abandoned_practice = (
            data.get("playMode") == "practice"
            and data["status"] == "playing"
            and bool(game)
            and not finished
        )
        if abandoned_practice:
            if row.code in connected:
                continue
            humans = [p for p in game.get("players", []) if p.get("key")]
            last_seen = max(
                [row.updated_at or 0, *((p.get("lastSeen") or 0) for p in humans)]
            )
            has_account = any(
                p.get("accountId") is not None
                or (isinstance(p.get("key"), str) and p["key"].startswith("account:"))
                for p in humans
            )
            expiry = (
                ABANDONED_ACCOUNT_PRACTICE_SECONDS
                if has_account
                else ABANDONED_PRACTICE_SECONDS
            )
            if last_seen > now - expiry:
                continue
            expired = copy.deepcopy(data)
            expired.update(status="closed", closedReason="empty")
            mark_terminal(expired, now)
            row.payload = compact(expired)
            receipts += Receipt.query.filter_by(code=row.code).delete(
                synchronize_session=False
            )
            compacted += 1
            if compacted >= limit:
                break
            continue
        if data["status"] != "closed" and not finished:
            continue
        terminal_at = (
            data.get("_closed_at")
            if data["status"] == "closed"
            else data.get("_finished_at")
        )
        terminal_at = terminal_at if terminal_at is not None else row.updated_at
        if terminal_at > cutoff or row.code in connected:
            continue
        # A final match whose archive has not committed must retain its source.
        if (
            finished
            and not game.get("endedByConcession")
            and not data.get("developmentFixture")
        ):
            if db.session.get(MatchResult, game["matchId"]) is None:
                continue
        row.payload = compact(copy.deepcopy(data))
        receipts += Receipt.query.filter_by(code=row.code).delete(
            synchronize_session=False
        )
        compacted += 1
        if compacted >= limit:
            break
    db.session.commit()
    return {"rooms_compacted": compacted, "receipts_deleted": receipts}
