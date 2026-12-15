use cosi_executor::{Session, realtime::Realtime};
use std::io::{self, Write};

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let mut scripted = Session::default();
    let mut live = Realtime::default();
    let mut output = io::stdout().lock();
    if args.len() == 3 && args[..2] == ["--realtime", "--controller"] {
        live = Realtime::with_controller(args[2].clone());
    } else if !args.is_empty() && args != ["--realtime"] {
        return Err(io::Error::other(
            "usage: cosi-executor [--realtime [--controller PATH]]",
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
