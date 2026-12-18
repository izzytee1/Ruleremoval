"""Typed, tenant-scoped workspace preferences; no arbitrary local storage or secrets."""
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from forge_backend.services.lead_filters import LeadFilters


class SavedLeadFilter(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=80)
    criteria: LeadFilters

    @field_validator('name')
    @classmethod
    def trim_name(cls, value):
        if not value.strip():
            raise ValueError('Filter name is required')
        return value.strip()


class WorkspacePreferencesIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=0)
    scrollbar_mode: Literal['section-hover', 'hidden'] = 'section-hover'
    saved_lead_filters: list[SavedLeadFilter] = Field(default_factory=list, max_length=30)

    @field_validator('saved_lead_filters')
    @classmethod
    def unique_filter_names(cls, value):
        if len({item.name.casefold() for item in value}) != len(value):
            raise ValueError('Saved filter names must be unique')
        return value


class SearchSite(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=80)
    template: str = Field(max_length=1000)

    @field_validator('name')
    @classmethod
    def valid_name(cls, value):
        value = value.strip()
        if not value or value.casefold() in {'google ai', 'google search', 'truepeoplesearch', 'fastpeoplesearch'}:
            raise ValueError('Use a distinct custom site name')
        return value

    @field_validator('template')
    @classmethod
    def valid_template(cls, value):
        if value.count('{query}') != 1 or any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
            raise ValueError('Use one {query} placeholder in a valid HTTPS URL')
        parts = urlsplit(value)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None or parts.password is not None
                or '{' in parts.netloc or '}' in parts.netloc or parts.fragment
                or '{query}' not in (parts.path + '?' + parts.query)):
            raise ValueError('Use a fixed HTTPS host and a query/path placeholder')
        return value


class SearchSitesIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(ge=0)
    sites: list[SearchSite] = Field(default_factory=list, max_length=20)

    @field_validator('sites')
    @classmethod
    def unique_sites(cls, value):
        if len({item.name.casefold() for item in value}) != len(value):
            raise ValueError('Custom site names must be unique')
        return value
