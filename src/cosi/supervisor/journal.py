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


@dataclass(frozen=True, slots=True)
class GroupedEvidence:
    max_delay_ns: int

    def __post_init__(self) -> None:
        if not uint(self.max_delay_ns) or self.max_delay_ns == 0:
            raise ValueError("Expected a positive evidence delay")


class Journal:
    def __init__(
        self,
        path: Path,
        *,
        build: str,
        clock_domain: str = "monotonic",
        policy: GroupedEvidence | None = None,
    ):
        if not build or not clock_domain:
            raise ValueError("Missing journal metadata")
        self._path = path
        self._build = build
        self._clock_domain = clock_domain
        self._failed = False
        self._bound = False
        self._closed = True
        self._sequence = 0
        self._policy = policy
        self._pending: list[tuple[Event, str]] = []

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
        if cell.observation_requirements is not None:
            config["observation_requirements"] = asdict(cell.observation_requirements)
        if self._policy is not None:
            config["evidence_max_delay_ns"] = self._policy.max_delay_ns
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

    def _write(
        self, statement: str | None = None, params: tuple[object, ...] = ()
    ) -> None:
        self.check()
        try:
            self._db.execute("BEGIN IMMEDIATE")
            for event, data in self._pending:
                self._db.execute(
                    "INSERT INTO events VALUES (?,?)", (event.sequence, data)
                )
            if statement is not None:
                self._db.execute(statement, params)
            self._commit()
        except BaseException as error:
            self._failed = True
            with suppress(sqlite3.Error):
                self._db.rollback()
            if isinstance(error, (sqlite3.Error, OSError)):
                raise JournalError("Commit failed or result unknown") from error
            raise
        self._pending.clear()

    @property
    def flush_deadline_ns(self) -> int | None:
        if not self._pending or self._policy is None:
            return None
        first, _ = self._pending[0]
        return first.observed_ns + self._policy.max_delay_ns

    def flush_if_due(self, now_ns: int) -> None:
        self.check()
        deadline = self.flush_deadline_ns
        if deadline is not None and now_ns >= deadline:
            self.flush()

    def flush(self) -> None:
        self.check()
        if self._pending:
            self._write()

    def _can_wait(self, event: Event, payload: Message) -> bool:
        if event.operation == "dispatch" and "report" not in payload:
            if self._pending:
                self._failed = True
                raise JournalError("Unflushed dispatch")
            return event.outcome == "dispatched" or (
                self._policy is not None
                and event.outcome in ("expired", "insufficient_time")
            )
        deadline = self.flush_deadline_ns
        if deadline is None or event.observed_ns >= deadline or len(self._pending) != 1:
            return False
        dispatch, _ = self._pending[0]
        return (
            dispatch.outcome == "dispatched"
            and "report" in payload
            and event.operation == event.outcome == "received"
            and event.command_id == dispatch.command_id
        )

    def append(self, event: Event, payload: Message) -> None:
        self.check()
        if event.sequence != self._sequence + 1:
            self._failed = True
            raise JournalError("Journal sequence mismatch")
        try:
            data = serialize({**asdict(event), **payload})
        except (TypeError, ValueError, OverflowError) as error:
            self._failed = True
            raise JournalError("Cannot encode journal event") from error
        if self._can_wait(event, payload):
            self._pending.append((event, data))
        else:
            self._write("INSERT INTO events VALUES (?,?)", (event.sequence, data))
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


def _check_config(config: Message) -> None:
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


def _check_report(row: Message, released: set[int]) -> None:
    report = row["report"]
    key = row["command_id"]
    if (
        not isinstance(report, dict)
        or report.get("id") != key
        or report["event"] != row["operation"]
        or report.get("at_ns") != row["reported_ns"]
        or report.get("generation") != row["generation"]
    ):
        raise JournalError("Invalid report reference")
    if row["outcome"] == row["operation"] and key is not None and key not in released:
        raise JournalError("Report without release")


def _check_request(row: Message, requests: dict[tuple[str, str], Message]) -> None:
    identity = (row["actor"], row["request_id"])
    first = requests.get(identity)
    if row["retry"]:
        fields = ("input", "operation", "outcome", "command_id")
        if first is None or any(first[field] != row[field] for field in fields):
            raise JournalError("Invalid request retry")
    elif row["outcome"] == "conflict":
        if first is None or (
            first["input"] == row["input"] and first["operation"] == row["operation"]
        ):
            raise JournalError("Invalid request conflict")
    elif first is not None:
        raise JournalError("Duplicate request")
    else:
        requests[identity] = row


def _check_command(row: Message, config: Message, expected_id: int) -> None:
    command = row["command"]
    submitted = row["input"]
    if row["operation"] == "proposal":
        expires = min(
            submitted["job"]["snapshot"]["fresh_until_ns"],
            row["observed_ns"] + config["limits"]["max_authorization_horizon_ns"],
        )
    else:
        expires = submitted["expires_ns"]
    if (
        not uint(row["command_id"])
        or row["command_id"] != expected_id
        or command["id"] != expected_id
        or command["session"] != config["session"]
        or command["owner"] != row["actor"]
        or command["generation"] != row["generation"]
        or command["issued_ns"] != row["observed_ns"]
        or command["expires_ns"] != expires
        or command["resource"] != config["space"]["resource"]
        or command["space"] != config["space"]["id"]
        or command["hold_ns"] != submitted["action"]["hold_ns"]
        or command["positions_rad"] != submitted["action"]["positions_rad"]
    ):
        raise JournalError("Invalid command reference")


def _check_dispatch(row: Message, approved: set[int], released: set[int]) -> None:
    key = row["command_id"]
    if row["outcome"] != "unknown_command" and key not in approved:
        raise JournalError("Dispatch without approval")
    if row["outcome"] == "dispatched":
        if key in released:
            raise JournalError("Duplicate release")
        released.add(key)


def validate(history: History) -> None:
    config = history.config
    _check_config(config)
    requests: dict[tuple[str, str], Message] = {}
    approved: set[int] = set()
    released: set[int] = set()
    previous = 0
    for sequence, row in enumerate(history.events, 1):
        now = row["observed_ns"]
        if row["sequence"] != sequence or not uint(now) or now < previous:
            raise JournalError("Invalid event order")
        previous = now
        if "report" in row:
            _check_report(row, released)
        elif row["operation"] in ("submit", "proposal", "grant"):
            _check_request(row, requests)
            if not row["retry"] and row["outcome"] == "approved":
                _check_command(row, config, config["first_command_id"] + len(approved))
                approved.add(row["command_id"])
        elif row["operation"] == "dispatch":
            _check_dispatch(row, approved, released)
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
