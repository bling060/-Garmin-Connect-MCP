"""Offline unit tests for scripts/install_connectors.py and connector templates."""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "install_connectors.py"


def _load_installer():
    spec = importlib.util.spec_from_file_location("install_connectors", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


installer = _load_installer()


def test_creates_brand_new_mcp_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    repo_dir = tmp_path / "garmin-connect-mcp"
    repo_dir.mkdir()
    config_file = tmp_path / "nested" / ".gemini" / "config" / "mcp_config.json"

    exit_code = installer.main(
        ["--client", "antigravity", "--repo", str(repo_dir), "--config", str(config_file)]
    )

    assert exit_code == 0
    assert config_file.is_file()
    data = json.loads(config_file.read_text(encoding="utf-8"))
    assert data == {
        "mcpServers": {
            "garmin-connect": {
                "command": "uv",
                "args": ["run", "--directory", repo_dir.resolve().as_posix(), "garmin-mcp"],
            }
        }
    }
    assert list(config_file.parent.glob("*.bak")) == []
    stdout = capsys.readouterr().out
    assert "Next steps:" in stdout
    assert "list_accounts" in stdout


def test_merges_existing_config_preserves_other_servers_and_creates_backup(tmp_path: Path):
    repo_dir = tmp_path / "garmin-connect-mcp"
    repo_dir.mkdir()
    config_file = tmp_path / "mcp_config.json"
    original = {
        "otherTopLevel": True,
        "mcpServers": {
            "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem"]},
            "github": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-github"]},
        },
    }
    original_text = json.dumps(original, indent=2) + "\n"
    config_file.write_text(original_text, encoding="utf-8")

    fixed_time = datetime(2026, 12, 29, 20, 35, 0)
    result = installer.install_connector(
        client="antigravity",
        repo=repo_dir,
        config_path=config_file,
        dry_run=False,
        now=fixed_time,
    )

    assert result.existed is True
    assert result.wrote_file is True
    assert result.backup_path == tmp_path / "mcp_config.json.20261229-203500.bak"
    assert result.backup_path.is_file()
    assert result.backup_path.read_text(encoding="utf-8") == original_text

    updated = json.loads(config_file.read_text(encoding="utf-8"))
    assert updated["otherTopLevel"] is True
    assert updated["mcpServers"]["filesystem"] == original["mcpServers"]["filesystem"]
    assert updated["mcpServers"]["github"] == original["mcpServers"]["github"]
    assert updated["mcpServers"]["garmin-connect"] == {
        "command": "uv",
        "args": ["run", "--directory", repo_dir.resolve().as_posix(), "garmin-mcp"],
    }


def test_dry_run_makes_no_disk_changes_for_new_and_existing_configs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    repo_dir = tmp_path / "garmin-connect-mcp"
    repo_dir.mkdir()

    # Case 1: target config and parent directory do not exist
    new_dir = tmp_path / "nonexistent"
    new_config = new_dir / "mcp_config.json"
    code_new = installer.main(
        ["--client", "antigravity", "--repo", str(repo_dir), "--config", str(new_config), "--dry-run"]
    )
    assert code_new == 0
    assert not new_config.exists()
    assert not new_dir.exists()

    # Case 2: target config already exists
    existing_config = tmp_path / "existing_mcp_config.json"
    before = '{"mcpServers": {"keep-me": {"command": "echo"}}}\n'
    existing_config.write_text(before, encoding="utf-8")

    code_existing = installer.main(
        [
            "--client",
            "antigravity",
            "--repo",
            str(repo_dir),
            "--config",
            str(existing_config),
            "--dry-run",
        ]
    )
    assert code_existing == 0
    assert existing_config.read_text(encoding="utf-8") == before
    assert list(tmp_path.glob("*.bak")) == []
    assert "[DRY-RUN]" in capsys.readouterr().out


def test_invalid_existing_json_is_rejected_without_modification(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    repo_dir = tmp_path / "garmin-connect-mcp"
    repo_dir.mkdir()
    bad_config = tmp_path / "mcp_config.json"
    bad_config.write_text("{not valid json", encoding="utf-8")

    code = installer.main(
        ["--client", "antigravity", "--repo", str(repo_dir), "--config", str(bad_config)]
    )

    assert code == 1
    assert bad_config.read_text(encoding="utf-8") == "{not valid json"
    assert list(tmp_path.glob("*.bak")) == []
    assert "not valid JSON" in capsys.readouterr().err


def test_bundled_templates_use_placeholders_without_secrets():
    templates = [
        REPO_ROOT / "integrations" / "antigravity" / "mcp_config.template.json",
        REPO_ROOT / "integrations" / "gemini-web" / "mcp-superassistant.template.json",
    ]
    for template_path in templates:
        raw = template_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
        entry = parsed["mcpServers"]["garmin-connect"]
        assert entry["command"] == "uv"
        assert "<REPO_PATH>" in entry["args"]
        assert "C:/Users" not in raw
        assert "C:\\Users" not in raw
        assert "GARMIN_PERSONAL_API_KEY" not in raw


def test_with_skill_installs_bundled_skill_and_backs_up_existing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    config_file = tmp_path / "mcp_config.json"
    skill_dest = tmp_path / "skills" / "garmin-health-coach" / "SKILL.md"
    source_skill = REPO_ROOT / "skills" / "garmin-health-coach" / "SKILL.md"

    # 1. Fresh install with --with-skill
    code = installer.main(
        [
            "--client",
            "antigravity",
            "--repo",
            str(REPO_ROOT),
            "--config",
            str(config_file),
            "--with-skill",
            "--skill-path",
            str(skill_dest),
        ]
    )
    assert code == 0
    assert config_file.is_file()
    assert skill_dest.is_file()
    assert skill_dest.read_text(encoding="utf-8") == source_skill.read_text(encoding="utf-8")
    assert list(skill_dest.parent.glob("*.bak")) == []
    assert "garmin-health-coach" in capsys.readouterr().out

    # 2. Overwrite existing SKILL.md -> must create timestamped .bak preserving old content
    skill_dest.write_text("# Old custom skill\n", encoding="utf-8")
    fixed_time = datetime(2026, 12, 29, 21, 5, 0)
    result = installer.install_connector(
        client="antigravity",
        repo=REPO_ROOT,
        config_path=config_file,
        with_skill=True,
        skill_path=skill_dest,
        dry_run=False,
        now=fixed_time,
    )
    assert result.skill_result is not None
    assert result.skill_result.existed is True
    assert result.skill_result.wrote_file is True
    expected_bak = skill_dest.parent / "SKILL.md.20261229-210500.bak"
    assert result.skill_result.backup_path == expected_bak
    assert expected_bak.read_text(encoding="utf-8") == "# Old custom skill\n"
    assert skill_dest.read_text(encoding="utf-8") == source_skill.read_text(encoding="utf-8")


def test_with_skill_dry_run_makes_no_disk_changes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    # Case 1: neither config nor skill exists
    config_file = tmp_path / "new_cfg" / "mcp_config.json"
    skill_dest = tmp_path / "new_skills" / "garmin-health-coach" / "SKILL.md"
    code = installer.main(
        [
            "--client",
            "antigravity",
            "--repo",
            str(REPO_ROOT),
            "--config",
            str(config_file),
            "--with-skill",
            "--skill-path",
            str(skill_dest),
            "--dry-run",
        ]
    )
    assert code == 0
    assert not config_file.exists()
    assert not skill_dest.exists()
    assert not skill_dest.parent.exists()

    # Case 2: existing SKILL.md remains untouched and no .bak is created
    skill_dest.parent.mkdir(parents=True)
    skill_dest.write_text("# Keep unchanged\n", encoding="utf-8")
    code2 = installer.main(
        [
            "--client",
            "antigravity",
            "--repo",
            str(REPO_ROOT),
            "--config",
            str(config_file),
            "--with-skill",
            "--skill-path",
            str(skill_dest),
            "--dry-run",
        ]
    )
    assert code2 == 0
    assert skill_dest.read_text(encoding="utf-8") == "# Keep unchanged\n"
    assert list(skill_dest.parent.glob("*.bak")) == []
    assert "[DRY-RUN]" in capsys.readouterr().out
