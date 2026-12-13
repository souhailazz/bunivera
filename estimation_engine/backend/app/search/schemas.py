from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ProductSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    supplier_id: str | None = None
    limit: int = Field(default=20, ge=1, le=100)
    user_id: str | None = None
    session_id: str | None = None
    # Product search is used by estimators and supplier-catalogue UI. Keep
    # persisted BOQ line items out unless a caller explicitly requests the
    # broader mixed search for diagnostics.
    supplier_only: bool = True
    include_historical_quotes: bool = False


class ProductSearchResult(BaseModel):
    product_id: str | None = None
    supplier_id: str | None = None
    line_item_id: int | None = None
    designation: str
    reference: str | None = None
    supplier_name: str | None = None
    brand: str | None = None
    category: str | None = None
    unit: str | None = None
    price: float | None = None
    currency: str | None = None
    availability: str | None = None
    score: float
    match_reasons: list[str] = Field(default_factory=list)
    source_type: str = "supplier_product"
    raw: dict[str, Any] = Field(default_factory=dict)


class ProductSearchResponse(BaseModel):
    query: str
    normalized_query: str
    total: int
    items: list[ProductSearchResult] = Field(default_factory=list)


class AliasRequest(BaseModel):
    failed_query: str = Field(min_length=1, max_length=500)
    successful_query: str = Field(min_length=1, max_length=500)
    product_id: str | None = None
    supplier_id: str | None = None
    user_id: str | None = None
    session_id: str | None = None


class AliasResponse(BaseModel):
    id: str
    failed_query: str
    successful_query: str
    normalized_failed_query: str
    normalized_successful_query: str
    product_id: str | None = None
    supplier_id: str | None = None
    hit_count: int = 1


class ReindexRequest(BaseModel):
    product_id: str | None = None
    limit: int | None = Field(default=None, ge=1, le=10000)


class ChatRecommendationRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None
    user_id: str | None = None
    api_key: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


class ExtractedRequirement(BaseModel):
    designation: str
    quantity: float | None = None
    unit: str | None = None
    location: str | None = None
    confidence: float | None = None


class ChatRecommendationResponse(BaseModel):
    session_id: str
    reply: str
    context_used: bool
    extracted_requirements: list[ExtractedRequirement] = Field(default_factory=list)
    matched_products: list[ProductSearchResult] = Field(default_factory=list)

