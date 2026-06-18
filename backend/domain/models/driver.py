"""
driver.py — Driver entity for the ECR prediction domain.
"""

from dataclasses import dataclass
from typing import Literal

ActivityStatus = Literal["active", "drifting", "inactive"]
ShiftBlock = Literal["Dawn", "Morning", "Midday", "Afternoon", "Night", "Undetermined"]


@dataclass(frozen=True)
class Driver:
    """Represents an ECR (taxi/rideshare) driver entity.

    Attributes
    ----------
    provider_id : int
        Internal numeric identifier in the Redshift ``providers`` table.
    mongo_id : str
        External identifier used by Braze for push notification targeting.
    activity_status : ActivityStatus
        Derived from connection frequency over the last 14 days:
        - 'active'   — connected on 4+ of the last 14 days
        - 'drifting' — connected on 1-3 of the last 14 days
        - 'inactive' — zero connections in the last 14 days
    shift_block : ShiftBlock
        Dominant working shift inferred from historical hourly probabilities.
    tenure_days : int
        Total number of days with at least one connection hour recorded
        in the available historical data.
    """

    provider_id: int
    mongo_id: str
    activity_status: ActivityStatus = "active"
    shift_block: ShiftBlock = "Undetermined"
    tenure_days: int = 0
