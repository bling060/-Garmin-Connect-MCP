"""Safe one-command MCP connector installer (Python 3.12+ stdlib only)."""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

SUPPORTED_CLIENTS = ("antigravity",)
SERVER_NAME = "garmin-connect"
SKILL_NAME = "garmin-health-coach"


@dataclass(frozen=True)
class SkillInstallResult:
    """Summary of a bundled Skill install (or dry-run) operation."""

    source_path: Path
    target_path: Path
    existed: bool
    dry_run: bool
    wrote_file: bool
    backup_path: Path | None


@dataclass(frozen=True)
class InstallResult:
    """Summary of an install (or dry-run) operation."""

    client: str
    repo_path: Path
    config_path: Path
    existed: bool
    dry_run: bool
    wrote_file: bool
    backup_path: Path | None
    merged_config: dict[str, Any]
    skill_result: SkillInstallResult | None = None


def default_config_path(client: str) -> Path:
    """Return the default MCP config path for the given client."""
    if client == "antigravity":
        return Path.home() / ".gemini" / "config" / "mcp_config.json"
    raise ValueError(f"Unsupported client '{client}'. Supported: {', '.join(SUPPORTED_CLIENTS)}")


def default_skill_path(client: str) -> Path:
    """Return the default Antigravity Skill destination path."""
    if client == "antigravity":
        return Path.home() / ".gemini" / "config" / "skills" / SKILL_NAME / "SKILL.md"
    raise ValueError(f"Unsupported client '{client}'. Supported: {', '.join(SUPPORTED_CLIENTS)}")


def build_server_entry(repo_path: Path) -> dict[str, Any]:
    """Build the stdio MCP server entry for garmin-connect."""
    resolved = Path(repo_path).expanduser().resolve()
    return {
        "command": "uv",
        "args": [
            "run",
            "--directory",
            resolved.as_posix(),
            "garmin-mcp",
        ],
    }


def _next_backup_path(config_path: Path, now: datetime | None = None) -> Path:
    """Generate a non-clobbering timestamped .bak path next to config_path."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    candidate = config_path.with_name(f"{config_path.name}.{stamp}.bak")
    counter = 1
    while candidate.exists():
        candidate = config_path.with_name(f"{config_path.name}.{stamp}-{counter}.bak")
        counter += 1
    return candidate


def _load_existing_config(config_path: Path) -> dict[str, Any]:
    raw_text = config_path.read_text(encoding="utf-8-sig").strip()
    if not raw_text:
        return {}
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Existing config is not valid JSON: {config_path}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"Existing config root must be a JSON object: {config_path}")
    return parsed


def merge_config(
    existing: dict[str, Any],
    repo_path: Path,
    *,
    server_name: str = SERVER_NAME,
) -> dict[str, Any]:
    """Return a copy of existing with only mcpServers[server_name] set."""
    merged = copy.deepcopy(existing)
    servers = merged.get("mcpServers")
    if servers is None:
        servers = {}
        merged["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise ValueError("'mcpServers' in existing config must be a JSON object.")
    servers[server_name] = build_server_entry(repo_path)
    return merged


def install_skill(
    *,
    client: str,
    repo: str | Path,
    skill_path: str | Path | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> SkillInstallResult:
    """Install the bundled garmin-health-coach SKILL.md with backup safety."""
    if client not in SUPPORTED_CLIENTS:
        raise ValueError(f"Unsupported client '{client}'. Supported: {', '.join(SUPPORTED_CLIENTS)}")

    repo_path = Path(repo).expanduser().resolve()
    source_path = repo_path / "skills" / SKILL_NAME / "SKILL.md"
    if not source_path.is_file():
        raise FileNotFoundError(f"Bundled skill file not found: {source_path}")

    target_path = (
        Path(skill_path).expanduser().resolve()
        if skill_path is not None
        else default_skill_path(client)
    )
    existed = target_path.exists()
    if existed and target_path.is_dir():
        raise ValueError(f"Skill path is a directory, expected a file: {target_path}")

    if dry_run:
        return SkillInstallResult(
            source_path=source_path,
            target_path=target_path,
            existed=existed,
            dry_run=True,
            wrote_file=False,
            backup_path=None,
        )

    backup_path: Path | None = None
    if existed:
        backup_path = _next_backup_path(target_path, now=now)
        shutil.copy2(target_path, backup_path)
    else:
        target_path.parent.mkdir(parents=True, exist_ok=True)

    shutil.copy2(source_path, target_path)
    return SkillInstallResult(
        source_path=source_path,
        target_path=target_path,
        existed=existed,
        dry_run=False,
        wrote_file=True,
        backup_path=backup_path,
    )


def install_connector(
    *,
    client: str,
    repo: str | Path,
    config_path: str | Path | None = None,
    with_skill: bool = False,
    skill_path: str | Path | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> InstallResult:
    """Merge the garmin-connect MCP entry into a client config with backup safety."""
    if client not in SUPPORTED_CLIENTS:
        raise ValueError(f"Unsupported client '{client}'. Supported: {', '.join(SUPPORTED_CLIENTS)}")

    repo_path = Path(repo).expanduser().resolve()
    target_path = (
        Path(config_path).expanduser().resolve()
        if config_path is not None
        else default_config_path(client)
    )

    existed = target_path.exists()
    if existed and target_path.is_dir():
        raise ValueError(f"Config path is a directory, expected a file: {target_path}")

    existing_data = _load_existing_config(target_path) if existed else {}
    merged = merge_config(existing_data, repo_path)

    # Validate bundled skill source before writing config so partial writes do not occur.
    if with_skill:
        source_skill = repo_path / "skills" / SKILL_NAME / "SKILL.md"
        if not source_skill.is_file():
            raise FileNotFoundError(f"Bundled skill file not found: {source_skill}")

    if dry_run:
        skill_result = (
            install_skill(
                client=client,
                repo=repo_path,
                skill_path=skill_path,
                dry_run=True,
                now=now,
            )
            if with_skill
            else None
        )
        return InstallResult(
            client=client,
            repo_path=repo_path,
            config_path=target_path,
            existed=existed,
            dry_run=True,
            wrote_file=False,
            backup_path=None,
            merged_config=merged,
            skill_result=skill_result,
        )

    backup_path: Path | None = None
    if existed:
        backup_path = _next_backup_path(target_path, now=now)
        shutil.copy2(target_path, backup_path)
    else:
        target_path.parent.mkdir(parents=True, exist_ok=True)

    serialized = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    target_path.write_text(serialized, encoding="utf-8")

    skill_result = (
        install_skill(
            client=client,
            repo=repo_path,
            skill_path=skill_path,
            dry_run=False,
            now=now,
        )
        if with_skill
        else None
    )

    return InstallResult(
        client=client,
        repo_path=repo_path,
        config_path=target_path,
        existed=existed,
        dry_run=False,
        wrote_file=True,
        backup_path=backup_path,
        merged_config=merged,
        skill_result=skill_result,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safely install the read-only garmin-connect MCP server entry.",
    )
    parser.add_argument(
        "--client",
        required=True,
        choices=SUPPORTED_CLIENTS,
        help="Target MCP client (currently supports: antigravity).",
    )
    parser.add_argument(
        "--repo",
        required=True,
        help="Local path to the garmin-connect-mcp repository.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Optional override for the client MCP config JSON path.",
    )
    parser.add_argument(
        "--with-skill",
        action="store_true",
        help="Also install the bundled garmin-health-coach SKILL.md into the client's skills folder.",
    )
    parser.add_argument(
        "--skill-path",
        default=None,
        help="Optional override for the destination SKILL.md path when --with-skill is set.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the merged config without creating backups or writing files.",
    )
    return parser


def _print_summary(result: InstallResult) -> None:
    mode = "DRY-RUN" if result.dry_run else "APPLIED"
    action = "update existing" if result.existed else "create new"
    print(f"[{mode}] Client: {result.client}")
    print(f"[{mode}] Action: {action} config -> {result.config_path}")
    if result.backup_path is not None:
        print(f"[{mode}] Backup created: {result.backup_path}")
    elif result.dry_run and result.existed:
        print("[DRY-RUN] Backup would be created before writing (no files modified).")
    if result.skill_result is not None:
        skill = result.skill_result
        skill_action = "update existing" if skill.existed else "install new"
        print(f"[{mode}] Skill: {skill_action} {SKILL_NAME} -> {skill.target_path}")
        if skill.backup_path is not None:
            print(f"[{mode}] Skill backup created: {skill.backup_path}")
        elif skill.dry_run and skill.existed:
            print("[DRY-RUN] Skill backup would be created before overwriting (no files modified).")
    print("\nMerged mcpServers['garmin-connect'] preview:")
    print(json.dumps({"mcpServers": {SERVER_NAME: result.merged_config["mcpServers"][SERVER_NAME]}}, indent=2, ensure_ascii=False))
    print("\nNext steps:")
    print(f"  1. Ensure {result.repo_path / '.env'} is configured (copy from .env.example; never put secrets in mcp_config.json).")
    print("  2. Restart or reload Antigravity so it picks up the 'garmin-connect' MCP server.")
    print("  3. Run the read-only 'list_accounts' tool in chat to verify connectivity.")
    if result.skill_result is not None:
        print("  4. Try asking: '检查我的健康状态' or 'check my training readiness' to invoke garmin-health-coach.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = install_connector(
            client=args.client,
            repo=args.repo,
            config_path=args.config,
            with_skill=args.with_skill,
            skill_path=args.skill_path,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    _print_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
