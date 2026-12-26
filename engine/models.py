from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator


class Freshness(BaseModel):
    max_age_days: Annotated[int, Field(strict=True, gt=0)]


class Source(BaseModel):
    search_url: str


class FindBody(BaseModel):
    contract: Literal["agent-search/1"]
    query: str
    role: str | None = None
    freshness: Freshness | None = None
    source: Source | None = None

    @field_validator("query")
    @classmethod
    def query_not_blank(cls, value):
        if not value.strip():
            raise ValueError("query must be a non-empty string.")
        return value


class InspectBody(BaseModel):
    contract: Literal["agent-search/1"]
    url: str
    query: str
    account: dict | None = None


class OpenBody(BaseModel):
    contract: Literal["agent-search/1"]
    url: str
    slice_id: str
    account: dict | None = None
