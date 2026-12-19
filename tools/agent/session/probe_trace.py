"""probe 埋点。全文写入一个文档，避免终端被召回和思维截断。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ProbeTrace:
    """按节追加。调用方决定写哪几步。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# 会话追问埋点\n", encoding="utf-8")

    def add(self, title: str, body: str) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n## {title}\n\n")
            handle.write(body)
            if not body.endswith("\n"):
                handle.write("\n")


def dump_messages(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for message in messages:
        role = message.get("role") or ""
        parts.append(f"### {role}\n\n{message.get('content') or ''}")
    return "\n\n".join(parts)


def dump_json(value: Any) -> str:
    return "```json\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n```\n"
