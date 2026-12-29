# Configurable claim evaluation suites

Replay structured lookup and calculation claims offline against recorded
evidence packets. Create packets through the normal question execution workflow
and run the suite against the same metadata store. Each packet retains its
original question, binding version, operation version, and evidence scope.

Run the manifest with the CLI or pass the same object as `suite` to the
`eval.claim_suite` tool with `project_id`.

```bash
kdaf --metadata-store metadata.sqlite3 eval claim-suite PROJECT_ID suite.json > report.json
```

A v1 manifest has `schema_version: 1`, a nonempty `suite_id`, and a nonempty
`cases` array. Each case has a unique `case_id`, the complete recorded `packet`,
a structured `claim` (see [question bindings](question-bindings.md)), and
an independently authored `expected` object.

| Expected field | Values |
| --- | --- |
| `verdict` (required) | `supported`, `contradicted`, or `insufficient` |
| `reason` | Exact verification reason when the diagnostic matters |
| `arithmetic` | `match`, `mismatch`, or `unscored` |
| `citation_eligible` | Boolean for direct lookup cases |

A case passes when the verdict, grounding status, and each supplied diagnostic
match. The report contains overall counts and separate lookup and calculation
counts. False accepts use scored unsupported cases as the denominator. False
rejects use scored supported cases. Correct abstentions use scored insufficient
cases. Invalid cases and blocked evidence are reported separately and excluded
from those denominators. A successful CLI invocation means a report was produced.
Check the report's failed, blocked, and error counts when gating on results.

The suite returns JSON and links evaluated cases to the existing answer audit
events. This version replays supplied packets. Live evidence generation and
persistent suite registration are follow-up work.

The public synthetic regression runs independent regional and program-cost
suites with supported, contradicted, insufficient, and scope-bound claims.

```bash
python -m pytest -q tests/test_question_execution.py \
  -k 'direct_lookup_checks_cited_reporting_scope or calculation_distinguishes_scope'
```
