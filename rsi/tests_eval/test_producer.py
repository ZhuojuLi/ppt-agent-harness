"""Protocol fixtures; these are not actual model review evidence."""
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from ppt_eval.common import digest
from ppt_eval.health import inspect_trace
from ppt_eval.producer import inspect_run
from pptx import Presentation
from pptx.util import Inches


def write(path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def native_run(root, *, mode='full_page') -> Any:
    ppt = Presentation()
    for title in ('First', 'Second'):
        slide = ppt.slides.add_slide(ppt.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1)).text = title
    artifact = root / 'result.pptx'
    ppt.save(artifact)
    sha = digest(artifact)
    pages = []
    for number, color in ((1, 'red'), (2, 'blue')):
        image = root / f'renders/{sha}/page-{number}.png'
        image.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (120, 90), color).save(image)
        pages.append({'page': number, 'path': str(image), 'sha256': digest(image)})
    overview = root / f'renders/{sha}/overview.png'
    Image.new('RGB', (240, 90), 'white').save(overview)
    render = {'sha256': sha, 'pages': pages, 'overview': str(overview), 'overview_sha256': digest(overview)}
    delivery = {'status': 'completed', 'pptx': str(artifact), 'sha256': sha, 'page_count': 2, 'sources': []}
    state = {'version': 1, 'status': 'completed', 'delivery': delivery, 'turns': 1,
             'config': {'model': 'protocol-fixture'}, 'usage': [{'total_tokens': 42}],
             'renders': {sha: render}, 'reviews': {sha: {str(p['page']): {
                 'verdict': 'pass', 'mode': mode, 'page_image_sha256': p['sha256']} for p in pages}},
             'seen_images': {p['path']: p['sha256'] for p in pages} if mode == 'full_page' else {str(overview): digest(overview)}}
    trace = root / '.ppt-agent/events.jsonl'
    trace.parent.mkdir()
    events = [
        {'kind': 'model_request_started', 'turn': 1, 'timestamp': '2026-10-20T00:00:00+00:00', 'image_count': 2},
        {'kind': 'model_response', 'turn': 1, 'timestamp': '2026-10-20T00:00:01+00:00', 'duration_seconds': 1, 'usage': {'total_tokens': 42}},
        {'kind': 'tool_started', 'name': 'record_review', 'id': 'review-1', 'timestamp': '2026-10-20T00:00:01+00:00'},
        {'kind': 'tool_finished', 'name': 'record_review', 'id': 'review-1', 'timestamp': '2026-10-20T00:00:02+00:00', 'duration_seconds': 1, 'result': {'ok': True}},
        {'kind': 'session_stopped', 'status': 'completed', 'timestamp': '2026-10-20T00:00:02+00:00'}]
    trace.write_text(''.join(json.dumps(e) + '\n' for e in events))
    write(root / 'delivery.json', delivery)
    write(root / '.ppt-agent/session.json', state)
    case = {'id': 'native-fixture', 'query': 'Protocol fixture', 'trace': str(trace),
            'producer_workspace': str(root), 'constraints': {'require_visual_review': True}}
    return case, artifact, state


def verdict(info, cid) -> Any:
    return next(c['verdict'] for c in info['checks'] if c['id'] == cid)


def test_native_host_evidence_and_health_are_consumed_without_fake_zero(tmp_path) -> None:
    case, artifact, _ = native_run(tmp_path)
    value = inspect_run(case, artifact)
    assert value['status'] == 'collected' and verdict(value, 'delivery.review_evidence') == 'pass'
    assert value['usage']['total_tokens'] == 42
    health = inspect_trace(Path(case['trace']))
    assert health['model_calls'] == 1 and health['tool_calls'] == 1
    assert health['failed_calls'] == 0 and health['duration_unknown_calls'] == 0


def test_overview_only_qualifies_for_explicit_edit_policy(tmp_path) -> None:
    case, artifact, state = native_run(tmp_path, mode='overview')
    assert verdict(inspect_run(case, artifact), 'delivery.review_evidence') == 'unknown'
    original = tmp_path / 'inputs/original.pptx'
    original.parent.mkdir()
    original.write_bytes(artifact.read_bytes())
    case['original'] = str(original)
    case['constraints']['producer_review_policy'] = 'overview_first'
    state['editing'] = {'original': 'inputs/original.pptx', 'sha256': digest(original), 'policy': 'restyle', 'target_pages': 2}
    write(tmp_path / '.ppt-agent/session.json', state)
    assert verdict(inspect_run(case, artifact), 'delivery.review_evidence') == 'pass'
    case['constraints']['producer_review_policy'] = 'full_page'
    assert verdict(inspect_run(case, artifact), 'delivery.review_evidence') == 'unknown'


def test_identical_page_reuse_follows_original_evidence_and_checks_actual_bytes(tmp_path) -> None:
    case, artifact, state = native_run(tmp_path)
    sha = digest(artifact)
    source_sha = 'a' * 64
    current = state['renders'][sha]['pages'][0]
    old_image = tmp_path / 'renders/previous/page-2.png'
    old_image.parent.mkdir()
    old_image.write_bytes(Path(current['path']).read_bytes())
    old = {'page': 2, 'path': str(old_image), 'sha256': current['sha256']}
    state['renders'][source_sha] = {'pages': [old]}
    state['reviews'][source_sha] = {'2': {'verdict': 'pass', 'mode': 'full_page', 'page_image_sha256': old['sha256']}}
    state['reviews'][sha]['1'].update(reused_from=source_sha, reused_from_page=2)
    state['seen_images'].pop(current['path'])
    state['seen_images'][str(old_image)] = old['sha256']
    write(tmp_path / '.ppt-agent/session.json', state)
    assert verdict(inspect_run(case, artifact), 'delivery.review_evidence') == 'pass'
    Image.new('RGB', (120, 90), 'yellow').save(old_image)
    changed = inspect_run(case, artifact)
    assert changed['status'] == 'error' and verdict(changed, 'delivery.producer_integrity') == 'error'


@pytest.mark.parametrize('mutation', ['artifact', 'seen', 'version', 'path', 'trace'])
def test_mismatched_or_missing_evidence_does_not_pass(tmp_path, mutation) -> None:
    case, artifact, state = native_run(tmp_path)
    if mutation == 'artifact':
        state['delivery']['sha256'] = '0' * 64
    elif mutation == 'seen':
        state['seen_images'] = {}
    elif mutation == 'version':
        state['version'] = 99
    elif mutation == 'path':
        state['renders'][digest(artifact)]['pages'][0]['path'] = '/etc/passwd'
    else:
        case['trace'] = str(tmp_path / 'other.jsonl')
    write(tmp_path / '.ppt-agent/session.json', state)
    value = inspect_run(case, artifact)
    if mutation == 'seen':
        assert verdict(value, 'delivery.review_evidence') == 'unknown'
    else:
        assert value['status'] == 'error'


def test_native_unfinished_spans_remain_incomplete_and_check_failure_is_not_process_failure(tmp_path) -> None:
    trace = tmp_path / 'events.jsonl'
    events = [
        {'kind': 'model_request_started', 'turn': 1},
        {'kind': 'tool_started', 'id': 'check', 'name': 'check_pptd'},
        {'kind': 'tool_finished', 'id': 'check', 'name': 'check_pptd', 'duration_seconds': .1,
         'result': {'ok': False, 'errors': 1, 'issues': [{'code': 'missing_color'}]}},
        {'kind': 'tool_started', 'id': 'shell', 'name': 'shell'},
        {'kind': 'tool_finished', 'id': 'shell', 'name': 'shell', 'duration_seconds': .1,
         'result': {'ok': False, 'returncode': 1, 'output': 'error'}}]
    trace.write_text(''.join(json.dumps(e) + '\n' for e in events))
    value = inspect_trace(trace)
    assert value['observed_calls'] == 3
    assert value['statuses']['incomplete'] == 1 and value['failed_calls'] == 1
    assert next(c for c in value['calls'] if c['tool'] == 'check_pptd')['status'] == 'completed'


def test_unknown_normalized_contract_version_is_rejected(tmp_path) -> None:
    case, artifact, _ = native_run(tmp_path)
    manifest = tmp_path / 'run-result.json'
    write(manifest, {'schema_version': 99, 'producer': 'ppt_agent'})
    case['producer_result'] = str(manifest)
    value = inspect_run(case, artifact)
    assert value['status'] == 'error' and 'Unsupported producer' in value['error']


def test_successful_resumed_delivery_keeps_old_unknown_call_without_marking_it_active(tmp_path) -> None:
    case, artifact, state = native_run(tmp_path)
    trace = Path(case['trace'])
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    history = [{'kind': 'model_request_started', 'turn': 0},
               {'kind': 'session_stopped', 'status': 'interrupted'},
               {'kind': 'session_resumed', 'previous_status': 'interrupted'}]
    trace.write_text(''.join(json.dumps(e) + '\n' for e in history + events))
    state['turns'] = 2
    write(tmp_path / '.ppt-agent/session.json', state)
    value = inspect_run(case, artifact)
    assert verdict(value, 'delivery.producer_termination') == 'pass'
    assert value['usage']['unknown_usage_calls'] == 1 and value['usage']['total_tokens'] is None
    health = inspect_trace(trace)
    assert health['model_calls'] == 2 and health['statuses']['incomplete'] == 1
