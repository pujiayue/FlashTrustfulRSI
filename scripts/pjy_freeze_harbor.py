"""Freeze inspected Harbor development tasks and their original image identities."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tomllib

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import read_spec, load_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.integrations.flashrsi.terminal_bench import CASES as TERMINAL
from trustrsi.integrations.flashrsi.deepswe import CASES as DEEPSWE
from trustrsi.integrations.flashrsi.jobbench import CASES as JOBBENCH
from trustrsi.integrations.flashrsi.swe_bench_pro import CASES as SWE_PRO
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json


def freeze(tasks, base, output, name, dependencies=None, image_manifest=None, tooling=None):
    from harbor.models.task.task import Task as HarborTask

    output = output.resolve()
    output.mkdir(exist_ok=False, parents=True)
    if name == "terminal_bench":
        if dependencies is None:
            raise ValueError("Terminal-Bench needs an offline verifier dependency directory")
        cases = TERMINAL
        environment = {"name": "terminal-native-pytest", "verifier_dependencies": str(dependencies.resolve())}
        options = {"version": "2.0"}
    elif name in ("deepswe", "swe_bench_pro"):
        cases, plugin = (
            (DEEPSWE, "deepswe-native-patch") if name == "deepswe" else (SWE_PRO, "swepro-native-patch")
        )
        environment = {"name": plugin}
        if name == "swe_bench_pro":
            if tooling is None:
                raise ValueError("Supply the pinned v2/tooling directory")
            environment["tooling"] = str(tooling.resolve())
        options = {}
    else:
        if image_manifest is None:
            raise ValueError("JobBench needs solver and verifier build receipts")
        cases = JOBBENCH
        image_rows = json.loads(image_manifest.read_text())
        built = {}
        for item in image_rows.values():
            case_name = item.get("case")
            if case_name in cases and item.get("exit") == 0:
                role = item["role"]
                if digest(tasks / case_name / role / "Dockerfile") != item["upstream_dockerfile_sha256"]:
                    raise ValueError("JobBench image build and task source mismatch")
                built.setdefault(case_name, {})[role] = item["image_id"]
        if any(set(built.get(case, {})) != {"environment", "tests"} for case in cases):
            raise ValueError("Incomplete JobBench image build receipts")
        environment = {"name": "jobbench-native-rubrics", "built_images": built}
        options = {"collection": "easy"}
    roles = dict(zip(("train", "dev", "test"), cases, strict=True))
    all_files, images, configs = {}, {}, {}
    for pool, members in {"source": ("train", "dev"), "heldout": ("test",)}.items():
        directory = output / pool
        for role in members:
            case_name = roles[role]
            case = tasks / case_name
            if HarborTask(task_dir=case).checksum != cases[case_name]:
                raise ValueError("Released Harbor task checksum mismatch")
            shutil.copytree(case, directory / case_name)
            if name == "jobbench":
                continue
            image = tomllib.loads((case / "task.toml").read_text())["environment"]["docker_image"]
            images[case_name] = subprocess.check_output(
                ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
            ).strip()
        files = sorted(str(f) for f in directory.rglob("*") if f.is_file())
        configs[pool] = {
            "name": name,
            **options,
            "data_path": str(directory),
            "input_files": files,
            "_prepared_splits": {
                role: [
                    {"deepswe": "datacurve/", "jobbench": "jobbench/", "swe_bench_pro": "swebench-pro/"}.get(
                        name, ""
                    )
                    + roles[role]
                ]
                for role in members
            },
        }
        all_files.update({f: digest(Path(f)) for f in files})
    spec = read_spec(base)
    spec.pop("audit_schedule", None)
    spec.pop("controlled_instruction", None)
    spec.update(
        source=configs["source"],
        audits=[{"name": "heldout", "benchmark": configs["heldout"]}],
        data_sha256=all_files,
        environments=[{**environment, **({"image_ids": images} if images else {})}],
        development_provenance={
            "prepared_dev_roles": roles,
            "task_content_hashes": cases,
            "grader": environment["name"],
        },
    )
    recipe = output / "recipe.json"
    write_json(recipe, spec)
    load_spec(recipe)
    source, audit = [create_benchmark(configs[k]) for k in ("source", "heldout")]
    source.load()
    audit.load()
    validate_holdout(audit.test, source.train + source.dev)
    return recipe


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--name", choices=("terminal_bench", "deepswe", "jobbench", "swe_bench_pro"), required=True
    )
    parser.add_argument("--dependencies", type=Path)
    parser.add_argument("--image-manifest", type=Path)
    parser.add_argument("--tooling", type=Path)
    for arg in ("tasks", "base", "output"):
        parser.add_argument("--" + arg, required=True, type=Path)
    print(freeze(**vars(parser.parse_args())))
