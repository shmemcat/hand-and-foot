"""Idempotent account-owned deletion callback for this game's records only."""
import copy
import re
import secrets
from flask import jsonify, request
from sqlalchemy.exc import SQLAlchemyError
from . import engine
from .leaderboard import invalidate_leaderboard_cache
from .lifecycle import depart, players
from .models import AchievementUnlock, DeletedAccount, MatchResult, Receipt, Room, db
from .storage_cleanup import mark_terminal


def _record_name(names, value):
    if not isinstance(value, str) or not value or value == "Deleted player":
        return
    names.add(value)
    if value.endswith(" (bot)"):
        base = value[: -len(" (bot)")]
        if base:
            names.add(base)
    else:
        names.add(f"{value} (bot)")


_WENT_OUT_SUFFIX = " went out first."
_MESSAGE_PREFIX_SUFFIXES = (
    _WENT_OUT_SUFFIX,
    " picked up their foot.",
    " played ",
    " chose their hand.",
    " leads.",
    " drew ",
    " laid down ",
    " replaced ",
    "’s turn.",
    "'s turn.",
)


def _scrub_reason(item, names):
    if not isinstance(item, str) or not names or not item.endswith(_WENT_OUT_SUFFIX):
        return item
    speaker = item[: -len(_WENT_OUT_SUFFIX)]
    if speaker in names:
        return "Deleted player" + _WENT_OUT_SUFFIX
    return item


def _scrub_message(item, names):
    if not isinstance(item, str) or not names:
        return item
    for name in sorted(names, key=len, reverse=True):
        if item.startswith(name):
            rest = item[len(name):]
            if any(rest.startswith(suffix) for suffix in _MESSAGE_PREFIX_SUFFIXES):
                return "Deleted player" + rest
    return item


def _scrub_history_reasons(data, names):
    if not names:
        return False
    changed = False
    for entry in data.get("history", []):
        if not isinstance(entry, dict):
            continue
        reason = entry.get("reason")
        scrubbed = _scrub_reason(reason, names)
        if scrubbed != reason:
            entry["reason"] = scrubbed
            changed = True
    return changed


def scrub_text(value, names):
    if isinstance(value, list):
        return [scrub_text(item, names) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key == "name" and item in names:
            item = "Deleted player"
        elif key == "reason" and isinstance(item, str):
            item = _scrub_reason(item, names)
        elif key == "message" and isinstance(item, str):
            item = _scrub_message(item, names)
        result[key] = scrub_text(item, names)
    return result


def register_cleanup(app, lock, announce, disconnect_principal=None):
    @app.post("/_internal/games/v1/handandfoot/delete-user")
    def delete_user():
        expected = app.config["GAME_ACCOUNT_TOKENS"].get("handandfoot", "")
        authorization = request.headers.get("Authorization", "")
        try:
            authorized = secrets.compare_digest(authorization.encode("utf-8"), ("Bearer " + expected).encode("utf-8"))
        except UnicodeEncodeError:
            authorized = False
        if len(expected) < 32 or request.headers.get("X-Cards-Service") != "accounts" or not authorized:
            return jsonify(error="Not authorized"), 401
        value = request.get_json(silent=True)
        if (not isinstance(value, dict) or type(value.get("user_id")) is not int
                or not 0 < value["user_id"] < 2**63
                or not isinstance(value.get("request_id"), str)
                or not re.fullmatch(r"[a-f0-9]{32}", value["request_id"])):
            return jsonify(error="Invalid deletion request"), 400
        uid, receipt = value["user_id"], value["request_id"]
        principal = f"account:{uid}"
        changed = []
        already_deleted = False
        try:
            with lock:
                if db.session.get(DeletedAccount, uid) is not None:
                    already_deleted = True
                else:
                    rooms = Room.query.all()
                    results = MatchResult.query.all()
                    names = set()
                    for row in rooms:
                        groups = [row.payload["players"]]
                        if row.payload.get("game"):
                            groups.append(row.payload["game"]["players"])
                            groups.append(row.payload["game"].get("departed", []))
                        for group in groups:
                            for p in group:
                                if p.get("key") == principal or p.get("accountId") == uid:
                                    _record_name(names, p.get("name"))
                    for row in results:
                        for group in (row.payload.get("players", []), row.payload.get("departed", [])):
                            for player in group:
                                if player.get("key") == principal or player.get("accountId") == uid:
                                    _record_name(names, player.get("name"))
                    db.session.add(DeletedAccount(user_id=uid, request_id=receipt))
                    for row in rooms:
                        data = copy.deepcopy(row.payload)
                        touched = principal in data.get("removed", {})
                        target = next((p for p in players(data) if p.get("key") == principal), None)
                        if target:
                            target.update(name="Deleted player", utcOffsetMinutes=None)
                            depart(data, target, "conceded" if data.get("game") and data["game"]["phase"] != "finished" else "left")
                            touched = True
                        data.get("removed", {}).pop(principal, None)
                        for group in [data["players"], data.get("game", {}).get("players", []) if data.get("game") else []]:
                            for player in group:
                                if player.get("key") == principal or player.get("accountId") == uid:
                                    if data.get("game"):
                                        data["game"].get("playerAchievements", {}).pop(player["id"], None)
                                    player.update(key=None, accountId=None, name="Deleted player", profileIcon="user", cardBack="single-leaves", away=not player["bot"], utcOffsetMinutes=None)
                                    touched = True
                        if data.get("game"):
                            for departed in data["game"].get("departed", []):
                                if departed.get("key") == principal or departed.get("accountId") == uid:
                                    departed.update(key=None, accountId=None, name="Deleted player")
                                    touched = True
                        if not touched:
                            continue
                        roster = data["game"]["players"] if data.get("game") else data["players"]
                        if data["status"] == "lobby":
                            data["players"] = [p for p in roster if p.get("key")]
                            roster = data["players"]
                        if not any(p["id"] == data["hostId"] and p.get("key") for p in roster):
                            data["hostId"] = next((p["id"] for p in roster if p.get("key")), "")
                        if not any(p.get("key") for p in roster):
                            data.update(status="closed", closedReason="empty")
                        if data.get("game"):
                            for side in data["game"]["sides"]:
                                side["name"] = " & ".join(p["name"] for p in roster if p["team"] == side["id"])
                        data["revision"] += 1
                        data["token"] = engine.uid()
                        mark_terminal(data)
                        row.payload = scrub_text(data, names)
                        changed.append((row.code, data["revision"]))
                    for row in results:
                        data = copy.deepcopy(row.payload)
                        matching = [p for p in data.get("players", []) if p.get("key") == principal or p.get("accountId") == uid]
                        matching_departed = [p for p in data.get("departed", []) if p.get("key") == principal or p.get("accountId") == uid]
                        if matching or matching_departed:
                            deleted_teams = {p.get("team") for p in matching if p.get("team") is not None}
                            other_names = set()
                            for p in data.get("players", []):
                                if p not in matching:
                                    _record_name(other_names, p.get("name"))
                            for p in data.get("departed", []):
                                if p not in matching_departed:
                                    _record_name(other_names, p.get("name"))
                            missing_name = any(
                                not isinstance(p.get("name"), str) or not p["name"]
                                for p in matching
                            )
                            missing_departed_name = any(
                                not isinstance(p.get("name"), str) or not p["name"]
                                for p in matching_departed
                            )
                            for player in matching:
                                player["key"] = None
                                player["accountId"] = None
                                player.pop("name", None)
                                player.pop("utcOffsetMinutes", None)
                                player.pop("achievements", None)
                            for player in matching_departed:
                                player["key"] = None
                                player["accountId"] = None
                                player.pop("name", None)
                            scrub_names = names - other_names
                            _scrub_history_reasons(data, scrub_names)
                            shared_names = names & other_names
                            if shared_names or missing_name or missing_departed_name:
                                for entry in data.get("history", []):
                                    if not isinstance(entry, dict):
                                        continue
                                    reason = entry.get("reason")
                                    if not isinstance(reason, str) or not reason.endswith(_WENT_OUT_SUFFIX):
                                        continue
                                    speaker = reason[: -len(_WENT_OUT_SUFFIX)]
                                    if speaker == "Deleted player":
                                        continue
                                    if speaker in shared_names:
                                        scores = entry.get("scores")
                                        if isinstance(scores, list) and scores:
                                            if any(isinstance(s, dict) and s.get("team") in deleted_teams and s.get("goingOut", 0) > 0 for s in scores):
                                                entry["reason"] = "Deleted player" + _WENT_OUT_SUFFIX
                                        else:
                                            entry["reason"] = "Deleted player" + _WENT_OUT_SUFFIX
                                        continue
                                    if not (missing_name or missing_departed_name) or speaker in other_names:
                                        continue
                                    scores = entry.get("scores")
                                    if missing_departed_name and not missing_name:
                                        entry["reason"] = "Deleted player" + _WENT_OUT_SUFFIX
                                    elif isinstance(scores, list) and scores:
                                        if any(isinstance(s, dict) and s.get("team") in deleted_teams and s.get("goingOut", 0) > 0 for s in scores):
                                            entry["reason"] = "Deleted player" + _WENT_OUT_SUFFIX
                                        elif missing_departed_name:
                                            entry["reason"] = "Deleted player" + _WENT_OUT_SUFFIX
                                    else:
                                        entry["reason"] = "Deleted player" + _WENT_OUT_SUFFIX
                            row.payload = data
                        elif names and data.get("playMode") == "online" and "departed" not in data:
                            other_names = set()
                            for p in data.get("players", []):
                                _record_name(other_names, p.get("name"))
                            scrub_names = names - other_names
                            if _scrub_history_reasons(data, scrub_names):
                                row.payload = data
                    Receipt.query.filter_by(principal=principal).update({"principal": "deleted"})
                    AchievementUnlock.query.filter_by(user_id=uid).delete()
                    db.session.commit()
                    invalidate_leaderboard_cache(app)
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Hand & Foot account deletion failed for user %s", uid)
            return jsonify(error="Database temporarily unavailable"), 503
        if disconnect_principal is not None:
            disconnect_principal(principal)
        if not already_deleted:
            for code, revision in changed:
                announce(code, revision)
        return jsonify(version=1, deleted=True, request_id=receipt)
