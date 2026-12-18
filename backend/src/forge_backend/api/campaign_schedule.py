"""Validate the optional campaign timezone."""
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import AfterValidator, Field


def validate_campaign_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Select a valid IANA time zone") from exc
    return value


CampaignTimezone = Annotated[str, Field(min_length=1, max_length=64), AfterValidator(validate_campaign_timezone)]
