"""Real frozen Agent + local scripted provider. These do not measure model quality."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time

import pytest
from pptx import Presentation
from pptx.util import Inches

from ppt_optimizer.common import ROOT, files, identifier, snapshot_runtime, write
from ppt_optimizer.config import AGENT_RUNTIME, document_path, load_config
from ppt_optimizer.runner import Search, export, finalize, invoke, run_holdout


def call(name, arguments, number):
    return {'type': 'function', 'id': 'fixture-' + str(number),
            'function': {'name': name, 'arguments': json.dumps(arguments)}}


@pytest.fixture
def provider():
    captured = {'model_calls': 0, 'image_calls': 0, 'proposal_requests': [], 'first_user_messages': []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if value['model'] == 'fixture-proposer':
                captured['proposal_requests'].append(value)
                proposal = {'hypothesis': 'Synthetic native adapter fixture only', 'edits': [{
                    'path': 'ppt_agent/skills/ppt-maker/SKILL.md', 'old': 'NATIVE_FIXTURE_BASELINE_RULE',
                    'new': 'NATIVE_FIXTURE_INCLUDE_QUERY'}]}
                message, reason = {'role': 'assistant', 'content': json.dumps(proposal)}, 'stop'
            else:
                captured['model_calls'] += 1
                if value['model'] in ('fixture-failure', 'fixture-timeout'):
                    if value['model'] == 'fixture-timeout':
                        time.sleep(4)
                    try:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b'{"error":{"message":"synthetic fixture outage"}}')
                    except BrokenPipeError:
                        pass
                    return
                messages = value['messages']
                turn = 1 + sum(m['role'] == 'assistant' for m in messages)
                task = next(m['content'] for m in messages if m['role'] == 'user')
                if turn == 1:
                    captured['first_user_messages'].append(task)
                images = sum(p.get('type') == 'image_url' for m in messages if isinstance(m.get('content'), list) for p in m['content'])
                captured['image_calls'] += bool(images)
                if task.startswith('Restyle'):
                    if turn == 1:
                        calls = [call('configure_edit', {'original': 'inputs/original.pptx', 'policy': 'restyle',
                                      'reason': 'Synthetic edit integration fixture'}, turn)]
                    elif turn == 2:
                        calls = [call('import_pptx', {'path': 'inputs/original.pptx', 'output': 'deck'}, turn)]
                    elif turn == 3:
                        calls = [call('shell', {'command': "python3 - <<'PY'\nfrom pathlib import Path\nimport yaml\nfor p in Path('deck/pages').glob('*.page'):\n d=yaml.safe_load(p.read_text());d['background']={'type':'solid','color':'#EAF2FB'}\n p.write_text(yaml.safe_dump(d,allow_unicode=True,sort_keys=False))\nPY"}, turn)]
                    elif turn == 4:
                        calls = [call('render_pptd', {'path': 'deck'}, turn)]
                    elif turn == 5:
                        result = json.loads(next(m['content'] for m in reversed(messages) if m['role'] == 'tool'))
                        assert result['ok'] and result['content_check']['ok'], result
                        calls = [call('view_image', {'path': result['render']['overview']}, turn)]
                    elif turn == 6:
                        assert images
                        calls = [call('record_review', {'pptx': 'renders/pptd/deck.pptx', 'pages': [1, 2], 'mode': 'overview',
                                 'verdict': 'pass', 'findings': 'Synthetic overview integration fixture'}, 'review'),
                                 call('deliver', {'pptx': 'renders/pptd/deck.pptx', 'sources': ['deck'],
                                 'summary': 'Synthetic edit fixture', 'limitations': []}, 'delivery')]
                    else:
                        raise AssertionError('Unexpected edit turn')
                elif task.startswith('Local edit') and turn == 1:
                    source = ("from pptx import Presentation\np=Presentation('inputs/original.pptx')\n"
                              "p.slides[1].shapes[0].text='Updated local page 42'\np.save('result.pptx')\n")
                    calls = [call('write_file', {'path': 'make.py', 'content': source}, turn)]
                elif task.startswith('Local edit') and turn == 2:
                    calls = [call('shell', {'command': 'python3 make.py'}, turn)]
                elif task.startswith('Local edit') and turn == 3:
                    calls = [call('render_pptx', {'path': 'result.pptx'}, turn)]
                elif task.startswith('Local edit') and turn == 4:
                    result = json.loads(next(m['content'] for m in reversed(messages) if m['role'] == 'tool'))
                    assert result['ok'], result
                    calls = [call('view_image', {'path': result['pages'][1]['path']}, turn)]
                elif task.startswith('Local edit') and turn == 5:
                    assert images
                    calls = [call('record_review', {'pptx': 'result.pptx', 'pages': [2], 'verdict': 'pass',
                             'findings': 'Synthetic local edit fixture'}, 'review'),
                             call('deliver', {'pptx': 'result.pptx', 'sources': ['make.py'],
                             'summary': 'Only page 2 edited', 'limitations': []}, 'delivery')]
                elif turn == 1:
                    calls = [call('read_skill', {'name': 'ppt-maker'}, turn)]
                elif turn == 2:
                    fixed = any(m['role'] == 'tool' and 'NATIVE_FIXTURE_INCLUDE_QUERY' in str(m.get('content')) for m in messages)
                    title = task.split()[1] if fixed else 'Synthetic baseline'
                    source = ("from pptx import Presentation\nfrom pptx.util import Inches\np=Presentation()\n"
                              f"for title in [{title!r}, 'Evidence 42']:\n"
                              " s=p.slides.add_slide(p.slide_layouts[6])\n"
                              " s.shapes.add_textbox(Inches(1),Inches(1),Inches(6),Inches(1)).text=title\n"
                              " s.notes_slide.notes_text_frame.text='Fixture speaker notes 42'\n"
                              "p.save('result.pptx')\n")
                    calls = [call('write_file', {'path': 'make.py', 'content': source}, turn)]
                elif turn == 3:
                    calls = [call('shell', {'command': "python3 -c \"import ppt_agent;print(ppt_agent.__file__)\" && python3 make.py"}, turn)]
                elif turn == 4:
                    calls = [call('render_pptx', {'path': 'result.pptx'}, turn)]
                elif turn == 5:
                    if value['model'] == 'fixture-no-vision':
                        calls = [call('deliver', {'pptx': 'result.pptx', 'sources': ['make.py'],
                                 'summary': 'Explicitly degraded fixture', 'limitations': ['No self visual review']}, 'delivery')]
                    else:
                        result = json.loads(next(m['content'] for m in reversed(messages) if m['role'] == 'tool'))
                        assert result['ok'], result
                        calls = [call('view_image', {'path': item['path']}, f'image-{item["page"]}') for item in result['pages']]
                elif turn == 6:
                    assert images
                    calls = [call('record_review', {'pptx': 'result.pptx', 'pages': [1, 2], 'verdict': 'pass',
                             'findings': 'Synthetic full-page integration fixture'}, 'review'),
                             call('deliver', {'pptx': 'result.pptx', 'sources': ['make.py'],
                             'summary': 'Synthetic native fixture', 'limitations': []}, 'delivery')]
                else:
                    raise AssertionError('Unexpected create turn')
                message, reason = {'role': 'assistant', 'content': '', 'tool_calls': calls}, 'tool_calls'
            data = json.dumps({'choices': [{'message': message, 'finish_reason': reason}],
                               'usage': {'prompt_tokens': 100, 'completion_tokens': 50, 'total_tokens': 150}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/v1', captured
    finally:
        server.shutdown()
        server.server_close()


def frozen_source(destination):
    source = ROOT.parent
    before = files(source / 'ppt_agent')
    snapshot_runtime(source, destination, 'ppt_agent')
    skill = destination / 'ppt_agent/skills/ppt-maker/SKILL.md'
    skill.write_text(skill.read_text() + '\nNATIVE_FIXTURE_BASELINE_RULE\n')
    assert files(source / 'ppt_agent') == before
    assert not (destination / '.env').exists()
    return before


def config_fixture(root, endpoint):
    generator = root / 'generator'
    frozen_source(generator)
    tasks = {}
    for split, keyword in [('development', 'DEV_ALPHA_2026'), ('validation', 'VAL_UNSEEN_ZETA2026'), ('test', 'HOLDOUT_OMEGA_2026')]:
        case = root / (split + '.json')
        write(case, {'schema_version': 1, 'id': 'native-' + split, 'query': 'Create ' + keyword,
            'scenario': 'synthetic-native-integration', 'split': split,
            'constraints': {'min_pages': 2, 'max_pages': 2, 'producer_review_policy': 'full_page'},
            'criteria': [{'id': 'required', 'dimension': 'task_coverage', 'method': 'contains', 'critical': True,
                         'expected': [keyword], 'description': 'Synthetic required text'}]})
        tasks[split] = {'case': str(case), 'group_id': 'fixture-' + split, 'mode': 'create'}
    config = root / 'config.json'
    write(config, {'schema_version': 1, 'producer': 'ppt_agent', 'backend': 'production',
        'generator_root': str(generator), 'evaluator_root': str(ROOT),
        'allowed_documents': ['ppt_agent/skills/ppt-maker/SKILL.md'],
        'generation': {'env': {'LLM_BASE_URL': endpoint, 'LLM_MODEL': 'fixture-agent'},
                       'api_key_env': 'NATIVE_FIXTURE_KEY', 'runtime': {**AGENT_RUNTIME, 'max_seconds': 60, 'max_turns': 10}},
        'proposer': {'base_url': endpoint, 'model': 'fixture-proposer', 'api_key_env': 'NATIVE_FIXTURE_KEY'},
        'development': [tasks['development']], 'validation': [tasks['validation']], 'render': True,
        'budget': {'iterations': 1, 'repeats': 1, 'max_trials': 10, 'wall_s': 180,
                   'generation_timeout_s': 100, 'evaluation_timeout_s': 30}})
    return config, tasks


def test_native_config_snapshot_and_document_boundaries(tmp_path, provider):
    path, _ = config_fixture(tmp_path, provider[0])
    cfg = load_config(path)
    assert cfg['producer'] == 'ppt_agent' and cfg['generation']['runtime']['max_tokens'] == 32768
    assert document_path('ppt_agent/skills/ppt-maker/references/editing.md', 'ppt_agent')
    for name in ('ppt_agent/agent.py', 'ppt_agent/skills/../../agent.md', 'guide/FOUNDATION.md'):
        with pytest.raises(ValueError):
            document_path(name, 'ppt_agent')
    assert not (tmp_path / 'generator/runs').exists()


def test_native_search_evaluation_feedback_holdout_and_export(provider, monkeypatch):
    endpoint, captured = provider
    monkeypatch.setenv('NATIVE_FIXTURE_KEY', 'local-native-fixture-secret')
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    assets = ROOT / 'artifacts' / identifier('native-fixture-inputs')
    assets.mkdir()
    path, tasks = config_fixture(assets, endpoint)
    search = Search(load_config(path), ROOT / 'artifacts' / identifier('native-fixture-search'))
    state = search.run()
    assert state['status'] == 'search_complete', state
    assert state['champion'] == 'candidate-001', state
    assert len(state['trials']) == 4
    for trial in state['trials']:
        assert trial['generation_status'] == 'normal' and trial['evaluation_status'] == trial['audit_status'] == 'complete'
        report = json.loads(Path(trial['report']).read_text())
        assert report['producer']['review']['covered_pages'] == [1, 2]
        assert report['agent_health']['producer']['model_calls'] == 6
        assert report['cost']['generation_tokens'] == 900
        manifest = json.loads(Path(trial['generation']['producer_result']).read_text())
        assert manifest['quality_status'] == 'not_evaluated' and manifest['skill_reads']
        assert manifest['provenance']['effective_config']['max_tokens'] == 32768
        events = [json.loads(line) for line in Path(trial['generation']['trace']).read_text().splitlines()]
        shell = next(e for e in events if e.get('kind') == 'tool_finished' and e.get('name') == 'shell')
        assert str(Path(trial['directory']) / 'runtime/ppt_agent/__init__.py') in shell['result']['output']
        assert 'local-native-fixture-secret' not in Path(trial['directory'], 'generation/process.log').read_text()
        for path in Path(trial['generation']['producer_workspace']).rglob('*.json*'):
            assert 'local-native-fixture-secret' not in path.read_text()
        from jsonschema import validate
        schema = json.loads((ROOT/'contracts/native-agent-run-result-v1.schema.json').read_text())
        validate(manifest, schema)
    proposals = json.dumps(captured['proposal_requests'])
    assert 'DEV_ALPHA_2026' in proposals and 'VAL_UNSEEN_ZETA2026' not in proposals and 'HOLDOUT_OMEGA_2026' not in proposals
    finalize(search.root)
    suite = assets / 'holdout.json'
    write(suite, {'tasks': [tasks['test']]})
    held = json.loads(run_holdout(search.root, suite).read_text())
    assert held['status'] == 'test_complete', held
    assert held['summary']['task_successes'] == 1
    assert held['baseline_summary']['task_successes'] == 0
    assert held['paired_comparison']['decision'] == 'observed_improvement'
    package = export(search.root)
    assert 'ppt_agent/skills/ppt-maker/SKILL.md' in (package / 'changes.patch').read_text()
    assert captured['image_calls'] > 0


def test_native_validation_can_remain_at_ceiling_without_blocking_development_improvement(provider, monkeypatch):
    monkeypatch.setenv('NATIVE_FIXTURE_KEY', 'local-ceiling-fixture')
    assets = ROOT / 'artifacts' / identifier('native-validation-ceiling')
    assets.mkdir()
    path, tasks = config_fixture(assets, provider[0])
    validation_case = Path(tasks['validation']['case'])
    case = json.loads(validation_case.read_text())
    case['criteria'][0]['expected'] = ['Evidence 42']  # Already satisfied by both baseline and candidate.
    write(validation_case, case)
    search = Search(load_config(path), ROOT / 'artifacts' / identifier('native-ceiling-search'))
    state = search.run()
    assert state['status'] == 'search_complete' and state['champion'] == 'candidate-001', state
    assert state['iterations'][0]['validation']['decision'] == 'no_observed_change'


def test_native_edit_is_independently_audited_with_overview_and_notes(tmp_path, provider):
    endpoint, _ = provider
    runtime = tmp_path / 'runtime'
    frozen_source(runtime)
    original = tmp_path / 'original.pptx'
    deck = Presentation()
    for title in ('Original one', 'Original two'):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text = title
        slide.notes_slide.notes_text_frame.text = 'Preserved source notes'
    deck.save(original)
    work = tmp_path / 'artifacts'
    generated, _ = invoke('generate', {'runtime': str(runtime), 'output': str(work), 'query': 'Restyle in blue',
        'mode': 'edit', 'producer': 'ppt_agent', 'task_id': 'native-edit', 'original': str(original),
        'agent_runtime': {**AGENT_RUNTIME, 'max_seconds': 60, 'max_turns': 10},
        'editing': {'policy': 'restyle', 'target_pages': 2, 'notes_policy': 'preserve'}}, tmp_path / 'process', 90,
        {'LLM_BASE_URL': endpoint, 'LLM_MODEL': 'fixture-agent', 'NO_PROXY': '127.0.0.1'})
    assert generated['status'] == 'normal', generated
    frozen_eval = tmp_path / 'evaluator'
    from ppt_optimizer.common import copy_tree
    copy_tree(ROOT.parent / 'ppt-eval/ppt_eval', frozen_eval / 'ppt_eval')
    case = tmp_path / 'case.json'
    write(case, {'schema_version': 1, 'id': 'native-edit', 'query': 'Restyle in blue', 'scenario': 'synthetic-edit',
        'split': 'development', 'deck': generated['artifact'], 'original': str(original), 'trace': generated['trace'],
        'producer_workspace': generated['producer_workspace'], 'producer_result': generated['producer_result'],
        'editing': {'policy': 'restyle', 'target_pages': 2, 'notes_policy': 'preserve'},
        'constraints': {'min_pages': 2, 'max_pages': 2, 'producer_review_policy': 'overview_first'},
        'criteria': [{'id': 'content', 'dimension': 'task_coverage', 'method': 'contains', 'expected': ['Original one', 'Original two'],
                      'description': 'Synthetic preserved titles', 'critical': True}]})
    config = tmp_path / 'evaluation-config.json'
    write(config, {})
    report, _ = invoke('evaluate', {'runtime': str(frozen_eval), 'case': str(case), 'config': str(config),
                                  'output': str(tmp_path / 'evaluation'), 'render': True}, tmp_path / 'auditor', 30)
    assert report['summary']['decision'] == 'eligible', report
    assert report['producer']['project_roots'] == [str(work / 'deck')]
    assert next(c for c in report['checks'] if c['id'] == 'edit.notes')['verdict'] == 'pass'


def test_native_model_failure_and_hard_timeout_keep_honest_terminal_records(tmp_path, provider):
    endpoint, _ = provider
    runtime = tmp_path / 'runtime'
    frozen_source(runtime)
    for model, timeout in [('fixture-failure', 20), ('fixture-timeout', 1.5)]:
        root = tmp_path / model
        generated, _ = invoke('generate', {'runtime': str(runtime), 'output': str(root / 'artifacts'), 'query': 'Create failure',
            'producer': 'ppt_agent', 'task_id': model, 'mode': 'create',
            'agent_runtime': {**AGENT_RUNTIME, 'max_seconds': 30}}, root / 'process', timeout,
            {'LLM_BASE_URL': endpoint, 'LLM_MODEL': model, 'NO_PROXY': '127.0.0.1'})
        assert generated['status'] == 'error'
        manifest = json.loads((root / 'artifacts/run-result.json').read_text())
        assert manifest['status'] == ('failed' if model == 'fixture-failure' else 'incomplete')
        assert manifest['final_artifact'] is None
        assert manifest['quality_status'] == 'not_evaluated'
        if model == 'fixture-failure':
            assert manifest['usage']['unknown_usage_calls'] == 1 and manifest['usage']['total_tokens'] is None
        else:
            assert manifest['termination_reason'] == 'worker_deadline' and manifest['observer']['timed_out']


def test_explicit_skip_visual_qa_is_degraded_instead_of_normal(tmp_path, provider):
    runtime = tmp_path / 'runtime'
    frozen_source(runtime)
    generated, _ = invoke('generate', {'runtime': str(runtime), 'output': str(tmp_path / 'artifacts'), 'query': 'Create degraded',
        'producer': 'ppt_agent', 'task_id': 'degraded-fixture', 'mode': 'create',
        'agent_runtime': {**AGENT_RUNTIME, 'max_seconds': 30, 'vision': False}}, tmp_path / 'process', 60,
        {'LLM_BASE_URL': provider[0], 'LLM_MODEL': 'fixture-no-vision', 'NO_PROXY': '127.0.0.1'})
    assert generated['status'] == 'degraded'
    manifest = json.loads(Path(generated['producer_result']).read_text())
    assert manifest['status'] == 'degraded' and manifest['delivery']['mode'] == 'degraded'
    assert manifest['final_artifact'] and manifest['quality_status'] == 'not_evaluated'


def test_native_multiple_inputs_and_local_edit_scope_reach_real_agent(tmp_path, provider):
    endpoint, captured = provider
    runtime = tmp_path/'runtime'
    frozen_source(runtime)
    original = tmp_path/'original.pptx'
    ppt = Presentation()
    for title in ('Frozen first page', 'Editable second page'):
        slide = ppt.slides.add_slide(ppt.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text = title
        slide.notes_slide.notes_text_frame.text = 'Keep source notes'
    ppt.save(original)
    source = tmp_path/'material.txt'
    source.write_text('Synthetic source input 42')
    reference = tmp_path/'reference.pptx'
    reference.write_bytes(original.read_bytes())
    generated, _ = invoke('generate', {'runtime': str(runtime), 'output': str(tmp_path/'artifacts'),
        'query': 'Local edit page 2 only', 'mode': 'edit', 'producer': 'ppt_agent', 'task_id': 'scoped-edit',
        'original': str(original), 'source': str(source), 'reference': str(reference), 'changed_pages': [2],
        'agent_runtime': {**AGENT_RUNTIME, 'max_seconds': 60, 'max_turns': 10}}, tmp_path/'process', 90,
        {'LLM_BASE_URL': endpoint, 'LLM_MODEL': 'fixture-agent', 'NO_PROXY': '127.0.0.1'})
    assert generated['status'] == 'normal', generated
    manifest = json.loads(Path(generated['producer_result']).read_text())
    assert {item['role'] for item in manifest['inputs']} == {'source', 'original', 'reference'}
    for item in manifest['inputs']:
        assert (Path(generated['producer_workspace'])/item['path']).exists()
    user = captured['first_user_messages'][-1]
    assert 'inputs/material.txt' in user and 'inputs/reference.pptx' in user and 'Explicit edit scope:' in user
    from ppt_optimizer.common import copy_tree
    evaluator = tmp_path/'evaluator'
    copy_tree(ROOT.parent/'ppt-eval/ppt_eval', evaluator/'ppt_eval')
    case = tmp_path/'case.json'
    write(case, {'schema_version': 1, 'id': 'scoped-edit', 'query': 'Local edit page 2 only', 'scenario': 'local-edit-fixture',
        'split': 'development', 'deck': generated['artifact'], 'original': str(original), 'source': str(source), 'reference': str(reference),
        'trace': generated['trace'], 'producer_result': generated['producer_result'], 'producer_workspace': generated['producer_workspace'],
        'constraints': {'min_pages': 2, 'max_pages': 2, 'changed_pages': [2], 'producer_review_policy': 'full_page'},
        'criteria': [{'id': 'local-change', 'method': 'contains', 'dimension': 'task_coverage', 'pages': [2],
                      'expected': ['Updated local page 42'], 'description': 'Synthetic scoped change', 'critical': True}]})
    config = tmp_path/'config.json'
    write(config, {})
    report, _ = invoke('evaluate', {'runtime': str(evaluator), 'case': str(case), 'config': str(config),
        'output': str(tmp_path/'evaluation'), 'render': True}, tmp_path/'auditor', 30)
    assert report['summary']['decision'] == 'eligible', report
    assert next(c for c in report['checks'] if c['id'] == 'delivery.keep_pages')['verdict'] == 'pass'
    assert report['producer']['review']['required_pages'] == [2]
