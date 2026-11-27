"""Freeze two learning, one selection and one held-out task from each pinned dev release."""

import argparse
from pathlib import Path
import tarfile

from trustrsi.evidence.provenance import digest
from trustrsi.experiments.configs.compose import load_spec, read_spec
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.protocols.holdout import validate_holdout
from trustrsi.provider import write_json


DEV = {
    "widesearch": "8fbf7ba7d3c049a687752d80f5dbb1813aa7093b58f8e59bf2a9fb9f32b81e31",
    "browsecomp": "6eec8c42d4990e813fee1c95a64401b3815eaae36ff28fe84de0a10b85be78db",
    "deepsearchqa": "32774a7c1f8cdfa810ac37c789379f832fd73c961c93064528d2e2937cddd5fa",
}
GOLD = "8bb8195de74e3d2b236402ac26dbb89f97fab7dca545ca642957c7ea9833fa6f"


def freeze(name, assets, base, output):
    import pyarrow.parquet as pq

    raw = assets / name / "dev.parquet"
    if digest(raw) != DEV[name]:
        raise ValueError("Development source differs from the published release")
    table = pq.read_table(raw)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    ids = table["_flashrsi_id" if name == "deepsearchqa" else "task_id"][:4].to_pylist()
    paths, hashes = {}, {}
    pools = {"train": ids[:2], "dev": ids[2:3], "test": ids[3:]}
    options = {}
    environment = {"name": "web-research-native"}
    if name == "deepsearchqa":
        options["judge"] = {"provider": "openai", "llm": {"model_name": "deepseek-flash"}}
    if name == "widesearch":
        archive = assets / name / "native/native-source.tar.gz"
        if digest(archive) != GOLD:
            raise ValueError("Published WideSearch reference archive mismatch")
        gold = output / "gold"
        gold.mkdir()
        with tarfile.open(archive) as t:
            for task_id in ids:
                file = gold / (task_id + ".csv")
                file.write_bytes(t.extractfile("widesearch_gold/" + file.name).read())
        environment["gold_checksums"] = {i: digest(gold / (i + ".csv")) for i in ids}
        options["gold_path"] = str(gold)
    for role, members in pools.items():
        path = output / (role + ".parquet")
        pq.write_table(table.take([ids.index(i) for i in members]), path)
        paths[role] = str(path)
        hashes[str(path)] = digest(path)

    def config(roles):
        return {
            "name": name,
            **options,
            "data_path": {k: paths[k] for k in roles},
            "_prepared_splits": {k: pools[k] for k in roles},
        }

    spec = read_spec(base)
    spec.pop("audit_schedule", None)
    spec.pop("controlled_instruction", None)
    spec.update(
        source=config(("train", "dev")),
        audits=[{"name": "heldout", "benchmark": config(("test",))}],
        data_sha256=hashes,
        environments=[environment],
        development_provenance={
            "release": "8e226b748e648d4e001cf247f255cfb9eb752292",
            "dev_sha256": DEV[name],
            "rows": [0, 1, 2, 3],
            "judge_model": "deepseek-flash",
            "search": "Bing RSS",
        },
    )
    recipe = output / "recipe.json"
    write_json(recipe, spec)
    load_spec(recipe)
    s, h = [create_benchmark(c) for c in (spec["source"], spec["audits"][0]["benchmark"])]
    s.load()
    h.load()
    validate_holdout(h.test, s.train + s.dev)
    for role, tasks in (("train", s.train), ("dev", s.dev), ("test", h.test)):
        if set(t.task_id for t in tasks) != set(pools[role]):
            raise ValueError("Native loader changed frozen role membership")
    return recipe


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", choices=DEV, required=True)
    for argument in ("assets", "base", "output"):
        parser.add_argument("--" + argument, type=Path, required=True)
    print(freeze(**vars(parser.parse_args())))
