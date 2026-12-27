from __future__ import annotations

from dataclasses import dataclass


@dataclass
class CostSummary:
    actual_ai_inr: float
    actual_communication_inr: float
    actual_infra_inr: float
    estimated_ai_inr: float
    estimated_communication_inr: float
    estimated_infra_inr: float
    rescued_shipments: int
    total_actual_inr: float
    total_estimated_inr: float
    cost_per_rescued_actual_inr: float | None
    cost_per_rescued_estimated_inr: float | None
    cost_per_rescued_combined_inr: float | None
    notes: str
    ai_cost_status: str = "UNMEASURED_OR_DISABLED"
    communication_cost_status: str = "UNMEASURED_OR_DISABLED"
    infra_cost_status: str = "UNMEASURED_OR_DISABLED"


def _bucket_status(actual: float, estimated: float) -> str:
    if actual > 0:
        return "ACTUAL"
    if estimated > 0:
        return "ESTIMATED"
    return "UNMEASURED_OR_DISABLED"


def compute_cost_summary(
    *,
    actual_ai_inr: float,
    actual_comm_inr: float,
    actual_infra_inr: float,
    estimated_ai_inr: float,
    estimated_comm_inr: float,
    estimated_infra_inr: float,
    rescued_shipments: int,
) -> CostSummary:
    total_actual = round(actual_ai_inr + actual_comm_inr + actual_infra_inr, 4)
    total_est = round(estimated_ai_inr + estimated_comm_inr + estimated_infra_inr, 4)
    combined = round(total_actual + total_est, 4)

    if rescued_shipments > 0:
        cpr_actual = round(total_actual / rescued_shipments, 4)
        cpr_est = round(total_est / rescued_shipments, 4)
        cpr_combined = round(combined / rescued_shipments, 4)
    else:
        cpr_actual = None
        cpr_est = None
        cpr_combined = None

    notes = (
        "No fabricated figures: zero values mean unmeasured or disabled "
        "(e.g. deterministic mode without external LLM key)."
    )
    return CostSummary(
        actual_ai_inr=round(actual_ai_inr, 4),
        actual_communication_inr=round(actual_comm_inr, 4),
        actual_infra_inr=round(actual_infra_inr, 4),
        estimated_ai_inr=round(estimated_ai_inr, 4),
        estimated_communication_inr=round(estimated_comm_inr, 4),
        estimated_infra_inr=round(estimated_infra_inr, 4),
        rescued_shipments=rescued_shipments,
        total_actual_inr=total_actual,
        total_estimated_inr=total_est,
        cost_per_rescued_actual_inr=cpr_actual,
        cost_per_rescued_estimated_inr=cpr_est,
        cost_per_rescued_combined_inr=cpr_combined,
        notes=notes,
        ai_cost_status=_bucket_status(actual_ai_inr, estimated_ai_inr),
        communication_cost_status=_bucket_status(actual_comm_inr, estimated_comm_inr),
        infra_cost_status=_bucket_status(actual_infra_inr, estimated_infra_inr),
    )
