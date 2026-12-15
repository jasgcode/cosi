use rustix::event::{PollFd, PollFlags, poll};
use rustix::net::{AddressFamily, SocketAddrUnix, SocketFlags, SocketType, connect, socket_with};
use serde_json::{Value, json};
use std::io::{ErrorKind, Read, Write};
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};

const LIMIT: usize = 65536;

pub(super) struct Link {
    path: String,
    pub persistent: bool,
    pub budget: Duration,
    stream: Option<UnixStream>,
    closed: bool,
    exchanges: u64,
    connections: u64,
    samples: Option<Vec<[u64; 4]>>,
    buffer: Vec<u8>,
}

fn wait(stream: &UnixStream, flags: PollFlags, until: Instant) -> Option<()> {
    let timeout = until
        .checked_duration_since(Instant::now())?
        .try_into()
        .ok()?;
    (poll(&mut [PollFd::new(stream, flags)], Some(&timeout)).ok()? > 0).then_some(())
}

impl Link {
    pub fn new(path: String, persistent: bool, budget: Duration, metrics: bool) -> Self {
        Self {
            path,
            persistent,
            budget,
            stream: None,
            closed: false,
            exchanges: 0,
            connections: 0,
            samples: metrics.then(Vec::new),
            buffer: Vec::new(),
        }
    }

    pub fn close(&mut self) {
        self.stream = None;
        self.closed = true;
    }

    pub fn inspect(&self) -> Value {
        json!({"connections":self.connections,"exchanges":self.exchanges,"closed":self.closed,"samples":self.samples})
    }

    pub fn sample(&self) -> Option<[u64; 4]> {
        self.samples
            .as_ref()?
            .get(self.exchanges as usize - 1)
            .copied()
    }

    pub fn exchange(&mut self, request: Value) -> Option<Value> {
        self.exchange_since(request, Instant::now())
    }

    pub fn exchange_since(&mut self, mut request: Value, started: Instant) -> Option<Value> {
        if self.closed {
            return None;
        }
        let until = started
            + if request["op"] == "bind" {
                Duration::from_secs(1)
            } else {
                self.budget
            };
        self.exchanges += 1;
        request["exchange_id"] = json!(self.exchanges);
        let result = self.transfer(request, started, until);
        if result.is_none() {
            self.close();
        } else if !self.persistent {
            self.stream = None;
        }
        result
    }

    fn transfer(&mut self, request: Value, started: Instant, until: Instant) -> Option<Value> {
        let mut data = serde_json::to_vec(&request).ok()?;
        data.push(b'\n');
        if data.len() > LIMIT {
            return None;
        }
        let encoded = Instant::now();
        let connecting = self.stream.is_none();
        if connecting {
            let addr = SocketAddrUnix::new(self.path.as_str()).ok()?;
            let fd = socket_with(
                AddressFamily::UNIX,
                SocketType::STREAM,
                SocketFlags::CLOEXEC | SocketFlags::NONBLOCK,
                None,
            )
            .ok()?;
            connect(&fd, &addr).ok()?;
            self.stream = Some(UnixStream::from(fd));
            self.connections += 1;
        }
        let connected = Instant::now();
        let stream = self.stream.as_mut()?;
        let mut bytes = data.as_slice();
        while !bytes.is_empty() {
            if Instant::now() >= until {
                return None;
            }
            match stream.write(bytes) {
                Ok(0) => return None,
                Ok(n) => bytes = &bytes[n..],
                Err(e) if e.kind() == ErrorKind::WouldBlock => wait(stream, PollFlags::OUT, until)?,
                Err(_) => return None,
            }
        }
        self.buffer.clear();
        let mut chunk = [0; 4096];
        loop {
            if Instant::now() >= until {
                return None;
            }
            match stream.read(&mut chunk) {
                Ok(0) => return None,
                Ok(n) => {
                    if self.buffer.len() + n > LIMIT {
                        return None;
                    }
                    self.buffer.extend_from_slice(&chunk[..n]);
                    if chunk[..n].contains(&b'\n') {
                        if chunk[..n - 1].contains(&b'\n') {
                            return None;
                        }
                        break;
                    }
                    if self.buffer.len() == LIMIT {
                        return None;
                    }
                }
                Err(e) if e.kind() == ErrorKind::WouldBlock => wait(stream, PollFlags::IN, until)?,
                Err(_) => return None,
            }
        }
        let read = Instant::now();
        let mut response: Value = serde_json::from_slice(&self.buffer).ok()?;
        if response.as_object_mut()?.remove("exchange_id")?.as_u64()? != self.exchanges {
            return None;
        }
        let end = Instant::now();
        if end >= until {
            return None;
        }
        if let Some(samples) = &mut self.samples
            && samples.len() < 16384
        {
            samples.push([
                if connecting {
                    (connected - encoded).as_nanos() as u64
                } else {
                    0
                },
                (encoded - started).as_nanos() as u64,
                (end - read).as_nanos() as u64,
                (end - started).as_nanos() as u64,
            ]);
        }
        Some(response)
    }
}
