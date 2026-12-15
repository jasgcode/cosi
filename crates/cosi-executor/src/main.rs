use cosi_executor::{Session, realtime::Realtime};
use std::io::{self, Write};
use std::time::Duration;

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let mut scripted = Session::default();
    let mut live = Realtime::default();
    let mut output = io::stdout().lock();
    if args.len() >= 3 && args[..2] == ["--realtime", "--controller"] {
        let mut persistent = false;
        let mut metrics = false;
        let mut async_ipc = false;
        let mut budget = 1_000_000;
        let mut options = args[3..].iter();
        while let Some(flag) = options.next() {
            match flag.as_str() {
                "--persistent" => persistent = true,
                "--metrics" => metrics = true,
                "--async-ipc" => async_ipc = true,
                "--exchange-us" => {
                    budget = options
                        .next()
                        .and_then(|s| s.parse::<u64>().ok())
                        .filter(|n| (1..=1_000_000).contains(n))
                        .ok_or_else(|| io::Error::other("Expected 1–1000000 µs"))?
                }
                _ => return Err(io::Error::other("Invalid controller option")),
            }
        }
        if async_ipc && !persistent {
            return Err(io::Error::other("--async-ipc requires --persistent"));
        }
        live = Realtime::configured(
            args[2].clone(),
            persistent,
            Duration::from_micros(budget),
            metrics,
        )
        .with_async_ipc(async_ipc);
    } else if !args.is_empty() && args != ["--realtime"] {
        return Err(io::Error::other(
            "usage: cosi-executor [--realtime [--controller PATH [--persistent [--async-ipc]] [--exchange-us N] [--metrics]]]",
        ));
    }
    for line in io::stdin().lines() {
        let line = line?;
        let response = if args.is_empty() {
            scripted.exchange(&line)
        } else {
            live.exchange(&line)
        };
        writeln!(output, "{response}")?;
        output.flush()?;
    }
    if let Some(report) = live.close() {
        writeln!(output, "{report}")?;
    }
    Ok(())
}
