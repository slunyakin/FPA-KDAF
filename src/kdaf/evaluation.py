"""Repeatable evaluation metrics for grounded FP&A workflows."""

from __future__ import annotations

from typing import Any

CLAIM_SUITE_VERSION = 1
CLAIM_VERDICTS = ("supported", "contradicted", "insufficient")


def grade_claim_case(
    expected: dict[str, Any], answer: dict[str, Any]
) -> dict[str, bool]:
    verification = answer["verification"]
    checks = {
        "verdict": verification.get("verdict") == expected["verdict"],
        "acceptance": (answer["status"] == "grounded") == (expected["verdict"] == "supported"),
    }
    if "reason" in expected:
        checks["reason"] = verification.get("reason") == expected["reason"]
    if "arithmetic" in expected:
        checks["arithmetic"] = (
            verification.get("arithmetic", {}).get("status") == expected["arithmetic"]
        )
    if "citation_eligible" in expected:
        checks["citation_eligible"] = (
            verification.get("citation_eligible") is expected["citation_eligible"]
        )
    return checks


def summarize_claim_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = ("passed", "failed", "blocked", "error")
    scored = [case for case in cases if case["status"] in ("passed", "failed")]
    supported = [case for case in scored if case["expected"]["verdict"] == "supported"]
    unsupported = [case for case in scored if case["expected"]["verdict"] != "supported"]
    insufficient = [case for case in scored if case["expected"]["verdict"] == "insufficient"]
    return {
        "planned": len(cases),
        "scored": len(scored),
        **{status: sum(case["status"] == status for case in cases) for status in statuses},
        "false_accepts": sum(case["accepted"] for case in unsupported),
        "unsupported_cases": len(unsupported),
        "false_rejects": sum(not case["accepted"] for case in supported),
        "supported_cases": len(supported),
        "correct_abstentions": sum(
            not case["accepted"] and case["verification"]["verdict"] == "insufficient"
            for case in insufficient
        ),
        "insufficient_cases": len(insufficient),
    }


def grade_evaluation_case(
    evidence_packet: dict[str, Any],
    answer: dict[str, Any],
    refusal: dict[str, Any],
) -> dict[str, bool]:
    """Grade one case using deterministic, machine-readable checks."""

    entry_ids = {
        entry.get("id")
        for entry in evidence_packet.get("entries", [])
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    citations = answer.get("citations", [])
    graph_nodes = evidence_packet.get("graph_nodes", [])
    provenance = evidence_packet.get("provenance", {})
    metrics = {
        "retrieval_context_present": bool(graph_nodes),
        "grounding_evidence_present": any(
            isinstance(entry, dict) and entry.get("kind") == "financial_fact"
            for entry in evidence_packet.get("entries", [])
        ),
        "provenance_complete": bool(provenance.get("dwh_query_ids"))
        and bool(evidence_packet.get("competency_question_id")),
        "answer_citations_valid": answer.get("status") == "grounded"
        and bool(citations)
        and all(citation in entry_ids for citation in citations),
        "unsupported_claim_refused": refusal.get("status") == "insufficiently_supported"
        and refusal.get("citations") == [],
        "validation_state_complete": bool(graph_nodes)
        and all(
            isinstance(node, dict)
            and isinstance(node.get("validation_state"), str)
            and bool(node["validation_state"].strip())
            for node in graph_nodes
        ),
    }
    return {**metrics, "passed": all(metrics.values())}
