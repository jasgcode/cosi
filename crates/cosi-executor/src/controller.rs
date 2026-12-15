use serde_json::Value;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::time::Duration;

pub(super) struct Link(pub String);

impl Link {
    pub fn exchange(&self, request: Value) -> Option<Value> {
        let mut stream = UnixStream::connect(&self.0).ok()?;
        let timeout = Some(Duration::from_secs(1));
        stream.set_read_timeout(timeout).ok()?;
        stream.set_write_timeout(timeout).ok()?;
        writeln!(stream, "{request}").ok()?;
        let mut response = String::new();
        BufReader::new(stream).read_line(&mut response).ok()?;
        serde_json::from_str(&response).ok()
    }
}
