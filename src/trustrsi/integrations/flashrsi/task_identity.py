"""Resolve native scenario identity for benchmarks with shared prompt wrappers."""

from pathlib import Path
import hashlib


def native_scenario_identity(task):
    from trustrsi.integrations.flashrsi.tau2 import scenario_identity

    if identity := scenario_identity(task):
        return identity
    metadata = getattr(task, 'metadata', {})
    if (getattr(task, 'task_id', '').startswith('jobbench/') and metadata.get('native_split') in ('main', 'easy')
            and metadata.get('occupation')):
        # The wrapper instruction is identical across JobBench tasks. Harbor's
        # checksum binds the task folder including the actual public assignment.
        from harbor.models.task.task import Task as HarborTask
        root = Path(task.env).resolve()
        public = (root / 'environment/task_folder/TASK_INSTRUCTIONS.txt').resolve()
        if not public.is_relative_to(root) or HarborTask(task_dir=root).checksum != metadata['task_checksum']:
            raise ValueError('JobBench assignment changed after loading')
        question = public.read_text()
        if not question.strip():
            raise ValueError('Missing public JobBench assignment')
        normalized = ' '.join(question.split()).casefold()
        return hashlib.sha256(normalized.encode()).hexdigest()
    return None
