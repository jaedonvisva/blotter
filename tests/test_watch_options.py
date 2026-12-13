"""Everything a user might want different lives in the project's one settings file, or on the command line."""
import subprocess
from dataclasses import fields

import pytest
import yaml

from trade_agent_view import cli
from trade_agent_view.config import Settings, load_mandate, load_settings
from trade_agent_view.watch import connect as setup
from trade_agent_view.watch.notify import notifier


@pytest.fixture
def project(tmp_path, monkeypatch):
    path = tmp_path / "bot"
    path.mkdir()
    monkeypatch.setenv("TAV_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "find_binary", lambda name: f"/somewhere/{name}")
    return path, tmp_path / "home"


def options(project, home, **settings):
    path = setup.load(project, home).dir / "mandate.yaml"
    raw = yaml.safe_load(path.read_text())
    raw["settings"] = settings
    path.write_text(yaml.safe_dump(raw))


def test_every_setting_is_listed_in_the_file_connect_writes(project):
    path, home = project
    text = setup.connect(path, "paper", home)[-1].read_text()
    for f in fields(Settings):
        assert f"# {f.name}:" in text, f.name
    assert load_settings(setup.load(path, home).dir / "mandate.yaml") == Settings()  # all commented out


def test_settings_are_read_from_the_file(project):
    path, home = project
    setup.connect(path, None, home, live=True)
    options(path, home, account_read_s=45, history_days=3, grace_s=2, port=9000)
    core = cli.build_watch(str(path))
    assert core.venue.journal.every == 45 and core.settings.grace_s == 2 and core.settings.port == 9000
    assert (core.clock() - core.venue.journal.since).days == 3


def test_a_misspelt_setting_is_refused(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text("agent_id: a\nsettings:\n  acount_read_s: 5\n")
    with pytest.raises(ValueError, match="acount_read_s"):
        load_settings(path)


def test_krakens_data_folder_can_be_somewhere_else(project, tmp_path):
    path, home = project
    setup.connect(path, "paper", home)
    options(path, home, kraken_data_dir=str(tmp_path / "elsewhere"))
    core = cli.build_watch(str(path))
    assert core.venue.journal.path == tmp_path / "elsewhere" / "paper" / "journal.jsonl"


def test_alerts_can_go_to_any_command_or_nowhere(tmp_path, capsys):
    out = tmp_path / "got"
    tool = tmp_path / "send"
    tool.write_text(f'#!/bin/sh\nprintf "%s|%s|%s" "$@" > {out}\n')
    tool.chmod(0o755)
    notifier([str(tool), "--to-me"])("Title", "Body; rm -rf /")
    assert out.read_text() == "--to-me|Title|Body; rm -rf /"
    notifier(False)("Quiet", "but printed")
    assert "! Quiet: but printed" in capsys.readouterr().out


def test_paper_money_and_fee_are_chosen_when_connecting(project, monkeypatch):
    path, _ = project
    made = []

    def run(argv, **_):
        made.append(argv)
        return subprocess.CompletedProcess(argv, 1 if argv[1:3] == ["workspace", "show"] and len(made) == 1 else 0,
                                           "{}", "")

    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli.main(["connect", str(path), "--workspace", "w", "--paper-capital", "250", "--paper-fee", "0.004"]) == 0
    init = next(a for a in made if "init" in a)
    assert init[init.index("--capital") + 1] == "250" and init[init.index("--fee-rate") + 1] == "0.004"


def test_the_port_on_the_command_line_wins(project, monkeypatch, capsys):
    path, home = project
    setup.connect(path, "paper", home)
    options(path, home, port=9000)
    served = []
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: served.append(kw["port"]))
    cli.main(["watch", str(path)])
    cli.main(["watch", str(path), "--port", "9111"])
    assert served == [9000, 9111]


def test_the_recorder_in_front_of_the_exchange_reads_the_same_settings(tmp_path):
    (tmp_path / "m.yaml").write_text("agent_id: a\nsettings:\n  grace_s: 2\n")
    (tmp_path / "fleet.yaml").write_text("agents:\n  - id: one\n    mandate: m.yaml\n  - id: two\n")
    for argv, expected in ((["--mandate", str(tmp_path / "m.yaml"), "--db", str(tmp_path / "e.db")], [2]),
                           (["--fleet", str(tmp_path / "fleet.yaml"), "--data-dir", str(tmp_path / "d")], [2, 10])):
        args = cli.parser().parse_args(["serve", "--venue", "fake", *argv])
        assert [core.settings.grace_s for core in cli.build_cores(args)] == expected
