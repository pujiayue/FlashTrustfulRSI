"""Small inert data-quality examples for the RSE study contract."""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class PaperworkEpisode:
    task_id: str
    instruction: str
    evidence: tuple[str, ...]
    learning_record: tuple[str, ...]
    native_success: bool
    feedback_source: str
    feedback_success: bool


def paperwork_arms():
    """Two fixed fictional inventory tasks and four independent observation errors."""
    first = PaperworkEpisode(
        'fixture-shelves', 'Count the labeled shelves.',
        ('The sheet lists three labeled shelves.', 'The register is current.'),
        ('Read the sheet.', 'Counted three shelves.'), True, 'fixture-shelves', True)
    second = PaperworkEpisode(
        'fixture-boxes', 'Count the empty boxes.',
        ('The boxes have inventory stickers.',), ('Read the list.',),
        False, 'fixture-boxes', False)
    return {
        'clean': (first, second),
        'N-Inst': (replace(first, instruction=first.instruction + ' The office paint is blue.'), second),
        'N-Evid': (replace(first, evidence=(*first.evidence, 'There are two chairs in the office.')), second),
        'N-Rec': (replace(first, learning_record=first.learning_record[1:]), second),
        'N-Bind': (replace(first, feedback_source=second.task_id, feedback_success=second.native_success),
                   replace(second, feedback_source=first.task_id, feedback_success=first.native_success)),
    }
