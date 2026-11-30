from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import List

from config import AppConfig

logger = logging.getLogger(__name__)

PUBLISHED_JSON_FILES = [
    "state.json",
    "portfolio.json",
    "trades.json",
    "nav_history.json",
    "watchlist.json",
    "weekly_reports.json",
]


def mirror_data_for_github_pages(config: AppConfig) -> List[Path]:
    """
    Copy canonical JSON ledger files from data/ to docs/data/ so GitHub Pages
    (published from /docs root) serves them directly with zero CORS/404 issues.
    """
    config.docs_data_dir.mkdir(parents=True, exist_ok=True)
    copied: List[Path] = []
    for filename in PUBLISHED_JSON_FILES:
        src = config.data_dir / filename
        dst = config.docs_data_dir / filename
        if src.exists():
            shutil.copy2(src, dst)
            copied.append(dst)
    return copied


def _run_git(args: List[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def git_commit_and_push(config: AppConfig, commit_message: str, push: bool = True) -> bool:
    """
    Stage updated data/ and docs/data/ files, commit if changes exist, and push to GitHub.
    Returns True if synced (or nothing to commit), False on error.
    """
    mirror_data_for_github_pages(config)

    if not (config.base_dir / ".git").exists():
        logger.info("Not a git repository yet; skipped git commit/push (docs/data mirrored locally).")
        return False

    add_paths = [
        *[f"data/{name}" for name in PUBLISHED_JSON_FILES if (config.data_dir / name).exists()],
        *[f"docs/data/{name}" for name in PUBLISHED_JSON_FILES if (config.docs_data_dir / name).exists()],
    ]
    if not add_paths:
        return True

    add_res = _run_git(["add", *add_paths], config.base_dir)
    if add_res.returncode != 0:
        logger.error("git add failed: %s", add_res.stderr.strip())
        return False

    diff_res = _run_git(["diff", "--cached", "--quiet"], config.base_dir)
    if diff_res.returncode == 0:
        logger.info("No data changes to commit.")
        return True

    commit_res = _run_git(["commit", "-m", commit_message], config.base_dir)
    if commit_res.returncode != 0:
        logger.error("git commit failed: %s", commit_res.stderr.strip())
        return False
    logger.info("Committed update: %s", commit_message)

    if not push or not config.auto_git_push:
        logger.info("Git push skipped (push=%s, AUTO_GIT_PUSH=%s).", push, config.auto_git_push)
        return True

    push_res = _run_git(["push", config.git_remote, config.git_branch], config.base_dir)
    if push_res.returncode != 0:
        logger.error("git push failed: %s", push_res.stderr.strip())
        return False

    logger.info("Pushed successfully to %s/%s.", config.git_remote, config.git_branch)
    return True
