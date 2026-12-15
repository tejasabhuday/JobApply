"""Adapter registry: one lookup table used by discovery, verification and tests."""

from __future__ import annotations

from .ashby import AshbyAdapter
from .base import Adapter, board_from_url, is_india_location
from .generic import GenericCareersAdapter
from .greenhouse import GreenhouseAdapter
from .hn import discover_from_hn
from .lever import LeverAdapter
from .smartrecruiters import SmartRecruitersAdapter
from .workday import WorkdayAdapter

ADAPTERS: dict[str, Adapter] = {
    "greenhouse": GreenhouseAdapter(),
    "lever": LeverAdapter(),
    "ashby": AshbyAdapter(),
    "smartrecruiters": SmartRecruitersAdapter(),
    "workday": WorkdayAdapter(),
    "generic": GenericCareersAdapter(),
}

#: Platforms whose public feed is known-good from an unauthenticated client.
VERIFIED_PUBLIC_FEEDS = ("greenhouse", "lever", "ashby", "smartrecruiters", "generic")

__all__ = [
    "ADAPTERS",
    "Adapter",
    "VERIFIED_PUBLIC_FEEDS",
    "board_from_url",
    "is_india_location",
    "discover_from_hn",
]
