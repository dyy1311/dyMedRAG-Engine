#!/usr/bin/env python3
"""rebuild.py —— 按 profile 重排 ingest 副本的标题层级。

用法：
  python -m tools.corpus.clean.heading_gov --all
  python -m tools.corpus.clean.heading_gov --all --apply
  python -m tools.corpus.clean.heading_gov --book KEY
  python -m tools.corpus.clean.heading_gov --list

原则：
  * 默认仅写报告。--apply 才覆盖 profiles.yaml 里的 src（corpus/ingest/…）。
  * 每个动作进 corpus/reports/heading_gov_report.json，可审计。
  * 规则在同目录 profiles.yaml，不要另起一套清洗器。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

import yaml

_ROOT_BOOT = Path(__file__).resolve().parents[4]
if str(_ROOT_BOOT) not in sys.path:
    sys.path.insert(0, str(_ROOT_BOOT))

from tools.corpus.clean.heading_gov import mdstruct as M  # noqa: E402

# 项目根：tools/corpus/clean/heading_gov/rebuild.py → parents[4]
ROOT = Path(__file__).resolve().parents[4]
PROFILES = Path(__file__).resolve().parent / 'profiles.yaml'
REPORT = ROOT / 'corpus' / 'reports' / 'heading_gov_report.json'

WS = re.compile(r'[\s\u3000]+')


def clean_toc_title(t: str) -> str:
    """目录条目的标题：尾部残留的页码（1 个空格 + 数字）也一并去掉。"""
    t = clean_title(t)
    return re.sub(r'\s+\d{1,4}$', '', t).strip()


def expand_patterns(cfg: dict, patterns: dict) -> dict:
    """把 rules/promote 里 match 的 $name 展开成命名正则。"""
    cfg = dict(cfg)
    for sec in ('rules', 'promote'):
        if sec not in cfg:
            continue
        new = []
        for r in cfg[sec]:
            r = dict(r)
            m = r.get('match', '')
            if isinstance(m, str) and m.startswith('$') and m[1:] in patterns:
                r['match'] = patterns[m[1:]]
            new.append(r)
        cfg[sec] = new
    return cfg


def clean_title(t: str) -> str:
    """统一标题文本：去页码尾巴、去分隔竖线、压缩空白。

    保留 ``N | TITLE``（OpenStax 章式）里的竖线；``第N节 | X`` 这类改空格。
    """
    t = re.sub(r'[\u00a0\u2000-\u200b\u3000]', ' ', t).strip()
    # OCR 把汉字中间塞进窄空格：直接并掉
    t = re.sub(r'(?<=[\u4e00-\u9fff])[\u00a0\u2000-\u200b](?=[\u4e00-\u9fff])', '', t)
    # 去掉目录页码尾巴：…… 70 / ....60 / . 29 / ..... 9
    t = re.sub(r'\s*[.．·…⋯]{2,}\s*\d{1,4}\s*$', '', t)
    t = re.sub(r'\s*[.．·…⋯]{2,}\s*$', '', t)
    t = re.sub(r'\s{2,}\d{1,4}\s*$', '', t)
    if not re.match(r'^\d+\s*[|｜]', t):
        t = re.sub(r'\s*[|｜]\s*', ' ', t)
    t = re.sub(r'\s{2,}', ' ', t)
    return t.strip()


def clean_slug(s: str) -> str:
    """URL 路径片 → 可读章名：解码百分号、下划线换空格、压空白。"""
    from urllib.parse import unquote
    t = unquote(s).replace('_', ' ')
    return re.sub(r'\s{2,}', ' ', t).strip()


class Plan:
    def __init__(self, doc: M.Doc, cfg: dict):
        self.doc = doc
        self.cfg = cfg
        self.drop_ranges: list[tuple[int, int, str]] = []
        self.replace: dict[int, str] = {}
        self.insert_before: dict[int, list[str]] = {}
        self.log: list[dict] = []
        self.toc: list[M.TocEntry] = []
        self.body_start = 0
        self.toc_range = (-1, -1)
        self.blank: set[int] = set()      # 只删该行、不删整块
        self.chap_seen: set[int] = set()   # 已产出的章号，用于去重
        # 正文行级过滤：页脚样板、缩略图说明等（只对非标题行生效）
        self.body_drop = [re.compile(p) for p in (cfg.get('body_line_drop') or [])]

    def note(self, kind, lineno, text, extra=''):
        self.log.append({'kind': kind, 'line': lineno + 1, 'text': str(text)[:100], 'note': extra})

    def add_drop(self, a, b, why):
        if b > a:
            self.drop_ranges.append((a, b, why))

    def in_drop(self, i):
        return any(a <= i < b for a, b, _ in self.drop_ranges)

    # ---------------------------------------------------- 阶段 1：定位正文起点
    def stage_locate(self):
        cfg = self.cfg
        lines = self.doc.lines
        if 'body_start_line' in cfg:
            self.body_start = int(cfg['body_start_line']) - 1
            return
        pat = re.compile(cfg['body_start'])
        # 目录块里的同名标题会误命中，先探测目录，从目录之后开始找
        marker, toc_end, _, _ = M.detect_toc(lines)
        search_from = toc_end if marker >= 0 else 0
        self.body_start = len(lines)
        for i in range(search_from, len(lines)):
            if i in self.doc.fence_lines:
                continue
            if pat.search(lines[i]):
                self.body_start = i
                break
        if self.body_start >= len(lines):
            # 目录在书末（如 append 目录）时，从文件头重新找
            for i, ln in enumerate(lines):
                if i not in self.doc.fence_lines and pat.search(ln):
                    self.body_start = i
                    break
        if self.body_start >= len(lines):
            self.note('warn', 0, 'body_start 未命中，正文取全文')
            self.body_start = 0

    # ---------------------------------------------------- 阶段 2：前置区（封面/目录/序言）
    def stage_front(self):
        cfg = self.cfg.get('front', {})
        lines = self.doc.lines
        meta_re = re.compile(
            r'^\s*#*\s*(Layer|Source_Type|License|Year|Source|Reference_Role|Book)\s*:', re.I)
        dropped = kept_meta = 0
        for i in range(self.body_start):
            ln = lines[i]
            if meta_re.match(ln):
                txt = re.sub(r'^\s*#*\s*', '', ln).strip()
                self.replace[i] = f'<!-- {txt} -->'
                kept_meta += 1
                continue
            self.replace[i] = ''
            if ln.strip():
                dropped += 1
        if dropped:
            self.note('front-drop', 0,
                      f'前置区（封面/版权/编委/序言/目录）删除 {dropped} 行非空内容',
                      f'正文起 L{self.body_start+1}')
        if kept_meta:
            self.note('meta->comment', 0, f'{kept_meta} 行元数据转 HTML 注释')

    # ---------------------------------------------------- 阶段 3：解析目录锚点
    def stage_toc(self):
        cfg = self.cfg.get('toc') or {}
        if not cfg.get('enabled'):
            return
        lines = self.doc.lines
        rng = cfg.get('range')
        if rng:                                   # 显式指定目录行区间（1-based，左闭右开）
            s, e = int(rng[0]) - 1, int(rng[1]) - 1
            marker, dens = s, 1.0
            e = min(e, len(lines))
        else:
            marker, e1, hits, dens = M.detect_toc(lines)
            s = e = -1
        # 目录块范围：marker..body_start（若目录在正文内则用探测结果）
        if rng:
            pass
        elif marker >= 0 and marker < self.body_start:
            s, e = marker, self.body_start
        elif marker >= 0:
            s, e = marker, e1
        else:
            s, e = -1, -1
        if s >= 0 and cfg.get('drop_when_in_body') and s >= self.body_start:
            self.add_drop(s, e, '目录页码表（正文内）')
        rules = [(re.compile(p), lv) for p, lv in cfg['levels']]
        if s < 0:
            self.note('warn', 0, '未探测到目录块，跳过回填')
            return
        entries = []
        for i in range(s + 1, e):
            raw = lines[i].strip()
            if not raw or raw.startswith(('![', '<!--', '|', '>')):
                continue
            txt = M.HEAD_RE.sub(lambda m: m.group(2), raw)
            hit = None
            for pat, lvl in rules:
                if pat.search(txt):
                    hit = (pat, lvl)
                    break
            if hit:
                entries.append(M.TocEntry(hit[1], M.norm_title(txt), txt, i))
            elif entries and re.match(r'^(CHAPTER|Chapter|PART|Part|UNIT|Unit)\s+\d+\s*$',
                                      entries[-1].raw) and len(txt) < 120:
                # 目录里 "CHAPTER 8" 与标题分两行：合并成一条
                prev = entries[-1]
                prev.raw = f'{prev.raw} {txt}'
                prev.title = M.norm_title(prev.raw)
        # 目录常印两遍（带页码版 + 不带页码版）：按归一化标题去重
        seen_k, uniq = set(), []
        for ent in entries:
            if ent.title in seen_k:
                continue
            seen_k.add(ent.title)
            uniq.append(ent)
        if len(uniq) != len(entries):
            self.note('toc-dedupe', s, f'目录重复条目 {len(entries)-len(uniq)} 条已去重')
        entries = uniq
        self.toc = entries
        self.toc_range = (s, e)
        # 篇被排在它所属的章之后（印刷目录错位）：把首个「篇」提到组首
        hoist = cfg.get('hoist')
        if hoist and entries:
            hp = re.compile(hoist)
            if not hp.search(entries[0].raw):
                for k in range(min(20, len(entries))):
                    if entries[k].level == 1 and hp.search(entries[k].raw):
                        entries.insert(0, entries.pop(k))
                        self.note('toc-hoist', entries[0].lineno, entries[0].raw,
                                  '目录里「篇」排在章之后，提到组首')
                        break
        self.note('toc-parse', s, f'目录块 L{s+1}..L{e}，解析锚点 {len(entries)} 条',
                  f'页码密度 {dens:.2f}')

    # ---------------------------------------------------- 阶段 4：正文分级
    def stage_levels(self):
        rules = [(re.compile(r['match']), r) for r in self.cfg.get('rules', [])]
        default = self.cfg.get('default', 'by_original')
        cap1 = self.cfg.get('default_h1_max')      # 默认路径下 H1 的最深层级
        maxlen = self.cfg.get('max_heading_len', 110)
        for h in self.doc.heads:
            if h.lineno < self.body_start or self.in_drop(h.lineno):
                continue
            if len(h.text) > maxlen:
                # OCR 粘连成整段的"标题"：一律降为正文
                h.new_level = 0
                h.action = 'too-long->body'
                continue
            for pat, r in rules:
                if pat.search(h.text):
                    self._apply(h, r)
                    break
            else:
                if default == 'by_original':
                    h.new_level = h.level
                    h.action = 'keep'
                    if cap1 and h.new_level < cap1:
                        h.new_level = cap1
                        h.action = f'cap->H{cap1}'
                else:
                    h.new_level = 0
                    h.action = 'default-body'
            if h.new_level is not None and h.new_level > 0:
                ct = clean_title(h.text)
                if ct != h.text:
                    h.text = ct

    def _apply(self, h: M.Head, r: dict):
        act = r.get('action', 'level')
        why = r.get('why', act)
        if r.get('chapter') and act != 'merge_next' and self._is_dup_chapter(h.text):
            self.blank.add(h.lineno)
            h.new_level = -1
            h.action = 'dup-chapter->删'
            return
        if act == 'body':
            h.new_level = 0
            h.action = why
        elif act == 'bold':
            # 专题框/构件名：去掉结构节点但保留文本，加粗留在正文里当分段标记
            h.new_level = 0
            h.keep_raw = '**' + clean_title(h.text) + '**'
            h.action = why
        elif act == 'drop':
            a, b = self.doc.block_range(h)
            self.add_drop(a, b, why)
            h.new_level = -1
            h.action = why
        elif act == 'drop_line':
            self.blank.add(h.lineno)
            h.new_level = -1
            h.action = why
        elif act == 'list':
            h.new_level = 0
            h.keep_raw = clean_title(re.sub(r'^\s*#*\s*', '', h.text))
            h.action = why
        elif act == 'merge_next':
            nxt = self._next_text_line(h.lineno)
            title = clean_title(re.sub(r'^\s*#*\s*', '', nxt[1])) if nxt else ''
            if nxt is not None and self._looks_like_title(title):
                j = nxt[0]
                num = re.search(r'(\d+)', h.text)
                if r.get('bold'):
                    # 断行标题（"Disorders of the" + 下一行）：合并后降为粗体正文
                    h.text = clean_title(h.text + ' ' + title)
                    h.new_level = 0
                    h.keep_raw = '**' + h.text + '**'
                else:
                    h.text = f'{num.group(1)} | {title}' if num \
                        else clean_title(h.text + ' ' + title)
                    h.new_level = r['level']
                h.action = why
                self.blank.add(j)
                self.note('merge-next', h.lineno, f'{h.text[:60]} <- L{j+1}')
            else:
                h.new_level = 0
                h.action = 'merge-failed->body'
        else:
            h.new_level = r['level']
            h.action = why
            if r.get('strip'):
                h.text = re.sub(r['strip'], '', h.text, count=1)
        if r.get('chapter'):
            self._register_chapter(h)

    def _is_dup_chapter(self, text: str) -> bool:
        if not self.cfg.get('dedupe_chapters'):
            return False
        m = re.search(r'(\d+)', text)
        return bool(m and int(m.group(1)) in self.chap_seen)

    def _register_chapter(self, h: M.Head):
        if not self.cfg.get('dedupe_chapters') or h.new_level != 1:
            return
        m = re.search(r'(\d+)', h.text)
        if m:
            self.chap_seen.add(int(m.group(1)))

    @staticmethod
    def _looks_like_title(t: str) -> bool:
        """判断一行是否配当标题：不是题干或答案列表。"""
        if not t or len(t) > 90:
            return False
        if re.match(r'^\d+[\.\、]\s*\S', t):          # 1. D 2. C ...
            return False
        if len(re.findall(r'\d+[\.\、]\s', t)) >= 3:    # 密集编号 = 答案串
            return False
        if t.endswith(('。', '；', ',', ';')) and len(t) > 30:
            return False
        if re.match(r'^(Review Questions?|Case ?Stud(y|ies)|Unfolding Case Study|Key Terms|'
                    r'Chapter Summary|Chapter Review|Suggested Reading|Summary|Introduction|'
                    r'References|Answer Key|Index|Appendix|Preface|Study where you want)', t, re.I):
            return False
        return True

    def _next_text_line(self, lineno, span=3):
        for j in range(lineno + 1, min(len(self.doc.lines), lineno + 1 + span)):
            t = self.doc.lines[j].strip()
            if not t:
                continue
            return j, t
        return None

    # ---------------------------------------------------- 阶段 5：裸行提升
    def stage_promote(self):
        for r in self.cfg.get('promote', []):
            pat = re.compile(r['match'])
            for i, ln in enumerate(self.doc.lines):
                if i < self.body_start or i in self.doc.fence_lines or self.in_drop(i):
                    continue
                if M.HEAD_RE.match(ln):
                    continue
                t = ln.strip()
                if not t or len(t) > 120 or not pat.match(t):
                    continue
                if self.cfg.get('dedupe_chapters') and r.get('chapter'):
                    m = re.search(r'(\d+)', t)
                    if m and int(m.group(1)) in self.chap_seen:
                        continue              # 该章号已有真章，裸行不再提升
                    if m:
                        self.chap_seen.add(int(m.group(1)))
                self.replace[i] = '#' * r['level'] + ' ' + clean_title(t)
                self.note('promote', i, t, f'裸行提升为 L{r["level"]}')
                # 紧邻的下一行若是纯大写标题，并入
                if r.get('merge_next'):
                    nx = self._next_text_line(i)
                    if nx and self._looks_like_title(nx[1].strip()):
                        self.replace[i] = ('#' * r['level'] + ' '
                                           + clean_title(t + ' ' + nx[1]))
                        self.blank.add(nx[0])
                        self.note('promote-merge', nx[0], nx[1], '并入上一行章标题')

    # ---------------------------------------------------- 阶段 6：LibreTexts 章节回填
    def _libre_pages(self) -> list[dict]:
        """LibreTexts 页表：页名 H1 + Source 行 + 章号/节号（取自 URL 路径）。"""
        lines = self.doc.lines
        url_re = re.compile(r'^#\s*Source:\s*(\S+)')
        num_re = re.compile(r'/(\d{2})(?:\.(\d{2}))?%3A_([^/?#]*)')
        pages = []
        for i, ln in enumerate(lines):
            m = url_re.match(ln)
            if not m:
                continue
            k = i - 1
            while k >= 0 and not lines[k].strip():
                k -= 1
            if k < 0:
                continue
            hm = M.HEAD_RE.match(lines[k])
            if not hm:
                continue
            parts = num_re.findall(m.group(1))
            if not parts:
                cha = sec = cha_slug = ''
            else:
                cha, cha_slug = parts[0][0], clean_slug(parts[0][2])
                if len(parts) > 1:
                    sec = parts[1][1] or parts[1][0]
                else:
                    sec = '00'
            pages.append({'title_line': k, 'src_line': i,
                          'title': hm.group(2).strip(),
                          'cha': cha, 'sec': sec, 'cha_slug': cha_slug})
        return pages

    def stage_reorder_libre(self):
        """LibreTexts 导出页序普遍乱（章主页与子页交错），按 URL 章号/节号重排。

        必须在其它标注之前跑：重排会重算全部行号。
        """
        cfg = self.cfg.get('libretexts') or {}
        if not cfg.get('enabled') or not cfg.get('reorder'):
            return
        pages = self._libre_pages()
        if len(pages) < 2:
            return
        lines = self.doc.lines
        starts = [p['title_line'] for p in pages]
        blocks = []
        for idx, p in enumerate(pages):
            a = p['title_line']
            b = starts[idx + 1] if idx + 1 < len(pages) else len(lines)
            blocks.append({'a': a, 'b': b, 'cha': p['cha'], 'sec': p['sec'],
                           'title': p['title'], 'idx': idx})
        prefix = lines[:starts[0]] if starts[0] > 0 else []
        renamed = 0
        for i, blk in enumerate(blocks):
            if blk['a'] != starts[i]:
                renamed += 1
        blocks.sort(key=lambda b: (
            int(b['cha']) if b['cha'] else 99,
            int(b['sec']) if b['sec'] else 0,
            b['idx'],
        ))
        out = list(prefix)
        for blk in blocks:
            out.extend(lines[blk['a']:blk['b']])
        if renamed == 0 and out == lines:
            return
        self.doc = M.Doc.from_lines(self.doc.path, out)
        self.body_start = 0
        self.note('libre-reorder', 0,
                  f'按 URL 章号重排 {len(blocks)} 页（原序错位 {renamed} 处）')

    # ---------------------------------------------------- 阶段 6：LibreTexts 章回填
    def stage_libretexts(self):
        cfg = self.cfg.get('libretexts') or {}
        if not cfg.get('enabled'):
            return
        lines = self.doc.lines
        pages = self._libre_pages()
        for p in pages:
            p['chap'] = (p['cha'], '') if p['cha'] else None
        if not pages:
            self.note('warn', 0, 'LibreTexts: 未识别到页面结构')
            return
        ch_title = {}
        for p in pages:
            if p['cha'] and p['cha'] not in ch_title:
                ch_title[p['cha']] = p['cha_slug'] or p['title']
        last_chap = None
        drop_front = bool(cfg.get('drop_front'))
        starts = [q['title_line'] for q in pages]
        for i, p in enumerate(pages):
            if drop_front and p['cha'] == '00':
                # 前置件整页删（标题+正文）：平台介绍、编委、授权说明，不进知识库
                end = starts[i + 1] if i + 1 < len(starts) else len(lines)
                self.add_drop(p['title_line'], end, 'front-matter→删')
                h0 = self.doc.head_at(p['title_line'])
                if h0 is not None:
                    h0.new_level = -1
                    h0.action = 'front-matter→删'
                continue
            self.blank.add(p['src_line'])
            nx = self._next_text_line(p['src_line'], span=1)
            if nx and re.match(r'^#\s*Book:', nx[1]):
                self.blank.add(nx[0])
            if p['cha'] and p['cha'] != last_chap:
                last_chap = p['cha']
                name = ch_title.get(p['cha'], '')
                self.insert_before.setdefault(p['title_line'], []).append(
                    f'# {p["cha"]} {name}'.rstrip())
                self.note('libre-chapter', p['title_line'],
                          f'{p["cha"]} {name}', '按 Source URL 路径回填章')
            h = self.doc.head_at(p['title_line'])
            if h is not None:
                h.new_level = 2
                h.text = clean_title(p['title'])
                h.action = 'libre-page->H2'
        self.note('libre-pages', 0,
                  f'LibreTexts 页面 {len(pages)} 个，'
                  f'章 {len({p["cha"] for p in pages if p["cha"]})} 个')

    # ---------------------------------------------------- 阶段 7：目录回填缺失章
    def stage_insert(self):
        cfg = self.cfg.get('insert_chapters') or {}
        if not cfg.get('enabled') or not self.toc:
            return
        want = set(cfg.get('levels', [1]))
        window = cfg.get('window', 16)
        entries = self.toc
        body_heads = [h for h in self.doc.heads
                      if h.lineno >= self.body_start and not self.in_drop(h.lineno)
                      and h.new_level not in (None, -1)]
        seen = {h.key for h in body_heads}
        pi = 0
        last_line = self.body_start - 1
        inserted = 0
        for h in body_heads:
            j = None
            for c in range(pi, min(len(entries), pi + window)):
                if entries[c].key == h.key:
                    j = c
                    break
            if j is None:                      # 精确键未命中，退回宽松键
                hk = M.loose_key(h.text)
                if hk:
                    for c in range(pi, min(len(entries), pi + window)):
                        if M.loose_key(entries[c].raw) == hk:
                            j = c
                            break
            if j is None:
                continue
            # 命中条目本身就是章级 → 把正文这条标题提级，而不是插入重复标题
            if entries[j].level in want and h.new_level != entries[j].level:
                h.new_level = entries[j].level
                h.action = 'toc-promote'
                self.note('toc-promote', h.lineno, h.text, f'提为 L{entries[j].level}')
            pending = [e for e in entries[pi:j] if e.level in want and e.title not in seen]
            if pending:
                # 插在「最早未被消费的正文标题」前
                anchor = h.lineno
                for hh in body_heads:
                    if hh.lineno > last_line:
                        anchor = hh.lineno
                        break
                for e in pending:
                    self.insert_before.setdefault(anchor, []).append(
                        '#' * e.level + ' ' + clean_toc_title(re.sub(r'^\s*#*\s*', '', e.raw)))
                    seen.add(e.title)
                    inserted += 1
                    self.note('toc-insert', anchor, e.raw, f'目录回填 L{e.level}')
            pi = j + 1
            last_line = max(last_line, h.lineno)
        if inserted:
            self.note('toc-insert-sum', 0, f'目录回填 {inserted} 个缺失章标题')

    # ---------------------------------------------------- 渲染
    # ---------------------------------------------------- 阶段 8：层级收口
    def stage_fix_levels(self):
        """最终保险：标题层级不得比前一个标题深超过 1 级（Markdown MD001）。

        0005 的 build_structure 靠"父级不够就压一级"消化跳级，但只压一次：
        H1 → H3 → H3 的第二个 H3 会被挂到第一个 H3 下面变成子节点，
        同级变父子。所以输出侧必须先把跳级抹平，让 A11 的 # 个数即真层级。
        """
        prev = 0
        prev_orig = 0
        fixed = 0
        for h in self.doc.heads:
            # 目录回填的章标题由 render 插在本行之前，要先算进上一级
            for s in self.insert_before.get(h.lineno, []):
                m = M.HEAD_RE.match(s)
                if m:
                    prev = len(m.group(1))
                    prev_orig = prev
            if h.new_level is None or h.new_level <= 0:
                continue
            if h.lineno in self.blank or self.in_drop(h.lineno):
                continue
            orig = h.new_level
            if prev and orig == prev_orig:
                # 与上一个标题同源同级（如"一、""二、"）：跟随它降级，否则第一个会吞掉后面的兄弟
                want = prev
            elif prev:
                want = min(orig, prev + 1)
            else:
                want = 1
            if want != orig:
                h.new_level = want
                h.action = (h.action + '|clamp').lstrip('|')
                fixed += 1
            prev = h.new_level
            prev_orig = orig
        if fixed:
            self.note('level-clamp', 0, f'{fixed} 个标题跳级已压平（MD001）')

    def render(self) -> list[str]:
        drop = set()
        for a, b, _ in self.drop_ranges:
            drop.update(range(a, b))
        drop |= self.blank
        replace = dict(self.replace)
        for h in self.doc.heads:
            if h.new_level in (None, -1):
                continue
            if h.lineno in drop:
                continue
            if h.new_level == 0:
                replace[h.lineno] = h.keep_raw if h.keep_raw else h.text
            else:
                replace[h.lineno] = '#' * h.new_level + ' ' + h.text
        out = []
        for i in range(len(self.doc.lines)):
            if i in self.insert_before:
                out.extend(self.insert_before[i])
                if i and out[-1].strip():
                    out.append('')
            if i in drop:
                continue
            if self.body_drop and not M.HEAD_RE.match(self.doc.lines[i]) \
                    and any(p.search(self.doc.lines[i]) for p in self.body_drop):
                continue
            out.append(replace.get(i, self.doc.lines[i]))
        # 压缩 3+ 连续空行
        res = []
        blank = 0
        for ln in out:
            if ln.strip():
                blank = 0
                res.append(ln)
            else:
                blank += 1
                if blank <= 1:
                    res.append('')
        return res


def post_dedupe(lines: list[str], cfg: dict) -> tuple[list[str], int]:
    """收尾保险：章号全局唯一的书（OpenStax 族），同一章号只保留第一个 H1。"""
    if not cfg.get('dedupe_chapters'):
        return lines, 0
    seen, out, dropped = set(), [], 0
    for ln in lines:
        m = M.HEAD_RE.match(ln)
        if m and len(m.group(1)) == 1:
            t = m.group(2).strip()
            if re.match(r'^(?:CHAPTER|Chapter|\d+\s*\|)', t):
                num = re.search(r'(\d+)', t)
                if num:
                    n = int(num.group(1))
                    if n in seen:
                        dropped += 1
                        continue
                    seen.add(n)
        out.append(ln)
    return out, dropped


# ---------------------------------------------------------------- 验收

def acceptance(out_lines: list[str], cfg: dict) -> dict:
    # 权威口径：只看 markdown 真实声明的标题
    sim = M.simulate(out_lines, include_bare=False)
    lv = {1: [], 2: [], 3: []}
    for level, lineno, text in sim:
        if level in lv:
            lv[level].append((lineno, text))
    # 残留风险：无 # 但形似编号标题的裸行（A11 可能误抬为章）
    all_sim = M.simulate(out_lines, include_bare=True)
    md = {(l, t) for l, _, t in sim}
    bare_false = [(ln, t) for l, ln, t in all_sim if (l, t) not in md]
    exp = cfg.get('expect_level1')
    bad = []
    for _, t in lv[1]:
        # 中文书里被抬成章的编号列表项：必须含汉字且短
        if re.match(r'^\d+[\.\、]\s*\S', t) and re.search(r'[\u4e00-\u9fff]', t) \
                and len(t) < 40 and not re.match(r'^\d+\s*[|｜]\s*\S', t):
            bad.append(t)
        elif re.search(r'(Learning Objective|External Website|Report an Error|openstax|'
                       r'版权所有|侵权必究|编委|Preface|About the Author|Study where you want|'
                       r'CONNECTION|Answer Key|Index$)', t, re.I):
            bad.append(t)
    ok_cnt = exp is None or abs(len(lv[1]) - exp) <= max(2, round(exp * 0.18))
    return {
        'level1': len(lv[1]), 'level2': len(lv[2]), 'level3': len(lv[3]),
        'expect_level1': exp, 'level1_ok': ok_cnt,
        'level1_suspicious': bad[:20], 'bare_heading_risk': len(bare_false),
        'bare_samples': [t for _, t in bare_false[:6]],
        'level1_titles': [t for _, t in lv[1][:400]],
        'ok': ok_cnt and not bad,
    }

# ---------------------------------------------------------------- 驱动

def run_one(key, cfg, write, verbose=True):
    src = ROOT / cfg['src']
    if not src.resolve().is_relative_to(ROOT / 'corpus/ingest') or src.is_symlink():
        return {'key': key, 'error': '目标须为当前工程 corpus/ingest 下的普通文件'}
    if not src.is_file():
        return {'key': key, 'error': f'missing {src}'}
    doc = M.Doc.load(str(src))
    plan = Plan(doc, cfg)
    plan.stage_locate()
    plan.stage_reorder_libre()
    plan.stage_front()
    plan.stage_toc()
    plan.stage_levels()
    plan.stage_promote()
    plan.stage_libretexts()
    plan.stage_insert()
    plan.stage_fix_levels()
    out = plan.render()
    out, dup_dropped = post_dedupe(out, cfg)
    if dup_dropped:
        plan.note('post-dedupe', 0, f'重复章号标题 {dup_dropped} 条已删')
    cfg2 = dict(cfg)
    if cfg2.get('expect_level1') == 'toc':
        cfg2['expect_level1'] = sum(1 for e in plan.toc if e.level == 1) or None
    acc = acceptance(out, cfg2)
    if not any(line.strip() for line in out):
        acc['ok'] = False
    wrote = write and acc['ok']
    if wrote:
        # 同目录发布，写入或替换失败时保留原件。
        with tempfile.TemporaryDirectory(dir=src.parent, prefix='.heading-') as tmp:
            candidate = Path(tmp) / src.name
            candidate.write_text('\n'.join(out) + '\n', encoding='utf-8')
            candidate.chmod(src.stat().st_mode & 0o777)
            candidate.replace(src)
    rec = {'key': key, 'src': str(src.relative_to(ROOT)),
           'out': str(src.relative_to(ROOT)) if wrote else '',
           'lines_in': len(doc.lines), 'lines_out': len(out),
           'body_start': plan.body_start + 1,
           'heads_in': len(doc.heads), 'acceptance': acc,
           'actions': plan.log, 'wrote': wrote}
    if verbose:
        a = acc
        flag = 'OK ' if a['ok'] else '!! '
        print(f'\n{flag}{key}')
        print(f'   行 {rec["lines_in"]}->{rec["lines_out"]}  正文起 L{rec["body_start"]}  '
              f'L1={a["level1"]}(期望{a["expect_level1"]}) L2={a["level2"]} L3={a["level3"]} '
              f'裸行风险={a["bare_heading_risk"]}')
        if a['level1_suspicious']:
            print(f'   可疑L1: {a["level1_suspicious"][:5]}')
        print(f'   L1: {a["level1_titles"][:10]}')
    return rec


def main():
    ap = argparse.ArgumentParser(
        description='按 profiles.yaml 重排 L1/L4 ingest 标题层级。默认仅写报告。')
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument('--book', help='corpus_id')
    scope.add_argument('--all', action='store_true')
    ap.add_argument('--apply', action='store_true', help='覆盖 corpus/ingest 源文件')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--only', help='只跑 must 或 secondary')
    a = ap.parse_args()
    if a.apply and not (a.book or a.all or a.only):
        ap.error('写入前请用 --book、--only 或 --all 明确选择范围')

    conf = yaml.safe_load(PROFILES.read_text(encoding='utf-8'))
    pats = conf.get('patterns', {})
    books = {k: expand_patterns(v, pats) for k, v in conf['books'].items()}
    if a.list:
        for k, v in books.items():
            print(f'{v.get("family", "-"):16} {v.get("priority", "-"):10} {k}')
        return
    keys = [a.book] if a.book else list(books)
    if a.book and a.book not in books:
        ap.error(f'未找到书目配置: {a.book}')
    if a.only:
        keys = [k for k in keys if books[k].get('priority') == a.only]
    if not keys:
        ap.error('没有匹配的书目')
    recs = [run_one(k, books[k], a.apply, not a.quiet) for k in keys]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(recs, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'\n报告: {REPORT.relative_to(ROOT)}')
    failed = [r['key'] for r in recs if 'error' in r or not r['acceptance']['ok']]
    if failed:
        print('标题治理未通过，核对报告和原件:', ', '.join(failed), file=sys.stderr)
        raise SystemExit(1)


if __name__ == '__main__':
    main()
