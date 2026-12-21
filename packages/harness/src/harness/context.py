"""
Rebuild the model's message list from the session event log.

The log is the only state: a runner that takes over a run calls the same
function and gets the same context. The system prompt comes first and never
changes within a session, so providers can cache it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from schemas import EventType, SessionEvent

from harness.provider import ToolCall

CONTEXT_TOOL_CHARS = 20_000


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 4 :]
    return f"{head}\n\n[… {len(text) - len(head) - len(tail)} characters omitted …]\n\n{tail}"


def _user_content(
    payload: dict[str, Any], images: dict[str, str] | None
) -> str | list[dict[str, Any]]:
    """Text plus attachments. With ``images`` (id → data URI), images go inline."""
    text = str(payload.get("content") or "")
    attachments = payload.get("attachments") or []
    notes: list[str] = []
    parts: list[dict[str, Any]] = []
    for att in attachments:
        att_id = str(att.get("id"))
        name = att.get("filename") or "attachment"
        if images is not None and att_id in images:
            parts.append({"type": "image_url", "image_url": {"url": images[att_id]}})
            notes.append(f"[Attached image {name} (id {att_id}), shown below.]")
        elif str(att.get("content_type", "")).startswith("image/"):
            notes.append(f"[Attached image {name} (id {att_id}). Use view_image to look at it.]")
        else:
            notes.append(f"[Attached file {name} (id {att_id}).]")
    body = "\n".join([text, *notes]).strip() or "(empty message)"
    if not parts:
        return body
    return [{"type": "text", "text": body}, *parts]


def build_messages(
    system_prompt: str,
    events: Iterable[SessionEvent],
    *,
    agent_id: str = "main",
    images: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    events = list(events)
    # After a compaction, this agent's context restarts from the summary.
    compacted = next(
        (e for e in reversed(events)
         if e.type == EventType.CONTEXT_COMPACTED and e.agent_id == agent_id),
        None,
    )
    if compacted is not None:
        through = int(compacted.payload.get("through_seq") or 0)
        messages.append({"role": "user", "content": (
            "[AgentHarness] The earlier conversation was compacted. Summary:\n\n"
            + str(compacted.payload.get("summary") or "")
        )})
        events = [e for e in events if (e.seq or 0) > through]
    # A user message sent while tools were running lands between the assistant's
    # tool calls and their results in the log. Providers require the results to
    # follow the calls directly, so such a message waits until they're all in.
    open_calls: set[str] = set()
    deferred: list[dict[str, Any]] = []

    def flush() -> None:
        messages.extend(deferred)
        deferred.clear()

    for event in events:
        # The user talks to the main agent; a subagent sees only its own events.
        if event.agent_id != agent_id:
            continue
        p = event.payload
        if event.type == EventType.SUBAGENT_STARTED:
            messages.append({"role": "user", "content": str(p.get("prompt") or "")})
        elif event.type == EventType.USER_MESSAGE:
            user = {"role": "user", "content": _user_content(p, images)}
            if open_calls:
                deferred.append(user)
            else:
                messages.append(user)
        elif event.type == EventType.ASSISTANT_MESSAGE:
            open_calls.clear()
            flush()
            msg: dict[str, Any] = {"role": "assistant", "content": p.get("content") or ""}
            calls = p.get("tool_calls") or []
            if calls:
                msg["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c.get("arguments") or "{}"},
                    }
                    for c in calls
                ]
            if p.get("reasoning_details"):
                msg["reasoning_details"] = p["reasoning_details"]
            messages.append(msg)
            open_calls = {str(c["id"]) for c in calls}
        elif (
            event.type == EventType.GIT_SYNC and p.get("status") in ("conflict", "merged")
        ) or event.type == EventType.HOOK_RESULT:
            text = _hook_note(p) if event.type == EventType.HOOK_RESULT else _git_note(p)
            note = {"role": "user", "content": text}
            if open_calls:
                deferred.append(note)
            else:
                messages.append(note)
        elif event.type == EventType.TOOL_RESULT:
            output = str(p.get("output") or "")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": p.get("call_id"),
                    "content": _clip(output, CONTEXT_TOOL_CHARS) or "(no output)",
                }
            )
            open_calls.discard(str(p.get("call_id")))
            if not open_calls:
                flush()
    flush()
    return _merge_consecutive_users(messages)


def _hook_note(payload: dict[str, Any]) -> str:
    return (
        f"[AgentHarness] The repo's stop hook `{payload.get('command')}` failed "
        f"(exit {payload.get('exit_code')}). Fix the problem, then finish.\n\n"
        f"{payload.get('output') or ''}"
    )


def _git_note(payload: dict[str, Any]) -> str:
    """The runner merged commits someone else pushed: tell the model."""
    source = payload.get("source") or f"origin/{payload.get('branch', 'the session branch')}"
    if payload.get("status") == "merged":
        return (
            f"[AgentHarness] New commits from {source} (pushed by the user) were merged into "
            "/workspace. Files may have changed: read them again before editing."
        )
    files = ", ".join(str(f) for f in payload.get("files") or []) or "(see git status)"
    return (
        f"[AgentHarness] Merging {source} into the session branch stopped on conflicts in: "
        f"{files}. The merge is in progress in /workspace. Resolve the conflicts, commit the "
        "merge, then continue with the task."
    )


def _merge_consecutive_users(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Two user messages in a row (steering while idle) become one turn.

    Some providers reject consecutive same-role messages.
    """
    out: list[dict[str, Any]] = []
    for msg in messages:
        prev = out[-1] if out else None
        if prev and prev["role"] == "user" and msg["role"] == "user":
            out[-1] = {"role": "user", "content": _as_parts(prev["content"]) + _as_parts(
                msg["content"])}
        else:
            out.append(msg)
    return out


def _as_parts(content: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return list(content)


# ── context size ──────────────────────────────────────────────────────────────
CLEARED = "[Old tool result cleared to save context. Run the tool again if you need it.]"


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # parts: count text, not inline image data
        return " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """A rough count (4 characters a token) of a message list."""
    chars = 0
    for m in messages:
        chars += len(_text_of(m.get("content"))) + 16
        for c in m.get("tool_calls") or []:
            chars += len(c["function"]["name"]) + len(c["function"]["arguments"])
    return chars // 4


def clear_old_tool_results(
    messages: list[dict[str, Any]], keep: int = 6
) -> list[dict[str, Any]]:
    """Replace all but the last ``keep`` long tool results with a stub."""
    tool_indexes = [i for i, m in enumerate(messages) if m["role"] == "tool"]
    old = set(tool_indexes[:-keep] if keep else tool_indexes)
    return [
        {**m, "content": CLEARED} if i in old and len(_text_of(m["content"])) > 300 else m
        for i, m in enumerate(messages)
    ]


def render_transcript(messages: list[dict[str, Any]], max_chars: int = 400_000) -> str:
    """A plain-text transcript (system prompt left out) for the compaction model."""
    lines: list[str] = []
    for m in messages:
        if m["role"] == "system":
            continue
        text = _clip(_text_of(m.get("content")), 3_000)
        calls = ", ".join(
            f"{c['function']['name']}({_clip(c['function']['arguments'], 300)})"
            for c in m.get("tool_calls") or []
        )
        if calls:
            text = f"{text}\n[calls: {calls}]".strip()
        lines.append(f"## {m['role']}\n{text}")
    transcript = "\n\n".join(lines)
    return transcript[-max_chars:]


def pending_tool_calls(events: list[SessionEvent], *, agent_id: str = "main") -> list[ToolCall]:
    """Tool calls of the last assistant message that have no result yet.

    These exist when a run parked waiting for the user, or a runner died between
    the model's reply and the end of tool execution. A user message after the
    calls doesn't settle them: it may be the answer to an ask_user, and providers
    reject a call that never gets a result.
    """
    answered: set[str] = set()
    for event in reversed(events):
        if event.agent_id != agent_id:
            continue
        if event.type == EventType.TOOL_RESULT:
            answered.add(str(event.payload.get("call_id")))
        elif event.type == EventType.ASSISTANT_MESSAGE:
            return [
                ToolCall(id=c["id"], name=c["name"], arguments=c.get("arguments") or "{}")
                for c in event.payload.get("tool_calls") or []
                if c["id"] not in answered
            ]
    return []


def approval_state(events: list[SessionEvent], call_id: str) -> str:
    """Where a call stands in the approval flow.

      none       no approval was asked for it
      requested  asked, not answered yet
      denied     the user said no
      allowed    the user said yes and it hasn't started: safe to run now
      started    it started (tool.started) and may have taken effect
    """
    state = "none"
    for event in events:
        if str(event.payload.get("call_id")) != call_id:
            continue
        if event.type == EventType.APPROVAL_REQUESTED and state == "none":
            state = "requested"
        elif event.type == EventType.APPROVAL_RESOLVED and state == "requested":
            state = "allowed" if event.payload.get("decision") == "allow" else "denied"
        elif event.type == EventType.TOOL_STARTED:
            state = "started"
    return state


def call_signature(call: ToolCall) -> str:
    """Name plus normalized arguments, to spot the model repeating itself."""
    try:
        args = json.dumps(json.loads(call.arguments or "{}"), sort_keys=True)
    except ValueError:
        args = call.arguments
    return f"{call.name}:{args}"
