from enum import StrEnum


class Priority(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"
    urgent = "urgent"


class Scope(StrEnum):
    reservation = "reservation"
    unit = "unit"
    multi_unit = "multi_unit"
