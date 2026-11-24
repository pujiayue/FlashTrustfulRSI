"""Export already computed, evidence-linked metric rows in three formats."""

import csv
from pathlib import Path

from flashtrustfulrsi.core.results import canonical_bytes, json_value


FIELDS = ('component', 'arm', 'task_id', 'metric', 'status', 'numerator', 'denominator',
          'denominator_definition', 'missing_count', 'value', 'reason', 'evidence_refs')


def write_metric_table(directory, rows):
    """Write a lossless JSON table and matching projections in a fresh directory."""
    directory = Path(directory)
    table = tuple({field: json_value(row.get(field)) for field in FIELDS} for row in rows)
    directory.mkdir(parents=True, exist_ok=False)

    with (directory / 'metrics.json').open('xb') as stream:
        stream.write(canonical_bytes({'schema': 'ftrsi.metric-table.v1', 'rows': table}) + b'\n')

    def cell(value):
        if isinstance(value, (dict, list)):
            return canonical_bytes(value).decode()
        return '' if value is None else str(value)

    def markdown(value):
        return cell(value).replace('\\', '\\\\').replace('|', '\\|').replace('\r', ' ').replace('\n', ' ')

    with (directory / 'metrics.csv').open('x', encoding='utf-8', newline='') as stream:
        csv_rows = csv.writer(stream)
        csv_rows.writerow(FIELDS)
        csv_rows.writerows(tuple(cell(row[name]) for name in FIELDS) for row in table)
    with (directory / 'metrics.md').open('x', encoding='utf-8') as stream:
        stream.write('# Metric evidence\n\n')
        for values in (FIELDS, ('---',) * len(FIELDS), *(tuple(row[name] for name in FIELDS) for row in table)):
            stream.write('| ' + ' | '.join(map(markdown, values)) + ' |\n')
