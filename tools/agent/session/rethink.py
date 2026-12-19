"""复写判断。只点名要重写的医学槽，不填槽。"""
from __future__ import annotations

from typing import Any, Callable

from tools.agent.thought_chain.loop import load_json_object


def choose_rewrite(
    *,
    query: str,
    host_note: str,
    complete_fn: Callable[..., str],
    order: list[str],
    llm_kwargs: dict[str, Any] | None = None,
) -> list[str]:
    """复写判断只点名槽。顺序服从 rewrite_order。药物三槽不由这次判断打开。"""
    from tools.agent.thought_chain.config import load_agent, loop_lang

    lang = loop_lang(load_agent())
    if lang == "en":
        system = (
            "You only name slots to rewrite. Do not fill them. "
            "From the host diff and the user's words, return one JSON object: {\"rewrite\":[\"mechanism.symptoms\"]}. "
            "Choose only names from the given order, keep that order, and use an empty list when nothing medical needs rewriting. "
            "Every name in that order is a medical slot. Personal-portrait slots are not in the order. "
            "The three drug slots are not in the order. When is_change is true the host opens the label lookup; you do not name those slots. "
            "A lab result or a symptom supplement names only the mechanism slots changed by the new facts, and summary.final_summary. "
            "If the user did not ask about treatment, a drug, or whether something can be used, do not name clinical.guideline_treatment. "
            "When the utterance changes the disease or the body part, name the mechanism slots and the summary. Do not name every old slot just to keep the old text. "
            "Do not output any other text."
        )
        user = "What changed:\n" + host_note + "\nUtterance:\n" + query + "\nOrder:\n" + "\n".join(order)
    else:
        system = (
            "你只点名要复写的槽，不填槽。"
            "根据宿主差异和用户原话，只返回一个 JSON：{\"rewrite\":[\"mechanism.symptoms\"]}。"
            "只从给定顺序里选，保持该顺序。没有要改的医学槽就交空列表。"
            "顺序里的名字都是医学槽，summary 也是医学槽，不是个人画像。个人画像不在顺序里。"
            "药物三槽不在顺序里。is_change 为真时宿主会自己打开药物链，你不要点名药物三槽。"
            "化验或症状的补充，只点名被新事实改写的机制槽和 summary.final_summary。"
            "用户没有问治疗、用药、能不能用时，不要点名 clinical.guideline_treatment。"
            "换了一个病或身体部位时，点名机制槽和总结，不要为了保留旧文把旧槽全部点上。"
            "不要输出其他文字。"
        )
        user = "变化:\n" + host_note + "\n原话:\n" + query + "\n顺序:\n" + "\n".join(order)
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    from tools.agent.session.diagnostics import ExecutorCall

    record = ExecutorCall("rewrite")
    raw = record.invoke(complete_fn, messages, **(llm_kwargs or {}))
    obj = record.parse(load_json_object, raw)
    named = {str(item) for item in (obj.get("rewrite") or [])}
    return [item for item in order if item in named]
