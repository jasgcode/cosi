mod ipc;
use super::controller::Link;
use super::{Command, Config, Pack, Request, invalid, named_command};
use ipc::{Call, Ipc};
use rustix::time::{ClockId, clock_gettime};
use serde::Deserialize;
use serde_json::{Value, json};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::thread;
use std::time::Duration;

fn now_ns() -> u64 {
    let t = clock_gettime(ClockId::Monotonic);
    t.tv_sec as u64 * 1_000_000_000 + t.tv_nsec as u64
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Live {
    Open(Config),
    Heartbeat {
        session: String,
        resource: String,
        generation: u64,
        sequence: u64,
        issued_ns: u64,
    },
    Receive {
        #[serde(default)]
        delay_ns: u64,
        #[serde(deserialize_with = "named_command")]
        command: Command,
    },
    Cancel {
        session: String,
        resource: String,
        generation: u64,
        id: u64,
    },
    Retire {
        session: String,
        resource: String,
        generation: u64,
    },
    Inspect {},
}

enum Event {
    Command(Live),
    Response(Option<Value>, Option<[u64; 4]>),
    Disconnect,
}

struct Scheduler {
    ipc: Option<Ipc>,
    link: Option<Link>,
    unknown: bool,
    pack: Pack,
    release: u64,
    events: Vec<Value>,
}

impl Scheduler {
    fn due(&self) -> Option<u64> {
        if self.unknown {
            return None;
        }
        self.command_due()
            .into_iter()
            .chain(self.pack.watchdog.due())
            .min()
    }

    fn command_due(&self) -> Option<u64> {
        let pending = self.pack.pending.map(|id| &self.pack.seen[&id]);
        if let Some(flight) = self.ipc.as_ref().and_then(|ipc| ipc.flight) {
            return Some(pending.map_or(flight.deadline, |c| flight.deadline.min(c.expires_ns)));
        }
        if let Some(running) = &self.pack.running {
            let end = running.due_ns;
            return Some(pending.map_or(end, |c| end.min(c.expires_ns)));
        }
        pending.map(|c| c.expires_ns.min(self.release.max(c.not_before_ns)))
    }

    fn advance(&mut self) -> Option<Duration> {
        while let Some(due) = self.due() {
            let now = now_ns();
            if due > now {
                return Some(Duration::from_nanos(due - now).min(Duration::from_secs(60)));
            }
            if self.pack.watchdog.due().is_some_and(|d| now >= d) {
                self.events.push(self.pack.trip(now, "watchdog_expired"));
                self.request_stop();
                continue;
            }
            if let Some(flight) = self.ipc.as_ref().and_then(|ipc| ipc.flight) {
                if now >= flight.deadline {
                    self.fail(flight.call);
                } else if let Some(id) = self.pack.pending.take() {
                    self.pack.now = now;
                    self.events
                        .push(json!({"event":"expired","id":id,"at_ns":now}));
                }
                continue;
            }
            let report = self.pack.handle(Request::Advance { now_ns: now });
            match report["event"].as_str() {
                Some("dispatch") => self.perform(Call::Start(report["id"].as_u64().unwrap())),
                Some("poll") => self.perform(Call::Poll(report["id"].as_u64().unwrap())),
                _ => self.events.push(report),
            }
        }
        None
    }

    fn fail(&mut self, call: Call) {
        self.unknown = true;
        if let Some(link) = self.link.as_mut() {
            link.close();
        }
        if let Some(ipc) = self.ipc.as_mut() {
            self.pack.pending = None;
            ipc.close();
        }
        self.events
            .push(json!({"event":"controller_unknown","id":call.id(),"at_ns":now_ns()}));
    }

    fn request_stop(&mut self) {
        if self.unknown || self.pack.config.preempt_latency_ns == 0 {
            return;
        }
        let Some(id) = self
            .pack
            .dispatching
            .or_else(|| self.pack.running.as_ref().map(|r| r.id))
        else {
            return;
        };
        if let Some(ipc) = self.ipc.as_mut() {
            if ipc.stop_sent == Some(id) {
                return;
            }
            ipc.stop_requested = Some(id);
            if ipc.flight.is_some() {
                return;
            }
            ipc.stop_sent = Some(id);
            if let Some(running) = self.pack.running.as_mut() {
                running.request_stop(now_ns(), self.pack.config.preempt_latency_ns);
            }
        } else if self.link.is_none()
            || self
                .pack
                .running
                .as_ref()
                .is_none_or(|r| r.due_ns >= r.end_ns)
        {
            return;
        }
        self.perform(Call::Cancel(id));
    }

    fn perform(&mut self, call: Call) {
        if let Some(ipc) = self.ipc.as_mut() {
            if ipc.submit(call, &self.pack).is_none() {
                self.fail(call);
            }
            return;
        }
        let reply = self
            .link
            .as_mut()
            .and_then(|link| link.exchange(call.request(&self.pack)));
        if reply
            .and_then(|report| self.apply(call, self.pack.now, self.pack.watchdog.due(), report))
            .is_none()
        {
            self.fail(call);
        }
    }

    fn response(&mut self, reply: Option<Value>, sample: Option<[u64; 4]>) {
        let Some(flight) = self.ipc.as_mut().and_then(|ipc| ipc.finish(sample)) else {
            return;
        };
        if now_ns() >= flight.deadline
            || reply
                .and_then(|report| {
                    self.apply(flight.call, flight.issued, flight.start_before, report)
                })
                .is_none()
        {
            self.fail(flight.call);
            return;
        }
        if let Some(running) = self.pack.running.as_ref()
            && self
                .ipc
                .as_ref()
                .is_some_and(|ipc| ipc.stop_requested == Some(running.id))
        {
            self.request_stop();
        }
    }

    fn apply(
        &mut self,
        call: Call,
        issued: u64,
        start_before: Option<u64>,
        report: Value,
    ) -> Option<()> {
        match call {
            Call::Start(id) | Call::Poll(id) => {
                let dispatch = matches!(call, Call::Start(_));
                let result = self.record(id, dispatch, issued, start_before, report)?;
                if dispatch {
                    self.pack.dispatching = None;
                }
                if result["event"] != "running" {
                    self.events.push(result);
                }
            }
            Call::Cancel(id) => {
                if report["event"] != "lost"
                    && (report["id"] != id
                        || !matches!(
                            report["event"].as_str(),
                            Some("cancelling" | "already_terminal")
                        ))
                {
                    return None;
                }
            }
            Call::Retire => {
                let config = &self.pack.config;
                if report["event"] != "retired"
                    || report["resource"] != config.resource
                    || report["session"] != config.session
                    || report["generation"] != config.generation
                {
                    return None;
                }
                self.pack.retirement_confirmed =
                    self.ipc.is_some() && self.pack.watchdog.trip.is_none();
            }
        }
        Some(())
    }

    fn record(
        &mut self,
        id: u64,
        dispatch: bool,
        issued: u64,
        start_before: Option<u64>,
        mut report: Value,
    ) -> Option<Value> {
        let now = now_ns();
        if report["id"] != id {
            return None;
        }
        let event = report["event"].as_str()?;
        if !dispatch && event == "running" {
            let due = report["due_ns"].as_u64()?;
            if due <= issued || due > self.pack.seen[&id].expires_ns {
                return None;
            }
            self.pack.running.as_mut()?.due_ns = due;
            return Some(report);
        }
        let at = report["at_ns"].as_u64()?;
        if at > now {
            return None;
        }
        match (dispatch, event) {
            (true, "started") => {
                let cmd = &self.pack.seen[&id];
                if at < issued
                    || start_before.is_some_and(|deadline| at >= deadline)
                    || at
                        .checked_add(cmd.hold_ns)?
                        .checked_add(self.pack.config.execution_reserve_ns)?
                        > cmd.expires_ns
                {
                    return None;
                }
                self.pack.start(id, at)
            }
            (
                true,
                "expired"
                | "insufficient_time"
                | "insufficient_reserve"
                | "supervision_elapsed"
                | "stale_generation",
            ) => {}
            (false, "completed" | "overrun" | "preempted") => {
                let running = self.pack.running.as_ref()?;
                let cmd = &self.pack.seen[&id];
                let start = running.end_ns - cmd.hold_ns;
                let cutoff = cmd
                    .expires_ns
                    .min(start.saturating_add(self.pack.config.max_hold_ns));
                let excess = at.saturating_sub(cutoff);
                let expected = if at < running.due_ns && at < running.end_ns {
                    return None;
                } else if at < running.end_ns {
                    "preempted"
                } else if excess > 0 {
                    "overrun"
                } else {
                    "completed"
                };
                if (event == "preempted"
                    && self
                        .ipc
                        .as_ref()
                        .is_some_and(|ipc| ipc.stop_sent != Some(id)))
                    || event != expected
                    || report.get("overrun_ns").map_or(Some(0), Value::as_u64)? != excess
                {
                    return None;
                }
                self.pack.running = None;
            }
            _ => return None,
        }
        report["occurred_at_ns"] = json!(at);
        report["observed_at_ns"] = json!(now);
        Some(report)
    }

    fn handle(&mut self, request: Live) -> Value {
        if self.unknown && !matches!(request, Live::Inspect {}) {
            return json!({"event":"controller_unknown","at_ns":now_ns()});
        }
        match request {
            Live::Open(_) => invalid(),
            Live::Heartbeat {
                session,
                resource,
                generation,
                sequence,
                issued_ns,
            } => self.pack.handle(Request::Heartbeat {
                now_ns: now_ns(),
                session,
                resource,
                generation,
                sequence,
                issued_ns,
            }),
            Live::Inspect {} => {
                let mut result = self.pack.inspect(now_ns());
                result["events"] = json!(self.events);
                if let Some(link) = &self.link {
                    result["transport"] = link.inspect();
                } else if let Some(ipc) = &self.ipc {
                    result["transport"] = ipc.inspect();
                }
                result
            }
            Live::Receive { delay_ns, command } => {
                let time = now_ns();
                let Some(release) = time.checked_add(delay_ns) else {
                    return invalid();
                };
                let reply = self.pack.handle(Request::Receive {
                    now_ns: time,
                    command,
                });
                if reply["event"] == "received" {
                    self.release = release;
                }
                reply
            }
            Live::Cancel {
                session,
                resource,
                generation,
                id,
            } => self.pack.handle(Request::Cancel {
                now_ns: now_ns(),
                session,
                resource,
                generation,
                id,
            }),
            Live::Retire {
                session,
                resource,
                generation,
            } => self.pack.handle(Request::Retire {
                now_ns: now_ns(),
                session,
                resource,
                generation,
            }),
        }
    }

    fn process(&mut self, request: Live) -> Value {
        let mut reply = self.handle(request);
        if self.link.is_some() && reply["event"] == "retired" {
            self.perform(Call::Retire);
            reply["at_ns"] = json!(now_ns());
        } else if reply["event"] == "retiring"
            && self.ipc.as_ref().is_some_and(|ipc| ipc.flight.is_none())
        {
            self.perform(Call::Retire);
        }
        let tripped = self.pack.watchdog.trip.as_ref() == Some(&reply);
        if tripped {
            self.events.push(reply.clone());
        }
        if tripped || reply["event"] == "draining" || reply["event"] == "cancelling" {
            self.request_stop();
        }
        if self.unknown && reply.get("event").is_some() {
            return json!({"event":"controller_unknown","at_ns":now_ns()});
        }
        reply
    }

    fn disconnect(&mut self) {
        if self.pack.watchdog.trip.is_none() {
            let now = now_ns();
            let reason = if self.pack.watchdog.due().is_some_and(|d| now >= d) {
                "watchdog_expired"
            } else {
                "disconnected"
            };
            self.events.push(self.pack.trip(now, reason));
            self.request_stop();
        }
    }

    fn run(mut self, requests: Receiver<Event>, replies: Sender<Value>) -> Option<Value> {
        let mut closing = false;
        loop {
            let event = match self.advance() {
                Some(timeout) => match requests.recv_timeout(timeout) {
                    Ok(event) => event,
                    Err(RecvTimeoutError::Timeout) => continue,
                    Err(RecvTimeoutError::Disconnected) => break,
                },
                None if closing => break,
                None => match requests.recv() {
                    Ok(event) => event,
                    Err(_) => break,
                },
            };
            if !matches!(event, Event::Disconnect) {
                self.advance();
            }
            match event {
                Event::Response(reply, sample) => self.response(reply, sample),
                Event::Command(request) => {
                    if replies.send(self.process(request)).is_err() {
                        break;
                    }
                }
                Event::Disconnect => {
                    if self.unknown || self.pack.config.watchdog_timeout_ns == 0 {
                        return None;
                    }
                    closing = true;
                    self.disconnect();
                }
            }
        }
        let trip = self.pack.watchdog.trip.as_ref()?;
        let terminal = self
            .events
            .last()
            .filter(|_| !trip["running_id"].is_null() || !trip["dispatching_id"].is_null());
        Some(json!({"event":"closed","trip":trip,"terminal":terminal}))
    }
}

#[derive(Default)]
pub struct Realtime {
    worker: Option<Worker>,
    controller: Option<Link>,
    async_ipc: bool,
}

struct Worker {
    requests: Sender<Event>,
    replies: Receiver<Value>,
    handle: thread::JoinHandle<Option<Value>>,
}

impl Drop for Realtime {
    fn drop(&mut self) {
        self.close();
    }
}

impl Realtime {
    pub fn with_controller(path: String) -> Self {
        Self::configured(path, false, Duration::from_secs(1), false)
    }

    pub fn configured(path: String, persistent: bool, budget: Duration, metrics: bool) -> Self {
        Self {
            controller: Some(Link::new(path, persistent, budget, metrics)),
            worker: None,
            async_ipc: false,
        }
    }

    pub fn with_async_ipc(mut self, enabled: bool) -> Self {
        self.async_ipc = enabled;
        self
    }

    pub fn close(&mut self) -> Option<Value> {
        let worker = self.worker.take()?;
        let _ = worker.requests.send(Event::Disconnect);
        worker.handle.join().expect("scheduler stopped")
    }

    pub fn exchange(&mut self, line: &str) -> Value {
        let Ok(request) = serde_json::from_str::<Live>(line) else {
            return invalid();
        };
        if let Some(worker) = &self.worker {
            worker
                .requests
                .send(Event::Command(request))
                .expect("scheduler stopped");
            return worker.replies.recv().expect("missing executor reply");
        }
        let Live::Open(config) = request else {
            return invalid();
        };
        let Some(mut pack) = Pack::new(config) else {
            return invalid();
        };
        if self.async_ipc && self.controller.as_ref().is_none_or(|link| !link.persistent) {
            return invalid();
        }
        if let Some(controller) = &mut self.controller {
            let request =
                json!({"op":"bind","config":pack.config,"persistent":controller.persistent});
            if controller.exchange(request)
                != Some(json!({"event":"bound","independent_timeout":true}))
            {
                controller.close();
                return json!({"event":"unsupported_controller"});
            }
            pack.external = true;
        }
        let (tx, rx) = channel();
        let ipc = if self.async_ipc {
            pack.async_ipc = true;
            self.controller
                .take()
                .map(|controller| Ipc::spawn(controller, tx.clone()))
        } else {
            None
        };
        let link = self.controller.take();
        let (reply, result) = channel();
        let handle = thread::spawn(move || {
            Scheduler {
                ipc,
                link,
                unknown: false,
                pack,
                release: 0,
                events: vec![],
            }
            .run(rx, reply)
        });
        self.worker = Some(Worker {
            requests: tx,
            replies: result,
            handle,
        });
        json!({"event":"opened"})
    }
}
