import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from ppt_eval.audit import run_audit
from ppt_eval.cases import load_case
from ppt_eval.common import result
from ppt_eval.evidence import collect_evidence, discover_artifacts, qualify_claims
from ppt_eval.model import load_config
from ppt_eval.reviewer import reconcile, run_review, schema_for, validate_review


def shape(text, *, footer=False) -> dict[str, Any]:
    return {"text": text, "bounds_emu": [900, 550, 80, 20] if footer else [50, 60, 800, 100], "nested": False}


def deck(texts, footers=None) -> dict[str, Any]:
    slides = []
    for i, text in enumerate(texts, 1):
        shapes = [shape(text)]
        if footers:
            shapes.append(shape(footers[i - 1], footer=True))
        slides.append({"page": i, "text": "\n".join(s["text"] for s in shapes), "shapes": shapes})
    return {"page_count": len(slides), "size_emu": [1000, 600], "slides": slides}


def artifacts(tmp_path, texts, intents=None) -> Any:
    paths=[]
    for i, text in enumerate(texts, 1):
        p=tmp_path/f'{i}.page'
        p.write_text(yaml.safe_dump({"elements": [{"elementType":"text", "elementId":"desc", "content":{"text":text}}]},allow_unicode=True))
        paths.append(p.name)
    (tmp_path/'deck.pptd').write_text(yaml.safe_dump({"pages":paths}))
    (tmp_path/'design.json').write_text(json.dumps({"pages":[{"intent":t,"pageType":"divider"} for t in (intents or texts)]}))
    return discover_artifacts(tmp_path/'deck.pptx',{})


def test_native_prefix_and_source_already_truncated_are_proven(tmp_path) -> None:
    intent='第二章过渡页。读者任务：转入价值观话题。构图与第一章过渡页完全一致。'
    native=intent[:30]
    bundle=artifacts(tmp_path,[native],[intent])
    checks,evidence=collect_evidence({"evidence_policy":{"deny_design_metadata":True}},deck([native]),bundle)
    assert checks[0]['verdict']=='fail' and checks[0]['critical']
    fact=evidence['facts'][0]
    assert fact['prefix_chars']==30 and fact['quote']==native
    assert '渲染前' in fact['interpretation']
    findings=[{"id":"F1","reason":"右侧渲染裁切","evidence":[{"page":1,"observation":"截断"}]}]
    initial=copy.deepcopy(findings)
    assert qualify_claims(findings,evidence['facts'])[0]['finding_id']=='F1'
    assert findings[0]['reason']==initial[0]['reason']
    assert findings[0]['review_notes']


def test_full_design_copy_also_flagged_and_legitimate_design_training_is_not_convicted(tmp_path) -> None:
    text='读者任务：学习构图与章节编排的基本规则。'
    bundle=artifacts(tmp_path,[text])
    checks,evidence=collect_evidence({},deck([text]),bundle)
    assert checks==[] and evidence['facts'][0]['kind']=='native_design_copy'
    checks,_=collect_evidence({'evidence_policy':{'deny_design_metadata':True}},deck([text]),bundle)
    assert checks[0]['verdict']=='fail'


def test_stale_or_wrong_page_artifact_cannot_prove_leak_or_pass(tmp_path) -> None:
    text='读者任务：展示第三章的具体构图规则。'
    bundle=artifacts(tmp_path,[text])
    checks,evidence=collect_evidence({'evidence_policy':{'deny_design_metadata':True}},deck(['正式读者文案']),bundle)
    assert not evidence['facts']
    assert checks[0]['verdict']=='unknown'


def test_attachment_traversal_bad_yaml_and_oversized_files_are_not_executed(tmp_path) -> None:
    inside=tmp_path/'inside';inside.mkdir()
    secret=tmp_path/'outside.page';secret.write_text('not a deck')
    (inside/'deck.pptd').write_text(yaml.safe_dump({'pages':['../outside.page','bad.page']}))
    (inside/'bad.page').write_text('elements: [')
    bundle=discover_artifacts(inside/'deck.pptx',{})
    assert bundle['status']=='partial' and len(bundle['errors'])==2
    assert str(secret) not in bundle['inputs']
    (inside/'design.json').write_bytes(b' '*2_000_001)
    assert discover_artifacts(inside/'deck.pptx',{})['status']=='partial'


def test_footer_checks_require_explicit_numbering_contract() -> None:
    d=deck(['甲','乙','丙'],['01','01','3 / 3'])
    bundle={'design':None,'pages':[],'status':'unavailable','errors':[]}
    checks,e=collect_evidence({},d,bundle)
    assert checks==[] and any(f['kind']=='repeated_footer_candidate' for f in e['facts'])
    checks,_=collect_evidence({'evidence_policy':{'navigation':{'page_numbers':{'mode':'physical','format':'two_digit'}}}},d,bundle)
    assert checks[0]['verdict']=='fail'
    assert {x['page'] for x in checks[0]['evidence']}=={2,3}
    assert checks[0]['evidence'][0]['expected']=='02'


def test_numbering_10_is_not_misclassified_as_different_padding() -> None:
    d=deck(['内容']*10,[f'{i:02d}' for i in range(1,11)])
    p={'navigation':{'page_numbers':{'mode':'physical','format':'two_digit'}}}
    assert collect_evidence({'evidence_policy':p},d,{'design':None,'pages':[],'status':'unavailable','errors':[]})[0][0]['verdict']=='pass'


def test_chapter_number_is_checked_against_frozen_mapping() -> None:
    d=deck(['内容'])
    d['slides'][0]['shapes'].append(shape('新人手册 · 第二章 入职流程',footer=True))
    policy={'navigation':{'sections':[{'number':1,'title':'入职流程','pages':[1]}]}}
    checks,_=collect_evidence({'evidence_policy':policy},d,{'design':None,'pages':[],'status':'unavailable','errors':[]})
    assert checks[0]['verdict']=='fail' and checks[0]['evidence'][0]['expected_chapter']==1


def test_system_registry_produces_question_and_respects_aliases() -> None:
    d=deck(['OA 审批\n企业云盘','在入职系统中打卡','门禁、邮箱、OA、财务系统都能自己登录'])
    systems={'names':['OA 审批','企业云盘'],'inventory_pages':[1]}
    bundle={'design':None,'pages':[],'status':'unavailable','errors':[]}
    checks,e=collect_evidence({'evidence_policy':{'systems':systems}},d,bundle)
    assert checks[0]['verdict']=='unknown'
    assert {f['term'] for f in e['facts']}=={'入职系统','财务系统'}
    systems['aliases']={'入职系统':'OA 审批','财务系统':'OA 审批'}
    assert collect_evidence({'evidence_policy':{'systems':systems}},d,bundle)[0][0]['verdict']=='pass'


def review_obj() -> dict[str, Any]:
    return {'summary':'复核完成','check_reviews':[{'id':'action','verdict':'fail','page':1,'evidence_ref':'P1-L1','evidence':'','source_ref':'','reason':'入口未说明'}], 'claim_limits':[], 'findings':[]}


CRITERIA=[{'id':'action','dimension':'communication','method':'judge_content'}]
SLIDES=[{'page':1,'text':'财务系统都能自己登录'}]


@pytest.mark.parametrize('field,value',[('id','invented'),('verdict','pass'),('page',2),('page',True),('evidence_ref','P1-L99'),('source_ref','P1-L1')])
def test_reviewer_rejects_invented_target_upgrade_or_quote(field,value) -> None:
    obj=review_obj();obj['check_reviews'][0][field]=value
    v=validate_review(obj,CRITERIA,[],SLIDES,'',{})
    assert not v['check_reviews'] and v['rejected']


def test_one_bad_review_does_not_erase_valid_independent_one() -> None:
    obj=review_obj();obj['check_reviews'].append({**obj['check_reviews'][0],'id':'invented'})
    validated=validate_review(obj,CRITERIA,[],SLIDES,'',{})
    assert len(validated['check_reviews'])==1 and len(validated['rejected'])==1


def test_structured_review_cannot_confuse_slide_and_source_refs() -> None:
    schema=schema_for(CRITERIA,[],[1])
    props=schema['properties']['check_reviews']['items']['properties']
    assert props['source_ref']=={'type':'string','const':''}
    assert props['evidence_ref']['pattern'].startswith('^P')
    assert schema['properties']['findings']['items']['properties']['source_ref']['const']==''


def test_reconciliation_preserves_first_pass_and_cannot_erase_deterministic_failure() -> None:
    original=result('action','communication','pass','初审通过',method='judge_content')
    hard=result('evidence.hard','communication','fail','确定性失败')
    r={'checks':[original,hard],'findings':[],'initial_checks':copy.deepcopy([original,hard])}
    proposal=result('action','communication','fail','复核有证据',evidence=[{'page':1,'quote':'财务系统'}],method='judge_content')
    forbidden={**hard,'verdict':'pass'}
    reconcile(r,{'batches':[{'check_reviews':[proposal,forbidden]}]}, {'facts':[]})
    assert r['checks'][0]['verdict']=='fail'
    assert r['initial_checks'][0]['verdict']=='pass'
    assert r['checks'][1]['verdict']=='fail'
    assert r['reconciliation']['changes'][0]['before']=='pass'


def test_review_budget_and_no_screenshot_fallback_are_explicit(tmp_path) -> None:
    class Client:
        config={'visual':{'model':'fake','pages_per_call':1},'evidence_review':{'max_calls':1}}
        def call(self,role,system,user,**kw) -> dict[str, Any]:
            assert role=='visual' and isinstance(user,list)
            return {'summary':'已看本页','check_reviews':[],'claim_limits':[],'findings':[]}
    d=deck(['甲','乙'])
    pages=[]
    for i in (1,2):
        p=tmp_path/f'{i}.png';p.write_bytes(b'pretend image');pages.append(p)
    r=run_review(Client(),{'criteria':CRITERIA,'query':'需求','scenario':'培训'},d,'',{'initial_checks':[],'initial_findings':[]},{},{'facts':[]},pages)
    assert r['status']=='partial' and r['covered_pages']==[1] and r['unreviewed_pages']==[2]
    Client.config={}
    assert run_review(Client(),{},d,'',{}, {},{},[])['status']=='not_run'


@pytest.mark.parametrize('policy',[{'deny_design_metadata':'yes'},{'navigation':{'page_numbers':{'mode':'guess','format':'two_digit'}}},{'systems':{'names':['OA'],'inventory_pages':[True]}}])
def test_case_rejects_unfrozen_or_ambiguous_evidence_contracts(fixtures,tmp_path,policy) -> None:
    case=json.loads(fixtures['baseline'].read_text());case['evidence_policy']=policy
    p=tmp_path/'case.json';p.write_text(json.dumps(case))
    with pytest.raises(ValueError):
        load_case(p)


def test_artifact_hashes_participate_in_input_stability(fixtures,tmp_path,monkeypatch) -> None:
    import ppt_eval.audit
    case=load_case(fixtures['baseline'])
    case['artifact_dir']=str(tmp_path)
    design=tmp_path/'design.json';design.write_text('{"pages":[]}')
    p=tmp_path/'case.json';p.write_text(json.dumps(case))
    fn=ppt_eval.audit.collect_evidence
    def mutate(*args) -> Any:
        answer=fn(*args)
        design.write_text('{"pages":[],"changed":true}')
        return answer
    monkeypatch.setattr(ppt_eval.audit,'collect_evidence',mutate)
    r=run_audit(p,tmp_path/'out')
    assert r['inputs_unchanged'] is False
    assert next(c for c in r['checks'] if c['id']=='delivery.input_stability')['verdict']=='error'
    assert (tmp_path/'out/initial-review.json').exists()
    assert '证据复核' in (tmp_path/'out/report.html').read_text()


def test_review_configuration_budget_is_validated(tmp_path) -> None:
    p=tmp_path/'config.yaml';p.write_text('evidence_review:\n  max_calls: 0\n')
    with pytest.raises(ValueError):
        load_config(p)


def test_audit_runs_review_and_keeps_original_pass(fixtures,tmp_path,monkeypatch) -> None:
    from ppt_eval.extract import read_deck
    from ppt_eval.model import ModelClient
    case=load_case(fixtures['baseline'])
    case['criteria']=[{'id':'action','dimension':'communication','method':'judge_content','description':'操作入口闭环'}]
    p=tmp_path/'case.json';p.write_text(json.dumps(case))
    config=tmp_path/'config.yaml'
    config.write_text('content:\n  model: stub\n  base_url: http://127.0.0.1:1/v1\n')
    slides=read_deck(Path(case['deck']))['slides']
    number=next(i for i,line in enumerate(slides[2]['text'].splitlines(),1) if '先查文档' in line)
    ref=f'P3-L{number}'
    labels=[]
    def fake_call(self,role,system,user,*,label,schema=None) -> Any:
        labels.append(label)
        self.calls.append({'role':role,'model':'stub','status':'completed','usage':None,'wall_s':0})
        row={'id':'action','verdict':'pass','page':3,'evidence_ref':ref,'evidence':'','source_ref':'','reason':'初审意见'}
        if label=='content-audit':
            return {'verdicts':[row],'findings':[]}
        return {'summary':'复核反例','check_reviews':[{**row,'verdict':'fail','reason':'受控复核反例'}],'claim_limits':[],'findings':[]}
    monkeypatch.setattr(ModelClient,'_call',fake_call)
    r=run_audit(p,tmp_path/'out',config_path=config)
    assert labels==['content-audit','evidence-review-1']
    assert next(c for c in r['initial_checks'] if c['id']=='action')['verdict']=='pass'
    assert next(c for c in r['checks'] if c['id']=='action')['verdict']=='fail'
    assert r['cross_review']['mode']=='native_only'
    assert r['agent_health']['auditor']['model_calls']==2
    assert 'pass → fail' in (tmp_path/'out/report.html').read_text()
