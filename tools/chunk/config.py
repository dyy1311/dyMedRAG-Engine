#!/usr/bin/env python3
"""config.py — chunk_config.yaml 加载器（chunk 阶段唯一配置入口）。

与 `tools/corpus/config.py` 同构：进程缓存 + 绝对路径解析；不复制其实现，
只复用其「加载 YAML、按键取路径」的约定。

用法：
  from tools.chunk.config import load, value, dir, chunk_root
"""
from __future__ import annotations

from pathlib import Path

import yaml

# tools/chunk/config.py → 项目根（两级上）
ROOT = Path(__file__).resolve().parents[2]
CFG_PATH = ROOT / "chunk_config.yaml"

_CFG: dict | None = None


def load() -> dict:
    """加载 chunk_config.yaml（进程内缓存）。"""
    global _CFG
    if _CFG is None:
        if not CFG_PATH.exists():
            raise FileNotFoundError(f"缺少配置文件: {CFG_PATH}")
        _CFG = yaml.safe_load(CFG_PATH.read_text(encoding="utf-8"))
    return _CFG


def value(section: str, key: str):
    """取段内键；缺段/缺键抛 KeyError（不静默回落）。"""
    sec = load().get(section)
    if not isinstance(sec, dict):
        raise KeyError(f"未知配置段: {section}")
    if key not in sec:
        raise KeyError(f"配置缺键: {section}.{key}")
    return sec[key]


def chunk_root() -> Path:
    """chunk 产物根（与 corpus/ 平级）。"""
    rel = str(load()["paths"]["chunk_root"]).lstrip("./")
    return ROOT / rel


def dir(key: str) -> Path:  # noqa: A001 - 与 字段契约 登记的参数名一致
    """产物目录：segment / clean / manifests / reports → 绝对路径。"""
    rel = str(load()["paths"][f"{key}_dir"])
    return chunk_root() / rel


def manifest_path(root: Path | None = None) -> Path:
    """总 manifest（0012 起为 `chunk/manifest.jsonl`，不再使用 `manifests/` 子目录）。"""
    return (root or chunk_root()) / "manifest.jsonl"


def run_section() -> dict:
    """`run` 段：归档保留次数与 manifest 锁超时。"""
    return dict(load()["run"])


def segment_section() -> dict:
    """segment 段只读副本（供规则函数显式传参）。"""
    return dict(load()["segment"])


def report_path(key: str, run_id: str) -> Path:
    """`reports.paths` 键 + run_id → 报告文件绝对路径（0012 起只有两份报告）。

    路径唯一事实源在 `chunk_config.yaml → reports.paths`；未注册键抛 KeyError。
    历史 `{date}` 模板一并兼容，便于迁移期读取旧报告。
    """
    rel = str(load()["reports"]["paths"][key]).format(run_id=run_id, date=run_id)
    return chunk_root() / rel


def excluded_groups() -> set[str]:
    """source.excluded_groups：chunk 输入排除的语料组（默认 l4_statpearls）。"""
    return {str(g) for g in load()["source"]["excluded_groups"]}


def excluded_layers() -> set[str]:
    """source.excluded_layers：chunk 输入排除的层（默认 L2/L3 结构化记录）。"""
    return {str(g) for g in load()["source"]["excluded_layers"]}
