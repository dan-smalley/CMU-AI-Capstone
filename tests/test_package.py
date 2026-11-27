import dogg


def test_package_imports() -> None:
    assert isinstance(dogg.__version__, str)
