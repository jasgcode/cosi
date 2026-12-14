import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def binary() -> Path:
    subprocess.run(
        ["cargo", "build", "--locked", "--quiet", "-p", "cosi-executor"],
        cwd=ROOT,
        check=True,
    )
    return (
        Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
        / "debug/cosi-executor"
    )
