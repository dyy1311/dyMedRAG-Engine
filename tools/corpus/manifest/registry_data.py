"""移植包的本地登记表。只声明本次工程获准使用的文件，不携带原库条目。"""
import re
from pathlib import Path

# (path, layer, source_type, subject, title, license, license_type, note, year)
NEW_ENTRIES = []
ROLE_OVERRIDES = {}

# 文献 txt 头部的元数据行前缀（这些行不是标题）
META_PREFIXES = ("Layer:", "Disease:", "Year:", "Source:")


def extract_literature_title(path: Path, max_lines: int = 30) -> str:
    """从文献 txt 头部提取真实标题。

    规则：取首个 `# ` 开头的行，跳过 Layer/Disease/Year/Source 元数据前缀行；
    未找到返回空串。只读前 max_lines 行。
    """
    with path.open(encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if i >= max_lines:
                break
            s = line.strip()
            if not s.startswith("# "):
                continue
            title = s[2:].strip()
            if title.startswith(META_PREFIXES):
                continue
            return title
    return ""


def extract_literature_year(path: Path, max_lines: int = 30) -> str:
    """F12：从文献 txt 头部 `# Year: YYYY | ...` 行抽取发表年。

    可靠原则：头部无年份或无法解析 → 返回 "unknown"（诚实标注缺口，
    禁止编造——用户裁决 2026-10-20）。
    """
    with path.open(encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if i >= max_lines:
                break
            s = line.strip()
            if s.startswith("# Year:") or s.startswith("<!-- Year:"):
                m = re.search(r"(19|20)\d{2}", s)
                if m:
                    return m.group(0)
            if s.startswith("## "):    # 进入正文区即止
                break
    return "unknown"
