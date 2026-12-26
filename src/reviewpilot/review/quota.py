import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

from reviewpilot.review.provider import ModelRequest, Usage

DAY = 86_400
LEASE = 180


@dataclass(frozen=True)
class Limits:
    requests_minute: int = 10
    requests_day: int = 100
    tokens_minute: int = 8000
    tokens_day: int = 70_000
    input_minute: int = 8000
    output_minute: int = 8000

    def __post_init__(self):
        limits = (
            (self.requests_minute, 10),
            (self.requests_day, 100),
            (self.tokens_minute, 8000),
            (self.tokens_day, 180_000),
            (self.input_minute, 8000),
            (self.output_minute, 8000),
        )
        if any(type(value) is not int or not 1 <= value <= maximum for value, maximum in limits):
            raise ValueError("Quota limits must be positive and within the Free ceilings")


class QuotaError(Exception):
    pass


def _integer(value: str | None) -> int | None:
    return int(value) if value and re.fullmatch(r"[0-9]{1,9}", value) else None


def _seconds(value: str | None) -> float | None:
    if not value or len(value) > 40:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value)
    parts = list(re.finditer(r"(\d+(?:\.\d+)?)(ms|h|m|s)", value))
    if "".join(part[0] for part in parts) != value:
        return None
    units = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
    return sum(float(part[1]) * units[part[2]] for part in parts)


class Quota:
    """Shared local reservations. A lost response stays charged at the reserved amount."""

    def __init__(self, path: Path, limits: Limits = Limits(), *, clock=time.time):
        self.path = path
        self.limits = limits
        self.clock = clock
        with self._transaction() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL NOT NULL,
                    lease REAL NOT NULL,
                    input INTEGER NOT NULL, output INTEGER NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS remote_quota (
                    name TEXT PRIMARY KEY, remaining INTEGER NOT NULL, reset REAL NOT NULL
                )
            """)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def reserve(self, request: ModelRequest) -> int:
        now = self.clock()
        needed_input, needed_output = request.input_reservation, request.output_limit
        total = needed_input + needed_output
        with self._transaction() as conn:
            conn.execute("DELETE FROM calls WHERE started <= ?", (now - DAY,))
            if conn.execute("SELECT 1 FROM calls WHERE lease > ?", (now,)).fetchone():
                raise QuotaError("model_slot_busy")
            remote = {
                name: remaining
                for name, remaining in conn.execute(
                    "SELECT name, remaining FROM remote_quota WHERE reset > ?", (now,)
                )
            }
            if "parked" in remote:
                raise QuotaError("provider_cooldown")
            if remote.get("requests", 1) < 1 or remote.get("tokens", total) < total:
                raise QuotaError("provider_quota")
            day_count, day_input, day_output = self._usage(conn, now - DAY)
            minute_count, minute_input, minute_output = self._usage(conn, now - 60)
            limits = self.limits
            if (
                day_count >= limits.requests_day
                or day_input + day_output + total > limits.tokens_day
            ):
                raise QuotaError("daily_quota")
            if (
                minute_count >= limits.requests_minute
                or minute_input + minute_output + total > limits.tokens_minute
                or minute_input + needed_input > limits.input_minute
                or minute_output + needed_output > limits.output_minute
            ):
                raise QuotaError("minute_quota")
            conn.execute(
                "UPDATE remote_quota SET remaining = remaining - 1 "
                "WHERE name = 'requests' AND reset > ?",
                (now,),
            )
            conn.execute(
                "UPDATE remote_quota SET remaining = remaining - ? "
                "WHERE name = 'tokens' AND reset > ?",
                (total, now),
            )
            return conn.execute(
                "INSERT INTO calls (started, lease, input, output) "
                "VALUES (?, ?, ?, ?) RETURNING id",
                (now, now + LEASE, needed_input, needed_output),
            ).fetchone()[0]

    @staticmethod
    def _usage(conn, cutoff):
        return conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(input), 0), COALESCE(SUM(output), 0) "
            "FROM calls WHERE started > ?",
            (cutoff,),
        ).fetchone()

    def settle(
        self,
        reservation: int,
        usage: Usage | None,
        headers: dict[str, str],
        error: str | None = None,
    ) -> None:
        now = self.clock()
        with self._transaction() as conn:
            if usage:
                conn.execute(
                    "UPDATE calls SET lease = 0, input = ?, output = ? WHERE id = ?",
                    (usage.input_tokens, usage.output_tokens, reservation),
                )
            else:
                conn.execute("UPDATE calls SET lease = 0 WHERE id = ?", (reservation,))

            for name, fallback in (("requests", DAY), ("tokens", 60)):
                remaining = _integer(headers.get(f"x-ratelimit-remaining-{name}"))
                reset = _seconds(headers.get(f"x-ratelimit-reset-{name}"))
                if remaining is not None:
                    self._set_hint(conn, name, remaining, now + (reset or fallback))
            retry_after = _seconds(headers.get("retry-after"))
            if error in {"rate_limited", "quota_exhausted", "server_error"}:
                if error == "quota_exhausted":
                    reset = _seconds(headers.get("x-ratelimit-reset-requests")) or DAY
                elif error == "rate_limited":
                    reset = 60 if retry_after is None else 0
                else:
                    reset = 0
                if max(reset, retry_after or 0):
                    self._set_hint(conn, "parked", 0, now + max(reset, retry_after or 0))

    @staticmethod
    def _set_hint(conn, name, remaining, reset):
        conn.execute(
            "INSERT INTO remote_quota (name, remaining, reset) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET "
            "remaining = excluded.remaining, reset = excluded.reset",
            (name, remaining, reset),
        )


class PostgresQuota(Quota):
    """Use the same quota decisions with a durable, shared PostgreSQL ledger."""

    def __init__(self, engine, limits: Limits = Limits(), *, clock=time.time):
        self.engine, self.limits, self.clock = engine, limits, clock

    @contextmanager
    def _transaction(self):
        with self.engine.begin() as connection:
            connection.execute(sa.text("SELECT pg_advisory_xact_lock(731255640, 1)"))
            yield _PostgresParameters(connection)


class _PostgresParameters:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, parameters):
        return self.connection.exec_driver_sql(statement.replace("?", "%s"), parameters)
