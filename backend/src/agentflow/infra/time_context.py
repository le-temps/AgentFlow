"""Runtime clock snapshots, appended separately from reusable instructions."""

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def sample(now=None):
    zone = os.getenv("AGENTFLOW_TIMEZONE", "Asia/Shanghai")
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise ValueError("Clock readings must include a timezone")
    local = instant.astimezone(ZoneInfo(zone))
    weekday = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[local.weekday()]
    chinese = "星期" + "一二三四五六日"[local.weekday()]
    text = (f"Current time sampled by AgentFlow: {local.isoformat(timespec='seconds')} [{zone}].\n"
            f"Local date: {local.date().isoformat()}; weekday: {weekday} ({chinese}).\n"
            "Interpret today, tomorrow and relative dates in this timezone unless the user specifies another. "
            "This clock reading does not provide current news, weather or external facts.")
    return {"timestamp": local.isoformat(), "timezone": zone, "date": local.date().isoformat(),
            "weekday": weekday, "text": text}


def reminder(reading):
    return "<system-reminder>\n" + reading["text"] + "\n</system-reminder>"
