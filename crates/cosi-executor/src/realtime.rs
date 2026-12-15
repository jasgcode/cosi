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
    pack: Pack,
    release: u64,
    events: Vec<Value>,
}

impl Scheduler {
    fn due(&self) -> Option<u64> {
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
            self.events
                .push(self.pack.handle(Request::Advance { now_ns: now }));
        }
        None
    }

    fn handle(&mut self, request: Live) -> Value {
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
        if self.pack.config.watchdog_timeout_ns == 0 {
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
            let reply = self.handle(request);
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
pub struct Realtime(Option<Worker>);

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
        let Some(pack) = Pack::new(config) else {
            return invalid();
        };
        let (tx, rx) = channel();
        let (reply, result) = channel();
        let handle = thread::spawn(move || {
            Scheduler {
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
