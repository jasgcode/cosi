import subprocess

import pytest


@pytest.fixture(scope="session")
def camera_binary() -> None:
    subprocess.run(
        ["cargo", "build", "--locked", "--quiet", "-p", "cosi-camera"], check=True
    )


@pytest.fixture(params=["python", "rust"])
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "rust":
        request.getfixturevalue("camera_binary")
        monkeypatch.setenv("COSI_CAMERA_BUILD", "debug")
    return request.param


@pytest.fixture(params=["copy", "borrow"])
def mode(request: pytest.FixtureRequest) -> str:
    return request.param
