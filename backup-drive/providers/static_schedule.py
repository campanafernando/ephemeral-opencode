"""ScheduleProvider with static, env-configurable schedules.  See :mod:`clocks`."""

from __future__ import annotations

from typing import Mapping, Optional, Sequence

from core.interfaces import ScheduleProvider
from core.models import ProviderInfo, Schedule


class StaticScheduleProvider(ScheduleProvider):
    name = "static"

    def __init__(self, schedules: Optional[Sequence[Schedule]] = None, *, env: Optional[Mapping[str, str]] = None) -> None:
        if schedules is None:
            import clocks

            schedules = clocks.load_schedules(env)
        self._schedules = list(schedules)

    def schedules(self) -> list[Schedule]:
        return list(self._schedules)

    def describe(self) -> ProviderInfo:
        return ProviderInfo(
            kind="schedule", name=self.name,
            details={"count": len(self._schedules), "enabled": sum(1 for s in self._schedules if s.enabled)},
        )
