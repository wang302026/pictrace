"""Pydantic request models."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class TaskCreate(BaseModel):
    title: Optional[str] = None
    asset_id: Optional[str] = None
    image_url: Optional[str] = None
    keywords: List[str] = Field(default_factory=list)
    enabled_platforms: Optional[List[str]] = None
    options: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("image_url")
    @classmethod
    def check_url(cls, value: Optional[str]) -> Optional[str]:
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("仅支持 http/https 图片地址")
        return value


class SettingsUpdate(BaseModel):
    values: Dict[str, Any] = Field(default_factory=dict)
    clear_secrets: List[str] = Field(default_factory=list)


class RetryRequest(BaseModel):
    pass