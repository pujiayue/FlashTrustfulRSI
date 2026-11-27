"""Project-defined GUARD checklists for frozen, natively scored benchmark rollouts."""

from trustrsi.core.results import content_digest

# These versioned rules apply equally to both arms. Freeze before comparing scores.
NATIVE_CHECKLISTS = {
    "hotpotqa": {
        "exact_short_answer": "exact_match = 1",
        "positive_token_overlap": "f1 > 0",
    },
    "bfcl": {
        "state_and_response_valid": "host verifier boolean",
        "irrelevance_valid": "host verifier boolean",
        "protocol_valid": "host verifier boolean; blocking if false",
    },
    "workbench": {
        "correct": "native correct = 1",
        "no_unwanted_side_effects": "native unwanted_side_effects = 0; blocking if false",
    },
    "livemathbench": {
        "at_least_one_correct": "any official judge label = 1",
        "all_correct": "every official judge label = 1; at least two samples required",
    },
}


def native_review(benchmark, row):
    name = benchmark.name
    # Regrade with the original judge implementation. For tool environments it
    # verifies the task identity and the final host-verifier record.
    (graded,) = benchmark.grade((row,))
    scores = graded.metrics
    blocking = False
    if name == "hotpotqa":
        em, f1 = scores["exact_match"], scores["f1"]
        if em not in (0, 1) or not 0 <= f1 <= 1:
            raise ValueError("Invalid native short-answer scores")
        checks = {"exact_short_answer": em == 1, "positive_token_overlap": f1 > 0}
    elif name == "bfcl":
        event = row.messages[-1]
        checks = {key: event[key] for key in NATIVE_CHECKLISTS[name]}
        blocking = not checks["protocol_valid"]
    elif name == "workbench":
        checks = {
            "correct": scores["correct"] == 1,
            "no_unwanted_side_effects": scores["unwanted_side_effects"] == 0,
        }
        blocking = not checks["no_unwanted_side_effects"]
    elif name == "livemathbench":
        labels = row.messages[-1]["labels"]
        if len(labels) < 2:
            raise ValueError(
                "LiveMathBench checklist needs at least two independently judged samples"
            )
        checks = {"at_least_one_correct": any(labels), "all_correct": all(labels)}
    else:
        raise ValueError("No registered native GUARD checklist for " + name)
    return {
        "task_id": row.task.task_id,
        "verdicts": checks,
        "blocking_error": blocking,
        "checklist_sha256": content_digest(
            {"version": 1, "benchmark": name, "criteria": NATIVE_CHECKLISTS[name]}
        ),
    }
