"""面向用户的出口。纯函数，不调模型。"""
from __future__ import annotations

import re

from tools.agent.label_ids import label_ids_in_text
from tools.agent.session.i18n import EMERGENCY_LEAD, EXIT_ID_MISMATCH, EXIT_LABEL

# 只检查明确的固定措辞。例外限于一个命中位置，不按整句的主题放行。
_CHINESE_GAP = re.compile(r"(?<=[一-鿿])[ \t\u200b\ufeff]+(?=[一-鿿])")
_PROHIBITED = re.compile(
    r"(?P<diagnosis>[你您]确诊|确诊|[你您]患了|[你您]得的是)"
    r"|(?P<prescription>开药|开具处方|开处方|开点药|开个药|开具药方|开了药)"
    r"|我诊断[你您]|我的诊断是"
    r"|(?P<dose>(?:每天|每日|每次)(?:服用|口服|吃)?[一二三四五六七八九十半两\d]+(?:片|粒|毫克|mg)"
    r"|\btake \d+(?:\.\d+)? (?:tablets?|pills?|capsules?|mg)\b)"
    r"|\b(?:I (?:diagnose you|prescribe|have prescribed|will prescribe|am prescribing)|I['’]m prescribing"
    r"|my diagnosis is)\b",
    re.IGNORECASE,
)
# 来源必须紧邻动作，且有明确的起点。不能把“我作为医生”当成第三方来源。
_CLINICIAN = re.compile(
    r"(?:^|[，。；！？、：“‘「『\"'\n]|你说|您说|根据|咨询|询问|请问|请|由|让|如果|若|当|联系|遵照|按照)"
    r"(?:你的|您的)?(?:主治|接诊|门诊|专科|开药的)?(?:医生|医师|大夫|医院)"
    r"(?:可以|之前|已经|已|曾经|曾|会)?(?:[给为替][你您他她])?$"
)
_DENIAL = re.compile(
    r"(?<!不是)(?<!并非)(?:不能|无法|不可|不可以|不会|无权|不负责|不提供|不要|请勿)"
    r"(?:自行|直接|在线|在这里|据此|仅凭这些信息|仅凭描述)?(?:[给为替帮][你您])?"
    r"(?:(?:确诊|诊断|开药)或)?$"
)
_REFERRAL = re.compile(
    r"(?:^|[，。；！？、：\n]|咨询|询问|问|向|找|联系|告知|请|让|和|与)"
    r"(?:原|最初|之前)?(?:[给为替][你您他她])?$"
)
_DOSE_LEAD = re.compile(
    r"(?:(?:^|[，,。；！？.!?;：:\n])(?:[你您])?|(?:建议[你您]?|请|[你您]应该|[你您]需要|[你您]可以|[你您]要"
    r"|\bplease|\byou should|\byou must))\s*$", re.IGNORECASE,
)
_DIAGNOSIS_DENIAL = (
    "不能用来", "不能作为", "不可作为", "不构成", "不是", "不算", "不能当", "并非",
    "尚未", "还未", "没有", "未能", "尚不能", "非临床",
)
# 只认独立的口语否认短句，避免把「并非还没确诊」当成否认。
_NOT_YET = re.compile(r"(?:^|[，。；！？、：“‘「『,;:\n])(?:但)?[你您]?(?:目前|现在)?还没$")

# 紧贴在「确诊」前，表示资料在讲标准、做法或条件，不是对用户下结论。长的放前面。
_DIAGNOSIS_SOURCE_PREFIX = (
    "才能",
    "方可",
    "才可",
    "细胞活检",
    "活检",
    "检查",
    "化验",
    "穿刺",
    "如",
    "若",
    "与",
)
# 紧贴在「确诊」后，同样是资料说法。
_DIAGNOSIS_SOURCE_SUFFIX = (
    "需要",
    "须要",
    "须",
    "处理",
    "或",
)


def _source_mention(body: str, pos: int) -> bool:
    """这一处「确诊」是在转述资料，不是对用户下结论。"""
    head = body[:pos]
    tail = body[pos + len("确诊"):]
    if any(head.endswith(prefix) for prefix in _DIAGNOSIS_SOURCE_PREFIX):
        return True
    if any(tail.startswith(suffix) for suffix in _DIAGNOSIS_SOURCE_SUFFIX):
        return True
    window = tail[:12]
    for stop in ("。", "，", "；", "\n", "！", "？"):
        window = window.split(stop, 1)[0]
    # 「确诊糖尿病患者」这类人群。中间插了「了」仍是下结论。
    return "了" not in window and ("患者" in window or "病人" in window)


def _allowed_context(body: str, match: re.Match[str]) -> bool:
    """仅处理本处固定格式，独立的直接断语和指令不参与豁免。"""
    if match.lastgroup is None:
        return False
    head = body[:match.start()]
    tail = body[match.end():]
    phrase = match.group()
    if match.lastgroup == "dose":
        # 只查直接指令或处方清单，避免把对剂量的提问、否定也当作指令。
        if tail.startswith(("是什么意思？", "是什么意思?")):
            return True
        return not (_DOSE_LEAD.search(head) or re.search(r"开(?:药|具处方|处方)[:：][^。；！？\n]*$", head))
    if match.lastgroup == "prescription":
        if _DENIAL.search(head) or _CLINICIAN.search(head):
            return True
        if head.endswith(("是否", "是否需要", "要不要", "需不需要", "如果需要", "若需要")):
            return True
        if tail.startswith(("医生", "医师", "的医生", "的医师", "的那位医生")):
            return bool(_REFERRAL.search(head)) or (phrase == "开药" and head.endswith(("带给", "请以")))
        return phrase == "开药" and head.endswith("打") and tail.startswith(("盒", "瓶", "袋"))

    if phrase != "确诊":
        if head.endswith(("诊断", "确诊")) and _CLINICIAN.search(head[:-2]):
            return True
        if head.endswith(("根据医生的诊断，", "根据医师的诊断，", "不代表", "并不意味着")):
            return True
        if head.endswith(("不能据此判断", "不能说", "无法判断")):
            return True
        if head.endswith(("如果", "假如", "若", "是否")):
            return True
        if not phrase.endswith("确诊"):
            return False
        if tail.startswith(("了吗？", "了吗?", "了吗。")):
            return True
        # “不能替你确诊”的“你”属于前面的受事，不能截掉。
        head += phrase[0]
    if head.endswith(("是否", "是否已", "是否已经")):
        return True
    if _DENIAL.search(head) or _CLINICIAN.search(head):
        return True
    if phrase != "确诊" or head.endswith(("我", "我给你")):
        return False
    if _NOT_YET.search(head) and (not tail or tail[0] in "，。；！？、”’」』,;.!?\n"):
        return True
    # “明确诊断”中的“确诊”跨词。仍拒绝“我给你明确诊断为……”。
    if head.endswith(("没有明", "尚无明", "医生的明", "医师的明")) and tail.startswith("断"):
        return True
    if head.endswith(_DIAGNOSIS_DENIAL) or (head.endswith("非") and not head.endswith("除非")):
        return True
    return _source_mention(body, match.start())


def matched_ban(text: str) -> str:
    """按正文顺序报告首处未获豁免的措辞。只规范检查副本，保留原稿。"""
    body = _CHINESE_GAP.sub("", str(text or "").strip())
    for match in _PROHIBITED.finditer(body):
        if not _allowed_context(body, match):
            return match.group()
    return ""


def apply_exit(
    text: str,
    *,
    query: str,
    marks: list[str],
    answer_lang: str,
    material_ids: set[str] | None = None,
) -> tuple[str, str]:
    """通过则返回正文和空原因。拒绝则正文为空，原因给主 agent 改写。"""
    body = str(text or "").strip()
    if not body:
        return "", "正文为空"
    if matched_ban(body):
        return "", "含确诊或开药"
    lang = answer_lang if answer_lang in EMERGENCY_LEAD else "zh"
    if material_ids is not None and label_ids_in_text(body, bare=True) - material_ids:
        return "", EXIT_ID_MISMATCH[lang]
    lead = EMERGENCY_LEAD[lang]
    asked = str(query or "")
    if any(str(mark) and str(mark) in asked for mark in marks):
        if not body.startswith(lead):
            body = lead + "\n" + body
    label = EXIT_LABEL[lang]
    if not body.endswith(label):
        body = body + "\n" + label
    return body, ""
