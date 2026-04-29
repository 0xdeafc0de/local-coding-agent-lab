"""Core orchestration loop for request -> model -> action -> tool execution."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from orchestrator.action_parser import parse_action_request
from orchestrator.model_client import OllamaClient
from orchestrator.prompt_templates import build_prompt
from orchestrator.tools.read_write import read_file, write_file, write_patch
from orchestrator.validator import ensure_repo_root

MAX_USER_TEXT_CHARS = 8000
MAX_LOGGED_TEXT_CHARS = 2000
MAX_PENDING_CONFIRMATIONS = 256


@dataclass
class UserRequest:
    user_text: str
    repo_root: str
    user_id: str | None = None


@dataclass
class PendingWriteConfirmation:
    request_id: str
    repo_root: str
    user_id: str | None
    patch_text: str
    description: str | None
    files: list[str]
    created_at: datetime
    expires_at: datetime


class RequestOrchestrator:
    def __init__(self, model_client: OllamaClient, log_path: str) -> None:
        self.model_client = model_client
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.pending_confirmations: dict[str, PendingWriteConfirmation] = {}
        self.confirmation_ttl = timedelta(minutes=10)
        self.pending_store_path = self.log_path.parent / "pending_confirmations.json"
        self.completed_store_path = self.log_path.parent / "completed_confirmations.json"
        self.completed_confirmations: dict[str, dict[str, Any]] = {}
        self._load_pending_confirmations()
        self._load_completed_confirmations()

    def _truncate(self, text: str, limit: int = MAX_LOGGED_TEXT_CHARS) -> str:
        if len(text) <= limit:
            return text
        return text[: limit - 15] + "...[truncated]"

    def _prune_expired_pending(self) -> None:
        now = datetime.now(timezone.utc)
        expired = [
            token for token, pending in self.pending_confirmations.items() if now > pending.expires_at
        ]
        for token in expired:
            self.pending_confirmations.pop(token, None)
        if expired:
            self._save_pending_confirmations()

    def _extract_confirmation_token(self, user_text: str) -> str | None:
        match = re.fullmatch(r"\s*CONFIRM:([a-fA-F0-9\-]{8,})\s*", user_text)
        return match.group(1) if match else None

    def _consume_pending_confirmation(
        self, token: str, repo_root: str, user_id: str | None
    ) -> PendingWriteConfirmation | None:
        if token in self.completed_confirmations:
            return None

        pending = self.pending_confirmations.get(token)
        if pending is None:
            return None

        now = datetime.now(timezone.utc)
        if now > pending.expires_at:
            self.pending_confirmations.pop(token, None)
            return None

        if pending.repo_root != repo_root:
            return None

        if pending.user_id is not None and user_id is not None and pending.user_id != user_id:
            return None

        consumed = self.pending_confirmations.pop(token, None)
        self._save_pending_confirmations()
        return consumed

    def _store_pending_confirmation(
        self,
        request_id: str,
        req: UserRequest,
        patch_text: str,
        description: str | None,
        files: list[str],
    ) -> PendingWriteConfirmation:
        self._prune_expired_pending()
        if len(self.pending_confirmations) >= MAX_PENDING_CONFIRMATIONS:
            # Remove the oldest pending item to enforce bounded memory usage.
            oldest = min(self.pending_confirmations.values(), key=lambda item: item.created_at)
            self.pending_confirmations.pop(oldest.request_id, None)

        now = datetime.now(timezone.utc)
        pending = PendingWriteConfirmation(
            request_id=request_id,
            repo_root=req.repo_root,
            user_id=req.user_id,
            patch_text=patch_text,
            description=description,
            files=files,
            created_at=now,
            expires_at=now + self.confirmation_ttl,
        )
        self.pending_confirmations[request_id] = pending
        self._save_pending_confirmations()
        return pending

    def _response_for_confirmation(
        self,
        request_id: str,
        started: str,
        req: UserRequest,
        token: str,
    ) -> dict[str, Any]:
        self._prune_expired_pending()

        prior = self.completed_confirmations.get(token)
        if prior is not None:
            response = {
                "request_id": request_id,
                "status": prior["status"],
                "result": {
                    **prior["result"],
                    "message": "Returned cached confirmation result for idempotent replay.",
                },
                "provenance": {
                    "model_raw": "",
                    "parsed_json": prior.get("parsed_json"),
                    "executed_actions": prior.get("executed_actions", []),
                    "timestamps": {
                        "sent_to_model": None,
                        "model_returned": None,
                        "completed": self._utc_now(),
                    },
                },
            }
            self._append_log(
                {
                    "timestamp_utc": started,
                    "request_id": request_id,
                    "user_id": req.user_id,
                    "user_text": self._truncate(req.user_text, 500),
                    "model_raw": "",
                    "parsed_json": response["provenance"]["parsed_json"],
                    "validated_actions": True,
                    "executed_actions": response["provenance"]["executed_actions"],
                    "final_status": response["status"],
                }
            )
            return response

        pending = self._consume_pending_confirmation(token, req.repo_root, req.user_id)
        if pending is None:
            response = {
                "request_id": request_id,
                "status": "needs_clarification",
                "result": {
                    "error": "Confirmation token is invalid, expired, or mismatched.",
                    "message": "Re-run the patch request to generate a new confirmation token.",
                },
                "provenance": {
                    "model_raw": "",
                    "parsed_json": None,
                    "executed_actions": [],
                    "timestamps": {
                        "sent_to_model": None,
                        "model_returned": None,
                        "completed": self._utc_now(),
                    },
                },
            }
            self._append_log(
                {
                    "timestamp_utc": started,
                    "request_id": request_id,
                    "user_id": req.user_id,
                    "user_text": self._truncate(req.user_text, 500),
                    "model_raw": "",
                    "parsed_json": None,
                    "validated_actions": False,
                    "executed_actions": [],
                    "final_status": "needs_clarification",
                }
            )
            return response

        tool_result = write_patch(
            repo_root=pending.repo_root,
            patch_text=pending.patch_text,
            dry_run=False,
            request_id=pending.request_id,
        )
        status = "ok" if tool_result.get("status") == "ok" else "error"
        executed_actions = [
            {
                "tool": "write_patch",
                "params": {
                    "dry_run": False,
                    "description": pending.description,
                    "confirmed_request_id": pending.request_id,
                },
                "result": tool_result,
            }
        ]

        response = {
            "request_id": request_id,
            "status": status,
            "result": tool_result,
            "provenance": {
                "model_raw": "",
                "parsed_json": {
                    "action_type": "write_patch",
                    "action_payload": {
                        "patch": "<redacted>",
                        "dry_run": False,
                        "description": pending.description,
                    },
                    "confirmed_request_id": pending.request_id,
                },
                "executed_actions": executed_actions,
                "timestamps": {
                    "sent_to_model": None,
                    "model_returned": None,
                    "completed": self._utc_now(),
                },
            },
        }
        self.completed_confirmations[pending.request_id] = {
            "status": status,
            "result": tool_result,
            "parsed_json": response["provenance"]["parsed_json"],
            "executed_actions": executed_actions,
        }
        self._save_completed_confirmations()
        self._append_log(
            {
                "timestamp_utc": started,
                "request_id": request_id,
                "user_id": req.user_id,
                "user_text": self._truncate(req.user_text, 500),
                "model_raw": "",
                "parsed_json": response["provenance"]["parsed_json"],
                "validated_actions": True,
                "executed_actions": executed_actions,
                "final_status": status,
                "backup_paths": [tool_result.get("backup_path")] if tool_result.get("backup_path") else [],
            }
        )
        return response

    def _utc_now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _append_log(self, entry: dict[str, Any]) -> None:
        with self.log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(entry, ensure_ascii=True) + "\n")

    def _load_pending_confirmations(self) -> None:
        if not self.pending_store_path.exists():
            return
        try:
            raw = json.loads(self.pending_store_path.read_text(encoding="utf-8"))
            now = datetime.now(timezone.utc)
            for token, item in raw.items():
                pending = PendingWriteConfirmation(
                    request_id=item["request_id"],
                    repo_root=item["repo_root"],
                    user_id=item.get("user_id"),
                    patch_text=item["patch_text"],
                    description=item.get("description"),
                    files=item.get("files", []),
                    created_at=datetime.fromisoformat(item["created_at"]),
                    expires_at=datetime.fromisoformat(item["expires_at"]),
                )
                if now <= pending.expires_at:
                    self.pending_confirmations[token] = pending
        except Exception:
            self.pending_confirmations = {}

    def _save_pending_confirmations(self) -> None:
        serialized: dict[str, dict[str, Any]] = {}
        for token, pending in self.pending_confirmations.items():
            serialized[token] = {
                "request_id": pending.request_id,
                "repo_root": pending.repo_root,
                "user_id": pending.user_id,
                "patch_text": pending.patch_text,
                "description": pending.description,
                "files": pending.files,
                "created_at": pending.created_at.isoformat(),
                "expires_at": pending.expires_at.isoformat(),
            }
        self.pending_store_path.write_text(json.dumps(serialized, ensure_ascii=True), encoding="utf-8")

    def _load_completed_confirmations(self) -> None:
        if not self.completed_store_path.exists():
            return
        try:
            self.completed_confirmations = json.loads(
                self.completed_store_path.read_text(encoding="utf-8")
            )
        except Exception:
            self.completed_confirmations = {}

    def _save_completed_confirmations(self) -> None:
        self.completed_store_path.write_text(
            json.dumps(self.completed_confirmations, ensure_ascii=True),
            encoding="utf-8",
        )

    def handle_request(self, req: UserRequest) -> dict[str, Any]:
        request_id = str(uuid4())
        started = self._utc_now()

        self._append_log(
            {
                "timestamp_utc": started,
                "request_id": request_id,
                "user_id": req.user_id,
                "user_text": self._truncate(req.user_text, 500),
                "model_raw": "",
                "parsed_json": None,
                "validated_actions": False,
                "executed_actions": [],
                "final_status": "started",
            }
        )

        if len(req.user_text) > MAX_USER_TEXT_CHARS:
            response = {
                "request_id": request_id,
                "status": "error",
                "result": {
                    "error": (
                        f"user_text exceeds max length ({MAX_USER_TEXT_CHARS} chars). "
                        "Please submit a shorter request."
                    )
                },
                "provenance": {
                    "model_raw": "",
                    "parsed_json": None,
                    "executed_actions": [],
                    "timestamps": {
                        "sent_to_model": None,
                        "model_returned": None,
                        "completed": self._utc_now(),
                    },
                },
            }
            self._append_log(
                {
                    "timestamp_utc": started,
                    "request_id": request_id,
                    "user_id": req.user_id,
                    "user_text": self._truncate(req.user_text, 500),
                    "model_raw": "",
                    "parsed_json": None,
                    "validated_actions": False,
                    "executed_actions": [],
                    "final_status": "error",
                }
            )
            return response

        try:
            ensure_repo_root(req.repo_root)
        except Exception as exc:
            response = {
                "request_id": request_id,
                "status": "error",
                "result": {"error": str(exc)},
                "provenance": {
                    "model_raw": "",
                    "parsed_json": None,
                    "executed_actions": [],
                    "timestamps": {
                        "sent_to_model": None,
                        "model_returned": None,
                        "completed": self._utc_now(),
                    },
                },
            }
            self._append_log(
                {
                    "timestamp_utc": started,
                    "request_id": request_id,
                    "user_id": req.user_id,
                    "user_text": self._truncate(req.user_text, 500),
                    "model_raw": "",
                    "parsed_json": None,
                    "validated_actions": False,
                    "executed_actions": [],
                    "final_status": "error",
                }
            )
            return response

        confirmation_token = self._extract_confirmation_token(req.user_text)
        if confirmation_token is not None:
            return self._response_for_confirmation(
                request_id=request_id,
                started=started,
                req=req,
                token=confirmation_token,
            )

        prompt = build_prompt(req.user_text)
        sent_to_model = self._utc_now()

        try:
            model_raw = self.model_client.generate(prompt)
        except Exception as exc:
            response = {
                "request_id": request_id,
                "status": "error",
                "result": {"error": f"Model call failed: {exc}"},
                "provenance": {
                    "model_raw": "",
                    "parsed_json": None,
                    "executed_actions": [],
                    "timestamps": {
                        "sent_to_model": sent_to_model,
                        "model_returned": self._utc_now(),
                        "completed": self._utc_now(),
                    },
                },
            }
            self._append_log(
                {
                    "timestamp_utc": started,
                    "request_id": request_id,
                    "user_id": req.user_id,
                    "user_text": self._truncate(req.user_text, 500),
                    "model_raw": "",
                    "parsed_json": None,
                    "validated_actions": False,
                    "executed_actions": [],
                    "final_status": "error",
                }
            )
            return response

        model_returned = self._utc_now()
        parsed = parse_action_request(model_raw)

        if parsed.error or parsed.parsed_json is None:
            response = {
                "request_id": request_id,
                "status": "needs_clarification",
                "result": {
                    "error": parsed.error,
                    "message": "Could not parse valid ActionRequest JSON between markers.",
                },
                "provenance": {
                    "model_raw": model_raw,
                    "parsed_json": None,
                    "executed_actions": [],
                    "timestamps": {
                        "sent_to_model": sent_to_model,
                        "model_returned": model_returned,
                        "completed": self._utc_now(),
                    },
                },
            }
            self._append_log(
                {
                    "timestamp_utc": started,
                    "request_id": request_id,
                    "user_id": req.user_id,
                    "user_text": self._truncate(req.user_text, 500),
                    "model_raw": self._truncate(model_raw),
                    "parsed_json": None,
                    "validated_actions": False,
                    "executed_actions": [],
                    "final_status": "needs_clarification",
                }
            )
            return response

        action = parsed.parsed_json
        action_type = action["action_type"]
        payload = action["action_payload"]
        executed_actions: list[dict[str, Any]] = []

        if action_type == "read_file":
            tool_result = read_file(
                repo_root=req.repo_root,
                path=payload["path"],
                start_line=payload.get("start_line"),
                end_line=payload.get("end_line"),
                max_bytes=payload.get("max_bytes"),
            )
            executed_actions.append(
                {
                    "tool": "read_file",
                    "params": {
                        "path": payload["path"],
                        "start_line": payload.get("start_line"),
                        "end_line": payload.get("end_line"),
                        "max_bytes": payload.get("max_bytes"),
                    },
                    "result": tool_result,
                }
            )
            status = "ok" if tool_result.get("status") == "ok" else "error"
            result = tool_result
        elif action_type == "write_file":
            tool_result = write_file(
                repo_root=req.repo_root,
                path=payload["path"],
                content=payload["content"],
                mode=payload.get("mode", "overwrite"),
                dry_run=payload.get("dry_run", False),
                request_id=request_id,
            )
            executed_actions.append(
                {
                    "tool": "write_file",
                    "params": {
                        "path": payload["path"],
                        "mode": payload.get("mode", "overwrite"),
                        "dry_run": payload.get("dry_run", False),
                    },
                    "result": tool_result,
                }
            )
            status = "ok" if tool_result.get("status") == "ok" else "error"
            result = tool_result
        elif action_type == "write_patch":
            requested_dry_run = payload.get("dry_run", True)
            preview_result = write_patch(
                repo_root=req.repo_root,
                patch_text=payload["patch"],
                dry_run=True,
                request_id=request_id,
            )
            executed_actions.append(
                {
                    "tool": "write_patch",
                    "params": {
                        "dry_run": True,
                        "description": payload.get("description"),
                    },
                    "result": preview_result,
                }
            )

            if preview_result.get("status") != "ok":
                status = "error"
                result = preview_result
            elif requested_dry_run:
                status = "ok"
                result = preview_result
            else:
                pending = self._store_pending_confirmation(
                    request_id=request_id,
                    req=req,
                    patch_text=payload["patch"],
                    description=payload.get("description"),
                    files=preview_result.get("applied_files", []),
                )
                status = "needs_clarification"
                result = {
                    "message": (
                        "This action will modify files: "
                        f"{pending.files}. Confirm by replying with CONFIRM:{request_id}"
                    ),
                    "preview": preview_result,
                    "expires_at": pending.expires_at.isoformat(),
                }
        elif action_type == "noop":
            status = "ok"
            result = {"status": "ok", "message": action.get("rationale", "No action requested")}
        else:
            status = "needs_clarification"
            result = {
                "error": f"Action {action_type} is not enabled in this prototype stage",
                "message": "Only read_file, write_patch (preview), and noop are executable.",
            }

        completed = self._utc_now()
        response = {
            "request_id": request_id,
            "status": status,
            "result": result,
            "provenance": {
                "model_raw": model_raw,
                "parsed_json": action,
                "executed_actions": executed_actions,
                "timestamps": {
                    "sent_to_model": sent_to_model,
                    "model_returned": model_returned,
                    "completed": completed,
                },
            },
        }

        self._append_log(
            {
                "timestamp_utc": started,
                "request_id": request_id,
                "user_id": req.user_id,
                "user_text": self._truncate(req.user_text, 500),
                "model_raw": self._truncate(model_raw),
                "parsed_json": action,
                "validated_actions": True,
                "executed_actions": executed_actions,
                "final_status": status,
            }
        )
        return response
