use serde_json::Value;

#[derive(Default)]
pub(super) struct Watchdog {
    pub deadline_ns: Option<u64>,
    sequence: Option<u64>,
    pub trip: Option<Value>,
}

impl Watchdog {
    pub fn due(&self) -> Option<u64> {
        self.deadline_ns.filter(|_| self.trip.is_none())
    }

    pub fn renew(&mut self, timeout: u64, now: u64, sequence: u64, issued: u64) -> &'static str {
        if timeout == 0 {
            return "watchdog_disabled";
        }
        let Some(deadline) = issued.checked_add(timeout) else {
            return "invalid_heartbeat";
        };
        if issued > now {
            return "invalid_heartbeat";
        }
        if self.trip.is_some() {
            return "watchdog_expired";
        }
        if deadline <= now
            || self.sequence.is_some_and(|s| sequence <= s)
            || self.deadline_ns.is_some_and(|d| deadline <= d)
        {
            return "stale_heartbeat";
        }
        self.sequence = Some(sequence);
        self.deadline_ns = Some(deadline);
        "heartbeat"
    }
}
