#!/usr/bin/env python3
"""verify_tree.py —— 用真实 A11+0005 切块器量治理前后的 wiki 树。

不猜口径：直接 import vector/structure.py 的 build_structure()，
喂一份"仿真 A11"（heading / body / table），拿回 knowledge_unit 树与 text_chunk。

用法：
  python -m tools.wiki.verify_tree
  python -m tools.wiki.verify_tree --src corpus/ingest
  python -m tools.wiki.verify_tree --cmp
  python -m tools.wiki.verify_tree --tree --book 影像

判据（来自 wiki/ 与 vector/ 的真实消费路径）：
  A 空壳叶     : 无子节点且 member_text_ids 空 → plan_abstract 返回 none，
                 节点存在但既无正文也无摘要，hang() 追链到此是死胡同。
  B 层级分布   : chapter 应接近课本真实章数；section 不该直接挂 document。
  C 重名章     : 同 corpus 内 chapter 标题重复 → 目录树出现两个"第一章"。
  D 链长       : ancestor_unit_ids 长度 ≤ 3（document+chapter+section）。
  E 无标题     : unit_title 为空或形如纯页码。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.vector.structure import build_structure  # noqa: E402

BOOKS = ROOT / 'tools' / 'corpus' / 'clean' / 'heading_gov' / 'books.jsonl'
OUT = ROOT / 'corpus' / 'reports'
DIRTY = ROOT / 'wiki_need_review' / 'ingest'
CLEAN = ROOT / 'corpus' / 'ingest'

_HEAD = re.compile(r'^(#{1,6})[ \t]+(\S.*?)[ \t]*$')
_FENCE = re.compile(r'^\s*(```|~~~)')
_TABLE = re.compile(r'^\s*\|')


# ------------------------------------------------------------------ 仿真 A11
def make_blocks(lines: list[str]) -> list[dict]:
    """markdown → 0008 风格区块（只保留 construction 需要的三型）。

    heading 单行；连续表格行成一块；其余非空连续行为 body 段。
    围栏代码块整体算 body，不解析其中的 #。
    """
    blocks: list[dict] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if _FENCE.match(line):
            j = i + 1
            while j < n and not _FENCE.match(lines[j]):
                j += 1
            blocks.append({'content_type': 'body',
                           'line_start': i + 1, 'line_end': min(j + 1, n)})
            i = j + 1
            continue
        if _HEAD.match(line):
            blocks.append({'content_type': 'heading',
                           'line_start': i + 1, 'line_end': i + 1})
            i += 1
            continue
        if _TABLE.match(line):
            j = i
            while j + 1 < n and _TABLE.match(lines[j + 1]):
                j += 1
            blocks.append({'content_type': 'table',
                           'line_start': i + 1, 'line_end': j + 1})
            i = j + 1
            continue
        j = i
        while j + 1 < n and lines[j + 1].strip() \
                and not _HEAD.match(lines[j + 1]) and not _TABLE.match(lines[j + 1]) \
                and not _FENCE.match(lines[j + 1]):
            j += 1
        blocks.append({'content_type': 'body',
                       'line_start': i + 1, 'line_end': j + 1})
        i = j + 1
    return blocks


# ------------------------------------------------------------------ 量一本
def measure(path: Path, corpus_id: str, depth: int = 4) -> dict:
    lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
    blocks = make_blocks(lines)
    res = build_structure(corpus_id, lines, blocks, depth=depth, profile='l1_l4')
    units, chunks = res['units'], res['chunks']
    by_uid = {u['unit_id']: u for u in units}
    n_chunk_of = Counter(c['unit_id'] for c in chunks)

    level_cnt = Counter(u['unit_level_name'] for u in units)
    chapters = [u['unit_title'] for u in units if u['unit_level_name'] == 'chapter']
    dup_ch = [t for t, c in Counter(chapters).items() if c > 1]

    shells, shells_under = [], []
    for u in units:
        if u['unit_level_name'] == 'document':
            continue
        if u['child_unit_ids']:
            continue
        if not u['member_text_ids']:
            shells.append(u['unit_title'])
            parent = by_uid.get(u['parent_unit_id'] or '')
            shells_under.append((parent['unit_title'] if parent else '', u['unit_title']))

    # section 直接挂 document 的（说明缺章）
    orphan = [u['unit_title'] for u in units
              if u['unit_level_name'] == 'section'
              and (by_uid.get(u['parent_unit_id'] or '') or {}).get('unit_level_name') == 'document']

    max_chain = max((len(u['ancestor_unit_ids']) for u in units), default=0)
    bad_title = [u['unit_title'] for u in units
                 if u['unit_level_name'] != 'document'
                 and (not u['unit_title'].strip()
                      or re.fullmatch(r'[\d\s\.\-—–页]*', u['unit_title']))]
    clen = [len(c['text']) for c in chunks]
    return {
        'file': path.name,
        'corpus_id': corpus_id,
        'lines': len(lines),
        'blocks': len(blocks),
        'units': len(units),
        'chunks': len(chunks),
        'level': dict(level_cnt),
        'chapters': chapters,
        'n_chapter': len(chapters),
        'dup_chapter': dup_ch,
        'shell_leaf': len(shells),
        'shell_samples': shells_under[:12],
        'orphan_section': len(orphan),
        'orphan_samples': orphan[:8],
        'max_chain': max_chain,
        'bad_title': bad_title[:8],
        'chunk_chars_avg': int(sum(clen) / len(clen)) if clen else 0,
        'chunk_chars_max': max(clen) if clen else 0,
    }


# ------------------------------------------------------------------ 树形打印
def print_tree(res_units: list[dict], limit_per: int = 200) -> None:
    by_parent: dict[str, list[dict]] = {}
    for u in res_units:
        by_parent.setdefault(u['parent_unit_id'] or '', []).append(u)
    roots = by_parent.get('', [])

    def walk(node, depth=0):
        flag = ''
        if not node['child_unit_ids'] and not node['member_text_ids']:
            flag = '  <空壳>'
        tag = {0: 'DOC', 1: 'CH', 2: 'SEC', 3: 'SUB'}[node['unit_level']]
        print(f'{"  " * depth}{tag} {node["unit_title"]}'
              f'  [{len(node["member_text_ids"])} texts, '
              f'{len(node["child_unit_ids"])} kids]{flag}')
        for c in by_parent.get(node['unit_id'], [])[:limit_per]:
            walk(c, depth + 1)

    for r in roots:
        walk(r)


def load_books() -> list[dict]:
    rows = []
    for line in BOOKS.read_text(encoding='utf-8').splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


# ------------------------------------------------------------------ CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', default=None, help='相对仓库根的 ingest 目录，默认 corpus/ingest')
    ap.add_argument('--book', default=None, help='corpus_id 或文件名片段')
    ap.add_argument('--tree', action='store_true', help='打印树形')
    ap.add_argument('--cmp', action='store_true', help='wiki_need_review/ingest vs corpus/ingest')
    ap.add_argument('--depth', type=int, default=4, choices=(3, 4))
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    a = ap.parse_args(argv)

    books = load_books()
    if a.book:
        books = [b for b in books
                 if a.book in b['corpus_id'] or a.book in b['ingest_path']]

    if a.cmp:
        rows = []
        for b in books:
            rel = Path(b['ingest_path'])
            if rel.parts and rel.parts[0] == 'ingest':
                rel = Path(*rel.parts[1:])
            before = DIRTY / rel
            after = CLEAN / rel
            name = before.name
            r = {'key': b['corpus_id'], 'name': name}
            for tag, p in (('before', before), ('after', after)):
                if p.is_file():
                    m = measure(p, f'{b["corpus_id"]}_{tag}', a.depth)
                    r[tag] = {k: m[k] for k in (
                        'units', 'chunks', 'level', 'n_chapter', 'shell_leaf',
                        'orphan_section', 'max_chain', 'chunk_chars_avg')}
                    r[tag]['dup_chapter'] = len(m['dup_chapter'])
                    r[tag]['bad_title'] = len(m['bad_title'])
            rows.append(r)
        print(f'{"book":46s} {"units":>11s} {"chapters":>9s} {"shell":>9s} '
              f'{"orphan":>9s} {"dupCh":>7s} {"chunks":>11s}')
        tot = Counter()
        for r in rows:
            bf, af = r.get('before'), r.get('after')
            if not bf or not af:
                print(f'{r["name"][:46]:46s}  MISSING')
                continue
            print(f'{r["name"][:46]:46s} '
                  f'{bf["units"]:5d}->{af["units"]:<5d} '
                  f'{bf["n_chapter"]:4d}->{af["n_chapter"]:<4d} '
                  f'{bf["shell_leaf"]:4d}->{af["shell_leaf"]:<4d} '
                  f'{bf["orphan_section"]:4d}->{af["orphan_section"]:<4d} '
                  f'{bf["dup_chapter"]:3d}->{af["dup_chapter"]:<3d} '
                  f'{bf["chunks"]:5d}->{af["chunks"]:<5d}')
            for k in ('units', 'chunks', 'n_chapter', 'shell_leaf',
                      'orphan_section', 'dup_chapter'):
                tot['b_' + k] += bf[k]
                tot['a_' + k] += af[k]
        print('\n合计  ' + '  '.join(
            f'{k}={tot["b_" + k]}->{tot["a_" + k]}'
            for k in ('units', 'chunks', 'n_chapter', 'shell_leaf',
                      'orphan_section', 'dup_chapter')))
        if a.json:
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / 'verify_cmp.json').write_text(
                json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
        return 0

    src = ROOT / (a.src or 'corpus/ingest')
    targets = []
    for b in books:
        rel = Path(b['ingest_path'])
        if rel.parts and rel.parts[0] == 'ingest':
            rel = Path(*rel.parts[1:])
        p = src / rel
        if p.is_file():
            targets.append((p, b['corpus_id']))
    if not targets:
        print(f'没有可测文件：{src}', file=sys.stderr)
        return 1

    rows = []
    for p, cid in targets:
        m = measure(p, cid, a.depth)
        rows.append(m)
        ch = '  '.join(m['chapters'][:6])
        print(f'\n{m["file"]}')
        print(f'  行{m["lines"]} 块{m["blocks"]} unit={m["units"]} '
              f'chunk={m["chunks"]} 均长{m["chunk_chars_avg"]}')
        print(f'  层级 doc={m["level"].get("document",0)} '
              f'ch={m["level"].get("chapter",0)} '
              f'sec={m["level"].get("section",0)} '
              f'sub={m["level"].get("subsection",0)}')
        print(f'  链长max={m["max_chain"]} 空壳叶={m["shell_leaf"]} '
              f'裸挂节={m["orphan_section"]} 重名章={len(m["dup_chapter"])} '
              f'坏标题={len(m["bad_title"])}')
        if m['dup_chapter']:
            print(f'  ! 重名章: {m["dup_chapter"][:5]}')
        if m['shell_samples']:
            print(f'  · 空壳样例: {m["shell_samples"][:5]}')
        if m['orphan_samples']:
            print(f'  · 裸挂节: {m["orphan_samples"][:5]}')
        print(f'  章: {ch}')
        if a.tree:
            lines = p.read_text(encoding='utf-8', errors='replace').splitlines()
            res = build_structure(cid, lines, make_blocks(lines),
                                  depth=a.depth, profile='l1_l4')
            print()
            print_tree(res['units'])

    if a.json:
        OUT.mkdir(parents=True, exist_ok=True)
        tag = src.name
        (OUT / f'verify_{tag}.json').write_text(
            json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
        print(f'\n[json] corpus/reports/verify_{tag}.json')
    return 0


if __name__ == '__main__':
    sys.exit(main())
