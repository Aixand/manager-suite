# Evaluate and accept work outcomes

Completing a task records a status change. Verification asks whether the result meets
its criteria. Acceptance records a separate decision about that result.

The release notes example records a review, checks one required criterion and accepts
the verified outcome. Expect `verified`.

```python
from work_manager import open_work_manager

with open_work_manager(":memory:") as manager:
    scope = manager.initialize_storage().defaults.workspace_id
    work = manager.create_work_item({"title": "Publish the release notes"})
    work = manager.set_expected_outcome(
        scope, work.id, "Readers can find the changes for this release.", work.version
    )
    criterion = manager.create_acceptance_criterion(
        scope,
        work.id,
        {"title": "Release notes list the shipped changes"},
        work.definition_revision,
    )
    baseline = manager.get_work_definition_baseline(scope, work.id)
    target = {
        "work_item_id": work.id,
        "definition_revision": baseline.definition_revision,
    }
    result = manager.record_work_result(
        {**target, "summary": "Published notes with the release."}
    )
    evidence = manager.register_evidence(
        {
            **target,
            "kind": "review",
            "title": "Release notes review",
            "summary": "Read the notes and confirmed the list of shipped changes.",
            "criterion_ids": [criterion.id],
            "work_result_id": result.id,
        }
    )
    assessment = manager.assess_acceptance_criterion(
        {
            **target,
            "criterion_id": criterion.id,
            "criterion_revision": criterion.criterion_revision,
            "result": "satisfied",
            "rationale": "The review covers the published notes.",
            "evidence_ids": [evidence.id],
            "expected_assessment_id": None,
        }
    )
    outcome = manager.assess_work_outcome(
        {
            **target,
            "result": "achieved",
            "rationale": "The required release-note review passed.",
            "work_result_id": result.id,
            "criterion_assessment_ids": [assessment.id],
            "expected_assessment_id": None,
        }
    )
    manager.accept_work_outcome(
        scope,
        work.id,
        {
            "definition_revision": baseline.definition_revision,
            "expected_acceptance_id": None,
            "outcome_assessment_id": outcome.id,
        },
    )
    print(manager.get_work_verification_status(scope, work.id))
```

## Identify the definition under review

- Work can complete with an empty expected outcome, zero criteria, and no evaluation.
  Expected outcome edits and material criterion changes create a new work definition
  revision. Criteria retain stable IDs through removal and restoration. Changes to a
  criterion's title, description, required classification, or membership in the
  definition increment its material revision. Ordering and metadata use its ordinary
  version.
- `get_work_definition_baseline` returns the immutable definition and exact criterion
  revisions for one work revision. A material edit preserves the previous baseline.
  Results record reported accomplishments and can be explicitly superseded. Registration
  preserves evidence content, its source and recording attribution, and its
  applicability to a baseline, any targeted criteria, and an optional result.

## Assess the evidence

- Evidence can describe support, contradiction, or inconclusive observations. An
  evaluator can use evidence with an unspecified claim as support. Reassociation records
  a reason and a new assertion for a different baseline while retaining the original.
  Withdrawal and invalidation require reasons and make affected evaluations stale. A
  correction can cite the replaced evidence when registering its own record.
- Assessments record an evaluator's conclusion. Supply the latest assessment ID when
  reassessing, or null for the first assessment. Satisfied criteria need applicable
  supporting evidence. Achieved outcomes need current satisfied assessments for every
  required criterion and applicable support. With zero criteria, an outcome can be
  assessed directly using evidence.

## Interpret verification and acceptance

- Verification uses this order of precedence, from highest to lowest. A current required
  failure or not-achieved outcome yields `failed`. An achieved outcome with every
  required criterion currently satisfied yields `verified`. A stale required evaluation
  or stale outcome yields `stale`. A current inconclusive evaluation yields
  `inconclusive`. Other current evaluation yields `partial`. Without applicable or
  relevant stale evaluation, the status is `not_assessed`. Diagnostics preserve
  simultaneous conditions, including optional failures.
- Ordinary acceptance requires current verification. Exceptional acceptance requires a
  reason and preserves the unresolved conditions at decision time. Rejection and
  withdrawal are also explicit and attributed. Changes in applicability can make a prior
  acceptance stale while preserving its original decision and history. Outcome
  evaluation and acceptance leave lifecycle transitions and dependency satisfaction to
  the existing rules.

## Review related work

- `get_work_outcome_context`, `get_verification_context`, and `get_acceptance_context`
  provide current and historical records with page limits. Project summaries include the
  project and its descendants. Collections cover direct members. Child verification
  contributes to counts, while the parent needs its own evidence and assessment. Use
  `get_evidence_invalidation_impact` and `get_verification_change_impact` to review
  affected records and diagnostics.
- Result, evidence, criterion assessment, and outcome assessment batches are atomic and
  accept idempotency keys. Evidence locators and hashes record provenance and integrity
  information. Work Manager derives verification from recorded evaluations and performs
  no external artifact inspection or test execution.
