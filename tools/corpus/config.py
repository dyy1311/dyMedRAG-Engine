#!/usr/bin/env python3
"""config.py — corpus_config.yaml 加载器（G5 工具 config 化的唯一路径入口）

全部语料工具经本模块读取 corpus_config.yaml：
  - load(): 加载并缓存整个配置（YAML）；
  - cfg(): 同 load() 的 dict 快捷方式；
  - corpus_root(): structure.corpus_root 绝对路径；
  - path(key): structure.paths[key] → 绝对路径（相对 corpus_root）；
  - journal_blacklist(): journals.blacklist 小写归一集合（fetch 拒收消费）。

优先级约定：CLI 参数 > corpus_config.yaml > 工具内置默认。
G 批次 Phase 2 的迁移开关 = structure.paths 值切换（旧值注释保留在 yaml 中）。
"""
from __future__ import annotations

from pathlib import Path

import yaml

# tools/corpus/config.py → 项目根（两级上）
ROOT = Path(__file__).resolve().parents[2]
CFG_PATH = ROOT / "corpus_config.yaml"
TEXTBOOK_REVISION = "registrations/.pending-revision"

_CFG: dict | None = None


def load() -> dict:
    """加载 corpus_config.yaml（进程内缓存）。"""
    global _CFG
    if _CFG is None:
        if not CFG_PATH.exists():
            raise FileNotFoundError(f"缺少配置文件: {CFG_PATH}")
        _CFG = yaml.safe_load(CFG_PATH.read_text(encoding="utf-8"))
    return _CFG


def cfg() -> dict:
    """load() 的别名（可读性）。"""
    return load()


def demo_enabled(config: dict | None = None) -> bool:
    """开发特批默认开启。显式关闭后只阻断准入，不删除原件和已建索引。"""
    settings = load() if config is None else config
    return settings.get("license", {}).get("demo_enabled", True) is True


def corpus_root() -> Path:
    """语料库根目录（structure.corpus_root）。"""
    rel = str(load()["structure"]["corpus_root"]).lstrip("./")
    return ROOT / rel


def manifest_path() -> Path:
    """语料总账本 MANIFEST.json（structure.manifest，相对项目根）。

    六个工具（audit_fields / corpus_patrol / build_layer_manifests /
    build_lifecycle_index / update_manifest / verify_manifest_titles）的
    MANIFEST 常量统一经此函数取值，禁止再硬编码 `ROOT / "docs" / ...`。
    """
    rel = str(load()["structure"]["manifest"]).lstrip("./")
    return ROOT / rel


def path(key: str) -> Path:
    """structure.paths 键 → 绝对路径（相对 corpus/）。"""
    rel = load()["structure"]["paths"][key]
    return corpus_root() / rel


def rel(key: str) -> str:
    """structure.paths 键 → 相对 corpus/ 的路径字符串。

    供"以 corpus_root 为根的相对拼接"场景（层 manifest 的
    LAYERS/ARCHIVE_DIRS、update_manifest 条目路径、tmp_path 测试）——
    与 path() 同源，Phase 2 切值后代码与测试自动跟随。
    """
    return str(load()["structure"]["paths"][key])


def path_opt(key: str) -> Path | None:
    """可选路径：键不存在或值为空时返回 None（预留学科等）。"""
    rel = load()["structure"]["paths"].get(key)
    return corpus_root() / rel if rel else None


def journal_blacklist() -> set[str]:
    """期刊黑名单（小写归一；空列表起步，命中即拒收）。"""
    return {str(j).strip().lower() for j in load()["journals"]["blacklist"]}


def state_dir(state: str) -> Path:
    """七态目录之一（structure.state_dirs 校验）。"""
    states = load()["structure"]["state_dirs"]
    if state not in states:
        raise KeyError(f"未知生命周期态: {state}（可选 {states}）")
    return corpus_root() / state
