"""Grounded answer generation with auditable local and HTTP-compatible providers."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from kdaf.calculation_verification import (
    CALCULATION_POLICY,
    valid_calculation_claim,
    verify_calculation,
)
from kdaf.direct_lookup import valid_lookup_claim, verify_lookup
from kdaf.metadata import MetadataError, MetadataRepository

_ROW_PREFIX = "Grounded DWH result: "
_CLAIM_POLICY = "exact-financial-row-v1"


def _render_row(entry: dict[str, Any]) -> str:
    return json.dumps(entry["data"], sort_keys=True) + f" [evidence:{entry['id']}]"


class AnswerError(ValueError):
    """Stable answer-generation failure."""

    def __init__(self, message: str, code: str = "answer_error") -> None:
        super().__init__(message)
        self.code = code


class AnswerProvider(Protocol):
    name: str

    def generate(self, prompt: str, model: str, parameters: dict[str, Any]) -> str: ...


@dataclass(frozen=True)
class DeterministicGroundedProvider:
    """Network-free provider used by the public demo and repeatable tests."""

    evidence_packet: dict[str, Any]
    name: str = "deterministic"

    def generate(self, prompt: str, model: str, parameters: dict[str, Any]) -> str:
        del prompt, model, parameters
        financial_entries = [
            entry
            for entry in self.evidence_packet.get("entries", [])
            if entry.get("kind") == "financial_fact"
        ]
        if not financial_entries:
            return "Insufficient evidence: the packet contains no financial facts."
        return _ROW_PREFIX + "\n".join(map(_render_row, financial_entries))


class OpenAICompatibleProvider:
    """Small adapter for OpenAI-compatible chat endpoints, including local gateways."""

    name = "openai-compatible"

    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 30) -> None:
        if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
            raise AnswerError("Provider base URL must use http or https", "invalid_provider")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def generate(self, prompt: str, model: str, parameters: dict[str, Any]) -> str:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            **parameters,
        }
        response = self._post("/v1/chat/completions", payload)
        try:
            return str(response["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise AnswerError("Provider returned an invalid response", "provider_error") from exc

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                decoded = json.loads(response.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            raise AnswerError("Provider request failed", "provider_unavailable") from exc
        if not isinstance(decoded, dict):
            raise AnswerError("Provider returned an invalid response", "provider_error")
        return decoded


class OllamaProvider(OpenAICompatibleProvider):
    """Adapter for Ollama's native generation endpoint."""

    name = "ollama"

    def generate(self, prompt: str, model: str, parameters: dict[str, Any]) -> str:
        response = self._post(
            "/api/generate",
            {"model": model, "prompt": prompt, "stream": False, "options": parameters},
        )
        output = response.get("response")
        if not isinstance(output, str):
            raise AnswerError("Provider returned an invalid response", "provider_error")
        return output


class GroundedAnswerService:
    """Generate and validate cited answers from one evidence packet."""

    def __init__(self, metadata: MetadataRepository) -> None:
        self.metadata = metadata

    def generate(
        self,
        evidence_packet: dict[str, Any],
        provider: AnswerProvider,
        *,
        model: str,
        parameters: dict[str, Any] | None = None,
        requested_claim: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _validate_evidence_packet(evidence_packet)
        try:
            project = self.metadata.get_project(evidence_packet["project_id"])
            run = self.metadata.get_run(evidence_packet["run_id"])
            question = self.metadata.get_competency_question(
                evidence_packet["competency_question_id"]
            )
        except MetadataError as exc:
            raise AnswerError(str(exc), exc.code) from exc
        if run.project_id != project.id or question.project_id != project.id:
            raise AnswerError(
                "Evidence packet project, run, and competency question do not match",
                "invalid_id",
            )
        cleaned_parameters = {} if parameters is None else parameters
        if not isinstance(cleaned_parameters, dict):
            raise AnswerError("Provider parameters must be an object", "invalid_input")
        if not isinstance(model, str) or not model.strip():
            raise AnswerError("Model is required", "missing_field")
        structured = isinstance(requested_claim, dict)
        calculation = structured and "formula" in requested_claim
        validate_claim = valid_calculation_claim if calculation else valid_lookup_claim
        if structured and not validate_claim(requested_claim):
            raise AnswerError("Invalid structured claim", "invalid_input")
        if (
            requested_claim is not None
            and not structured
            and (not isinstance(requested_claim, str) or not requested_claim.strip())
        ):
            raise AnswerError("Requested claim must be a non-empty string", "invalid_input")
        prompt = "" if structured else _build_prompt(evidence_packet, requested_claim)
        if not self.metadata.evidence_packet_matches(evidence_packet):
            result = _unverified("untrusted_packet")
            if structured:
                result["verification"] = {
                    "policy": CALCULATION_POLICY if calculation else "direct-lookup-scope-v1",
                    "verdict": "insufficient",
                    "reason": "untrusted_packet",
                }
        elif (expected_grain := evidence_packet.get("binding", {}).get("expected_grain")) and (
            not structured or any(
                type(requested_claim["grain"].get(key)) is not type(value)
                or requested_claim["grain"][key] != value
                for key, value in expected_grain.items()
            )
        ):
            reason = "binding_scope_mismatch" if structured else "structured_claim_required"
            result = _unverified(reason)
            result["verification"] = {
                "policy": "binding-scope-v1",
                "verdict": "contradicted" if structured else "insufficient",
                "reason": reason,
                "expected_grain": expected_grain,
            }
        elif structured:
            verify_claim = verify_calculation if calculation else verify_lookup
            verification = verify_claim(evidence_packet, requested_claim)
            result = _unverified(verification["reason"])
            if verification["verdict"] == "supported":
                citations = (
                    list(
                        dict.fromkeys(
                            operand["entry_id"] for operand in requested_claim["operands"]
                        )
                    )
                    if calculation
                    else [requested_claim["entry_id"]]
                )
                claim_json = json.dumps(requested_claim, sort_keys=True)
                references = " ".join(f"[evidence:{citation}]" for citation in citations)
                result = {
                    "status": "grounded",
                    "answer": f"{claim_json} {references}",
                    "citations": citations,
                }
            result["verification"] = verification
        elif requested_claim:
            result = _unverified("free_text_claim")
        else:
            output = provider.generate(prompt, model.strip(), cleaned_parameters)
            if not isinstance(output, str):
                raise AnswerError("Provider returned an invalid response", "provider_error")
            result = _verify_rows(output, evidence_packet)
        audit = self.metadata.record_audit_event(
            "answer.generated",
            "run",
            evidence_packet["run_id"],
            {
                "evidence_packet_id": evidence_packet["id"],
                "project_id": evidence_packet["project_id"],
                "run_id": evidence_packet["run_id"],
                "prompt": prompt,
                **({"claim": requested_claim} if structured else {}),
                "provider": provider.name,
                "model": model.strip(),
                "parameters": cleaned_parameters,
                "output": result["answer"],
                "status": result["status"],
                "verification": result["verification"],
            },
        )
        return {
            **result,
            "evidence_packet_id": evidence_packet["id"],
            "project_id": evidence_packet["project_id"],
            "run_id": evidence_packet["run_id"],
            "provider": provider.name,
            "model": model.strip(),
            "audit_event_id": audit.id,
        }


def _validate_evidence_packet(packet: Any) -> None:
    if not isinstance(packet, dict):
        raise AnswerError("Evidence packet must be an object", "invalid_input")
    for field in ("id", "project_id", "run_id", "competency_question_id", "question"):
        if not isinstance(packet.get(field), str) or not packet[field].strip():
            raise AnswerError(f"Evidence packet field is required: {field}", "missing_field")
    entries = packet.get("entries")
    if not isinstance(entries, list):
        raise AnswerError("Evidence packet entries must be a list", "invalid_input")
    entry_ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise AnswerError("Evidence packet entries must be objects", "invalid_input")
        if not isinstance(entry.get("id"), str) or not entry["id"].strip():
            raise AnswerError("Evidence packet entry ID is required", "missing_field")
        if not isinstance(entry.get("kind"), str) or not entry["kind"].strip():
            raise AnswerError("Evidence packet entry kind is required", "missing_field")
        entry_ids.append(entry["id"])
    if len(entry_ids) != len(set(entry_ids)):
        raise AnswerError("Evidence packet entry IDs must be unique", "invalid_input")


def _build_prompt(packet: dict[str, Any], requested_claim: str | None) -> str:
    claim = requested_claim or packet["question"]
    evidence = json.dumps(packet["entries"], sort_keys=True, separators=(",", ":"))
    return (
        "Return only relevant financial_fact rows. Prefix the output with "
        f"{_ROW_PREFIX!r}. Each line must contain the complete data object as JSON "
        "with keys sorted and standard spaces after separators, followed by a space "
        "and [evidence:<entry-id>]. If the evidence is insufficient, say so.\n"
        f"Question: {claim}\nEvidence: {evidence}"
    )


def _unverified(reason: str, claims: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {
        "status": "insufficiently_supported",
        "answer": "Insufficient evidence: the answer could not be verified.",
        "citations": [],
        "verification": {"policy": _CLAIM_POLICY, "reason": reason, "claims": claims or []},
    }


def _verify_rows(output: str, packet: dict[str, Any]) -> dict[str, Any]:
    if not output.startswith(_ROW_PREFIX):
        return _unverified("unsupported_output_format")
    eligible = {
        _render_row(entry): entry["id"]
        for entry in packet["entries"]
        if entry["kind"] == "financial_fact" and isinstance(entry.get("data"), dict)
    }
    claims = []
    citations = []
    for line in output.removeprefix(_ROW_PREFIX).split("\n"):
        entry_id = eligible.get(line)
        if entry_id is None:
            claims.append({"status": "unverified", "reason": "row_does_not_match_evidence"})
        else:
            claims.append({"status": "verified", "kind": "financial_fact", "entry_id": entry_id})
            citations.append(entry_id)
    if len(citations) != len(claims):
        return _unverified("unverified_claims", claims)
    return {
        "status": "grounded",
        "answer": output,
        "citations": citations,
        "verification": {"policy": _CLAIM_POLICY, "claims": claims},
    }
