import pytest


@pytest.fixture(autouse=True)
def isolated_personal_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("CODING_AGENT_CONFIG_HOME", str(tmp_path / "personal-config"))
