from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from config import AppConfig

logger = logging.getLogger(__name__)

# Only conversations whose initial/current summary starts with these exact
# scheduled-automation prefixes are eligible for automatic cleanup.
# Manual conversations (or any scheduled conversation where the user later
# replied, pinned, or starred) will never be touched.
SCHEDULED_SUMMARY_PREFIXES = ("執行台股模擬經理人",)
PENDING_DELETE_FILENAME = "pending_delete_conversations.json"


def _default_rpc_call(
    addr: str,
    csrf: str,
    method: str,
    payload: Dict[str, Any],
    timeout: int = 10,
) -> Dict[str, Any]:
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8").strip()
        return json.loads(raw) if raw else {}


def _is_not_found_error(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 404:
            return True
        try:
            body = exc.read().decode("utf-8", errors="ignore").lower()
            if "not_found" in body or "not found" in body:
                return True
        except Exception:
            pass
    return False


def is_safe_scheduled_conversation(conv: Dict[str, Any]) -> bool:
    """
    Return True only if the conversation is clearly an untouched scheduled
    tw-stock automation conversation (not pinned, not starred, and summary
    matches our scheduled automation prompt prefix).
    """
    annotations = conv.get("annotations") or {}
    if annotations.get("pinned") or annotations.get("starred"):
        return False

    state = conv.get("state") or {}
    summary = str(state.get("summary") or "").strip()
    return any(summary.startswith(prefix) for prefix in SCHEDULED_SUMMARY_PREFIXES)


def _load_pending_ids(queue_path: Path) -> List[str]:
    if not queue_path.exists():
        return []
    try:
        data = json.loads(queue_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if isinstance(x, str) and x.strip()]
    except Exception as exc:
        logger.warning("Failed to read %s: %s", queue_path, exc)
    return []


def _save_pending_ids(queue_path: Path, ids: List[str]) -> None:
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    deduped = list(dict.fromkeys(ids))
    tmp_path = queue_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(deduped, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, queue_path)


def cleanup_scheduled_conversation_after_push(
    config: AppConfig,
    *,
    env: Optional[Dict[str, str]] = None,
    rpc_call: Optional[Callable[[str, str, str, Dict[str, Any]], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Called after git_commit_and_push succeeds.

    Two-phase safe cleanup using Antigravity's ConversationService:
      1. Permanently delete any previously queued scheduled conversations that
         are now RUN_STATE_IDLE (and still unpinned/unstarred/unreplied).
      2. If the current conversation is itself an untouched scheduled tw-stock
         automation conversation, immediately archive it (so it disappears from
         the active list right away without interrupting the finishing turn)
         and enqueue its ID for permanent deletion on the next run.

    Never raises exceptions so a cleanup failure can never fail a trading run.
    """
    result: Dict[str, Any] = {
        "skipped": False,
        "deleted": [],
        "archived_and_queued": None,
        "remaining_queue": [],
    }

    if not config.auto_cleanup_conversation:
        result["skipped"] = True
        return result

    environ = env if env is not None else os.environ
    addr = str(environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = str(environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    current_id = str(environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()

    if not addr or not csrf or not current_id:
        result["skipped"] = True
        return result

    call = rpc_call or _default_rpc_call
    queue_path = config.logs_dir / PENDING_DELETE_FILENAME
    pending_ids = _load_pending_ids(queue_path)
    next_queue: List[str] = []

    # Phase 1: Permanently delete previously queued IDLE scheduled conversations.
    for cid in pending_ids:
        if cid == current_id:
            continue
        try:
            conv = call(addr, csrf, "GetConversation", {"conversationId": cid})
        except Exception as exc:
            if _is_not_found_error(exc):
                continue
            logger.warning("Could not inspect queued conversation %s: %s", cid, exc)
            next_queue.append(cid)
            continue

        if not is_safe_scheduled_conversation(conv):
            logger.info("Skipping auto-delete for %s (pinned/starred/replied by user).", cid)
            continue

        run_state = (conv.get("state") or {}).get("runState")
        if run_state == "RUN_STATE_IDLE":
            try:
                call(addr, csrf, "DeleteConversation", {"conversationId": cid})
                result["deleted"].append(cid)
                logger.info("Permanently deleted finished scheduled conversation: %s", cid)
            except Exception as exc:
                if not _is_not_found_error(exc):
                    logger.warning("Failed to delete conversation %s: %s", cid, exc)
                    next_queue.append(cid)
        else:
            next_queue.append(cid)

    # Phase 2: Archive current scheduled conversation immediately & enqueue for deletion.
    try:
        current_conv = call(addr, csrf, "GetConversation", {"conversationId": current_id})
        if is_safe_scheduled_conversation(current_conv):
            call(
                addr,
                csrf,
                "UpdateConversation",
                {
                    "conversationId": current_id,
                    "annotations": {"archived": True},
                },
            )
            next_queue.append(current_id)
            result["archived_and_queued"] = current_id
            logger.info(
                "Archived scheduled conversation %s and queued for permanent deletion.",
                current_id,
            )
        else:
            logger.debug(
                "Current conversation %s is not a scheduled stock automation; leaving untouched.",
                current_id,
            )
    except Exception as exc:
        logger.warning("Could not archive/queue current conversation %s: %s", current_id, exc)

    try:
        _save_pending_ids(queue_path, next_queue)
    except Exception as exc:
        logger.warning("Failed to persist pending delete queue %s: %s", queue_path, exc)

    result["remaining_queue"] = list(dict.fromkeys(next_queue))
    return result
