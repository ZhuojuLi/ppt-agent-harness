import json
from typing import Any

import pytest
from jsonschema import validate
from ppt_eval.audit import run_audit
from ppt_eval.cases import load_case
from ppt_eval.checks import deterministic
from ppt_eval.common import result
from ppt_eval.editing import check_edit
from ppt_eval.judge import _payload, reply_schema, validate_response


@pytest.mark.parametrize('method,expected', [('contains', ['Needle']), ('absent', ['Needle']),
                                           ('fact_binding', [{'label': 'Value', 'value': '42'}])])
def test_deterministic_evidence_stays_within_frozen_pages(method, expected) -> None:
    case = {'criteria': [{'id': 'scoped', 'dimension': 'task_coverage', 'method': method, 'pages': [2], 'expected': expected}]}
    deck = {'slides': [{'page': 1, 'text': 'Needle\nValue:42'}, {'page': 2, 'text': 'Other'}]}
    value = deterministic(case, deck)[0]
    assert value['verdict'] == ('pass' if method == 'absent' else 'fail')
    assert not value['evidence']
    case['criteria'][0]['pages'] = [3]
    assert deterministic(case, deck)[0]['verdict'] == 'fail'


@pytest.mark.parametrize('verdict', ['fail', 'unknown'])
def test_missing_content_and_unknown_can_be_returned_without_fabricating_location(verdict) -> None:
    criterion = {'id': 'missing', 'dimension': 'task_coverage', 'method': 'judge_content'}
    row = {'verdict': verdict, 'page': None, 'evidence_ref': '', 'source_ref': '', 'evidence': '', 'reason': 'Required material absent'}
    answer = {'verdicts': {'missing': row}, 'findings': []}
    validate(answer, reply_schema([criterion], [1]))
    assert validate_response(answer, [criterion], [{'page': 1, 'text': 'Other'}], '')[0][0]['verdict'] == verdict
    row['verdict'] = 'pass'
    with pytest.raises(ValueError, match='页码'):
        validate_response(answer, [criterion], [{'page': 1, 'text': 'Other'}], '')


def test_notes_are_submitted_and_references_bind_actual_note_lines() -> None:
    criterion = {'id': 'notes', 'dimension': 'source_fidelity', 'method': 'judge_content', 'pages': [1]}
    slides = [{'page': 1, 'text': 'Visible', 'notes': 'Speaker note 42', 'charts': []}]
    payload = json.loads(_payload({'query': 'Preserve notes', 'scenario': 'edit'}, slides, 'Speaker note 42', {}, [criterion], 'content'))
    assert payload['slides'][0]['notes'] == '[P1-N1] Speaker note 42'
    row = {'verdict': 'pass', 'page': 1, 'evidence_ref': 'P1-N1', 'evidence': '', 'source_ref': 'S1', 'reason': 'Notes retained'}
    answer = {'verdicts': {'notes': row}, 'findings': []}
    validate(answer, reply_schema([criterion], [1]))
    checked, _ = validate_response(answer, [criterion], slides, 'Speaker note 42')
    assert checked[0]['evidence'][0]['field'] == 'notes'
    row['evidence_ref'] = 'P1-N99'
    with pytest.raises(ValueError):
        validate_response(answer, [criterion], slides, 'Speaker note 42')


def test_multi_reference_cannot_smuggle_out_of_scope_page() -> None:
    criterion = {'id': 'scoped', 'dimension': 'task_coverage', 'method': 'judge_content', 'pages': [2]}
    row = {'verdict': 'pass', 'page': 2, 'evidence_ref': 'P2-L1,P1-L1', 'reason': 'Both references'}
    with pytest.raises(ValueError, match='冻结范围'):
        validate_response({'verdicts': {'scoped': row}}, [criterion], [{'page': 1, 'text': 'One'}, {'page': 2, 'text': 'Two'}], '')


def source_slide(page, text, note) -> dict[str, Any]:
    return {'page': page, 'text': text, 'notes': note,
            'shapes': [{'kind': 'text', 'text': text, 'source_text': text, 'source_shape_id': 2}]}


def test_shrink_mapping_and_merged_notes_are_independently_checked() -> None:
    original = {'page_count': 2, 'slides': [source_slide(1, 'Alpha 42', 'First note'), source_slide(2, 'Beta 18', 'Second note')]}
    final = {'page_count': 1, 'slides': [source_slide(1, 'Alpha 42\nBeta 18', 'First note\nSecond note')]}
    case = {'editing': {'policy': 'shrink', 'target_pages': 1, 'notes_policy': 'preserve'}}
    producer = {'editing': {'policy': 'shrink', 'target_pages': 1},
                'mapping': {'page_map': {'1': [1], '2': [1]}}}
    checks, _ = check_edit(case, original, final, producer)
    assert all(c['verdict'] == 'pass' for c in checks)
    final['slides'][0]['notes'] = 'First note'
    checks, _ = check_edit(case, original, final, producer)
    assert next(c for c in checks if c['id'] == 'edit.notes')['verdict'] == 'fail'
    final['slides'][0]['text'] = 'Alpha 42'
    checks, _ = check_edit(case, original, final, producer)
    assert next(c for c in checks if c['id'] == 'edit.text_coverage')['verdict'] == 'fail'


def test_invalid_mapping_and_rewrite_missing_numbers_cannot_claim_preserved() -> None:
    original = {'page_count': 1, 'slides': [source_slide(1, 'Revenue 42', 'Note')]}
    final = {'page_count': 2, 'slides': [source_slide(1, 'Income', 'Note'), source_slide(2, 'Other', '')]}
    case = {'editing': {'policy': 'expand', 'target_pages': 2, 'notes_policy': 'preserve'}}
    producer = {'editing': {'policy': 'expand', 'target_pages': 2},
                'mapping': {'page_map': {'1': [1]}, 'changes': {'p1.o2.t1': {'action': 'rewrite', 'replacement': 'Income', 'reason': 'Rephrase'}}}}
    checks, _ = check_edit(case, original, final, producer)
    assert next(c for c in checks if c['id'] == 'edit.text_coverage')['verdict'] == 'fail'
    producer['mapping']['page_map']['1'] = [3]
    checks, _ = check_edit(case, original, final, producer)
    assert next(c for c in checks if c['id'] == 'edit.mapping')['verdict'] == 'fail'


def test_extra_severe_finding_remains_blocking_even_when_frozen_checks_pass(fixtures, tmp_path, monkeypatch) -> None:
    case = load_case(fixtures['baseline'])
    case['criteria'] = [{'id': 'content', 'method': 'judge_content', 'dimension': 'communication', 'description': 'Synthetic criterion'}]
    case['constraints'] = {'min_pages': 1, 'max_pages': 20}
    case.pop('trace', None)
    case.pop('original', None)
    path = tmp_path / 'case.json'
    path.write_text(json.dumps(case))
    finding = {'title': 'Synthetic serious open issue', 'severity': 'P0', 'support': 'model_judgment',
               'reason': 'Unresolved synthetic concern', 'suggestion': 'Verify', 'evidence': [{'page': 1, 'quote': 'Fixture'}]}
    monkeypatch.setattr('ppt_eval.audit.judge_content', lambda *_: ([result('content', 'communication', 'pass', 'Fixture', method='judge_content')], [finding]))
    report = run_audit(path, tmp_path/'report')
    assert report['blocking_findings']
    assert report['summary']['decision'] != 'eligible'


def test_director_execution_failure_is_exposed_outside_summary(fixtures, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr('ppt_eval.audit._director', lambda *_: {'status': 'error', 'reason': 'Synthetic outage'})
    report = run_audit(fixtures['baseline'], tmp_path/'report')
    assert report['audit_status'] == 'error' and report['director']['reason'] == 'Synthetic outage'


def test_mapped_edit_semantic_gate_uses_final_cross_review_instead_of_initial_pass(fixtures, tmp_path, monkeypatch) -> None:
    case = load_case(fixtures['baseline'])
    case['original'] = case['deck']
    case['criteria'] = [{'id': 'meaning', 'method': 'judge_content', 'dimension': 'source_fidelity', 'description': 'Synthetic source meaning'}]
    case['constraints'] = {'min_pages': 1, 'max_pages': 20}
    case.pop('trace', None)
    path = tmp_path/'case.json'
    path.write_text(json.dumps(case))
    monkeypatch.setattr('ppt_eval.audit.check_edit', lambda *_: ([], {'semantic_review_items': [{'action': 'omit', 'reason': 'Synthetic reason'}]}))
    monkeypatch.setattr('ppt_eval.audit.judge_content', lambda *_: ([result('meaning', 'source_fidelity', 'pass', 'Synthetic first pass', method='judge_content')], []))
    reviewed = {'status': 'completed', 'mode': 'native_only', 'covered_pages': [1, 2], 'unreviewed_pages': [],
                'batches': [{'pages': [1, 2], 'status': 'completed', 'summary': 'Synthetic review fixture',
                             'check_reviews': [{'id': 'meaning', 'verdict': 'fail', 'reason': 'Synthetic cross-review defect', 'evidence': []}],
                             'claim_limits': [], 'findings': []}]}
    monkeypatch.setattr('ppt_eval.audit.run_review', lambda *_: reviewed)
    report = run_audit(path, tmp_path/'report')
    gate = next(c for c in report['checks'] if c['id'] == 'edit.semantic_review')
    assert gate['critical'] and gate['verdict'] == 'fail'
