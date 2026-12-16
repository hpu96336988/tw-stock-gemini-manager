from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest.mock import patch

from config import AppConfig
from scripts.conversation_cleanup import (
    PENDING_DELETE_FILENAME,
    cleanup_scheduled_conversation_after_push,
    is_safe_scheduled_conversation,
)
from scripts.git_sync import git_commit_and_push


def _make_config(tmp_path: Path, *, auto_cleanup: bool = True, auto_push: bool = True) -> AppConfig:
    return AppConfig(
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        docs_data_dir=tmp_path / "docs" / "data",
        prompts_dir=tmp_path / "prompts",
        cache_dir=tmp_path / "data" / "market_cache",
        logs_dir=tmp_path / "logs",
        auto_git_push=auto_push,
        auto_cleanup_conversation=auto_cleanup,
    )


def _fake_env(conv_id: str) -> Dict[str, str]:
    return {
        "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
        "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
        "ANTIGRAVITY_CONVERSATION_ID": conv_id,
    }


def test_is_safe_scheduled_conversation_guards():
    assert is_safe_scheduled_conversation(
        {
            "annotations": {},
            "state": {"summary": "執行台股模擬經理人每日 16:30 盤後結算與獨立思考決策"},
        }
    )
    # Manual conversation must be rejected
    assert not is_safe_scheduled_conversation(
        {
            "annotations": {},
            "state": {"summary": "請幫我檢查 run_daily.py"},
        }
    )
    # Pinned or starred scheduled conversation must be rejected
    assert not is_safe_scheduled_conversation(
        {
            "annotations": {"pinned": True},
            "state": {"summary": "執行台股模擬經理人每日 08:30 盤前美股與重大新聞情報巡檢"},
        }
    )
    assert not is_safe_scheduled_conversation(
        {
            "annotations": {"starred": True},
            "state": {"summary": "執行台股模擬經理人每日 08:30 盤前美股與重大新聞情報巡檢"},
        }
    )


def test_cleanup_archives_current_and_deletes_previous_idle_run(tmp_path: Path):
    cfg = _make_config(tmp_path)
    calls: List[Tuple[str, Dict[str, Any]]] = []

    store: Dict[str, Dict[str, Any]] = {
        "conv-1": {
            "id": "conv-1",
            "annotations": {},
            "state": {
                "summary": "執行台股模擬經理人每日 08:30 盤前美股與重大新聞情報巡檢",
                "runState": "RUN_STATE_RUNNING",
            },
        },
        "conv-2": {
            "id": "conv-2",
            "annotations": {},
            "state": {
                "summary": "執行台股模擬經理人早盤 09:35 盤中即時撮合",
                "runState": "RUN_STATE_RUNNING",
            },
        },
    }

    def fake_rpc(addr: str, csrf: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        calls.append((method, payload))
        cid = payload["conversationId"]
        if method == "GetConversation":
            return store[cid]
        if method == "UpdateConversation":
            store[cid]["annotations"].update(payload["annotations"])
            return store[cid]
        if method == "DeleteConversation":
            del store[cid]
            return {}
        raise AssertionError(f"Unexpected method: {method}")

    # Run 1 (08:30): archives conv-1 and queues it
    res1 = cleanup_scheduled_conversation_after_push(cfg, env=_fake_env("conv-1"), rpc_call=fake_rpc)
    assert res1["archived_and_queued"] == "conv-1"
    assert res1["deleted"] == []
    assert store["conv-1"]["annotations"]["archived"] is True

    # conv-1 finishes its turn
    store["conv-1"]["state"]["runState"] = "RUN_STATE_IDLE"

    # Run 2 (09:35): permanently deletes conv-1, archives & queues conv-2
    res2 = cleanup_scheduled_conversation_after_push(cfg, env=_fake_env("conv-2"), rpc_call=fake_rpc)
    assert res2["deleted"] == ["conv-1"]
    assert "conv-1" not in store
    assert res2["archived_and_queued"] == "conv-2"
    assert store["conv-2"]["annotations"]["archived"] is True

    queue_file = cfg.logs_dir / PENDING_DELETE_FILENAME
    assert json.loads(queue_file.read_text(encoding="utf-8")) == ["conv-2"]


def test_cleanup_skips_manual_and_user_intervened_conversations(tmp_path: Path):
    cfg = _make_config(tmp_path)
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    # Pre-queue two previous conversations: one the user replied to, one still running
    (cfg.logs_dir / PENDING_DELETE_FILENAME).write_text(
        json.dumps(["conv-replied", "conv-running"]), encoding="utf-8"
    )

    store: Dict[str, Dict[str, Any]] = {
        "conv-replied": {
            "id": "conv-replied",
            "annotations": {"archived": True},
            "state": {
                "summary": "用戶後續追問：為什麼今天買這檔？",
                "runState": "RUN_STATE_IDLE",
            },
        },
        "conv-running": {
            "id": "conv-running",
            "annotations": {"archived": True},
            "state": {
                "summary": "執行台股模擬經理人每日 12:30 午盤盤中異動巡檢",
                "runState": "RUN_STATE_RUNNING",
            },
        },
        "conv-manual": {
            "id": "conv-manual",
            "annotations": {},
            "state": {
                "summary": "手動除錯 run_daily.py",
                "runState": "RUN_STATE_RUNNING",
            },
        },
    }

    deleted_ids: List[str] = []
    archived_ids: List[str] = []

    def fake_rpc(addr: str, csrf: str, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        cid = payload["conversationId"]
        if method == "GetConversation":
            return store[cid]
        if method == "UpdateConversation":
            archived_ids.append(cid)
            return store[cid]
        if method == "DeleteConversation":
            deleted_ids.append(cid)
            return {}
        raise AssertionError(method)

    res = cleanup_scheduled_conversation_after_push(cfg, env=_fake_env("conv-manual"), rpc_call=fake_rpc)
    assert deleted_ids == []
    assert archived_ids == []
    assert res["archived_and_queued"] is None
    # conv-replied dropped from queue; conv-running stays queued
    assert res["remaining_queue"] == ["conv-running"]


def test_cleanup_skips_when_disabled_or_outside_antigravity(tmp_path: Path):
    called = False

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called = True
        return {}

    cfg_off = _make_config(tmp_path, auto_cleanup=False)
    res_off = cleanup_scheduled_conversation_after_push(cfg_off, env=_fake_env("c1"), rpc_call=fail_if_called)
    assert res_off["skipped"] is True
    assert not called

    cfg_on = _make_config(tmp_path, auto_cleanup=True)
    res_no_env = cleanup_scheduled_conversation_after_push(cfg_on, env={}, rpc_call=fail_if_called)
    assert res_no_env["skipped"] is True
    assert not called


def test_git_commit_and_push_only_cleans_up_when_push_succeeds(tmp_path: Path):
    cfg = _make_config(tmp_path)
    (tmp_path / ".git").mkdir()
    cfg.data_dir.mkdir(parents=True)
    (cfg.data_dir / "state.json").write_text("{}", encoding="utf-8")

    # Case 1: push fails -> cleanup MUST NOT be called
    def mock_git_fail(args, cwd):
        if args[0] == "diff":
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[0] == "push":
            return subprocess.CompletedProcess(args, 1, "", "network error")
        return subprocess.CompletedProcess(args, 0, "", "")

    with patch("scripts.git_sync._run_git", side_effect=mock_git_fail), patch(
        "scripts.git_sync.git_pull_rebase", return_value=False
    ), patch("scripts.git_sync.cleanup_scheduled_conversation_after_push") as mock_cleanup:
        ok = git_commit_and_push(cfg, "test msg", push=True)
        assert ok is False
        mock_cleanup.assert_not_called()

    # Case 2: push succeeds -> cleanup MUST be called
    def mock_git_ok(args, cwd):
        if args[0] == "diff":
            return subprocess.CompletedProcess(args, 1, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    with patch("scripts.git_sync._run_git", side_effect=mock_git_ok), patch(
        "scripts.git_sync.cleanup_scheduled_conversation_after_push"
    ) as mock_cleanup:
        ok = git_commit_and_push(cfg, "test msg", push=True)
        assert ok is True
        mock_cleanup.assert_called_once_with(cfg)
