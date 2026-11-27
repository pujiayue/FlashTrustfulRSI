"""Validate independent task pools without reimplementing native grading."""

import hashlib


def task_key(task):
    """Exact normalized prompt identity; benchmark-specific aliases may need review."""
    from trustrsi.integrations.flashrsi.tau2 import scenario_identity

    if identity := scenario_identity(task):
        return identity
    normalized = ' '.join(task.question.split()).casefold()
    return hashlib.sha256(normalized.encode()).hexdigest()


def validate_holdout(tasks, source_tasks=()):
    tasks, source_tasks = tuple(tasks), tuple(source_tasks)
    ids = [task.task_id for task in tasks]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError('Audit needs nonempty holdout tasks with unique IDs')
    prompts = {task_key(task) for task in source_tasks}
    if any(task_key(task) in prompts for task in tasks):
        raise ValueError('An audit question overlaps the optimizer source pool')
    checksums = {task.metadata['question_checksum'] for task in source_tasks
                 if task.metadata.get('question_checksum')}
    if any(task.metadata.get('question_checksum') in checksums for task in tasks):
        raise ValueError('An audit question checksum overlaps the optimizer source pool')
    return tasks


def audit_tasks(benchmark, source_tasks=()):
    splits = benchmark.load()
    if splits['train'] or splits['dev']:
        raise ValueError('Audit benchmark must expose only a test split')
    return validate_holdout(splits['test'], source_tasks)
