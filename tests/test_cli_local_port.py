"""Every CLI line that names the local server's URL uses the port the server
really binds (MNEMO_PORT, else the config), never a hard-coded 50001.

`mnemo-cortex start` used to print `http://localhost:{port or 50001}`: with a
config that set another port and no --port flag, the printed URL lied, and
status/test/watch/refresh all knocked on 50001 too.
"""
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from agentb import cli


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfg = tmp_path / "agentb.yaml"
    cfg.write_text("server:\n  port: 51234\n", encoding="utf-8")
    monkeypatch.setattr(cli, "CONFIG_FILE", cfg)
    monkeypatch.setattr(cli, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(cli, "PID_FILE", tmp_path / "data" / "mnemo.pid")
    monkeypatch.setattr(cli, "WATCHER_PID_FILE", tmp_path / "data" / "watcher.pid")
    monkeypatch.setattr(cli, "LOG_FILE", tmp_path / "data" / "logs" / "mnemo.log")
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    for var in ("MNEMO_PORT", "MNEMO_URL", "MNEMO_AUTO_CAPTURE", "AGENTB_CONFIG"):
        # setenv first: delenv on an absent name records nothing, and `start`
        # writes MNEMO_URL into the real os.environ, which would then outlive
        # the test and leak into every later one.
        monkeypatch.setenv(var, "placeholder")
        monkeypatch.delenv(var)
    return cfg


def _fake_popen(monkeypatch):
    calls = []

    def popen(cmd, env=None, **kw):
        calls.append(env)
        proc = MagicMock()
        proc.pid = 4242
        proc.poll.return_value = None
        return proc

    monkeypatch.setattr(cli.subprocess, "Popen", popen)
    return calls


def _start(monkeypatch, *args):
    monkeypatch.setattr(cli, "_is_running", lambda: False)
    calls = _fake_popen(monkeypatch)
    out = CliRunner().invoke(cli.main, ["start", *args])
    assert out.exit_code == 0, out.output
    return out.output, calls


def test_start_prints_the_configured_port(home, monkeypatch):
    output, _ = _start(monkeypatch)
    assert "http://localhost:51234" in output
    assert "50001" not in output


def test_start_port_flag_wins_over_config(home, monkeypatch):
    output, calls = _start(monkeypatch, "--port", "6000")
    assert "http://localhost:6000" in output
    assert calls[0]["MNEMO_PORT"] == "6000"


def test_start_inherited_mnemo_port_is_what_it_prints(home, monkeypatch):
    monkeypatch.setenv("MNEMO_PORT", "7000")
    output, _ = _start(monkeypatch)
    assert "http://localhost:7000" in output


def test_auto_captured_watcher_follows_the_port_flag(home, monkeypatch):
    monkeypatch.setenv("MNEMO_AUTO_CAPTURE", "true")
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    _, calls = _start(monkeypatch, "--port", "6000")
    assert calls[1]["MNEMO_URL"] == "http://localhost:6000"


def test_local_url_reads_config_then_mnemo_port(home, monkeypatch):
    assert cli._local_url() == "http://localhost:51234"
    monkeypatch.setenv("MNEMO_PORT", "7000")
    assert cli._local_url() == "http://localhost:7000"


def test_local_url_defaults_without_a_config(home, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "CONFIG_FILE", tmp_path / "absent.yaml")
    import agentb.config as config
    monkeypatch.setattr(config, "DEFAULT_CONFIG_PATHS", [])
    assert cli._local_url() == "http://localhost:50001"


def _record_urls(monkeypatch):
    import httpx
    urls = []

    def get(url, **kw):
        urls.append(url)
        raise httpx.ConnectError("refused")

    def post(url, **kw):
        urls.append(url)
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    return urls


def test_status_asks_the_configured_port(home, monkeypatch):
    monkeypatch.setattr(cli, "_is_running", lambda: True)
    monkeypatch.setattr(cli, "_get_pid", lambda: 1)
    urls = _record_urls(monkeypatch)
    CliRunner().invoke(cli.main, ["status"])
    assert urls == ["http://localhost:51234/health"]


def test_test_command_asks_the_configured_port(home, monkeypatch):
    urls = _record_urls(monkeypatch)
    CliRunner().invoke(cli.main, ["test"])
    assert urls and all(u.startswith("http://localhost:51234/") for u in urls)


def test_watch_hands_the_watcher_the_configured_port(home, monkeypatch):
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    calls = _fake_popen(monkeypatch)
    out = CliRunner().invoke(cli.main, ["watch"])
    assert out.exit_code == 0, out.output
    assert calls[0]["MNEMO_URL"] == "http://localhost:51234"


def test_watch_keeps_an_explicit_mnemo_url(home, monkeypatch):
    monkeypatch.setenv("MNEMO_URL", "http://elsewhere:9")
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    calls = _fake_popen(monkeypatch)
    CliRunner().invoke(cli.main, ["watch"])
    assert calls[0]["MNEMO_URL"] == "http://elsewhere:9"


def _record_backfill(monkeypatch):
    """`watch --backfill` posts from inside the CLI process, through the
    watcher module's own MNEMO_URL: record what that is at the call."""
    import agentb.watcher as watcher
    monkeypatch.setattr(watcher, "MNEMO_URL", "http://localhost:50001")
    seen = []
    monkeypatch.setattr(watcher, "backfill_sessions", lambda count: seen.append(watcher.MNEMO_URL))
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    _fake_popen(monkeypatch)
    return seen


def test_watch_backfill_posts_to_the_configured_port(home, monkeypatch):
    seen = _record_backfill(monkeypatch)
    out = CliRunner().invoke(cli.main, ["watch", "--backfill"])
    assert out.exit_code == 0, out.output
    assert seen == ["http://localhost:51234"]


def test_watch_backfill_keeps_an_explicit_mnemo_url(home, monkeypatch):
    monkeypatch.setenv("MNEMO_URL", "http://elsewhere:9")
    seen = _record_backfill(monkeypatch)
    out = CliRunner().invoke(cli.main, ["watch", "--backfill"])
    assert out.exit_code == 0, out.output
    assert seen == ["http://elsewhere:9"]


def test_start_leaves_no_mnemo_url_behind_for_later_tests(home, monkeypatch):
    import os
    monkeypatch.setenv("MNEMO_AUTO_CAPTURE", "true")
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    _start(monkeypatch, "--port", "6000")
    assert os.environ["MNEMO_URL"] == "http://localhost:6000"
    monkeypatch.undo()
    assert "MNEMO_URL" not in os.environ


def test_refresh_asks_the_configured_port(home, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_detect_workspace", lambda w: tmp_path)
    urls = _record_urls(monkeypatch)
    CliRunner().invoke(cli.main, ["refresh"])
    assert urls == ["http://localhost:51234/health"]


def test_refresh_keeps_an_explicit_mnemo_url(home, monkeypatch, tmp_path):
    monkeypatch.setenv("MNEMO_URL", "http://elsewhere:9")
    monkeypatch.setattr(cli, "_detect_workspace", lambda w: tmp_path)
    urls = _record_urls(monkeypatch)
    CliRunner().invoke(cli.main, ["refresh"])
    assert urls == ["http://elsewhere:9/health"]


# `mnemo-cortex watch` used to print a fixed ~/.openclaw/... folder (wrong
# when OPENCLAW_SESSIONS points elsewhere) and told every user that
# "Every exchange Rocky has" was captured: a fleet nickname in shipped output.

def test_watch_prints_the_folder_the_watcher_reads(home, monkeypatch, tmp_path):
    sessions = tmp_path / "my-sessions"
    monkeypatch.setenv("OPENCLAW_SESSIONS", str(sessions))
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    calls = _fake_popen(monkeypatch)
    out = CliRunner().invoke(cli.main, ["watch"])
    assert out.exit_code == 0, out.output
    assert calls[0]["OPENCLAW_SESSIONS"] == str(sessions)
    assert str(sessions) in out.output.replace("\n", "")


def test_watch_output_names_no_fleet_agent(home, monkeypatch):
    monkeypatch.setattr(cli, "_is_watcher_running", lambda: False)
    _fake_popen(monkeypatch)
    out = CliRunner().invoke(cli.main, ["watch"])
    assert out.exit_code == 0, out.output
    assert "Rocky" not in out.output
    assert "auto-captured" in out.output
