"""knowledge_search, view_image and todo_write."""

from __future__ import annotations

import base64
from typing import Any

from harness.provider import ModelRequest, complete
from harness.tools.base import Tool, ToolContext, ToolResult

_TODO_STATUSES = ("pending", "in_progress", "completed")


class KnowledgeSearchTool(Tool):
    name = "knowledge_search"
    description = (
        "Search the documents the user uploaded to this project (hybrid vector + keyword "
        "search, reranked). Cite results as [filename#chunk]."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.knowledge is None:
            return ToolResult("The knowledge base is not available.", True)
        query = str(args.get("query") or "").strip()
        if not query:
            return ToolResult("query is required", True)
        hits = await ctx.knowledge.search(query, int(args.get("top_k") or 5))
        if not hits:
            return ToolResult("No matching documents. The project may have none uploaded.")
        return ToolResult(
            "\n\n".join(
                f"[{h.filename}#{h.chunk_index}] (score {h.score:.2f})\n{h.content}" for h in hits
            )
        )


class ViewImageTool(Tool):
    name = "view_image"
    description = (
        "Look at an image the user attached and answer a question about it (describe, read "
        "text, explain a diagram). Pass the attachment id shown in the message."
    )
    parameters = {
        "type": "object",
        "properties": {
            "attachment_id": {"type": "string"},
            "question": {"type": "string", "description": "What to find out from the image."},
        },
        "required": ["attachment_id"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.attachments is None or ctx.provider is None or not ctx.vision_model:
            return ToolResult("Image viewing is not available.", True)
        found = await ctx.attachments.load(str(args.get("attachment_id") or ""))
        if found is None:
            return ToolResult("No such attachment in this session.", True)
        if not found.content_type.startswith("image/"):
            return ToolResult(f"{found.filename} is not an image.", True)
        question = str(args.get("question") or "Describe this image in detail.")
        uri = f"data:{found.content_type};base64,{base64.b64encode(found.data).decode()}"
        response = await complete(
            ctx.provider,
            ModelRequest(
                model=ctx.vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": question},
                            {"type": "image_url", "image_url": {"url": uri}},
                        ],
                    }
                ],
                max_tokens=2048,
            ),
        )
        return ToolResult(response.content or "(no description)")


class TodoWriteTool(Tool):
    name = "todo_write"
    description = (
        "Replace the task list shown to the user. Use it for work with three or more steps: "
        "keep exactly one item in_progress and mark items completed as you finish them."
    )
    parameters = {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "status": {"type": "string", "enum": list(_TODO_STATUSES)},
                    },
                    "required": ["content", "status"],
                },
            }
        },
        "required": ["todos"],
        "additionalProperties": False,
    }
    # It only replaces session state with the same value, so re-running it after
    # a crash is harmless: treat it as read-only.
    read_only = True

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raw = args.get("todos")
        if not isinstance(raw, list):
            return ToolResult("todos must be a list", True)
        todos: list[dict[str, str]] = []
        for item in raw:
            if not isinstance(item, dict) or item.get("status") not in _TODO_STATUSES:
                return ToolResult(f"invalid todo: {item!r}", True)
            todos.append({"content": str(item.get("content", "")), "status": item["status"]})
        await ctx.emit("todo.updated", {"todos": todos})
        done = sum(t["status"] == "completed" for t in todos)
        return ToolResult(f"Task list updated ({done}/{len(todos)} done).")
