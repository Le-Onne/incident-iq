"""The command line, with the LLM swapped for a scripted one."""

import json

from backend.app.agents import __main__ as cli
from backend.app.agents.testing import ScriptedLLM
from tests.agents import scripts

DB = "db_connection_exhaustion_001"


def test_investigate_prints_and_saves_the_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "make_llm", lambda settings: ScriptedLLM(scripts.db_script()))
    out = tmp_path / "report.json"
    assert cli.main(["investigate", "--scenario", DB, "--out", str(out), "-q"]) == 0

    printed = capsys.readouterr()
    assert "**Conclusion:** Root cause identified" in printed.out
    assert "payments-pool" in printed.out and "Recommended actions (need human approval)" in printed.out
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["scenario_id"] == DB and saved["report"]["conclusion"] == "root_cause_identified"
    assert len(saved["tool_calls"]) == 7 and saved["evidence"][0]["id"] == "E1"


def test_missing_credentials_explain_how_to_add_a_key(monkeypatch, capsys):
    class NoKey:
        model = "claude-opus-5-5"

        def __init__(self, settings):
            import anthropic

            raise anthropic.AnthropicError("Could not resolve authentication method.")

    monkeypatch.setattr(cli, "make_llm", NoKey)
    assert cli.main(["investigate", "--scenario", DB, "-q"]) == 2
    assert "ANTHROPIC_API_KEY=" in capsys.readouterr().err


def test_settings_come_from_flags(monkeypatch, tmp_path):
    seen = {}

    def fake(settings):
        seen["settings"] = settings
        return ScriptedLLM(scripts.db_script())

    monkeypatch.setattr(cli, "make_llm", fake)
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    cli.main(["investigate", "--scenario", DB, "--effort", "medium", "--max-iterations", "2",
              "--max-tool-calls", "25", "--out", str(tmp_path / "r.json"), "-q"])
    s = seen["settings"]
    assert (s.model, s.effort, s.max_iterations, s.max_tool_calls) == ("claude-sonnet-5-5", "medium", 2, 25)
