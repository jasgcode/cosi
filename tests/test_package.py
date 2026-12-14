from importlib.resources import files

import cosi


def test_package_declares_inline_types() -> None:
    assert files(cosi).joinpath("py.typed").is_file()
