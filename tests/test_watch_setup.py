"""Setting a project up to be watched, and what the watching service serves."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from trade_agent_view import cli
from trade_agent_view.config import load_mandate
from trade_agent_view.server import create_app
from trade_agent_view.watch import connect as setup
from trade_agent_view.watch import live
from trade_agent_view.watch.notify import desktop_command

from .test_watch_core import Watched

ROOT = Path(__file__).parent.parent


def test_the_reporting_tool_answers(tmp_path):
    async def go():
        server = StdioServerParameters(command=sys.executable, args=["-m", "trade_agent_view.watch.report_tool"],
                                       cwd=str(ROOT))
        async with stdio_client(server) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                result = await session.call_tool("report_position", {"holdings": [{"coin": "BTC", "amount": 0.5}]})
                return tools, result

    tools, result = asyncio.run(go())
    assert [t.name for t in tools] == ["report_position"]
    assert "holdings" in tools[0].model_dump(by_alias=True)["inputSchema"]["required"]
    assert "Recorded" in result.content[0].text


def test_connect_adds_hooks_and_the_tool_and_keeps_what_was_there(tmp_path):
    project = tmp_path / "bot"
    (project / ".claude").mkdir(parents=True)
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
    (project / ".claude" / "settings.json").write_text(json.dumps(
        {"model": "haiku", "hooks": {"PreToolUse": [mine]}, "permissions": {"allow": ["Read"]}}))
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"kraken": {"command": "kraken-mcp"}}}))

    for _ in range(2):  # doing it again must not add anything twice
        setup.connect(project, "my-paper", tmp_path / "home", every_minutes=60)

    settings = json.loads((project / ".claude" / "settings.json").read_text())
    assert settings["model"] == "haiku" and settings["hooks"]["PreToolUse"][0] == mine
    assert len(settings["hooks"]["PreToolUse"]) == 2
    assert {"SessionStart", "SessionEnd", "Stop", "PostToolUse", "PostToolUseFailure"} <= set(settings["hooks"])
    assert settings["permissions"]["allow"] == ["Read", "mcp__blotter__report_position"]
    servers = json.loads((project / ".mcp.json").read_text())["mcpServers"]
    assert set(servers) == {"kraken", "blotter"}
    watch = setup.load(project, tmp_path / "home")
    assert watch.workspace == "my-paper" and watch.dir != project and project not in watch.dir.parents
    mandate = load_mandate(watch.dir / "mandate.yaml")
    assert mandate.run_every_minutes == 60 and mandate.exit_rules == []


def test_connect_will_not_overwrite_a_settings_file_it_cannot_read(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text("{ broken")
    try:
        setup.connect(tmp_path, "w", tmp_path / "home")
    except SystemExit as exc:
        assert "settings.json" in str(exc)
    else:
        raise AssertionError("it wrote over the file")
    assert (tmp_path / ".claude" / "settings.json").read_text() == "{ broken"


def test_the_watching_service_shows_pages_and_takes_no_orders(tmp_path):
    w = Watched(tmp_path)
    w.start_run()
    w.limit_buy(0.01)
    w.report(0.01)
    w.hook("Stop", last_assistant_message="I bought 0.01 BTC.")
    w.end_run()
    w.sleep(10)
    with TestClient(create_app(w.core, poll=False, watch=True), base_url="http://127.0.0.1") as client:
        for path in ("/", "/agents/bot", "/incidents"):
            assert client.get(path).status_code == 200, path
        incident = client.get(f"/agents/bot/incidents/{w.core.incidents()[0].id}")
        assert "Agent misreported its position" in incident.text and "I bought 0.01 BTC." in incident.text
        for path in ("/api/tool", "/api/events", "/api/fault", "/mcp"):
            assert client.post(path, json={}).status_code in (404, 405), path


def test_the_notification_text_cannot_run_as_script():
    command = desktop_command('Blotter', 'x" & (do shell script "touch /tmp/owned") & "')
    assert command[0] == "osascript" and command[-1].startswith('x" & ')
    assert all("touch /tmp/owned" not in part for part in command[:-1])


def test_a_real_account_is_connected_without_giving_the_agent_access(tmp_path, capsys, monkeypatch):
    project, home = tmp_path / "bot", tmp_path / "home"
    project.mkdir()
    monkeypatch.setenv("TAV_HOME", str(home))
    monkeypatch.setattr(cli, "find_binary", lambda name: f"/somewhere/{name}")
    monkeypatch.setattr(cli, "ensure_workspace", lambda name: pytest.fail("no paper account for a real one"))
    assert cli.main(["connect", str(project), "--live"]) == 0
    said = capsys.readouterr().out
    assert "/somewhere/kraken-mcp -s market\n" in said and "read-only" in said
    assert setup.load(project, home).live and setup.load(project, home).workspace is None


def test_watching_a_real_account_reads_it_and_nothing_else(tmp_path, monkeypatch):
    project, home = tmp_path / "bot", tmp_path / "home"
    project.mkdir()
    monkeypatch.setenv("TAV_HOME", str(home))
    monkeypatch.setattr(cli, "find_binary", lambda name: f"/somewhere/{name}")
    setup.connect(project, None, home, live=True)
    core = cli.build_watch(str(project))
    assert isinstance(core.venue.journal, live.LiveAccount) and core.venue.market.services == "market"


def test_connect_needs_to_know_which_account(tmp_path):
    for extra in ([], ["--live", "--workspace", "paper"]):
        with pytest.raises(SystemExit):
            cli.main(["connect", str(tmp_path), *extra])


def test_the_pages_say_when_the_account_is_real(tmp_path):
    w = Watched(tmp_path)
    with TestClient(create_app(w.core, poll=False, watch=True), base_url="http://127.0.0.1") as client:
        assert "Paper trading only" in client.get("/").text
    w.core.venue.journal.real = True
    with TestClient(create_app(w.core, poll=False, watch=True), base_url="http://127.0.0.1") as client:
        page = client.get("/").text
    assert "Real account, read-only" in page and "Paper trading only" not in page
