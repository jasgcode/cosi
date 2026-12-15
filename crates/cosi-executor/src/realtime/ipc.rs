use super::{Event, Link, Pack, now_ns};
use serde_json::{Value, json};
use std::sync::mpsc::{Sender, SyncSender, sync_channel};
use std::thread::{self, JoinHandle};
use std::time::Instant;

#[derive(Clone, Copy)]
pub(super) enum Call {
    Start(u64),
    Poll(u64),
    Cancel(u64),
    Retire,
}

impl Call {
    pub fn id(self) -> Option<u64> {
        match self {
            Self::Start(id) | Self::Poll(id) | Self::Cancel(id) => Some(id),
            Self::Retire => None,
        }
    }

    fn name(self) -> &'static str {
        match self {
            Self::Start(_) => "start",
            Self::Poll(_) => "poll",
            Self::Cancel(_) => "cancel",
            Self::Retire => "retire",
        }
    }

    pub fn request(self, pack: &Pack) -> Value {
        match self {
            Self::Start(id) => {
                json!({"op":"start","command":pack.seen[&id],"start_before_ns":pack.watchdog.due()})
            }
            Self::Poll(id) => json!({"op":"poll","id":id}),
            Self::Cancel(id) => {
                let c = &pack.seen[&id];
                json!({"op":"cancel","session":c.session,"resource":c.resource,"generation":c.generation,"id":id})
            }
            Self::Retire => {
                let c = &pack.config;
                json!({"op":"retire","session":c.session,"resource":c.resource,"generation":c.generation})
            }
        }
    }
}

#[derive(Clone, Copy)]
pub(super) struct Flight {
    pub call: Call,
    pub issued: u64,
    pub deadline: u64,
    pub start_before: Option<u64>,
}

pub(super) struct Ipc {
    jobs: Option<SyncSender<(Value, Instant)>>,
    worker: Option<JoinHandle<()>>,
    budget_ns: u64,
    stats: Value,
    pub flight: Option<Flight>,
    pub stop_requested: Option<u64>,
    pub stop_sent: Option<u64>,
}

impl Ipc {
    pub fn spawn(mut link: Link, tx: Sender<Event>) -> Self {
        let stats = link.inspect();
        let budget_ns = link.budget.as_nanos() as u64;
        let (jobs, rx) = sync_channel(1);
        let worker = thread::spawn(move || {
            while let Ok((request, started)) = rx.recv() {
                let response = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    link.exchange_since(request, started)
                }))
                .ok()
                .flatten();
                let failed = response.is_none();
                let sample = response.as_ref().and_then(|_| link.sample());
                if tx.send(Event::Response(response, sample)).is_err() || failed {
                    break;
                }
            }
        });
        Self {
            jobs: Some(jobs),
            worker: Some(worker),
            budget_ns,
            stats,
            flight: None,
            stop_requested: None,
            stop_sent: None,
        }
    }

    pub fn submit(&mut self, call: Call, pack: &Pack) -> Option<()> {
        if self.flight.is_some() {
            return None;
        }
        let started = Instant::now();
        let issued = now_ns();
        let flight = Flight {
            call,
            issued,
            deadline: issued.checked_add(self.budget_ns)?,
            start_before: pack.watchdog.due(),
        };
        self.jobs
            .as_ref()?
            .try_send((call.request(pack), started))
            .ok()?;
        self.flight = Some(flight);
        self.stats["exchanges"] = json!(self.stats["exchanges"].as_u64()? + 1);
        Some(())
    }

    pub fn finish(&mut self, sample: Option<[u64; 4]>) -> Option<Flight> {
        if let Some(value) = sample {
            self.stats["samples"].as_array_mut()?.push(json!(value));
        }
        self.flight.take()
    }

    pub fn inspect(&self) -> Value {
        let mut stats = self.stats.clone();
        stats["in_flight"] = json!(self.flight.map(|f| f.call.name()));
        stats
    }

    pub fn close(&mut self) {
        self.jobs = None;
        self.flight = None;
        self.stats["closed"] = json!(true);
    }
}

impl Drop for Ipc {
    fn drop(&mut self) {
        self.close();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::realtime::{Live, Scheduler};
    use std::sync::mpsc::channel;
    use std::time::Duration;

    #[test]
    fn worker_exit_before_submission_blocks_transfer() {
        let config = serde_json::from_value(json!({
            "session":"test","resource":"arm","generation":7,"space":"arm",
            "limits_rad":[[-1,1]],"max_hold_ns":5,"max_authorization_horizon_ns":10
        }))
        .unwrap();
        let mut pack = Pack::new(config).unwrap();
        pack.external = true;
        pack.async_ipc = true;
        let (events, _receiver) = channel();
        let mut ipc = Ipc::spawn(
            Link::new(String::new(), true, Duration::from_secs(1), false),
            events,
        );
        let (closed, rx) = sync_channel(1);
        drop(rx);
        ipc.jobs = Some(closed);
        ipc.worker.take().unwrap().join().unwrap();
        let mut scheduler = Scheduler {
            ipc: Some(ipc),
            link: None,
            pack,
            unknown: false,
            events: vec![],
            release: 0,
        };
        for _ in 0..2 {
            let reply = scheduler.process(Live::Retire {
                session: "test".into(),
                resource: "arm".into(),
                generation: 8,
            });
            assert_eq!(reply["event"], "controller_unknown");
        }
        assert_eq!(scheduler.events.len(), 1);
        assert_eq!(scheduler.events[0]["event"], "controller_unknown");
    }
}
