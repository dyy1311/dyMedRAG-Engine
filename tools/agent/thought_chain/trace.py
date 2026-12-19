"""思考链过程可见：思维流式 + 工具/填槽回合。默认打到 stderr。"""
from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from tools.wiki.hang import format_hang_path

TRACE_MODES = frozenset({"full", "compact"})


class ChainTrace:
    """CLI 进度。full=模型全部返回；compact=只打槽位原文、证据。summarize=False 时不打 # 总结。"""

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        mode: str = "full",
        summarize: bool = True,
    ):
        if mode not in TRACE_MODES:
            raise ValueError(f"trace 须是 full|compact，得到 {mode}")
        self.file = stream
        self.mode = mode
        self.summarize = summarize
        self._thinking_open = False
        # run_graph 从 loop.trace_excerpt_* / trace_event_chars 写入；未写入则只打条数
        self.excerpt_books = 0
        self.excerpt_hits = 0
        self.excerpt_chars = 0
        self.event_chars = 0

    def _write(self, text: str, *, newline: bool = True) -> None:
        if self.file is None:
            return
        self.file.write(text + ("\n" if newline else ""))
        self.file.flush()

    def line(self, text: str) -> None:
        self._close_thinking()
        if self.mode == "compact":
            return
        self._write(text)

    def opening(self, n_hits: int, collections: list[str]) -> None:
        names = ",".join(collections[:6])
        extra = f" 等{len(collections)}张表" if len(collections) > 6 else ""
        self.line(f"# 开场 混合检索+hang 命中 {n_hits} 条 [{names}{extra}]")

    def turn(self, index: int, step_id: str, chain: str) -> None:
        self.line(f"# 第{index}轮 链={chain} 当前步={step_id}")

    def delta(self, kind: str, text: str) -> None:
        if self.file is None or not text or self.mode == "compact":
            return
        if kind == "thinking":
            if not self._thinking_open:
                self._write("# 思考", newline=True)
                self._thinking_open = True
            self._write(text, newline=False)
            return
        if kind == "content":
            if self._thinking_open:
                self._write("", newline=True)
                self._thinking_open = False
                self._write("# 动作 JSON", newline=True)
            self._write(text, newline=False)

    def tool(self, name: str, args: dict[str, Any]) -> None:
        shown = json.dumps(args, ensure_ascii=False)
        if len(shown) > 240:
            shown = shown[:240] + "..."
        self.line(f"# 调用工具 {name} {shown}")

    def recall(self, title: str, bucket: dict[str, list[dict[str, Any]]] | None = None) -> None:
        """召回节选：篇数、每篇前几条 id / hang / content 头。"""
        data = bucket or {}
        n = sum(len(v or []) for v in data.values())
        self.line(f"# 召回 {title} {n}条 {len(data)}篇")
        if (
            self.mode == "compact"
            or self.excerpt_books < 1
            or self.excerpt_hits < 1
            or self.excerpt_chars < 1
            or not data
        ):
            return
        books = list(data.items())
        take_books = self.excerpt_books
        take_hits = self.excerpt_hits
        take_chars = self.excerpt_chars
        for cid, rows in books[:take_books]:
            self._write(f"#   {cid}  {len(rows or [])}条")
            for rec in (rows or [])[:take_hits]:
                sid = str(rec.get("set_id") or "").strip()
                tid = str(rec.get("text_id") or "").strip()
                ident = f"set_id={sid}" if sid else tid
                hang = format_hang_path(((rec.get("hang") or {}).get("chain")) or [])
                content = str(rec.get("content") or "").replace("\n", " ")
                if len(content) > take_chars:
                    content = content[:take_chars] + "..."
                hang_bit = f"  hang={hang}" if hang else ""
                self._write(f"#     {ident}{hang_bit}  {content}")
        rest = len(books) - min(len(books), take_books)
        if rest > 0:
            self._write(f"#   另{rest}篇未列")

    def turn_event(self, text: str) -> None:
        slim = text.replace("\n", " ")
        if self.event_chars >= 1 and len(slim) > self.event_chars:
            slim = slim[:self.event_chars] + "...(截断)"
        self.line(f"# 本轮 {slim}")

    def patch(
        self,
        filled: list[str],
        gaps_left: int,
        *,
        snapshot: dict[str, Any] | None = None,
    ) -> None:
        if self.mode == "compact":
            self._close_thinking()
            self._write_slots(filled, snapshot or {})
            return
        names = ",".join(filled) if filled else "（无新槽）"
        self.line(f"# 填写 {names}  仍缺 {gaps_left} 槽")

    def rethink_review(self, names: list[str]) -> None:
        """两种模式都打出 rethink_review 点名的槽。compact 不走 line。"""
        self._close_thinking()
        shown = "、".join(names) if names else "（空）"
        self._write(f"# rethink_review\n{shown}")

    def finish(self, summary: str | None = None) -> None:
        self._close_thinking()
        if summary and self.summarize:
            self._write("# 总结")
            self._write(summary)
        if self.mode == "full":
            self._write("# 结束")

    def _write_slots(self, filled: list[str], snapshot: dict[str, Any]) -> None:
        for dotted in filled:
            group, _, key = dotted.partition(".")
            slot = (snapshot.get(group) or {}).get(key) or {}
            text = str(slot.get("text") or "").strip()
            ids = [str(x) for x in (slot.get("evidence_ids") or []) if str(x).strip()]
            self._write(f"# {dotted}")
            self._write(text if text else "（空）")
            self._write("证据: " + (" ".join(ids) if ids else "（无）"))

    def _close_thinking(self) -> None:
        if self._thinking_open:
            self._write("", newline=True)
            self._thinking_open = False


def default_trace(*, mode: str = "full", summarize: bool = True) -> ChainTrace:
    stream = sys.stdout if mode == "compact" else sys.stderr
    return ChainTrace(stream, mode=mode, summarize=summarize)
