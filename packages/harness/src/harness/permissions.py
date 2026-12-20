"""
Permission modes and per-project rules.

Each tool has a risk level:

  read      looks without changing anything (read, grep, web_search …)
  sandbox   changes things inside the session's sandbox only (bash, edit …)
  external  acts outside the sandbox (create_pull_request, MCP writes, other agents)

Modes:

  plan   read-only: sandbox and external tools are refused
  auto   the default: the sandbox is isolated, so edits and commands run freely;
         only external actions ask the user
  ask    every sandbox or external action asks the user

Project rules override the mode. Each rule names a tool (or "*"), an optional
glob `pattern` matched against the call's subject (the bash command, the file
path, the URL), and an action: allow, ask or deny. Deny rules win over ask
rules, which win over allow rules. Plan mode can't be loosened by an allow rule.

An approval answered with "allow for this session" adds the tool to the
session's remembered set, derived from the log (`remembered_tools`).
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from schemas import EventType, SessionEvent

from harness.tools.base import Tool

MODES = ("plan", "auto", "ask")
ACTIONS = ("allow", "ask", "deny")
_PRECEDENCE = {"deny": 0, "ask": 1, "allow": 2}

PLAN_REFUSAL = (
    "Plan mode is read-only: this tool is not available. Investigate with read-only tools "
    "and describe the change you would make instead."
)


@dataclass(frozen=True)
class PermissionRule:
    tool: str
    action: str
    pattern: str | None = None

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> PermissionRule | None:
        tool = str(raw.get("tool") or "").strip()
        action = str(raw.get("action") or "").strip().lower()
        if not tool or action not in ACTIONS:
            return None
        pattern = raw.get("pattern")
        return cls(tool=tool, action=action, pattern=str(pattern) if pattern else None)

    def matches(self, tool: str, subject: str) -> bool:
        if not fnmatch.fnmatchcase(tool, self.tool):
            return False
        return self.pattern is None or fnmatch.fnmatchcase(subject, self.pattern)


@dataclass(frozen=True)
class Decision:
    action: str  # allow | ask | deny
    reason: str = ""


@dataclass
class PermissionPolicy:
    mode: str = "auto"
    rules: list[PermissionRule] = field(default_factory=list)
    session_allowed: set[str] = field(default_factory=set)

    @classmethod
    def build(
        cls,
        mode: str | None,
        rules: Iterable[dict[str, Any]] | None = None,
        events: Iterable[SessionEvent] = (),
    ) -> PermissionPolicy:
        parsed = [r for r in (PermissionRule.parse(x) for x in rules or []) if r is not None]
        return cls(
            mode=mode if mode in MODES else "auto",
            rules=parsed,
            session_allowed=remembered_tools(events),
        )

    def decide(self, tool: Tool, args: dict[str, Any]) -> Decision:
        subject = tool.subject(args)
        matched = sorted(
            (r for r in self.rules if r.matches(tool.name, subject)),
            key=lambda r: _PRECEDENCE[r.action],
        )
        rule = matched[0] if matched else None
        if rule is not None and rule.action == "deny":
            return Decision("deny", f"A project rule blocks {tool.name} here.")

        if self.mode == "plan" and tool.risk != "read":
            return Decision("deny", PLAN_REFUSAL)
        if rule is not None and rule.action == "ask":
            return Decision("ask", "A project rule asks before this.")
        if rule is not None or tool.name in self.session_allowed:
            return Decision("allow")

        if tool.risk == "read":
            return Decision("allow")
        if tool.risk == "external":
            return Decision("ask", "This acts outside the sandbox.")
        if self.mode == "ask":
            return Decision("ask", "Ask mode: every change needs approval.")
        return Decision("allow")


def remembered_tools(events: Iterable[SessionEvent]) -> set[str]:
    """Tools the user allowed "for this session" in an approval."""
    requested: dict[str, str] = {}
    allowed: set[str] = set()
    for event in events:
        p = event.payload
        if event.type == EventType.APPROVAL_REQUESTED:
            requested[str(p.get("call_id"))] = str(p.get("name"))
        elif (
            event.type == EventType.APPROVAL_RESOLVED
            and p.get("decision") == "allow"
            and p.get("remember")
        ):
            name = requested.get(str(p.get("call_id")))
            if name:
                allowed.add(name)
    return allowed
