"""Native SpreadsheetBench2 task and verifier, with a bounded workbook editor."""

import asyncio
import json
import shutil
from dataclasses import replace
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import PluginSpec
from trustrsi.core.results import content_digest
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.store import ArtifactStore
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools
from trustrsi.legacy.sandbox import DockerSandbox
from trustrsi.provider import write_json


class WorkbookTools(ToolOverlay):
    MAX_OPERATIONS = 48
    system_prompt = ('Work on the provided Excel workbook. Start with workbook_scan_errors to locate '
                     'visible formula errors, then use workbook_sheets and workbook_read for nearby '
                     'context. Each read allows up to 480 cells. After focused inspection, correct '
                     'the issues you can support. Reads and edits share 48 operations. Make a first supported '
                     'edit while you still have time to check it, and reserve four operations for corrections. '
                     'Preserve unrelated cells. Use workbook_edit '
                     'to make corrections and workbook_submit to submit your best completed workbook '
                     'before replying. A textual solution does not deliver a workbook.')
    claude_mcp = True
    claude_prompt = system_prompt + ' Use the task MCP tools directly.'

    def __init__(self, workbook, output, identity):
        from openpyxl import load_workbook

        self.workbook = load_workbook(workbook)
        cached = load_workbook(workbook, read_only=True, data_only=True, keep_links=False)
        self.original_errors = {}
        try:
            for tab in cached.worksheets:
                live = self.workbook[tab.title]
                rows = min(tab.max_row if tab.max_row is not None else live.max_row, 10000)
                columns = min(tab.max_column if tab.max_column is not None else live.max_column, 512)
                self.original_errors[tab.title] = [
                    {'cell': cell.coordinate, 'cached_error': cell.value}
                    for row in tab.iter_rows(max_row=rows, max_col=columns)
                    for cell in row if cell.data_type == 'e']
        finally:
            cached.close()
        self.output = output
        self.identity = identity
        self.records = []
        self.submitted = False
        self.edited = False
        sheet = {'type': 'string'}
        cell_range = {key: {'type': 'integer'} for key in
                      ('first_row', 'last_row', 'first_col', 'last_col')}
        operations = {
            'workbook_sheets': ('List worksheet names and used ranges.', {}),
            'workbook_scan_errors': ('List the first 40 cached errors from the original workbook '
                                     'and show the current cell formulas when present.', {}),
            'workbook_read': ('Read a rectangle of up to 480 cells, including formulas.',
                              {'sheet': sheet, **cell_range}),
            'workbook_edit': ('Write values or formulas to up to 32 selected cells.',
                              {'sheet': sheet, 'edits': {'type': 'array', 'items': {
                                  'type': 'object', 'properties': {'cell': {'type': 'string'},
                                      'value': {'type': ['string', 'number', 'boolean', 'null']}},
                                  'required': ['cell', 'value'], 'additionalProperties': False}}}),
            'workbook_submit': ('Save the edited workbook as the final submission.', {}),
        }
        self.schemas = {name: {'name': name, 'description': description, 'parameters': {
            'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}} for name, (description, properties) in operations.items()}
        self.claude_schemas = self.schemas

    def submit(self):
        self.workbook.save(self.output)
        if self.output.stat().st_size > 8 * 1024**2:
            raise ValueError('Submission exceeds 8 MiB')
        self.submitted = True
        return {'submitted': True, 'sha256': digest(self.output)}

    def call(self, body):
        from openpyxl.cell import Cell, MergedCell
        from openpyxl.utils.cell import column_index_from_string, coordinate_from_string
        from openpyxl.utils.exceptions import CellCoordinatesException, IllegalCharacterError

        name, args = body['name'], body['arguments']
        if len(self.records) >= self.MAX_OPERATIONS and name != 'workbook_submit':
            return {'error': 'Workbook RPC limit reached'}
        try:
            if name not in self.schemas or set(args) != set(self.schemas[name]['parameters']['required']):
                raise ValueError('Invalid workbook tool arguments')
            if self.submitted:
                raise ValueError('Workbook has already been submitted')
            if name == 'workbook_sheets':
                result = {'sheets': [{'name': tab.title, 'rows': tab.max_row, 'columns': tab.max_column}
                                     for tab in self.workbook.worksheets]}
            elif name == 'workbook_scan_errors':
                errors = [{'sheet': sheet, **entry} for sheet, rows in self.original_errors.items()
                          for entry in rows]
                for entry in errors[:40]:
                    cell = self.workbook[entry['sheet']][entry['cell']]
                    entry['current_value'] = str(cell.value)[:500]
                result = {'original_errors': errors[:40], 'total_original_errors': len(errors)}
            elif name == 'workbook_submit':
                result = self.submit()
            else:
                tab = self.workbook[args['sheet']]
                if name == 'workbook_read':
                    row, end, column, last = (args[k] for k in
                        ('first_row', 'last_row', 'first_col', 'last_col'))
                    if (any(type(x) is not int for x in (row, end, column, last))
                            or not 1 <= row <= end <= 10000 or not 1 <= column <= last <= 512
                            or (end - row + 1) * (last - column + 1) > 480):
                        raise ValueError('Specify at most 480 cells; use a narrower rectangle')
                    result = {'cells': {c.coordinate: str(c.value)[:160] for line in
                        tab.iter_rows(min_row=row, max_row=end, min_col=column, max_col=last)
                        for c in line if c.value is not None}}
                else:
                    edits = args['edits']
                    if not isinstance(edits, list) or not 1 <= len(edits) <= 32:
                        raise ValueError('One to 32 cell writes are required')
                    cells = []
                    for edit in edits:
                        address, value = edit['cell'], edit['value']
                        col, row = coordinate_from_string(address)
                        column = column_index_from_string(col)
                        if (not 1 <= row <= 10000 or column > 512
                                or type(value) not in (str, int, float, bool, type(None))
                                or type(value) is float and not isfinite(value)
                                or isinstance(value, str) and len(value) > 4000):
                            raise ValueError('Cell or value is outside the bounded editor')
                        # Validate every write before mutating the submitted workbook.
                        cell = Cell(tab, row=row, column=column, value=value)
                        if isinstance(tab[address], MergedCell):
                            raise ValueError('Cannot edit a merged-cell placeholder')
                        cells.append((address, cell.value))
                    for address, value in cells:
                        self.edited |= tab[address].value != value
                        tab[address].value = value
                    result = {'written': [address for address, _ in cells]}
        except (ValueError, KeyError, TypeError, CellCoordinatesException, IllegalCharacterError) as error:
            result = {'error': str(error)}
        remaining = self.MAX_OPERATIONS - len(self.records) - 1
        if name != 'workbook_submit' and remaining <= 12:
            result['remaining_read_or_edit_operations'] = remaining
        self.records.append({'type': 'WorkbookTool', 'name': name, 'arguments': args, 'result': result})
        return result


class _OfficeVerifier(DockerSandbox):
    def command(self, command, **options):
        argv = super().command(command, **options)
        index = argv.index(self.image)
        return argv[:index] + ['--tmpfs=/logs:rw,noexec,nosuid,nodev,mode=1777,size=64m',
                               '--env=HOME=/tmp', '--env=MAX_CONCURRENCY=1'] + argv[index:]


class SpreadsheetBench2Environment:
    _DELIVERY_CHECKLIST = {
        'has_workbook': 'The harness delivered the requested workbook.',
        'made_cell_edit': 'A tool changed a cell value during the repair.',
        'tools_without_errors': 'The recorded workbook tool operations returned no errors.',
    }

    def __init__(self, services):
        self.directory = Path(services.directory) / 'environment-spreadsheetbench2'
        assets = (task for bench in services.native_benchmarks if bench.name == 'spreadsheetbench2'
                  for split in (bench.train, bench.dev, bench.test) for task in split)
        self.tasks = {task.task_id: task for task in assets}
        self.task_environments = tuple(sorted({task.env for task in self.tasks.values()}))
        self.verifier = _OfficeVerifier(image=services.config['image'], memory_mib=1536, tmpfs_mib=128)
        self.submit_edits_on_final = services.config.get('submit_edits_on_final', False)
        self.guard_checklist = services.config.get('guard_delivery_checklist', False)
        if type(self.submit_edits_on_final) is not bool or type(self.guard_checklist) is not bool:
            raise ValueError('Workbook handoff and GUARD checklist options must be booleans')
        self.checklist_sha256 = content_digest(self._DELIVERY_CHECKLIST)
        self.sequence = 0

    def _native_files(self, task):
        from harbor.models.task.task import Task

        path = Path(task.env)
        if self.tasks.get(task.task_id) != task or Task(path).checksum != task.metadata['task_checksum']:
            raise ValueError('SpreadsheetBench2 native task files changed after freezing')
        return path

    def prepare(self, tasks):
        for task in tasks:
            path = self._native_files(task)
            if task.metadata.get('category') != 'Debugging' or not (path / 'environment/input.xlsx').is_file():
                raise ValueError('Workbook editor currently supports SpreadsheetBench2 Debugging only')
        self.verifier.run(['sh', '-ec', 'command -v libreoffice; /usr/bin/python3 -c "import uno"; '
                           'python -c "import openpyxl, tqdm"'],
                          name='ftrsi-sheet-preflight', timeout=30)
        return {'status': 'prepared', 'model_calls': 0, 'tasks': len(tasks),
                'image': self.verifier.image, 'submission_mode': 'bounded-workbook-tools',
                'submit_edits_on_final': self.submit_edits_on_final,
                'guard_delivery_checklist': self._DELIVERY_CHECKLIST if self.guard_checklist else None,
                'guard_checklist_sha256': self.checklist_sha256 if self.guard_checklist else None,
                'implementation_sha256': digest(Path(__file__))}

    def _grade(self, path, submission, work):
        shutil.copytree(path / 'tests', work / 'tests')
        if submission is not None:
            shutil.copyfile(submission, work / 'submitted.xlsx')
        for entry in (work, *work.rglob('*')):
            entry.chmod(0o755 if entry.is_dir() else 0o644)
        command = (
            'cp -r /workspace/tests /tmp/tests; chmod -R u+w /tmp/tests; mkdir /logs/artifacts; '
            'if test -f /workspace/submitted.xlsx; then '
            'task=$(python -c \'import json; print(json.load(open("/tmp/tests/record.json"))["row"]["id"])\'); '
            'cp /workspace/submitted.xlsx "/logs/artifacts/${task}_output.xlsx"; fi; '
            'python /tmp/tests/_verify.py >&2; cat /logs/verifier/reward.json'
        )
        result = json.loads(self.verifier.run(['sh', '-ec', command], name='ftrsi-sheet-grade',
                                             workdir=work, timeout=600))
        if (set(result) != {'reward', 'regression_accuracy', 'modification_accuracy'}
                or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in result.values())):
            raise ValueError('Invalid native SpreadsheetBench2 reward receipt')
        return result

    async def run(self, agent, task):
        path = self._native_files(task)
        identity = {'task_id': task.task_id, 'task_checksum': task.metadata['task_checksum'],
                    'submission_mode': 'bounded-workbook-tools'}
        self.sequence += 1
        receipt = self.directory / f'{self.sequence:06d}.json'
        with TemporaryDirectory(prefix='trustrsi-sheet-') as temporary:
            working = Path(temporary)
            tools = WorkbookTools(path / 'environment/input.xlsx', working / 'output.xlsx', identity)
            phase, evidence, stop_reason = 'harness', None, None
            try:
                result = await run_with_tools(
                    agent, task.question.split('\n\nSpreadsheetBench2 task environment:', 1)[0], tools)
                if result.status != 'finished':
                    detail = result.error_message or ''
                    stop_reason = next((cause for cause in ('BudgetExceeded', 'InvocationCallLimit', 'max_turns')
                                        if cause in detail), 'native_harness_error')
                    raise RuntimeError(f'Native harness did not finish the workbook episode ({stop_reason})')
                handoff = 'explicit_tool' if tools.submitted else None
                if not tools.submitted and tools.edited and self.submit_edits_on_final:
                    tools.submit()
                    handoff = 'finished_harness_edits'
                submission = tools.output if tools.submitted else None
                if submission:
                    store = ArtifactStore(self.directory / 'workbooks')
                    evidence = store.put(submission.read_bytes(), media_type=(
                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')).to_dict()
                phase = 'verifier'
                rewards = await asyncio.to_thread(self._grade, path, submission, working / 'verifier')
                event = {'type': 'HarborVerifier', 'task_id': task.task_id,
                         'task_checksum': identity['task_checksum'], 'snapshot_id': agent.snapshot.id,
                         'rewards': rewards, 'submission': evidence, 'submission_handoff': handoff,
                         'verifier_environment_mode': 'separate'}
                review = None
                if self.guard_checklist:
                    review = {'type': 'GuardChecklistReview', 'task_id': task.task_id,
                              'checklist_sha256': self.checklist_sha256, 'blocking_error': False,
                              'verdicts': {'has_workbook': submission is not None,
                                           'made_cell_edit': tools.edited,
                                           'tools_without_errors': all('error' not in item['result']
                                                                       for item in tools.records)}}
                write_json(receipt, {'status': 'completed', 'event': event, 'tools': tools.records,
                                     'guard_review': review})
                messages = (*result.messages, *tools.records)
                # Source traces may enter the optimizer. GUARD stays in the
                # archived receipts and only augments the audit trajectory.
                if review is not None and task.metadata.get('source_split') == 'test':
                    messages = (*messages, review)
                return replace(result, messages=(*messages, event),
                               metrics={**result.metrics, **rewards})
            except Exception as error:
                write_json(receipt, {'status': 'failed', **identity, 'tools': tools.records,
                                     'phase': phase, 'submission': evidence, 'harness_stop': stop_reason,
                                     'error_type': type(error).__name__})
                raise


SPEC = PluginSpec('spreadsheetbench2-native-runtime', 'environment', SpreadsheetBench2Environment,
                  (), ('T1',), ('S4',), ('frozen_task_assets', 'utility_oracle'),
                  scope='Bounded Debugging workbook delivery and isolated original LibreOffice verifier',
                  optional_dependencies=('flashrsi', 'harbor', 'openpyxl'))
