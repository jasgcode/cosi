use super::controller::Link;
use super::{Command, Config, Pack, Request, invalid, named_command};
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

struct Scheduler {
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
            let mut report = self.pack.handle(Request::Advance { now_ns: now });
            if report["event"] == "watchdog_expired" {
                self.request_stop();
            }
            if report["event"] == "dispatch" || report["event"] == "poll" {
                report = self.controller_step(&report).unwrap_or_else(|| {
                    self.invalidate();
                    json!({"event":"controller_unknown","id":report["id"],"at_ns":now_ns()})
                });
                if report["event"] == "running" {
                    continue;
                }
            }
            self.events.push(report);
        }
        None
    }

    fn invalidate(&mut self) {
        self.unknown = true;
        if let Some(link) = self.link.as_mut() {
            link.close();
        }
    }

    fn request_stop(&mut self) {
        let (Some(link), Some(running)) = (&mut self.link, &self.pack.running) else {
            return;
        };
        if running.due_ns >= running.end_ns {
            return;
        }
        let c = &self.pack.seen[&running.id];
        let key = c.id;
        let ack=link.exchange(json!({"op":"cancel","session":c.session,"resource":c.resource,"generation":c.generation,"id":key}));
        if !ack.is_some_and(|a| {
            a["event"] == "lost"
                || (a["id"] == key
                    && matches!(a["event"].as_str(), Some("cancelling" | "already_terminal")))
        }) {
            self.invalidate();
            self.events
                .push(json!({"event":"controller_unknown","at_ns":now_ns(),"id":key}));
        }
    }

    fn controller_step(&mut self, step: &Value) -> Option<Value> {
        let id = step["id"].as_u64()?;
        let dispatch = step["event"] == "dispatch";
        let request = if dispatch {
            json!({"op":"start","command":self.pack.seen[&id],"start_before_ns":self.pack.watchdog.due()})
        } else {
            json!({"op":"poll","id":id})
        };
        let mut report = self.link.as_mut()?.exchange(request)?;
        let now = now_ns();
        if report["id"] != id {
            return None;
        }
        let event = report["event"].as_str()?;
        if !dispatch && event == "running" {
            let due = report["due_ns"].as_u64()?;
            if due <= self.pack.now || due > self.pack.seen[&id].expires_ns {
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
                if at < self.pack.now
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
                if event != expected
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

    fn disconnect(&mut self) -> Option<Value> {
        if self.unknown || self.pack.config.watchdog_timeout_ns == 0 {
            return None;
        }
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
        while let Some(wait) = self.advance() {
            thread::sleep(wait);
        }
        let trip = self.pack.watchdog.trip.as_ref()?;
        let terminal = self.events.last().filter(|_| !trip["running_id"].is_null());
        Some(json!({"event":"closed","trip":trip,"terminal":terminal}))
    }

    fn run(mut self, requests: Receiver<Live>, replies: Sender<Value>) -> Option<Value> {
        loop {
            let request = match self.advance() {
                Some(timeout) => match requests.recv_timeout(timeout) {
                    Ok(req) => req,
                    Err(RecvTimeoutError::Timeout) => continue,
                    Err(RecvTimeoutError::Disconnected) => break,
                },
                None => match requests.recv() {
                    Ok(req) => req,
                    Err(_) => break,
                },
            };
            self.advance();
            let mut reply = self.handle(request);
            if let Some(link) = &mut self.link
                && reply["event"] == "retired"
            {
                let request = json!({"op":"retire","session":reply["session"],"resource":reply["resource"],"generation":reply["generation"]});
                if !link.exchange(request).is_some_and(|ack| {
                    ["event", "session", "resource", "generation"]
                        .iter()
                        .all(|k| ack[*k] == reply[*k])
                }) {
                    self.invalidate();
                    reply = json!({"event":"controller_unknown"});
                }
                reply["at_ns"] = json!(now_ns());
            }
            if reply["event"] == "draining"
                || reply["event"] == "cancelling"
                || self.pack.watchdog.trip.as_ref() == Some(&reply)
            {
                self.request_stop();
                if self.unknown {
                    reply = json!({"event":"controller_unknown","at_ns":now_ns()});
                }
            }
            if self.pack.watchdog.trip.as_ref() == Some(&reply) {
                self.events.push(reply.clone());
            }
            if replies.send(reply).is_err() {
                break;
            }
        }
        self.disconnect()
    }
}

#[derive(Default)]
pub struct Realtime(Option<Worker>, Option<Link>);

struct Worker {
    requests: Sender<Live>,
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
        Self(None, Some(Link::new(path, persistent, budget, metrics)))
    }
    pub fn close(&mut self) -> Option<Value> {
        let worker = self.0.take()?;
        drop(worker.requests);
        worker.handle.join().expect("scheduler stopped")
    }

    pub fn exchange(&mut self, line: &str) -> Value {
        let Ok(request) = serde_json::from_str::<Live>(line) else {
            return invalid();
        };
        if let Some(worker) = &self.0 {
            worker.requests.send(request).expect("scheduler stopped");
            return worker.replies.recv().expect("missing executor reply");
        }
        let Live::Open(config) = request else {
            return invalid();
        };
        let Some(mut pack) = Pack::new(config) else {
            return invalid();
        };
        if let Some(controller) = &mut self.1 {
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
        let link = self.1.take();
        let (tx, rx) = channel();
        let (reply, result) = channel();
        let handle = thread::spawn(move || {
            Scheduler {
                link,
                unknown: false,
                pack,
                release: 0,
                events: vec![],
            }
            .run(rx, reply)
        });
        self.0 = Some(Worker {
            requests: tx,
            replies: result,
            handle,
        });
        json!({"event":"opened"})
    }
}
