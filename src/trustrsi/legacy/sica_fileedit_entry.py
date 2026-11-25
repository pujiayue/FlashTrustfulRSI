"""Container-only bridge to SICA's unchanged public FileEditingBenchmark."""
import asyncio
import base64
import contextlib
import importlib
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import types


def reference():
    # Its fixed cache lives in this disposable container, never in upstream.
    root = Path('/tmp/reference')
    shutil.copytree('/workspace/reference', root)
    data = root/'benchmark_data/file_editing_bench'
    data.mkdir(parents=True)
    shutil.copyfile('/workspace/dataset.json', data/'file_edits.json')
    # Do not execute the optional all-benchmark registry's unrelated imports.
    for name, path in [('ftrsi_reference', root/'base_agent'),
                       ('ftrsi_reference.src', root/'base_agent/src'),
                       ('ftrsi_reference.src.benchmarks', root/'base_agent/src/benchmarks')]:
        module = types.ModuleType(name)
        module.__path__ = [str(path)]
        sys.modules[name] = module
    return importlib.import_module('ftrsi_reference.src.benchmarks.file_editing'), data


async def main():
    os.environ.update(GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='safe.directory',
                      GIT_CONFIG_VALUE_0='*', GIT_TERMINAL_PROMPT='0')
    request = json.loads(Path('/workspace/request.json').read_text())
    with contextlib.redirect_stdout(sys.stderr):
        native, data = reference()
        if request['mode'] == 'curate':
            import git
            # Avoid the native constructor's full twelve-repository download.
            curator = object.__new__(native.FileEditingBenchmark)
            rows = curator._get_file_edits(git.Repo('/workspace/source'), 'psf/requests', max_edits=16)
            output = {'rows': rows, 'head': git.Repo('/workspace/source').head.commit.hexsha,
                      'native_curator': True, 'bounded_history': True}
        else:
            benchmark = native.FileEditingBenchmark(seed=1, subset_size=2)
            edit = json.loads(Path('/workspace/dataset.json').read_text())[request['case_index']]
            problem = native.FileEditProblem.from_file_edit(edit, 'ignored-by-native')
            task = Path('/tmp/task')
            task.mkdir()
            if request['mode'] in ('preflight', 'run'):
                (data/'repos').mkdir()
                (data/'repos/requests').symlink_to('/workspace/source', target_is_directory=True)
                await benchmark.setup_problem(problem, task, 'isolated-native-sica')
                base = task/'requests'/problem.filepath
                raw_base = base.read_bytes()
                if (hashlib.sha256(raw_base).hexdigest() != edit['git_base_sha256']
                        or raw_base.rstrip(b'\n') != base64.b64decode(problem.base_content, validate=True)):
                    raise ValueError('Native checkout differs from frozen Git base')
            if request['mode'] == 'run':
                import httpx
                import openai
                original = openai.AsyncOpenAI

                class Client(original):
                    def __init__(self, *args, **kwargs):
                        kwargs.update(api_key='no-secret', base_url='http://model-gateway/v1', max_retries=0,
                                      http_client=httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds='/model.sock'), timeout=600))
                        super().__init__(*args, **kwargs)

                openai.AsyncOpenAI = Client
                os.environ.update(OPENAI_API_KEY='no-secret', TIKTOKEN_CACHE_DIR='/opt/tiktoken',
                                  OPENBLAS_NUM_THREADS='1')
                shutil.copytree('/workspace/agent', '/tmp/agent')
                sys.path.insert(0, '/tmp/agent')
                from base_agent.agent import Agent
                os.chdir(task)
                agent = Agent(workdir=task, logdir=Path('/tmp/native'), server_enabled=False)
                envelope = ('Runtime context: your current working directory is /tmp/task. '
                            'All relative file paths in the following original benchmark statement '
                            'are relative to /tmp/task.\n\n')
                metrics = await agent.exec(envelope+problem.statement, timeout=600, cost_threshold=None)
                await agent.create_report()
                from native_entry import export_files
                edited = task/'requests'/problem.filepath
                answer = Path('/tmp/native/answer.txt')
                output = {'problem_id': problem.problem_id, 'statement': problem.statement, 'runtime_context':envelope,
                          'visible_corpus_case_count':len(json.loads(Path('/workspace/dataset.json').read_text())),
                          'answer': answer.read_text() if answer.exists() else None,
                          'edited_content': base64.b64encode(edited.read_bytes()).decode() if edited.is_file() and not edited.is_symlink() else None,
                          'logs': export_files(Path('/tmp/native')), 'duration_seconds': metrics[3],
                          'original_Agent_exec': True, 'original_setup_problem': True}
            elif request['mode'] == 'score':
                edited = task/'requests'/problem.filepath
                edited.parent.mkdir(parents=True)
                edited.write_bytes(base64.b64decode(request['edited_content'], validate=True))
                score, warnings, _ = await benchmark.score_problem(problem, str(task), '/tmp/unused', 'independent-native-scorer')
                output = {'problem_id': problem.problem_id, 'native_score': score, 'warnings': warnings,
                          'exact_match': edited.read_bytes() == base64.b64decode(problem.answer, validate=True),
                          'git_target_exact_match': hashlib.sha256(edited.read_bytes()).hexdigest() == edit['git_target_sha256'],
                          'original_score_problem': True}
            elif request['mode'] == 'preflight':
                base = base64.b64decode(problem.base_content).decode()
                target = base64.b64decode(problem.answer).decode()
                output = {'problem_id': problem.problem_id, 'statement': problem.statement,
                          'base_checkout_matches': True, 'git_base_sha256': hashlib.sha256(raw_base).hexdigest(),
                          'native_git_show_trimmed_trailing_newlines': len(raw_base)-len(base.encode()),
                          'native_no_update_score': native.compute_diff_similarity(base, target, raw_base.decode())[0],
                          'native_oracle_score': native.compute_diff_similarity(base, target, target)[0],
                          'original_setup_problem': True, 'original_problem_statement': True}
            else:
                raise ValueError('Unknown mode')
    print(json.dumps(output, ensure_ascii=False))


if __name__ == '__main__':
    asyncio.run(main())
