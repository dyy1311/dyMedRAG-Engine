#!/usr/bin/env python3
"""log.py — 工具链统一 logging 入口（stdout + 轮转文件双 handler）

用法（CLI 脚本，直接执行时配置）：
    if __name__ == "__main__":
        setup_logging()
        sys.exit(main())

用法（被 import 的库模块，不配置、静默 INFO）：
    from tools.corpus.log import get_logger
    log = get_logger(__name__)
    log.info("[tag] 消息")   # 未 setup 时走 lastResort，仅 WARNING+ 上 stderr

约定：
  - stdout handler 承接原 print 的人读输出（StreamHandler 每条自动 flush，
    等价原 flush=True 语义）；
  - RotatingFileHandler 落 logs/（.gitignore 已忽略 *.log；5MB × 3 轮转）；
  - 机器可读 JSON 输出与 print(__doc__) usage 属程序数据接口，保留 print 不迁日志；
  - 级别语义：info=常规进度 / warning=跳过·拒收·降级 / error=失败与原 stderr 消息。
"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup_logging(level: int = logging.INFO, log_dir: Path | None = None) -> None:
    """配置 root logger：StreamHandler(stdout) + RotatingFileHandler(logs/)。

    幂等：重复调用不叠加 handler（仅刷新级别）；log_dir 缺省 logs/（自动创建）。
    """
    global _configured
    root = logging.getLogger()
    if _configured:
        root.setLevel(level)
        return
    root.setLevel(level)
    fmt = logging.Formatter(_FORMAT, _DATEFMT)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)

    d = log_dir if log_dir is not None else ROOT / "logs"
    d.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(
        d / "corpus_tools.log", maxBytes=5 * 1024 * 1024,
        backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    """模块级 logger（logging.getLogger 包装，保持将来可加统一过滤）。"""
    return logging.getLogger(name)


def _reset_for_tests() -> None:
    """还原全局状态（仅测试使用：清 handler + 复位幂等标记）。"""
    global _configured
    _configured = False
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
