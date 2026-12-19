#!/usr/bin/env python3
"""思考链 CLI。模型按步调工具填画像。不写四目录。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.agent.thought_chain.config import ThoughtChainError, load_agent  # noqa: E402
from tools.agent.thought_chain.loop import run_thought_chain  # noqa: E402
from tools.agent.thought_chain.trace import TRACE_MODES, default_trace  # noqa: E402
from tools.runtime.audit import AuditError  # noqa: E402
from tools.runtime.config import ProviderConfigError  # noqa: E402
from tools.runtime.llm import ProviderError  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="思考链。--intent 必填。--chain-id 选 portrait 或 medical。")
    p.add_argument("--query", required=True)
    p.add_argument("--intent", required=True, choices=("medical", "non_medical"))
    p.add_argument(
        "--chain-id",
        choices=("portrait", "medical"),
        default="medical",
        dest="chain_id",
        help="portrait=个人画像链；medical=医学画像链。缺省 medical",
    )
    p.add_argument(
        "--chain",
        choices=("on", "off"),
        default=None,
        help="覆盖 agent_config.loop.chain。on=填链。off 会报错，直答走会话工具。缺省用 yaml",
    )
    p.add_argument(
        "--reasoning-effort",
        choices=("low", "high", "max"),
        default=None,
        dest="reasoning_effort",
        help="覆盖 agent_config.loop.reasoning_effort。缺省用 yaml",
    )
    p.add_argument(
        "--enable-thinking",
        choices=("on", "off"),
        default=None,
        dest="enable_thinking",
        help="覆盖 agent_config.loop.enable_thinking。缺省用 yaml。开启填链时不写或只能 on；off 由宿主拒绝",
    )
    p.add_argument(
        "--answer-lang",
        choices=("zh", "en"),
        default=None,
        dest="answer_lang",
        help="覆盖 agent_config.loop.answer_lang。zh=中文提示词；en=全程英文提示词（召回原文不改）。缺省用 yaml",
    )
    p.add_argument("--patient", type=Path, default=None, help="自备的个体档案 YAML 路径")
    p.add_argument(
        "--fill-mode",
        choices=("comprehensive", "detailed"),
        default="comprehensive",
        dest="fill_mode",
        help="医学画像链完整填写的步长。复写由会话层决定，这里只影响直接跑链。缺省综合",
    )
    p.add_argument("--max-step", type=int, default=None, dest="max_step")
    p.add_argument(
        "--trace",
        choices=("full", "compact"),
        default="compact",
        help="full=模型全部返回；compact=只打槽位原文、证据。缺省读 agent_config.loop.trace",
    )
    p.add_argument(
        "--disclose",
        action="store_true",
        help="结束时 stdout 打 JSON：个体槽 + 召回原文 + 全量画像；不再打 # 总结",
    )
    p.add_argument("--repo", type=Path, default=None, help=argparse.SUPPRESS)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo or ROOT
    try:
        loop = load_agent(repo=repo).get("loop")
        if not isinstance(loop, dict) or loop.get("trace") not in TRACE_MODES:
            raise ThoughtChainError("agent_config.loop.trace 须是 full|compact")
        mode = args.trace or str(loop["trace"])
        chain = None if args.chain is None else args.chain == "on"
        enable_thinking = None if args.enable_thinking is None else args.enable_thinking == "on"
        out = run_thought_chain(
            query=args.query,
            intent=args.intent,
            chain_id=args.chain_id,
            patient_path=args.patient,
            repo=repo,
            max_step=args.max_step,
            tracer=default_trace(mode=mode, summarize=not args.disclose),
            disclose=args.disclose,
            chain=chain,
            reasoning_effort=args.reasoning_effort,
            enable_thinking=enable_thinking,
            answer_lang=args.answer_lang,
            fill_mode=args.fill_mode,
        )
    except ThoughtChainError as exc:
        print(f"[usage] {exc}", file=sys.stderr)
        return 2
    except (AuditError, ProviderError, ProviderConfigError) as exc:
        print(f"思考链失败: {exc}", file=sys.stderr)
        return 1
    if args.disclose:
        print(json.dumps(out.get("disclose") or {}, ensure_ascii=False, indent=2))
    elif mode == "full":
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
