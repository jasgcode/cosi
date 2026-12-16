import json
import sqlite3
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from types import TracebackType

from cosi.execution.client import Message
from cosi.execution.protocol import Evidence
from cosi.kernel.actions import JointSpace
from cosi.kernel.authorization import ExecutionLimits, uint
from cosi.kernel.resources import Cell
from cosi.supervisor.records import Event, Reply

VERSION = 1


class JournalError(RuntimeError):
    pass


def serialize(data: Message) -> str:
    return json.dumps(data, allow_nan=False, separators=(",", ":"), sort_keys=True)


class Journal:
    def __init__(self, path: Path, *, build: str, clock_domain: str = "monotonic"):
        if not build or not clock_domain:
            raise ValueError("Missing journal metadata")
        self._path = path
        self._build = build
        self._clock_domain = clock_domain
        self._failed = False
        self._bound = False
        self._closed = True
        self._sequence = 0
        self._pending: tuple[int, str] | None = None

    def __enter__(self) -> Journal:
        self._path.touch(mode=0o600, exist_ok=False)
        self._db = sqlite3.connect(self._path, timeout=0, isolation_level=None)
        try:
            mode = self._db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            self._db.execute("PRAGMA synchronous=FULL")
            if (
                mode != "wal"
                or self._db.execute("PRAGMA synchronous").fetchone()[0] != 2
            ):
                raise JournalError("Durable journal settings unavailable")
            self._db.executescript(f"""
                BEGIN IMMEDIATE;
                PRAGMA user_version={VERSION};
                CREATE TABLE session (config TEXT NOT NULL);
                CREATE TABLE events (sequence INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE finished (last_sequence INTEGER NOT NULL);
                COMMIT;
            """)
        except BaseException:
            self._db.close()
            raise
        self._closed = False
        return self

    def __exit__(
        self,
        error: type[BaseException] | None,
        value: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if error is None and self._bound and not self._failed:
                self._write("INSERT INTO finished VALUES (?)", (self._sequence,))
        finally:
            self._closed = True
            self._db.close()

    def start(
        self,
        cell: Cell,
        space: JointSpace,
        limits: ExecutionLimits,
        first_command_id: int,
    ) -> None:
        if self._bound:
            raise JournalError("Journal already bound")
        resources = cell.resources
        config = dict(
            session=resources.session,
            build=self._build,
            clock_domain=self._clock_domain,
            interfaces=[asdict(item) for item in resources.by_name.values()],
            readers={key: sorted(actors) for key, actors in resources.readers.items()},
            ownership={key: asdict(state) for key, state in cell.ownership.items()},
            space=asdict(space),
            limits=asdict(limits),
            first_command_id=first_command_id,
        )
        self._write("INSERT INTO session VALUES (?)", (serialize(config),))
        self._bound = True

    @property
    def failed(self) -> bool:
        return self._failed

    def check(self) -> None:
        if self._failed or self._closed:
            raise JournalError("Journal unavailable for this session")

    def _commit(self) -> None:
        self._db.commit()

    def _write(self, statement: str, params: tuple[object, ...]) -> None:
        self.check()
        try:
            self._db.execute("BEGIN IMMEDIATE")
            if self._pending is not None:
                self._db.execute("INSERT INTO events VALUES (?,?)", self._pending)
            self._db.execute(statement, params)
            self._commit()
        except BaseException as error:
            self._failed = True
            with suppress(sqlite3.Error):
                self._db.rollback()
            if isinstance(error, (sqlite3.Error, OSError)):
                raise JournalError("Commit failed or result unknown") from error
            raise
        self._pending = None

    def flush(self) -> None:
        self.check()
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self._write("INSERT INTO events VALUES (?,?)", pending)

    def append(self, event: Event, payload: Message) -> None:
        self.check()
        if event.sequence != self._sequence + 1:
            self._failed = True
            raise JournalError("Journal sequence mismatch")
        try:
            row = (event.sequence, serialize({**asdict(event), **payload}))
        except (TypeError, ValueError, OverflowError) as error:
            self._failed = True
            raise JournalError("Cannot encode journal event") from error
        if event.operation == "dispatch" and event.outcome == "dispatched":
            if self._pending is not None:
                self._failed = True
                raise JournalError("Unflushed dispatch")
            self._pending = row
        else:
            self._write("INSERT INTO events VALUES (?,?)", row)
        self._sequence = event.sequence


@dataclass(frozen=True, slots=True)
class History:
    config: Message
    events: tuple[Message, ...]
    closed: bool

    def status(self, actor: str, request_id: str) -> Reply:
        original = next(
            (
                row
                for row in self.events
                if row["actor"] == actor and row["request_id"] == request_id
            ),
            None,
        )
        if original is None:
            return Reply("unknown_request")
        key = original["command_id"]
        if key is None:
            return Reply(original["outcome"])
        dispatch = "unknown"
        evidence = Evidence()
        for row in self.events:
            if row["sequence"] <= original["sequence"] or row["command_id"] != key:
                continue
            if "report" in row:
                if row["outcome"] == row["operation"]:
                    evidence.observe(row["report"])
            elif row["operation"] == "dispatch" and dispatch == "unknown":
                dispatch = row["outcome"]
        return Reply(
            original["outcome"],
            key,
            dispatch=dispatch,
            execution=evidence.execution(key),
        )


def validate(history: History) -> None:
    config = history.config
    required = {
        "session",
        "build",
        "clock_domain",
        "interfaces",
        "readers",
        "ownership",
        "space",
        "limits",
        "first_command_id",
    }
    if (
        not isinstance(config, dict)
        or not required.issubset(config)
        or not uint(config["first_command_id"])
    ):
        raise JournalError("Invalid session configuration")
    requests: dict[tuple[str, str], Message] = {}
    approved: set[int] = set()
    released: set[int] = set()
    previous = 0
    for sequence, row in enumerate(history.events, 1):
        now = row["observed_ns"]
        if row["sequence"] != sequence or not uint(now) or now < previous:
            raise JournalError("Invalid event order")
        previous = now
        key = row["command_id"]
        outcome = row["outcome"]
        if "report" in row:
            report = row["report"]
            if (
                not isinstance(report, dict)
                or report.get("id") != key
                or report["event"] != row["operation"]
                or report.get("at_ns") != row["reported_ns"]
                or report.get("generation") != row["generation"]
            ):
                raise JournalError("Invalid report reference")
            if outcome == row["operation"] and key is not None and key not in released:
                raise JournalError("Report without release")
        elif row["operation"] in ("submit", "proposal", "grant"):
            identity = (row["actor"], row["request_id"])
            if row["retry"]:
                first = requests[identity]
                if any(
                    first[field] != row[field]
                    for field in ("input", "operation", "outcome", "command_id")
                ):
                    raise JournalError("Invalid request retry")
            elif outcome == "conflict":
                if identity not in requests:
                    raise JournalError("Conflict without original request")
            else:
                if identity in requests:
                    raise JournalError("Duplicate request")
                requests[identity] = row
                if outcome == "approved":
                    command = row["command"]
                    if row["operation"] == "proposal":
                        expires = min(
                            row["input"]["job"]["snapshot"]["fresh_until_ns"],
                            now + config["limits"]["max_authorization_horizon_ns"],
                        )
                    else:
                        expires = row["input"]["expires_ns"]
                    if (
                        not uint(key)
                        or key != config["first_command_id"] + len(approved)
                        or command["id"] != key
                        or command["session"] != history.config["session"]
                        or command["owner"] != row["actor"]
                        or command["generation"] != row["generation"]
                        or command["issued_ns"] != now
                        or command["expires_ns"] != expires
                        or command["resource"] != config["space"]["resource"]
                        or command["space"] != config["space"]["id"]
                        or command["hold_ns"] != row["input"]["action"]["hold_ns"]
                        or command["positions_rad"]
                        != row["input"]["action"]["positions_rad"]
                    ):
                        raise JournalError("Invalid command reference")
                    approved.add(key)
        elif row["operation"] == "dispatch":
            if outcome != "unknown_command" and key not in approved:
                raise JournalError("Dispatch without approval")
            if outcome == "dispatched":
                if key in released:
                    raise JournalError("Duplicate release")
                released.add(key)
        elif row["operation"] != "revoke":
            raise JournalError("Unknown event")


def read_journal(path: Path) -> History:
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                raise JournalError("Unsupported journal version")
            ((config,),) = db.execute("SELECT config FROM session").fetchall()
            events = []
            for sequence, data in db.execute(
                "SELECT sequence,data FROM events ORDER BY sequence"
            ):
                row = json.loads(data)
                if row["sequence"] != sequence:
                    raise JournalError("Invalid sequence")
                events.append(row)
            end = db.execute("SELECT last_sequence FROM finished").fetchall()
            if end and end != [(len(events),)]:
                raise JournalError("Invalid journal ending")
            history = History(json.loads(config), tuple(events), bool(end))
            validate(history)
            return history
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        raise JournalError("Invalid or unavailable journal") from error
