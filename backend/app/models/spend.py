"""
Spending limits (core/config.py, `spend_cap_*` and `max_active_searches_*`).

The policy is plain data handed to the store, which checks it inside the same
locked transaction that records the spend: a check made outside it could be
passed by two requests at once and spent twice.
"""

from dataclasses import dataclass, field
from enum import StrEnum


class SpendKind(StrEnum):
    SEARCH = "search"
    BRIEF_PARSE = "brief_parse"
    OUTREACH = "outreach"


class SpendStatus(StrEnum):
    #: Counted at its reservation: a search that may still spend up to it.
    RESERVED = "reserved"
    #: Counted at its amount: what was measured, or the reservation when nothing was.
    SETTLED = "settled"


class SpendScope(StrEnum):
    USER = "user"
    WORKSPACE = "workspace"
    SYSTEM = "system"


class SpendPeriod(StrEnum):
    #: The current UTC calendar day.
    DAY = "day"
    #: The current UTC calendar month.
    MONTH = "month"


@dataclass(frozen=True)
class SpendCap:
    scope: SpendScope
    period: SpendPeriod
    #: 0 or less: this cap is off.
    limit_eur: float


@dataclass(frozen=True)
class SpendPolicy:
    caps: list[SpendCap] = field(default_factory=list)
    #: Searches running at once; 0 or less: no limit.
    max_active_per_user: int = 0
    max_active_per_workspace: int = 0
    max_active_system: int = 0
