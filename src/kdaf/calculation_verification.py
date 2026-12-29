"""Verify bounded calculations over measures at one declared reporting grain."""

from fractions import Fraction
from typing import Any

from kdaf.direct_lookup import eligible_measure_values, valid_lookup_claim

CALCULATION_POLICY = "same-scope-calculation-v1"
_FORMULAS = ("difference", "ratio_percent")


def valid_calculation_claim(claim: dict[str, Any]) -> bool:
    if set(claim) != {"formula", "operands", "value", "unit", "scale", "granularity", "grain"}:
        return False
    operands = claim["operands"]
    if claim["formula"] not in _FORMULAS or not isinstance(operands, list) or len(operands) != 2:
        return False
    result_scope = {key: claim[key] for key in ("value", "unit", "scale", "granularity", "grain")}
    return all(
        isinstance(operand, dict)
        and set(operand) == {"entry_id", "metric"}
        and valid_lookup_claim({**result_scope, **operand})
        for operand in operands
    )


def verify_calculation(packet: dict[str, Any], claim: dict[str, Any]) -> dict[str, Any]:
    operation = packet.get("provenance", {}).get("data_operation") or {}
    contract = operation.get("evidence_contract") or {}
    formula = claim["formula"]
    result = {
        "policy": CALCULATION_POLICY,
        "formula": formula,
        "verdict": "insufficient",
        "reason": "missing_scope_contract",
        "operands": [],
        "arithmetic": {"status": "unscored"},
    }
    if not contract.get("scope") or not operation.get("query_id"):
        return result
    if contract["period"]["granularity"] != claim["granularity"] or set(claim["grain"]) != set(
        contract["grain"]
    ):
        return {**result, "reason": "incompatible_claim_scope"}

    values = []
    units = []
    for operand in claim["operands"]:
        metric = operand["metric"]
        measure = contract["measures"].get(metric)
        eligible = (
            eligible_measure_values(packet, operation["query_id"], claim["grain"], metric)
            if measure is not None
            else {}
        )
        selected = operand["entry_id"] in eligible
        result["operands"].append(
            {
                **operand,
                "citation_eligible": selected,
                "eligible_entry_ids": list(eligible),
            }
        )
        if len(eligible) == 1:
            values.append(Fraction(str(next(iter(eligible.values())))) * measure["scale"])
            units.append(measure["unit"])

    if len(values) != 2:
        return {**result, "reason": "missing_or_ambiguous_operand"}
    output_unit = "%" if formula == "ratio_percent" else units[0]
    if units[0] != units[1] or output_unit != claim["unit"]:
        return {**result, "reason": "incompatible_units"}
    left, right = values
    if formula == "ratio_percent" and right == 0:
        return {**result, "reason": "zero_denominator"}
    expected = round(100 * left / right, 2) if formula == "ratio_percent" else left - right
    matches = expected == Fraction(str(claim["value"])) * claim["scale"]
    result["arithmetic"] = {
        "status": "match" if matches else "mismatch",
        "expected": str(expected),
        "unit": output_unit,
    }
    if not matches:
        return {**result, "verdict": "contradicted", "reason": "calculation_value_mismatch"}
    if not all(operand["citation_eligible"] for operand in result["operands"]):
        return {**result, "reason": "ineligible_operand_citation"}
    return {**result, "verdict": "supported", "reason": "scope_and_calculation_match"}
