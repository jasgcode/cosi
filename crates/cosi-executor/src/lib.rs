mod controller;
pub mod realtime;
mod watchdog;
use serde::de::{MapAccess, Visitor, value::MapAccessDeserializer};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use watchdog::Watchdog;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Config {
    session: String,
    resource: String,
    generation: u64,
    space: String,
    limits_rad: Vec<[f64; 2]>,
    max_hold_ns: u64,
    max_authorization_horizon_ns: u64,
    #[serde(default)]
    execution_reserve_ns: u64,
    #[serde(default)]
    preempt_latency_ns: u64,
    #[serde(default)]
    watchdog_timeout_ns: u64,
}

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Command {
    id: u64,
    session: String,
    resource: String,
    owner: String,
    generation: u64,
    space: String,
    positions_rad: Vec<f64>,
    hold_ns: u64,
    issued_ns: u64,
    not_before_ns: u64,
    expires_ns: u64,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Open(Config),
    Heartbeat {
        now_ns: u64,
        session: String,
        resource: String,
        generation: u64,
        sequence: u64,
        issued_ns: u64,
    },
    Receive {
        now_ns: u64,
        #[serde(deserialize_with = "named_command")]
        command: Command,
    },
    Advance {
        now_ns: u64,
    },
    Cancel {
        now_ns: u64,
        session: String,
        resource: String,
        generation: u64,
        id: u64,
    },
    Retire {
        now_ns: u64,
        session: String,
        resource: String,
        generation: u64,
    },
    Inspect {},
}

fn named_command<'de, D: Deserializer<'de>>(input: D) -> Result<Command, D::Error> {
    struct NamedCommand;

    impl<'de> Visitor<'de> for NamedCommand {
        type Value = Command;

        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("a command object")
        }

        fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Command, A::Error> {
            Command::deserialize(MapAccessDeserializer::new(map))
        }
    }

    input.deserialize_map(NamedCommand)
}

struct Running {
    id: u64,
    end_ns: u64,
    due_ns: u64,
}

impl Running {
    fn request_stop(&mut self, now: u64, latency: u64) -> &'static str {
        if latency == 0 {
            return "already_running";
        }
        self.due_ns = self.due_ns.min(now.saturating_add(latency));
        "cancelling"
    }
}

struct Pack {
    external: bool,
    dispatching: Option<u64>,
    async_ipc: bool,
    retirement_confirmed: bool,
    config: Config,
    watchdog: Watchdog,
    now: u64,
    draining: bool,
    seen: HashMap<u64, Command>,
    cancelled: HashSet<u64>,
    last_id: Option<u64>,
    pending: Option<u64>,
    running: Option<Running>,
    starts: Vec<u64>,
    peak_outstanding_ns: u64,
}

fn invalid() -> Value {
    json!({"event":"invalid_message"})
}

impl Pack {
    fn new(config: Config) -> Option<Self> {
        if config.session.is_empty()
            || config.resource.is_empty()
            || config.space.is_empty()
            || config.limits_rad.is_empty()
            || config.execution_reserve_ns >= config.max_hold_ns
            || config.max_hold_ns > config.max_authorization_horizon_ns
            || config.limits_rad.iter().any(|[lo, hi]| lo > hi)
        {
            return None;
        }
        Some(Self {
            external: false,
            dispatching: None,
            async_ipc: false,
            retirement_confirmed: false,
            config,
            watchdog: Watchdog::default(),
            now: 0,
            draining: false,
            seen: HashMap::new(),
            cancelled: HashSet::new(),
            last_id: None,
            pending: None,
            running: None,
            starts: Vec::new(),
            peak_outstanding_ns: 0,
        })
    }

    fn routing_error(&self, session: &str, resource: &str) -> Option<&'static str> {
        if session != self.config.session {
            return Some("wrong_session");
        }
        if resource != self.config.resource {
            return Some("wrong_resource");
        }
        None
    }

    fn check(&self, c: &Command) -> Option<&'static str> {
        if c.generation != self.config.generation {
            return Some("stale_generation");
        }
        if self.draining {
            return Some("draining");
        }
        if self.config.watchdog_timeout_ns > 0 && self.watchdog.deadline_ns.is_none() {
            return Some("watchdog_unarmed");
        }
        let limits = &self.config.limits_rad;
        if c.space != self.config.space
            || c.owner.is_empty()
            || c.hold_ns == 0
            || c.hold_ns > self.config.max_hold_ns
            || c.positions_rad.len() != limits.len()
            || c.positions_rad
                .iter()
                .zip(limits)
                .any(|(x, [lo, hi])| x < lo || x > hi)
        {
            return Some("invalid_target");
        }
        if c.issued_ns > self.now || c.issued_ns > c.not_before_ns {
            return Some("invalid_issuance");
        }
        if c.expires_ns.saturating_sub(c.issued_ns) > self.config.max_authorization_horizon_ns {
            return Some("horizon_exceeded");
        }
        let earliest = self.now.max(c.not_before_ns);
        if earliest >= c.expires_ns {
            return Some("expired");
        }
        if c.hold_ns > c.expires_ns - earliest {
            return Some("insufficient_time");
        }
        let budget = self.config.max_hold_ns.min(c.expires_ns - earliest);
        if self.config.execution_reserve_ns > budget - c.hold_ns {
            return Some("insufficient_reserve");
        }
        None
    }

    fn receive(&mut self, c: Command) -> &'static str {
        if let Some(error) = self.routing_error(&c.session, &c.resource) {
            return error;
        }
        if c.generation == self.config.generation && self.cancelled.contains(&c.id) {
            return "cancelled_before_start";
        }
        if let Some(old) = self.seen.get(&c.id) {
            return if *old == c { "duplicate" } else { "conflict" };
        }
        if let Some(error) = self.check(&c) {
            return error;
        }
        if self.last_id.is_some_and(|id| c.id <= id) {
            return "out_of_order";
        }
        if self.pending.is_some() {
            return "busy";
        }
        self.last_id = Some(c.id);
        self.pending = Some(c.id);
        self.peak_outstanding_ns = self.peak_outstanding_ns.max(c.expires_ns - self.now);
        self.seen.insert(c.id, c);
        "received"
    }

    fn cancel(&mut self, session: &str, resource: &str, generation: u64, id: u64) -> &'static str {
        if let Some(error) = self.routing_error(session, resource) {
            return error;
        }
        if generation != self.config.generation {
            return "stale_generation";
        }
        if self.draining {
            return "draining";
        }
        if self.cancelled.contains(&id) {
            return "cancelled_before_start";
        }
        if self.dispatching == Some(id) {
            return if self.config.preempt_latency_ns == 0 {
                "dispatching"
            } else {
                "cancelling"
            };
        }
        if let Some(running) = self.running.as_mut().filter(|r| r.id == id) {
            return running.request_stop(self.now, self.config.preempt_latency_ns);
        }
        if self.pending == Some(id) {
            if self.now >= self.seen[&id].expires_ns {
                return "already_terminal";
            }
            self.pending = None;
        } else if self.seen.contains_key(&id) {
            return "already_terminal";
        } else if self.last_id.is_some_and(|last| id <= last) {
            return "out_of_order";
        }
        self.cancelled.insert(id);
        "cancelled_before_start"
    }

    fn inspect(&self, now: u64) -> Value {
        let starts: Vec<_> = self.starts.iter().map(|id| &self.seen[id]).collect();
        let latest = self
            .pending
            .into_iter()
            .chain(self.dispatching)
            .chain(self.running.as_ref().map(|r| r.id))
            .map(|id| self.seen[&id].expires_ns)
            .max()
            .unwrap_or(now);
        let mut log = json!({"starts":starts,"peak_outstanding_ns":self.peak_outstanding_ns,"outstanding_ns":latest.saturating_sub(now)});
        if self.config.watchdog_timeout_ns > 0 {
            log["watchdog"] =
                json!({"deadline_ns":self.watchdog.deadline_ns,"trip":self.watchdog.trip});
        }
        log
    }

    fn trip(&mut self, now: u64, reason: &str) -> Value {
        self.now = now;
        let mut event = json!({"event":reason,"at_ns":now,"discarded_id":self.pending.take(),"running_id":self.running.as_ref().map(|r|r.id)});
        if let Some(id) = self.dispatching {
            event["dispatching_id"] = json!(id);
        }
        self.watchdog.trip = Some(event.clone());
        if let Some(running) = &mut self.running {
            running.request_stop(now, self.config.preempt_latency_ns);
        }
        event
    }

    fn heartbeat(
        &mut self,
        session: &str,
        resource: &str,
        generation: u64,
        sequence: u64,
        issued: u64,
    ) -> &'static str {
        if let Some(error) = self.routing_error(session, resource) {
            return error;
        }
        if generation != self.config.generation {
            return "stale_generation";
        }
        if self.draining {
            return "draining";
        }
        self.watchdog
            .renew(self.config.watchdog_timeout_ns, self.now, sequence, issued)
    }

    fn advance(&mut self) -> Value {
        if let Some(id) = self.pending {
            let expiry = self.seen[&id].expires_ns;
            if expiry <= self.now && self.running.as_ref().is_none_or(|r| expiry < r.due_ns) {
                self.pending = None;
                return json!({"event":"expired","id":id});
            }
        }
        if let Some(running) = &self.running {
            if self.now < running.due_ns {
                return json!({"event":"idle"});
            }
            if self.external {
                return json!({"event":"poll","id":running.id});
            }
            let (id, end) = (running.id, running.end_ns);
            self.running = None;
            if self.now < end {
                return json!({"event":"preempted","id":id});
            }
            let command = &self.seen[&id];
            let cutoff = command
                .expires_ns
                .min((end - command.hold_ns).saturating_add(self.config.max_hold_ns));
            if self.now > cutoff {
                return json!({"event":"overrun","id":id,"overrun_ns":self.now-cutoff});
            }
            return json!({"event":"completed","id":id});
        }
        let Some(id) = self.pending else {
            return json!({"event":"idle"});
        };
        let c = &self.seen[&id];
        if self.now < c.not_before_ns {
            return json!({"event":"idle"});
        }
        self.pending = None;
        if let Some(error) = self.check(c) {
            return json!({"event":error,"id":id});
        }
        if self.external {
            if self.async_ipc {
                self.dispatching = Some(id);
            }
            return json!({"event":"dispatch","id":id});
        }
        self.start(id, self.now);
        json!({"event":"started","id":id})
    }

    fn start(&mut self, id: u64, at: u64) {
        self.starts.push(id);
        let end_ns = at + self.seen[&id].hold_ns;
        self.running = Some(Running {
            id,
            end_ns,
            due_ns: end_ns,
        });
    }

    fn retire(&mut self, session: String, resource: String, generation: u64) -> Value {
        if let Some(error) = self.routing_error(&session, &resource) {
            return json!({"event":error});
        }
        let expected = self
            .config
            .generation
            .checked_add(u64::from(!self.draining));
        if expected != Some(generation) {
            return json!({"event":"wrong_generation"});
        }
        self.config.generation = generation;
        self.cancelled.clear();
        self.pending = None;
        self.draining = true;
        if let Some(running) = &mut self.running {
            running.request_stop(self.now, self.config.preempt_latency_ns);
            return json!({"event":"draining"});
        }
        if self.dispatching.is_some() {
            return json!({"event":"draining"});
        }
        if self.async_ipc && !self.retirement_confirmed {
            return json!({"event":"retiring"});
        }
        self.draining = false;
        self.retirement_confirmed = false;
        self.watchdog = Watchdog::default();
        json!({"event":"retired","session":session,"resource":resource,"generation":generation})
    }

    fn handle(&mut self, request: Request) -> Value {
        let t = match &request {
            Request::Open(_) => return invalid(),
            Request::Inspect {} => return self.inspect(self.now),
            Request::Receive { now_ns, .. }
            | Request::Heartbeat { now_ns, .. }
            | Request::Cancel { now_ns, .. }
            | Request::Advance { now_ns }
            | Request::Retire { now_ns, .. } => *now_ns,
        };
        if t < self.now {
            return json!({"event":"clock_regression","at_ns":t});
        }
        self.now = t;
        if self.watchdog.due().is_some_and(|d| t >= d) {
            return self.trip(t, "watchdog_expired");
        }
        if self.watchdog.trip.is_some() && !matches!(request, Request::Advance { .. }) {
            return json!({"event":"watchdog_expired","at_ns":t});
        }
        let mut result = match request {
            Request::Heartbeat {
                session,
                resource,
                generation,
                sequence,
                issued_ns,
                ..
            } => json!({"event":self.heartbeat(&session,&resource,generation,sequence,issued_ns)}),
            Request::Receive { command, .. } => {
                let id = command.id;
                json!({"event":self.receive(command),"id":id})
            }
            Request::Cancel {
                session,
                resource,
                generation,
                id,
                ..
            } => json!({"event":self.cancel(&session,&resource,generation,id),"id":id}),
            Request::Advance { .. } => self.advance(),
            Request::Retire {
                session,
                resource,
                generation,
                ..
            } => self.retire(session, resource, generation),
            _ => unreachable!(),
        };
        result["at_ns"] = json!(t);
        result
    }
}

#[derive(Default)]
pub struct Session(Option<Pack>);

impl Session {
    pub fn exchange(&mut self, line: &str) -> Value {
        let Ok(request) = serde_json::from_str::<Request>(line) else {
            return invalid();
        };
        match (&mut self.0, request) {
            (None, Request::Open(config)) => {
                self.0 = Pack::new(config);
                if self.0.is_some() {
                    json!({"event":"opened"})
                } else {
                    invalid()
                }
            }
            (Some(pack), req) => pack.handle(req),
            _ => invalid(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn malformed_open_leaves_session_unbound() {
        let mut session = Session::default();
        for line in [
            "{",
            r#"{"op":"inspect"}"#,
            r#"{"op":"open","session":"only"}"#,
        ] {
            assert_eq!(session.exchange(line), invalid());
        }
        assert!(session.0.is_none());
    }

    #[test]
    fn generation_cannot_wrap() {
        let mut session = Session::default();
        let open = json!({"op":"open","session":"trial","resource":"arm","generation":u64::MAX,
            "space":"test","limits_rad":[[-1,1]],"max_hold_ns":1,"max_authorization_horizon_ns":1});
        assert_eq!(
            session.exchange(&open.to_string()),
            json!({"event":"opened"})
        );
        let retire =
            json!({"op":"retire","session":"trial","resource":"arm","generation":0,"now_ns":0});
        assert_eq!(
            session.exchange(&retire.to_string())["event"],
            "wrong_generation"
        );
    }
}
