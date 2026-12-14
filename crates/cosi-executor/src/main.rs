use cosi_executor::Session;
use std::io::{self, Write};

fn main() -> io::Result<()> {
    let mut session = Session::default();
    let mut output = io::stdout().lock();
    for line in io::stdin().lines() {
        writeln!(output, "{}", session.exchange(&line?))?;
        output.flush()?;
    }
    Ok(())
}
