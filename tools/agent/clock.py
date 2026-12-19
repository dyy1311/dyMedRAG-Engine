"""带偏移的时间。上下文总账和档案记录槽的正文开头用同一格式。"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

# 秒级，偏移写成 +08:00。会话索引的 updated_at 也用这个写法。
_STAMP_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}\n"
)


class ClockError(ValueError):
    """时区名字无法识别。"""


def zoned_stamp(zone_name: str = "") -> str:
    """当前时刻。zone_name 为空时用本机时区。"""
    if zone_name:
        try:
            zone = ZoneInfo(zone_name)
        except Exception as exc:
            raise ClockError(f"无法识别时区 {zone_name}") from exc
        moment = datetime.now(zone)
    else:
        moment = datetime.now().astimezone()
    return moment.isoformat(timespec="seconds")


def strip_stamp(text: str) -> str:
    """去掉正文第一行的时间戳。没有这一行则原样返回。"""
    return _STAMP_LINE.sub("", str(text or ""), count=1)


def prefix_stamp(text: str, zone_name: str = "") -> str:
    """非空正文开头加一行带时区的时间。已经有的那一行换成现在。"""
    bare = strip_stamp(text)
    if not bare:
        return ""
    return f"{zoned_stamp(zone_name)}\n{bare}"
