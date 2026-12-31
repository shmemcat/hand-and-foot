"""Per-player creation and unfinished-game limits for this single worker."""

import time
from flask import current_app, has_request_context, jsonify, request


class GameLimit(ValueError):
    def __init__(self, message, code="GAME_LIMIT", status=409):
        super().__init__(message)
        self.code, self.status = code, status


def ensure_capacity(count, *, player=None):
    limit = current_app.config.get("MAX_IN_PROGRESS_GAMES", 20)
    if count >= limit:
        subject = f"{player} has" if player else "You have"
        raise GameLimit(
            f"{subject} {limit} games in progress. Finish or concede one to make room."
        )


def check_creation(key, count=0, *, client_ip=None):
    ensure_capacity(count)
    now = time.monotonic()
    recent = current_app.extensions.setdefault("game_creation_times", {})
    for owner in list(recent):
        recent[owner] = [t for t in recent[owner] if t > now - 60]
        if not recent[owner]:
            del recent[owner]
    times = recent.setdefault(key, [])
    limit = current_app.config.get("GAME_CREATIONS_PER_MINUTE", 5)
    if len(times) >= limit:
        raise GameLimit(
            f"Please wait a minute before creating another game or lobby. You can create up to {limit} per minute.",
            "CREATION_RATE_LIMIT",
            429,
        )
    if client_ip is None and has_request_context():
        client_ip = request.remote_addr or None
    ip_times = None
    if client_ip:
        ip_recent = current_app.extensions.setdefault("ip_game_creation_times", {})
        for addr in list(ip_recent):
            ip_recent[addr] = [t for t in ip_recent[addr] if t > now - 60]
            if not ip_recent[addr]:
                del ip_recent[addr]
        ip_times = ip_recent.setdefault(client_ip, [])
        ip_limit = current_app.config.get("GAME_CREATIONS_PER_MINUTE_PER_IP", 20)
        if len(ip_times) >= ip_limit:
            raise GameLimit(
                "Please wait a minute before creating another game or lobby from this network.",
                "CREATION_RATE_LIMIT",
                429,
            )
    times.append(now)
    if ip_times is not None:
        ip_times.append(now)


def register_limits(app):
    @app.errorhandler(GameLimit)
    def rejected(error):
        response = jsonify(error=str(error), code=error.code)
        if error.status == 429:
            response.headers["Retry-After"] = "60"
        return response, error.status


def open_games(key):
    from .models import Room

    return sum(
        bool(row.payload.get("game"))
        and row.payload["status"] != "closed"
        and row.payload["game"]["phase"] != "finished"
        and any(p.get("key") == key for p in row.payload["game"]["players"])
        for row in Room.query.filter(Room.payload["status"].as_string() == "playing")
    )
