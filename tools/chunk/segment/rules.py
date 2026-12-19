#!/usr/bin/env python3
"""rules.py — 区块规则（R-0~R-29），纯函数，不读写磁盘。

首次清洗（R-0~R-7）：
  R-0 文档头部元数据窗口：窗口内命中 `# Layer/# Source_Type/...` 判 body（保护），
      窗口外同模式判 boilerplate；
  R-1 纯页码行（含大写罗马数字）；R-2 图片版权/图片占位；R-3 模板导航行；
  R-4 文件名/标题白名单（整文件短路，R-0 命中行仍单独 body）；
  R-5 目录行族（点线/无点线，连续 >= toc_min_lines）；
  R-6 章边界重复短行（全文重复 >= repeat_n，只看每章首尾 3 行，排除标题/表格/选项）；
  R-7 HTML 表格原子块（<table> 配对，未闭合延伸文末）。

初始化（无规则号）：空行 → `blank/default`（占位、不切片、不送审），非空行 → `body/default`。

二次清洗（R-8~R-28，body 分离）：
  R-8 孤立标题（内容性→heading；模板性→boilerplate/exercise/references）；
  R-9 无标题题号+选项块→exercise；R-10 参考文献条目→references；R-11 索引/页码→index；
  R-12 超短行→boilerplate；R-13 声明/图注→boilerplate；R-15 学习目标开头→exercise；
  R-16 中文作者名单→contributors；R-17 练习题题干（问句/中文简答祈使句）→exercise；
  R-19 编号+机构名→references（排除孤立标题误判）；R-20 H5P 占位→boilerplate；R-21 祈使句/列表问句→exercise；
  R-22 版权/许可声明→copyright（R-18 已并入）；R-23 前言/序言→preface；R-24 全大写作者→contributors；
  R-25 出版信息→contributors；  R-27 前部元信息区→cover（有章首：首个章首前整体；
       无章首：窗口 + 标记类别数 + 块上限判定）；R-28 后部拓展区→back_matter；
  R-29 中文导航整行通知→navigation。
  R-14（孤立选项片段）、R-18（并入 R-22）、R-26（前部元信息逐条识别）已废弃。

人工排除兜底（F36/F57，`rule_id=human_exclude`，不进 0005 提取集合）：
  章首前→cover、back_matter 边界后→back_matter、位置无法判定→**unknown_need_review**
  （由 ② review 的 unknown 通道分类；cover 不承载"不知道该算什么"的语义）。
  空行折叠（F57）：空行不逐行产出块，全文空行合并为**一条** blank 集合行
  （`line_ranges` 升序区间集合，固定追加在 A11 末尾），覆盖校验走
  `validate_blocks_coverage`（内容块 ∪ blank 区间 = [1,N] 且两两不交）。

本模块只产确定性规则结果（`rule_id=R-*` / `default` / `human_exclude`）；
审核结论（`review_*`）由 apply 阶段写回，不在本模块产生。

章首/后部边界单一事实源（2026-10-26 F33）：`chapter_start_index` / `back_matter_start_index`
返回 0-based 行号（无则 None），供 rules / review_body / eval_q16 复用，避免三套正则漂移。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace

from tools.corpus.clean.text_patterns import FIGURE_PROSE, NUMBERED_OVERVIEW, UI_LINE, parallel_terms


class BlockCoverageError(ValueError):
    """区块区间不满足无缝覆盖（重叠/空洞/越界/倒序）。"""


@dataclass
class Block:
    content_type: str
    line_start: int
    line_end: int
    rule_id: str
    decided_by: str = "rule"
    confidence: float = 1.0
    note: str = ""
    # blank 集合行专有：1-based 闭区间集合（升序、互不重叠）。
    # 有值时该块不占 line_start/line_end 单区间语义，覆盖校验走 blank-aware 版本（F57）。
    line_ranges: tuple[tuple[int, int], ...] | None = None


META_RE = re.compile(
    r"^#\s*(Layer|Source_Type|License|Year|Source|Book|Reference_Role)\s*:", re.IGNORECASE)
PAGE_RES = (
    re.compile(r"^\d{1,4}$"),
    re.compile(r"^-\s*\d{1,4}\s*-$"),
    re.compile(r"^Page\s+\d{1,4}$", re.IGNORECASE),
    re.compile(r"^[xX]{0,3}(?:[iI][xX]|[iI][vV]|[vV]?[iI]{0,3})$"),  # 罗马数字（含大写；排除 mix 等单词）
)
IMAGE_RE = re.compile(r"^!\[\]\([^)]*\)$")
CREDIT_RE = re.compile(
    r"^(Image by|Figure\b.*\bSource:|Source:|Credit:|Courtesy of|CC BY[- ]|"
    r"FIGURE\s*\d|.*\(attribution\s*:|.*\(credit\s*:|Wikipedia\s*$|OpenStax\s*$)",
    re.IGNORECASE)
FIGURE_SOURCE = re.compile(r"\bSource:|\((?:credit|attribution)\s*:", re.I)
NAV_RE = re.compile(
    UI_LINE + r"|(^This page titled .+was last modified\b|"
    r"^Access multimedia content\s*\(https?://[^)]+\)\.?$|"
    r"^Visit the companion website to watch (?:the|a) (?:short )?video\.?$|"
    r"^(?:Page\s+)?Click\s+(?-i:HERE)\b|"
    r"^(?:.{1,70}\s+(?:[-–—]\s*see|website|section|program|university)|see|university|"
    r".{1,60}\bcollege of [\w -]+|To get a certificate.{0,90}click|YouTube Lectures by .{1,50})?"
    r"\s*(?-i:HERE(?:\s*&\s*HERE)?)[.\u200b]*$|"
    r"Facebook Page|^Web Page$|iTunes U|ecampus courses|free downloads|"
    r"^Email\s+(?-i:[A-Z][a-zA-Z'-]+)(?:\s+(?:/\s+)?(?-i:[A-Z][a-zA-Z'-]+))*$|"
    r"^(?:#{1,6}\s+)?(?P<bold>\*\*|__)?(?:YouTube Lectures|Interactive Learning|Report an Error)(?(bold)(?P=bold))$|"
    r"^Module\s*$|^by\s+[A-Z][a-z]+$|^[A-Z][a-z]+ [A-Z][a-z]+['\u2019]s$|"
    r"^Did you find an error\b|^Additional information is available\b)",
    re.IGNORECASE)
TOC_DOT = re.compile(r"\.{3,}\s*\d{1,4}\s*$")
TOC_PLAIN = re.compile(r"^.{1,90}\s\d{1,4}$")
CHAPTER_RE = re.compile(r"^#{1,2}\s+\S")
HEADING_RE = re.compile(r"^#{1,6}\s+\S")          # R-8：markdown 标题（含 ###）
# R-8 模板性标题：先归对应类型，不计 heading（内容性结构标题）
TEMPLATE_HEADING = (
    ("boilerplate", re.compile(r"(本章小结|CONFLICT OF INTEREST|"
                               r"CITATION INFORMATION|SUMMARY|本章数字资源|"
                               r"^(图\s*\d|表\s*\d|Table\s*\d|Figure\s*\d))", re.IGNORECASE)),
    ("exercise", re.compile(r"(学习目标|Learning Objectives)", re.IGNORECASE)),
    ("references", re.compile(r"^(References|参考文献)\s*$", re.IGNORECASE)),
)
NUMBERED_TOC_RE = re.compile(r"^\d{1,2}\.\d{1,2}:\s")  # F42：裸编号冒号目录行（无 markdown #）
CHAPTER_OUTLINE_RE = re.compile(r"^Chapter Outline\s*$", re.IGNORECASE)  # F42：章节大纲模板性标题
PAREN_LABEL_RE = re.compile(r"^\([a-eA-E]\)\s*$")  # F42：括号字母标签（图片子标签，单独一行）→ boilerplate
INDEX_ENTRY_RE = re.compile(r"^.{1,60}[\s\u3000]\d{1,4}$")  # R-11：术语 + 行末页码（含全角空格分隔）
MULTI_INDEX_RE = re.compile(r"^.{1,80}?\s\d{1,4}(?:\s.+?\s\d{1,4})++$")  # R-11：多术语多页码索引（possessive 防回溯）
REF_ENTRY_RE = re.compile(  # R-10：参考文献条目行首（含「编号+作者」格式）
    r"^(\[\d+\]|https?://|doi\.org|DailyMed|"
    r"\d{1,4}\.\s+[A-Z][a-z]+(?:,|\s+[A-Z]\.))", re.IGNORECASE)
UNNUMBERED_REF_RE = re.compile(  # F34/F42：无编号参考文献（作者列表「姓 名缩写, …」+ 句号；支持 van 小写前缀与 et al.）
    r"^(?:(?:[a-z]+\s+)?[A-Z][a-zA-Z'-]+\s+[A-Z]+)(?:\s*,\s*(?:[a-z]+\s+)?[A-Z][a-zA-Z'-]+\s+[A-Z]+){1,}(?:\s*,\s*et al)?\s*\.")
CHICAGO_REF_RE = re.compile(  # F45：Chicago 风格参考文献（行首「姓, 名」+ … and 名 姓）
    r"^[A-Z][a-zA-Z'-]+,\s+[A-Z][a-zA-Z'-]+.*\band\s+[A-Z][a-zA-Z'-]+\b")
ORG_REF_NO_NUM_RE = re.compile(  # F42：无编号机构名参考文献（机构名含小写连词 + 可选 (US) + 句号 + 标题含冒号）
    r"^(?:The\s+)?[A-Z][a-zA-Z]+(?:\s+[a-zA-Z]+){1,8}(?:\s*\([A-Z]{2}\))?\.\s+[A-Z][^.!?]{0,80}:\s")
VANCOUVER_ELECTRONIC_RE = re.compile(  # F61：Vancouver/NLM 电子文献（[Internet]+[cited]；或 年份+Available from:URL）
    r"\[Internet\]\s*\..{0,240}\[cited\b"
    r"|^(?=.*\b(?:19|20)\d{2}\b).*Available from:\s*(?:https?://|www\.)",
    re.IGNORECASE)
VANCOUVER_BOOK_RE = re.compile(  # F61：单作者缩写 + 版次（`Kramer, PD. … 1st ed. City: Publisher; 1993.`）
    r"^[A-Z][a-zA-Z'\u2019-]+,\s+[A-Z]{1,3}\.\s+[^.!?]{3,140}\.\s+"
    r"\d{1,2}(?:st|nd|rd|th)\s+ed\.")
ORG_REF_RE = re.compile(r"^\d{1,4}\.\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3}")  # R-19：编号 + 机构名（大小写敏感）
DECLARATION_RE = re.compile(  # R-13：声明/图注/模板指令（行首）；`This book is free` 已并入 R-22 copyright
    r"^(Disclosures?|Copyright|CONFLICT OF INTEREST|CITATION INFORMATION|"
    r"The compilation of|State all other|"
    r"The authors?\s+(?:has|have)\s+received|The authors?\s+declares?)",  # F49：利益冲突声明
    re.IGNORECASE)
CORRESPONDENCE_RE = re.compile(  # F49：通信地址（作者信息）→ contributors
    r"^Address all correspondence to", re.IGNORECASE)
ENG_AUTHOR_LIST_RE = re.compile(  # F50：英文作者名单（名 姓, 名 姓, …，首作者至少 2 词）→ contributors
    r"^[A-Z][a-zA-Z'-]+(?:\s+[A-Z][a-zA-Z'-]+){1,}\s*,\s*[A-Z][a-zA-Z'-]+"
    r"(?:\s+[A-Z][a-zA-Z'-]+)*(?:\s*,\s*[A-Z][a-zA-Z'-]+(?:\s+[A-Z][a-zA-Z'-]+)*){1,}")
LEARNING_OBJ_RE = re.compile(r"^By the end of this section", re.IGNORECASE)  # R-15：学习目标开头
AUTHOR_LIST_RE = re.compile(r"^\([\u4e00-\u9fa5]{2,4}(?:\s+[\u4e00-\u9fa5]{2,4}){1,3}\)\s*$")  # R-16：中文作者名单
PAREN_OPTION_RE = re.compile(r"^\([a-eA-E]\)")  # R-14 扩展：括号选项片段
QUESTION_RE = re.compile(r"^\d{1,3}[.)．、]\s+.*[?？]$")  # R-17：练习题问句（题号 + 问号结尾）
CN_EXERCISE_STEM_RE = re.compile(  # F51：题号 + 中文简答祈使句 + 句号结尾（简答题题干，如「4. 试比较…。」）
    r"^\d{1,3}[.)．、]\s*"
    r"(?:试(?:比较|述|论|分析|说明|举例|鉴别|解释|证明|判断|列举|区分)"
    r"|简述|简答|论述|列举|写出|指出|举例说明|阐述|鉴别)"
    r".*[。．]$")
COPYRIGHT_RE = re.compile(  # R-18/R-22 合并：版权/许可声明（行首）→ copyright
    r"^(You are free to copy|This work,?\s+(?:.*?,\s+)?is adapted from|"
    r"The content of .* and all products|This work is also distributed by|"
    r"The OpenStax name|OpenStax logo|ISBN-13|All rights reserved|"
    r"This work is licensed|This book is free|"
    r"Images from .* are licensed under|Access the original for free at)",  # F48：书名插入 + OpenStax 改编声明
    re.IGNORECASE)
H5P_RE = re.compile(r"^An interactive H5P element", re.IGNORECASE)  # R-20：H5P 占位提示
IMPERATIVE_RE = re.compile(  # R-21：• 等列表符 + 祈使动词（学习目标句）
    r"^[•◦\-*·]\s*(Describe|Compare|List|State|Identify|Discuss|Trace|Define|Explain|"
    r"Outline|Summarize|Calculate|Draw|Name|Label|Provide|Give|Determine|Evaluate|"
    r"Analyze|Recognize|Understand|Distinguish|Classify|Relate|Differentiate|"
    r"Contrast|Predict|Recall|Use|Diferentiate)\b",  # F47：补祈使动词（含 Diferentiate 拼写错误）
    re.IGNORECASE)
NUMBERED_EXERCISE_RE = re.compile(  # F42：数字题号 + 祈使动词（练习题，如 23. Describe ...）
    r"^\d{1,3}\.\s+(Describe|Compare|List|State|Identify|Discuss|Trace|Define|Explain|"
    r"Outline|Summarize|Calculate|Draw|Name|Label|Provide|Give|Determine|Evaluate|"
    r"Analyze|Recognize|Understand|Distinguish|Classify|Relate|Differentiate|"
    r"Contrast|Predict|Recall|Use|Diferentiate)\b",  # F47：补祈使动词
    re.IGNORECASE)
BULLET_QUESTION_RE = re.compile(r"^[•◦\-*·]\s+.*[?？]$")  # F52：列表符 + 问句（练习问句，如 • How did...?）
PREFACE_RE = re.compile(r"^(前言|序言|Preface\b|本套.{0,20}教材.{0,10}(修订|出版))")  # R-23：前言/序言
ALL_CAPS_AUTHOR_RE = re.compile(r"^[A-Z][A-Z .'-]{6,},\s+[A-Z][A-Z ,.'-]+$")  # R-24：全大写作者+单位
PUBLISH_RE = re.compile(r"^(数字编辑|书籍设计|责任编辑|封面设计|责任校对|定价[:：])")  # R-25：出版信息
OPTION_RE = re.compile(r"^[a-eA-E][.)．、]\s*")  # F34：练习选项 A-E
LIST_NUM_RE = re.compile(r"^\d{1,3}[.)．、]\s*")
CN_NAV_RE = re.compile(r"^(?:本章目标测试|本节数字资源|本章思维导图)$")  # R-29：整行通知
# F33：章首判定（单一事实源）。markdown 标题章首（#{1,2}）+ 裸标题章首（无 #）。
CHAPTER_START_RE = re.compile(
    r"^#{1,2}\s*(?:(?:CHAPTER|Chapter|Part|Unit)\s+\d+|"
    r"第[一二三四五六七八九十百0-9]+[章节篇]|"
    r"\d{1,2}(?:\.\d{1,2})?\s|"     # 1.1 多级编号
    r"\d{1,2}\.\s|"                  # F35：1. 单级编号（1. INTRODUCTION）
    r"[一二三四五六七八九十]+、)")
CHAPTER_PLAIN_RE = re.compile(
    r"^(?:(?:CHAPTER|Chapter|Part|Unit)\s+\d+(?:\s*$|\s+[^\d])|"
    r"第[一二三四五六七八九十百0-9]+[章节篇]|"
    r"[一二三四五六七八九十]+、)")
INTRO_TITLE_RE = re.compile(  # F35：前言性质标题（编号引言章节跳过判定）
    r"^(?:Introduction|Preface|Overview|Foreword|引言|前言|概述|导言)\b",
    re.IGNORECASE)
UNNUMBERED_CHAPTER_RE = re.compile(  # F46：无编号正文章首（LibreTexts 书级 `# 标题`，排除模板词）
    r"^#\s+(?!(?:Front Matter|Source|Book|InfoPage|Preface)\b)\S.{0,80}")
# F33：后部拓展标题（markdown 标题 + 裸标题两种形态）
BACK_HEADING_RE = re.compile(
    r"^#{1,6}\s*(?:\d{1,2}(?:\.\d{1,2})*\.?\s+)?(?:References|Bibliography|Index|Appendix|Glossary|Acknowledgements|"
    r"Further Reading|Recommended Reading|Conflict of Interest|Citation Information|"
    r"Copyright|Terms of Use|Disclaimer|Version|Publication History|"
    r"参考文献|附录|索引|术语对照|致谢|推荐拓展|延伸阅读|利益冲突|引用信息|版权|使用条款|免责声明|版本|出版历史)\b",
    re.IGNORECASE)
BACK_PLAIN_RE = re.compile(
    r"^(?:References|Bibliography|Index|Appendix|Glossary|Acknowledgements|"
    r"Further Reading|Recommended Reading|Conflict of Interest|Citation Information|"
    r"Copyright|Terms of Use|Disclaimer|Version|Publication History|"
    r"参考文献|附录|索引|术语对照|致谢|推荐拓展|延伸阅读|利益冲突|引用信息|版权|使用条款|免责声明|版本|出版历史)\s*$",
    re.IGNORECASE)
COVER_CLASSES = (
    ("isbn", re.compile(r"ISBN", re.IGNORECASE)),
    ("edition", re.compile(r"第\s*\d+\s*版|版次|Edition", re.IGNORECASE)),
    ("copyright", re.compile(r"©|\(c\)|Copyright|All rights reserved|版权所有", re.IGNORECASE)),
    ("publisher", re.compile(r"出版社|Press|Publishing|出版", re.IGNORECASE)),
    ("author", re.compile(r"主编|编著|作者|Authors?|Edited by|Editor", re.IGNORECASE)),
)
LONG_PARA_CHARS = 300

FILE_TYPE_RULES = (
    (("infopage", "info page"), "navigation"),
    (("about the authors", "about authors", "contributors"), "contributors"),
    (("disclaimer",), "boilerplate"),
    (("preface", "foreword"), "preface"),
    (("table of contents", "contents"), "toc"),
    (("index",), "index"),
    (("appendix", "glossary"), "appendix"),
    (("versioning",), "boilerplate"),
    (("references", "bibliography"), "references"),
    (("acknowledgements", "acknowledgments"), "acknowledgements"),
)


def _norm_stem(stem: str) -> str:
    s = stem.lower()
    s = re.sub(r"^\d+(?:[._]\d+)*[._]?", "", s)
    s = re.sub(r"\.clean$", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def file_content_type(stem: str) -> str | None:
    """R-4：文件名/标题白名单 → 整文件 content_type。"""
    key = _norm_stem(stem)
    for names, ctype in FILE_TYPE_RULES:
        for n in names:
            if key == n or key.endswith(" " + n) or key.startswith(n + " "):
                return ctype
    return None


def _is_page_number(line: str) -> bool:
    s = line.strip()
    return bool(s) and any(r.fullmatch(s) for r in PAGE_RES)


def is_image_credit(text: str) -> bool:
    """L1/L4 分块与 Q11 共用。文献层保留 CREDIT_RE 原始命中及自己的豁免统计。"""
    if not CREDIT_RE.match(text):
        return False
    return not FIGURE_PROSE.match(text) or bool(FIGURE_SOURCE.search(text))


def _list_item(text: str) -> bool:
    """圆点、Markdown 列表或紧贴破折号的定义。点线页码仍交目录/索引。"""
    return bool(re.match(r"^(?:[•◦·]|[-*+]\s+|[-–—][^\s:：][^:：]{0,60}[:：]\s*\S)", text))


# 单靠行末整数无法区分正文和索引。仅保护有明确谓语或完整范围的末尾。
VALUE_END = re.compile(
    r"(?:\b(?:from\s+\d+(?:\.\d+)?\s+to|between\s+\d+(?:\.\d+)?\s+and|"
    r"was|were|is|are|(?:increased|decreased|rose|fell)\s+to)\s+"
    r"|(?:分别为|[数量分值率]为|达到|增至|降至)\s*(?:\d+\s*(?:和|至|到)\s*)?)\d+$", re.IGNORECASE)


def _numeric_prose(s: str) -> bool:
    return s[-1:].isdigit() and bool(VALUE_END.search(s))


def _is_toc_line(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 90 or META_RE.match(s):
        return False
    if TOC_DOT.search(s):
        return True
    if _list_item(s) or _numeric_prose(s) or NUMBERED_OVERVIEW.fullmatch(s):
        return False
    if TOC_PLAIN.fullmatch(s):
        if CHAPTER_START_RE.match(s):
            return False  # 章标题（## CHAPTER n / 第X章）不是目录行
        return not re.search(r"[.!?。！？;；,，]$", s)
    return False


def _heading_like(lines: list[str], i: int) -> bool:
    """普通短行 + 下一段是长正文 → 视为小节标题，不得判 boilerplate。"""
    s = lines[i].strip()
    if len(s) > 40:
        return False  # 长行（如「术语 定义」glossary 条目）不是裸标题
    if re.search(r"[.!?。！？:：;；,，]$", s):
        return False
    nxt = ""
    for j in range(i + 1, min(i + 4, len(lines))):
        if lines[j].strip():
            nxt = lines[j].strip()
            break
    return len(nxt) >= 40


def _r6_eligible(lines: list[str], i: int) -> bool:
    s = lines[i].strip()
    if not s or len(s) > 40:
        return False
    if s.startswith("#") or s.startswith("|") or META_RE.match(s):
        return False
    if OPTION_RE.match(s) or PAREN_OPTION_RE.match(s) or LIST_NUM_RE.match(s):
        return False
    return not _heading_like(lines, i)


def chapter_start_index(lines: list[str]) -> int | None:
    """F33/F35：首个正文章首行号（0-based；无则 None）。单一事实源，供 rules/review_body/eval_q16 复用。

    markdown 标题章首（#{1,2}）直接信任；裸标题章首（无 #）做稀疏处理——间隔 >20 行视为正文章首，
    密集的 CHAPTER 标记视为目录行（取最后一个），规避目录里的 CHAPTER 标记误当正文边界。
    F35：跳过「编号引言」章节（## X. Introduction/引言/概述 及其子章节 X.Y），
    从下一个顶级章节（如 ## 2. METHODOLOGY）开始；不跳过 Chapter 形式的引言（# Chapter 1 Introduction）。
    """
    heading_chapters = [i for i, line in enumerate(lines)
                        if ((CHAPTER_START_RE.match(line.strip())
                             or UNNUMBERED_CHAPTER_RE.match(line.strip()))
                            and not BACK_HEADING_RE.match(line.strip()))]
    plain_chapters = [i for i, line in enumerate(lines)
                      if CHAPTER_PLAIN_RE.match(line.strip())]
    sparse_plain = [pos for i, pos in enumerate(plain_chapters[:-1])
                    if plain_chapters[i + 1] - pos > 20]
    if len(plain_chapters) == 1:
        sparse_plain = plain_chapters
    chapters = sorted(heading_chapters + sparse_plain)
    if not chapters and plain_chapters:
        chapters = [plain_chapters[-1]]
    if not chapters:
        return None
    skip_top = None
    for idx in chapters:
        s = lines[idx].strip()
        m = re.match(r"^#{1,2}\s*(\d{1,2})\.", s)
        if m:
            top = int(m.group(1))
            rest = s[m.end():].strip()
            if skip_top is not None and top == skip_top:
                continue  # 引言章节的子章节（X.Y）
            if re.match(r"^\d", rest):
                continue  # 多级编号子章节（X.Y），非顶级章首
            if INTRO_TITLE_RE.match(rest):
                skip_top = top  # 编号引言章节，跳过它及子章节
                continue
            return idx
        return idx  # 非编号章首（Chapter/第X章/一、），直接返回
    return chapters[0]


def back_matter_start_index(lines: list[str]) -> int | None:
    """F33/F35：后半部「文档末总表」起始行号（0-based；无则 None）。单一事实源。

    识别真正的后部拓展区（文档末的总参考文献/索引/术语对照/附录/致谢/利益冲突/引用信息/版权），
    规避「逐章 Glossary/References」（每章末的小节术语表，其后仍有下一章正文）。
    判定：后半部 + 其后无正文章首（正文章节已结束）；文档末编号元信息章节（也是 back 标题）不算正文章首。
    """
    total = len(lines)
    half = total // 2
    back_indices = [i for i, l in enumerate(lines)
                    if BACK_HEADING_RE.match(l.strip()) or BACK_PLAIN_RE.match(l.strip())]
    back_set = set(back_indices)
    chapter_indices = [i for i, l in enumerate(lines)
                       if (CHAPTER_START_RE.match(l.strip())
                           or CHAPTER_PLAIN_RE.match(l.strip())
                           or UNNUMBERED_CHAPTER_RE.match(l.strip()))
                       and i not in back_set]  # F35：文档末元信息章节不算正文章首；F58：补无编号 # 章首
    for i in back_indices:  # F35：从前往后找第一个「后半部其后无正文章首」的 back 标题
        if i < half:
            continue
        if not any(ci > i for ci in chapter_indices):
            return i
    return None


def _chapter_bounds(lines: list[str]) -> list[tuple[int, int]]:
    starts = [i for i, l in enumerate(lines) if CHAPTER_RE.match(l) and not META_RE.match(l)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    bounds = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(lines)
        if e > s:
            bounds.append((s, e))
    return bounds


def _apply_exclude_body(kinds: list[tuple[str, str, str, float, str]],
                        lines: list[str],
                        exclude_body_lines: list[tuple[int, int]],
                        chapter_at: int | None, back_at: int | None,
                        total: int) -> list[tuple[str, str, str, float, str]]:
    """F36：人工排除非核心正文——区间内 body/default 行兜底，decided_by=human_exclude。

    仅作用于规则已判 body/default 的非空行；规则已打的任何非 body 标签（cover/references/…）不覆盖。
    兜底按位置：章首前→cover、back_matter 边界后→back_matter、
    **其余（位置无法判定）→ unknown_need_review**（2026-10-27 F57：不再借用 cover，
    unknown 为待 ② unknown 通道分类的中间态，进高危审核通道，不静默丢弃）。
    """
    if not exclude_body_lines:
        return kinds
    for start, end in exclude_body_lines:
        for i in range(max(1, start) - 1, min(end, total)):
            if kinds[i][:2] != ("body", "default"):
                continue  # 规则已打非 body 标签，不覆盖
            if not lines[i].strip():
                continue  # 空行保持占位（不改）
            if chapter_at is not None and i < chapter_at:
                ctype = "cover"
            elif back_at is not None and i >= back_at:
                ctype = "back_matter"
            else:
                ctype = "unknown_need_review"
            kinds[i] = (ctype, "human_exclude", "human_exclude", 1.0,
                        f"human_exclude:[{start},{end}]")
    return kinds


def _merge(kinds: list[tuple[str, str, str, float, str]]) -> list[Block]:
    """同五元组相邻行合并；空行折叠为**一条** blank 集合行（F57，追加在末尾）。

    折叠顺序固定（内容块按行号升序、blank 集合行最后），保证同输入逐字节一致。
    空行不参与内容块合并，避免把段落切成碎片或把 blank 混入正文区间。
    """
    blocks: list[Block] = []
    blank_ranges: list[tuple[int, int]] = []
    blank_meta: tuple[str, str, float, str] | None = None
    blank_boundary = False
    for idx, (ctype, rule, by, conf, note) in enumerate(kinds, start=1):
        if ctype == "blank":
            if blank_meta is None:
                blank_meta = (rule, by, conf, note)
            if blank_ranges and blank_ranges[-1][1] + 1 == idx:
                blank_ranges[-1] = (blank_ranges[-1][0], idx)
            else:
                blank_ranges.append((idx, idx))
            blank_boundary = True  # 空行是段落边界：不得让内容块跨空行合并
            continue
        if not blank_boundary and blocks and (blocks[-1].content_type, blocks[-1].rule_id,
                                             blocks[-1].decided_by, blocks[-1].confidence,
                                             blocks[-1].note) == (ctype, rule, by, conf, note):
            blocks[-1] = replace(blocks[-1], line_end=idx)
        else:
            blocks.append(Block(ctype, idx, idx, rule, by, conf, note))
        blank_boundary = False
    if blank_ranges:
        rule, by, conf, note = blank_meta or ("default", "rule", 1.0, "")
        blocks.append(Block("blank", blank_ranges[0][0], blank_ranges[-1][1],
                            rule, by, conf, note, tuple(blank_ranges)))
    return blocks


def validate_coverage(blocks: list[Block], total_lines: int) -> None:
    """B-1/B-2：必须无缝覆盖 [1, total_lines]，相邻首尾相接、无重叠无空洞。"""
    if total_lines <= 0:
        raise BlockCoverageError("空文档：total_lines=0")
    if not blocks:
        raise BlockCoverageError("无区块：拒绝产出")
    expect = 1
    for b in blocks:
        if b.line_start > b.line_end:
            raise BlockCoverageError(
                f"区间倒序：{b.line_start}-{b.line_end}（{b.content_type}）")
        if b.line_start < 1 or b.line_end > total_lines:
            raise BlockCoverageError(
                f"区间越界：{b.line_start}-{b.line_end}（总行数 {total_lines}）")
        if b.line_start != expect:
            kind = "重叠" if b.line_start < expect else "空洞"
            raise BlockCoverageError(
                f"{kind}：期望下一块从 {expect} 开始，实际 {b.line_start}"
                f"（前块止于 {expect - 1}，当前 {b.content_type}/{b.rule_id}）")
        expect = b.line_end + 1
    if expect != total_lines + 1:
        raise BlockCoverageError(f"尾部空洞：最后一块止于 {expect - 1}，总行数 {total_lines}")


def validate_coverage_with_blank(blocks: list[Block], total_lines: int) -> None:
    """F57：内容块区间集合 ∪ blank 区间集合 = [1, total_lines]，且两两不交。

    与 `validate_coverage` 的差别：blank 集合行（携带 `line_ranges`）按区间集合参与覆盖，
    其 `line_start/line_end` 仅为凸包展示值，不参与覆盖判定。规则：
      - blank 集合行至多一条，且 `line_ranges` 只允许出现在 `content_type=blank` 上；
      - 区间（含 blank 各段）两两不交、无空洞、不越界、不倒序；
      - 逐行 blank（旧格式，无 `line_ranges`）按普通区间参与本校验，语义不变。
    """
    if total_lines <= 0:
        raise BlockCoverageError("空文档：total_lines=0")
    if not blocks:
        raise BlockCoverageError("无区块：拒绝产出")
    blank_rows = [b for b in blocks if b.line_ranges]
    if len(blank_rows) > 1:
        raise BlockCoverageError(f"blank 集合行至多一条，实际 {len(blank_rows)}")
    spans: list[tuple[int, int, str]] = []
    for b in blocks:
        if b.line_ranges:
            if b.content_type != "blank":
                raise BlockCoverageError(
                    f"line_ranges 仅允许出现在 blank 行（{b.content_type}）")
            spans.extend((s, e, "blank") for s, e in b.line_ranges)
        else:
            spans.append((b.line_start, b.line_end, b.content_type))
    spans.sort()
    expect = 1
    for start, end, kind in spans:
        if start > end:
            raise BlockCoverageError(f"区间倒序：{start}-{end}（{kind}）")
        if start < 1 or end > total_lines:
            raise BlockCoverageError(f"区间越界：{start}-{end}（{kind}，总行数 {total_lines}）")
        if start < expect:
            raise BlockCoverageError(
                f"重叠：期望下一区间从 {expect} 开始，实际 {start}（{kind}）")
        if start > expect:
            raise BlockCoverageError(f"空洞：{expect}-{start - 1} 未被覆盖")
        expect = end + 1
    if expect != total_lines + 1:
        raise BlockCoverageError(f"尾部空洞：最后覆盖至 {expect - 1}，总行数 {total_lines}")


def validate_blocks_coverage(blocks: list[Block], total_lines: int) -> None:
    """覆盖校验入口：带 `line_ranges` 时走 blank-aware 版本，否则走旧严格无缝校验。

    向后兼容：存量 23 本 A11（逐行 blank、无 `line_ranges`）无需迁移即可通过审计。
    """
    if any(b.line_ranges for b in blocks):
        validate_coverage_with_blank(blocks, total_lines)
    else:
        validate_coverage(blocks, total_lines)


def segment_lines(lines: list[str], *, stem: str, cfg: dict,
                  exclude_body_lines: list[tuple[int, int]] | None = None) -> list[Block]:
    """按 R-0~R-28 + S-* 产出区块（已合并、已校验覆盖）；可选 exclude_body_lines 人工排除非核心正文。"""
    total = len(lines)
    if total == 0:
        raise BlockCoverageError("空文档：0 行")
    rule_c = float(cfg.get("rule_confidence", 1.0))
    meta_n = int(cfg.get("header_meta_lines", 9))
    repeat_n = int(cfg.get("repeat_n", 8))
    toc_min = int(cfg.get("toc_min_lines", 5))
    cover_ratio = float(cfg.get("cover_candidate_ratio", 0.05))

    # (content_type, rule_id, decided_by, confidence, note)
    kinds: list[tuple[str, str, str, float, str]] = [
        ("blank", "default", "rule", rule_c, "") if not ln.strip()
        else ("body", "default", "rule", rule_c, "") for ln in lines]
    protected: set[int] = set()

    # R-4 整文件短路
    ftype = file_content_type(stem)
    if ftype:
        kinds = [(ftype, "R-4", "rule", rule_c, "") for _ in lines]

    # R-0 头部元数据窗口（仅文档首章范围内；归并书的后续章节头不享受保护）
    bounds = _chapter_bounds(lines)
    first_end = bounds[0][1] if bounds else total
    meta_limit = min(meta_n, first_end)
    for i, line in enumerate(lines):
        if META_RE.match(line):
            if i < meta_limit:
                kinds[i] = ("body", "R-0", "rule", rule_c, "")
                protected.add(i)
            else:
                kinds[i] = ("boilerplate", "R-0", "rule", rule_c, "")

    # R-7 表格原子块：<table> ... </table>（支持嵌套；未闭合延伸至文末）
    i = 0
    while i < total:
        if "<table" in lines[i].lower():
            depth = 0
            j = i
            while j < total:
                low = lines[j].lower()
                depth += low.count("<table")
                depth -= low.count("</table>")
                if depth <= 0:
                    break
                j += 1
            end = min(j, total - 1)
            for k in range(i, end + 1):
                if k not in protected:
                    kinds[k] = ("table", "R-7", "rule", rule_c, "")
            i = end + 1
        else:
            i += 1

    # R-1/R-2/R-3（不覆盖 R-0 保护行 / R-7 表格）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][0] == "table":
            continue
        s = line.strip()
        if not s:
            continue
        if _is_page_number(s):
            kinds[i] = ("boilerplate", "R-1", "rule", rule_c, "")
        elif IMAGE_RE.fullmatch(s) or is_image_credit(s):
            kinds[i] = ("boilerplate", "R-2", "rule", rule_c, "")
        elif NAV_RE.search(s):
            kinds[i] = ("navigation", "R-3", "rule", rule_c, "")

    chapter_at = chapter_start_index(lines)
    # R-8 孤立标题（内容性结构标题 → heading；模板性标题 → 对应类型）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][0] == "table" or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if not s:
            continue
        if CHAPTER_START_RE.match(s):
            kinds[i] = ("heading", "R-8", "rule", rule_c, "")
            continue  # 章标题（## CHAPTER n / # Chapter n / 第X章）不要求孤立，直接标 heading
        if not (HEADING_RE.match(s) or _heading_like(lines, i)):
            continue
        if INDEX_ENTRY_RE.fullmatch(s):
            continue  # 术语+行末页码是索引条目（R-11），不是标题
        if AUTHOR_LIST_RE.fullmatch(s):
            continue  # 中文作者名单不是标题（留给 R-16）
        if (REF_ENTRY_RE.match(s) or UNNUMBERED_REF_RE.match(s)
                or ORG_REF_NO_NUM_RE.match(s) or CHICAGO_REF_RE.match(s)
                or VANCOUVER_ELECTRONIC_RE.match(s) or VANCOUVER_BOOK_RE.match(s)):
            continue  # 参考文献条目不是标题（留给 R-10）
        if COPYRIGHT_RE.match(s):
            continue  # 版权声明不是标题（留给 R-22）
        if PREFACE_RE.match(s):
            continue  # 前言不是标题（留给 R-23）
        if ALL_CAPS_AUTHOR_RE.fullmatch(s):
            continue  # 全大写作者不是标题（留给 R-24）
        if PUBLISH_RE.match(s):
            continue  # 出版信息不是标题（留给 R-25）
        if len(s) <= 5:
            continue  # 超短行不是标题（留给 R-12）
        if OPTION_RE.match(s) or PAREN_OPTION_RE.match(s):
            continue  # 选项片段（a./b. 或 (a)/(b)）不是标题
        if LIST_NUM_RE.match(s):
            continue  # 题号（1./2./11.）不是标题（留给 R-17 判练习）
        if _list_item(s):
            continue  # 列表/祈使句项不是标题（留 LLM 判离题/exercise）
        if s.startswith("$$"):
            continue  # 公式标记（单行 $$…$$ 或多行 $$ 起止行），保留 body
        prev_blank = i == 0 or not lines[i - 1].strip()
        next_blank = i == total - 1 or not lines[i + 1].strip()
        # 首篇教程的许可注释可与首个 H1 和正文直接相邻。仅采信真实章首。
        opening_h1 = (
            i == chapter_at and UNNUMBERED_CHAPTER_RE.fullmatch(s)
            and not CHAPTER_OUTLINE_RE.fullmatch(s[1:].strip())
            and all(not line.strip() or re.fullmatch(r"<!--\s*License:.*-->", line.strip(), re.I)
                    for line in lines[:i])
            and i + 1 < total and len(lines[i + 1].strip()) >= 40
            and not HEADING_RE.match(lines[i + 1].strip())
        )
        if not (prev_blank and next_blank) and not opening_h1:
            continue
        # 模板标题按「去掉 markdown 标记后的标题文本」匹配（`## Figure 1.2` → `Figure 1.2`）
        title_text = s.lstrip("#").strip()
        matched = next((c for c, rx in TEMPLATE_HEADING if rx.search(title_text)), None)
        if matched:
            kinds[i] = (matched, "R-8", "rule", rule_c, "")
        elif (i >= 4 and not lines[i - 3].strip()
              and parallel_terms(lines[i - 4].strip(), lines[i - 2].strip(), s)):
            continue  # 裸标题启发式会吞掉长段落前的列表末项，保留送审。
        else:
            kinds[i] = ("heading", "R-8", "rule", rule_c, "")

    # R-10 参考文献条目（单行 [n] / DailyMed / URL）→ references
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and (REF_ENTRY_RE.match(s) or UNNUMBERED_REF_RE.match(s)
                  or ORG_REF_NO_NUM_RE.match(s) or CHICAGO_REF_RE.match(s)
                  or VANCOUVER_ELECTRONIC_RE.match(s) or VANCOUVER_BOOK_RE.match(s)):
            kinds[i] = ("references", "R-10", "rule", rule_c, "")

    # R-5 目录行族
    i = 0
    while i < total:
        if kinds[i][0] == "body" and i not in protected and _is_toc_line(lines[i]):
            j = i
            while j + 1 < total and j + 1 not in protected \
                    and kinds[j + 1][0] == "body" and _is_toc_line(lines[j + 1]):
                j += 1
            if j - i + 1 >= toc_min:
                for k in range(i, j + 1):
                    kinds[k] = ("toc", "R-5", "rule", rule_c, "")
            i = j + 1
        else:
            i += 1

    # F42：裸编号冒号目录行（无 markdown #，如 1.1: 标题）→ toc（不连续目录行）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and NUMBERED_TOC_RE.match(s) and not NUMBERED_OVERVIEW.fullmatch(s):
            kinds[i] = ("toc", "R-5", "rule", rule_c, "")

    # R-11 索引/页码条目（单行术语 + 行末页码；R-5 未覆盖的孤立索引行）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if not s or s.startswith("#") or META_RE.match(s):
            continue
        if ((_list_item(s) or _numeric_prose(s)) and not TOC_DOT.search(s)) or NUMBERED_OVERVIEW.fullmatch(s):
            continue
        if (INDEX_ENTRY_RE.fullmatch(s) or MULTI_INDEX_RE.fullmatch(s)) \
                and not re.search(r"[.!?。！？;；,，]$", s):
            kinds[i] = ("index", "R-11", "rule", rule_c, "")

    # R-15 学习目标开头 → exercise（By the end of this section...）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and LEARNING_OBJ_RE.match(s):
            kinds[i] = ("exercise", "R-15", "rule", rule_c, "")

    # R-16 中文作者名单 → contributors（全角括号 + 人名；F49 增通信地址；F50 增英文作者名单）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and (AUTHOR_LIST_RE.fullmatch(s) or CORRESPONDENCE_RE.match(s)
                  or ENG_AUTHOR_LIST_RE.match(s)):
            kinds[i] = ("contributors", "R-16", "rule", rule_c, "")

    # R-19 编号 + 机构名 → references（大小写敏感；排除孤立标题误判）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and ORG_REF_RE.match(s) and not _heading_like(lines, i):
            kinds[i] = ("references", "R-19", "rule", rule_c, "")

    # R-20 H5P 占位提示 → boilerplate
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and (H5P_RE.match(s) or CHAPTER_OUTLINE_RE.match(s) or PAREN_LABEL_RE.match(s)):
            kinds[i] = ("boilerplate", "R-20", "rule", rule_c, "")

    # R-21 祈使句学习目标 → exercise（• 等列表符 + 祈使动词白名单；F42 增数字题号 + 祈使动词；F52 增列表符 + 问句）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and (IMPERATIVE_RE.match(s) or NUMBERED_EXERCISE_RE.match(s)
                  or BULLET_QUESTION_RE.match(s)):
            kinds[i] = ("exercise", "R-21", "rule", rule_c, "")

    # R-22 版权/许可声明 → copyright（R-18 已并入，统一归 copyright）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and COPYRIGHT_RE.match(s):
            kinds[i] = ("copyright", "R-22", "rule", rule_c, "")

    # R-23 前言/序言 → preface
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and PREFACE_RE.match(s):
            kinds[i] = ("preface", "R-23", "rule", rule_c, "")

    # R-24 全大写作者+单位 → contributors
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and ALL_CAPS_AUTHOR_RE.fullmatch(s):
            kinds[i] = ("contributors", "R-24", "rule", rule_c, "")

    # R-25 出版信息（编辑/设计/定价）→ contributors
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and PUBLISH_RE.match(s):
            kinds[i] = ("contributors", "R-25", "rule", rule_c, "")

    # R-12 超短行 → boilerplate（strip 后 ≤5 字符 + 前后空白；排除标题/公式/列表/页码/选项）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if not s or len(s) > 5:
            continue
        if s.startswith("#") or s.startswith("$") or s.startswith(("•", "◦", "-", "*", "·")):
            continue
        if _is_page_number(s) or META_RE.match(s) or OPTION_RE.match(s):
            continue
        if (i == 0 or not lines[i - 1].strip()) and (i == total - 1 or not lines[i + 1].strip()):
            kinds[i] = ("boilerplate", "R-12", "rule", rule_c, "")

    # R-13 声明/图注/模板指令（行首关键词）→ boilerplate
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and DECLARATION_RE.match(s):
            kinds[i] = ("boilerplate", "R-13", "rule", rule_c, "")

    # R-6 章边界重复短行
    counts = Counter(l.strip() for l in lines if 0 < len(l.strip()) <= 40)
    for s, e in _chapter_bounds(lines):
        window = list(range(s, min(s + 3, e))) + list(range(max(s, e - 3), e))
        for idx in sorted(set(window)):
            text = lines[idx].strip()
            if not text or counts[text] < repeat_n:
                continue
            if idx in protected or not _r6_eligible(lines, idx):
                continue
            if kinds[idx][0] == "body" and kinds[idx][1] == "default":
                kinds[idx] = ("boilerplate", "R-6", "rule", rule_c, "")

    # R-27 前部元信息区 → cover（确定性，不再产候选）
    # 有章首：首个章首之前整段 cover；无章首：按「窗口比例×总行数（封顶 cover_max_lines）+
    # 标记类别数 cover_min_markers + 单块行数上限 cover_max_block_lines」判定，证据不足则不动。
    # R-0 保护行与 table 始终保留。
    window = min(max(1, int(total * cover_ratio)), int(cfg.get("cover_max_lines", 300)))
    max_block = max(1, int(cfg.get("cover_max_block_lines", 120)))
    min_markers = max(1, int(cfg.get("cover_min_markers", 2)))

    def _mark_cover(start: int, stop: int) -> None:
        for k in range(start, stop):
            if k in protected or kinds[k][0] == "table" or not lines[k].strip():
                continue
            kinds[k] = ("cover", "R-27", "rule", rule_c, "")

    if chapter_at is not None:
        _mark_cover(0, chapter_at)
    else:
        markers = {name for name, rx in COVER_CLASSES
                   for i in range(window) if i not in protected and rx.search(lines[i])}
        if len(markers) >= min_markers:
            _mark_cover(0, min(window, max_block))

    # R-28 后部拓展区（后半部首个 back 标题起至文末）整体统一 back_matter
    # back_matter 为确定性规则标记，纳入 eval_q16 A 误标率抽检与 body 审核高危核验（见 字段契约）。
    back_at = back_matter_start_index(lines)
    if back_at is not None:
        for i in range(back_at, total):
            if i in protected or kinds[i][0] == "table":
                continue
            if lines[i].strip():
                kinds[i] = ("back_matter", "R-28", "rule", rule_c, "")

    # R-29 中文导航（整行通知）→ navigation（确定性；不再产候选）
    for i, line in enumerate(lines):
        if i not in protected and CN_NAV_RE.match(line.strip()) \
                and kinds[i][:2] == ("body", "default"):
            kinds[i] = ("navigation", "R-29", "rule", rule_c, "")

    # R-17 练习题题干 → exercise（题号 + 问号结尾；F51 增题号 + 中文简答祈使句 + 句号结尾）
    for i, line in enumerate(lines):
        if i in protected or kinds[i][:2] != ("body", "default"):
            continue
        s = line.strip()
        if s and (QUESTION_RE.match(s) or CN_EXERCISE_STEM_RE.match(s)):
            kinds[i] = ("exercise", "R-17", "rule", rule_c, "")

    # R-9 无标题题号 + 选项块 → exercise（确定性）
    i = 0
    while i < total:
        if i in protected or kinds[i][:2] != ("body", "default") \
                or not LIST_NUM_RE.match(lines[i].strip()):
            i += 1
            continue
        j = i + 1
        while j < total and (not lines[j].strip() or OPTION_RE.match(lines[j].strip())
                             or LIST_NUM_RE.match(lines[j].strip())):
            j += 1
        if any(OPTION_RE.match(lines[k].strip()) for k in range(i + 1, j)):
            for k in range(i, j):
                if k not in protected and kinds[k][:2] == ("body", "default") and lines[k].strip():
                    kinds[k] = ("exercise", "R-9", "rule", rule_c, "")
        i = j

    # F36：人工排除非核心正文（可选，兜底 body/default 行）
    kinds = _apply_exclude_body(kinds, lines, exclude_body_lines or [], chapter_at, back_at, total)

    blocks = _merge(kinds)
    validate_blocks_coverage(blocks, total)
    return blocks
