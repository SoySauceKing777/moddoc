"""Shared wire contracts; model knowledge is defined only in model_schema."""
from typing import Any, TypedDict, NotRequired


class ModelCard(TypedDict):
    card_id: str
    model_uri: str
    schema_version: int
    revision: int
    label: str
    definition: str
    field_status: dict[str, dict]
    field_provenance: dict[str, dict]


class SubmissionBinding(TypedDict):
    card_id: str
    card_revision: int
    workbook_sha256: str
    adapter: str
    input_cells: dict[str, dict]
    output_cells: dict[str, dict]
    conventions: dict[str, Any]


class PricingRequest(TypedDict):
    adapter: str
    inputs: dict[str, Any]


class PricingResult(TypedDict):
    origin: str
    value: float
    currency: str
    unit: str
    quotation_basis: str
    sign_convention: str
    engine_version: str


class BenchmarkComparison(TypedDict):
    actual_origin: str
    reference_origin: str
    status: str
    signed_difference: NotRequired[float]
    absolute_difference: NotRequired[float]
    relative_difference: NotRequired[float | None]
    reason: NotRequired[str]


class ReportSnapshot(TypedDict):
    id: str
    template: str
    card_snapshot: dict
    submission: dict
    run: dict
    review_status: str
