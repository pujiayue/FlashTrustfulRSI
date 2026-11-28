"""Verify TravelPlanner owner-side conversion and scoring for a saved audit row."""

import json

from trustrsi.evidence.provider_receipts import settled


def travelplanner_witnesses(run, benchmark, *, splits=("test",), auxiliary=None):
    from flashrsi.benchmarks.travelplanner._prompts import CONVERSION_PREFIX
    from .travelplanner import _score, parse_plan

    membership = benchmark.load()
    tasks = {task.task_id: task for split in splits for task in membership[split]}
    environment = run / "environment-travelplanner"
    receipts = {}
    for path in sorted(environment.glob("*.json")):
        record = json.loads(path.read_bytes())
        if record["status"] != "completed" or record["task_id"] not in tasks:
            continue
        response_id = record["response_id"]
        if response_id in receipts:
            raise ValueError("TravelPlanner converter receipt reused")
        receipts[response_id] = path, record
    replies = {
        reply["id"]: (call, request, reply)
        for call, request, reply, *_ in (auxiliary if auxiliary is not None else settled(
            run, "judge", "https://api.deepseek.com/chat/completions"
        ))
    }

    def verify(row, snapshot):
        task = tasks[row["task"]["task_id"]]
        event = row["messages"][-1]
        converter = row["usage"]["benchmark_postprocess"]
        for response_id, (path, receipt) in tuple(receipts.items()):
            call, request, reply = replies[response_id]
            expected_prompt = (
                CONVERSION_PREFIX + "Text:\n" + row["output"] + "\nJSON:\n"
            )
            if (
                receipt["task_id"],
                receipt["snapshot_id"],
                receipt["converter_usage"],
            ) != (task.task_id, snapshot, converter) or request["messages"] != [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": expected_prompt},
            ]:
                continue
            if (
                call != receipt["request_id"]
                or receipt["database_checksum"] != benchmark._database_checksum
            ):
                raise ValueError(
                    "TravelPlanner conversion does not match the native episode"
                )
            plan = parse_plan(reply)
            scores = _score(
                {
                    "database": benchmark.config["database_path"],
                    "database_checksum": benchmark._database_checksum,
                    "row": benchmark._rows_by_id[task.task_id],
                    "plan": plan,
                }
            )
            if (
                event["type"] != "TravelPlannerVerifier"
                or event["snapshot_id"] != snapshot
                or event["plan"] != plan
                or scores != event["metrics"]
                or scores != receipt["metrics"]
                or scores != row["metrics"]
            ):
                raise ValueError("TravelPlanner original score does not reproduce")
            del receipts[response_id]
            return [path], 1, ("benchmark_postprocess",)
        raise ValueError(
            "Missing unique TravelPlanner converter receipt for saved trajectory"
        )

    return verify
