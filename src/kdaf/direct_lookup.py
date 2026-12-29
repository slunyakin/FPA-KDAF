"""Deterministic verification of a measure at a declared reporting scope."""

from decimal import Decimal
from fractions import Fraction
from typing import Any


def _number(value: Any) -> bool:
    return type(value) in (int, float) and Decimal(str(value)).is_finite()


def valid_lookup_claim(claim: dict[str, Any]) -> bool:
    return (
        set(claim) == {"entry_id", "metric", "value", "unit", "scale", "granularity", "grain"}
        and all(
            isinstance(claim[key], str) and claim[key].strip()
            for key in ("entry_id", "metric", "unit", "granularity")
        )
        and _number(claim["value"])
        and type(claim["scale"]) is int
        and claim["scale"] > 0
        and isinstance(claim["grain"], dict)
        and all(
            isinstance(name, str)
            and (
                (isinstance(value, str) and bool(value.strip()))
                or isinstance(value, bool)
                or _number(value)
            )
            for name, value in claim["grain"].items()
        )
    )


def verify_lookup(packet: dict[str, Any], claim: dict[str, Any]) -> dict[str, Any]:
    operation = packet.get("provenance", {}).get("data_operation") or {}
    contract = operation.get("evidence_contract") or {}
    result = {
        "policy": "direct-lookup-scope-v1",
        "verdict": "insufficient",
        "reason": "missing_scope_contract",
        "cited_entry_id": claim["entry_id"],
        "citation_eligible": False,
        "eligible_entry_ids": [],
    }
    if not contract.get("scope") or not operation.get("query_id"):
        return result

    measure = contract["measures"].get(claim["metric"])
    if (
        measure is None
        or measure["unit"] != claim["unit"]
        or contract["period"]["granularity"] != claim["granularity"]
        or set(claim["grain"]) != set(contract["grain"])
    ):
        return {**result, "reason": "incompatible_claim_scope"}

    eligible = eligible_measure_values(
        packet, operation["query_id"], claim["grain"], claim["metric"]
    )
    cited = claim["entry_id"] in eligible
    result.update(citation_eligible=cited, eligible_entry_ids=list(eligible))
    if len(eligible) != 1:
        return {**result, "reason": "missing_or_ambiguous_fact"}
    actual = next(iter(eligible.values()))
    actual_value = Fraction(str(actual)) * measure["scale"]
    claimed_value = Fraction(str(claim["value"])) * claim["scale"]
    if actual_value != claimed_value:
        return {**result, "verdict": "contradicted", "reason": "value_mismatch"}
    if not cited:
        return {**result, "reason": "ineligible_citation"}
    return {**result, "verdict": "supported", "reason": "scope_and_value_match"}


def eligible_measure_values(
    packet: dict[str, Any], query_id: str, grain: dict[str, Any], metric: str
) -> dict[str, int | float]:
    eligible = {}
    for entry in packet["entries"]:
        if entry["kind"] != "financial_fact" or entry.get("query_id") != query_id:
            continue
        row = entry["data"]
        if all(
            key in row and type(row[key]) is type(value) and row[key] == value
            for key, value in grain.items()
        ) and _number(row.get(metric)):
            eligible[entry["id"]] = row[metric]
    return eligible
