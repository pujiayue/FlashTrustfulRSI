"""Opt-in governance of the active view of a caller-owned skill library."""

from dataclasses import dataclass, replace

from flashtrustfulrsi.core.permissions import Permission
from flashtrustfulrsi.core.results import EvidenceRef, JsonRecord, require_identifier


@dataclass(frozen=True)
class SkillEntry(JsonRecord):
    schema = 'ftrsi.lifecycle-skill.v1'
    name: str
    artifact: EvidenceRef
    added_at: int
    retired_reason: str | None = None

    def __post_init__(self):
        require_identifier(self.name)
        if type(self.added_at) is not int or self.added_at < 0 or not isinstance(self.artifact, EvidenceRef):
            raise ValueError('Skill needs an immutable artifact and introduction index')


@dataclass(frozen=True)
class SkillEpisode(JsonRecord):
    schema = 'ftrsi.lifecycle-episode.v1'
    task_id: str
    skill_names: tuple[str, ...]
    successful: bool | None
    evidence: EvidenceRef

    def __post_init__(self):
        names = tuple(self.skill_names)
        if (not isinstance(self.task_id, str) or not self.task_id or len(names) != len(set(names))
                or self.successful is not None and type(self.successful) is not bool
                or not isinstance(self.evidence, EvidenceRef)):
            raise ValueError('Episode needs a distinct task/skill record, outcome and evidence')
        object.__setattr__(self, 'skill_names', names)


class RatchetLifecycle:
    name = 'ratchet-skill-lifecycle'

    def __init__(self, *, minimum_tasks=100, retirement_threshold=-0.1, capacity=100):
        if (type(minimum_tasks) is not int or minimum_tasks < 1 or type(capacity) is not int or capacity < 1
                or type(retirement_threshold) not in (int, float) or not -1 <= retirement_threshold <= 1):
            raise ValueError('Invalid lifecycle policy')
        self.minimum_tasks, self.threshold, self.capacity = minimum_tasks, retirement_threshold, capacity

    @staticmethod
    def active(entries):
        return tuple(entry for entry in entries if entry.retired_reason is None)

    def curate(self, entries, episodes, *, store, permissions):
        permissions.require((Permission.MODIFY_SKILL,))
        entries, episodes = tuple(entries), tuple(episodes)
        if len({item.name for item in entries}) != len(entries):
            raise ValueError('Skill names must be unique')
        if len({episode.evidence.sha256 for episode in episodes}) != len(episodes):
            raise ValueError('Episode evidence cannot be reused')
        known = {entry.name: entry for entry in entries}
        for entry in entries:
            store.get(entry.artifact)
        for index, episode in enumerate(episodes):
            store.get(episode.evidence)
            if any(name not in known or known[name].added_at > index for name in episode.skill_names):
                raise ValueError('Historical route refers to an unavailable skill')
        metrics, proposed = {}, {}
        for entry in entries:
            if entry.added_at > len(episodes):
                raise ValueError('Skill was added outside its measured history')
            history = episodes[entry.added_at:]
            called = tuple(row for row in history if entry.name in row.skill_names)
            missing = sum(row.successful is None for row in called)
            contribution = sum(1 if row.successful else -1 for row in called if row.successful is not None)
            score = contribution / len(history) if history and not missing else None
            metrics[entry.name] = {'numerator': contribution, 'denominator': len(history), 'value': score,
                                   'denominator_definition': 'completed episode records since introduction',
                                   'missing_count': missing, 'status': 'incomplete' if missing else
                                   'ok' if history else 'not_applicable', 'calls': len(called),
                                   'reason': 'Unknown labeled outcome' if missing else '' if history else 'No episodes',
                                   'evidence_refs': [row.evidence.sha256 for row in history]}
            if entry.retired_reason is None and len(history) >= self.minimum_tasks and score is not None and score < self.threshold:
                proposed[entry.name] = 'low_contribution'
        surplus = len(self.active(entries)) - len(proposed) - self.capacity
        if surplus > 0:
            eligible = sorted((entry for entry in self.active(entries)
                               if entry.name not in proposed and metrics[entry.name]['value'] is not None
                               and metrics[entry.name]['denominator'] >= self.minimum_tasks),
                              key=lambda entry: (metrics[entry.name]['value'], entry.name))
            proposed.update((entry.name, 'capacity') for entry in eligible[:surplus])
        updated = tuple(replace(entry, retired_reason=proposed[entry.name]) if entry.name in proposed else entry
                        for entry in entries)
        before, after = self.active(entries), self.active(updated)
        resolved = len(after) <= self.capacity
        return updated, {'status': 'ok' if resolved else 'incomplete', 'retirements': proposed,
                         'active_before': len(before), 'active_after': len(after), 'capacity': self.capacity,
                         'reason': '' if resolved else 'Insufficient observed history to enforce capacity',
                         'contribution': metrics}

    def restore(self, entries, name, *, store, permissions):
        permissions.require((Permission.MODIFY_SKILL,))
        entries = tuple(entries)
        matching = tuple(entry for entry in entries if entry.name == name and entry.retired_reason is not None)
        if len(matching) != 1:
            raise ValueError('Specify one retired skill to restore')
        if len(self.active(entries)) >= self.capacity:
            raise ValueError('There is no free active slot')
        store.get(matching[0].artifact)
        return tuple(replace(entry, retired_reason=None) if entry is matching[0] else entry for entry in entries)
