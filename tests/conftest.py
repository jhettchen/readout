import pytest


@pytest.fixture(autouse=True)
def _own_library(tmp_path_factory, monkeypatch):
    """Opening a document records it. Never in the library of whoever is
    running the tests."""
    folder = tmp_path_factory.mktemp("data")
    monkeypatch.setenv("READOUT_DATA", str(folder))
    return folder
