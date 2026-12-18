import json

from simulator.__main__ import main


def test_cli_generate_and_export(tmp_path, capsys):
    assert main(["list"]) == 0
    assert "db_connection_exhaustion_001" in capsys.readouterr().out

    assert main(["generate", "--scenario", "deployment_regression_001", "--seed", "5", "--out", str(tmp_path)]) == 0
    manifest = json.loads((tmp_path / "deployment_regression_001" / "manifest.json").read_text())
    assert manifest["seed"] == 5

    assert main(["export-expected", "--out", str(tmp_path / "scenarios")]) == 0
    assert (tmp_path / "scenarios" / "db_connection_exhaustion_001.json").exists()
