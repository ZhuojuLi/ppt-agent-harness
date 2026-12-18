"""Independent checks of frozen edit requirements and producer-supplied page maps."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .common import norm, result


def check_edit(case, original, final, producer) -> Any:
    spec = case.get('editing')
    if not spec:
        return [], {}
    checks, details = [], {'policy': spec['policy'], 'target_pages': spec['target_pages']}

    def add(cid, verdict, reason, evidence=None) -> None:
        checks.append(result(cid, 'source_fidelity', verdict, reason, critical=True, evidence=evidence))

    policy, target = spec['policy'], spec['target_pages']
    count = original['page_count']
    valid = final['page_count'] == target and (target == count if policy == 'restyle' else target > count if policy == 'expand'
                                              else target < count if policy == 'shrink' else True)
    registered = producer.get('editing') if producer else None
    if producer and (not registered or registered.get('policy') != policy or registered.get('target_pages') != target):
        valid = False
    add('edit.policy', 'pass' if valid else 'fail', f'冻结策略{policy}，原稿{count}页，目标{target}页，实际{final["page_count"]}页')
    mapping = producer.get('mapping') if producer else None
    if policy == 'restyle':
        mapping = {'page_map': {str(n): [n] for n in range(1, count + 1)}}
    if not isinstance(mapping, dict):
        add('edit.mapping', 'unknown', '缺少逐原页到成品页的实际内容映射')
        if spec['notes_policy'] == 'preserve':
            add('edit.notes', 'unknown', '没有映射，无法定位备注应保留的目标页')
        add('edit.text_coverage', 'unknown', '没有映射，不能核验保留、改写和省略的去向')
        return checks, details
    page_map = mapping.get('page_map')
    notes_map = mapping.get('notes_map', page_map)
    try:
        for name, values in (('page_map', page_map), ('notes_map', notes_map)):
            if not isinstance(values, dict) or set(values) != {str(n) for n in range(1, count + 1)}:
                raise ValueError(name + '没有逐一覆盖全部原页')
            for targets in values.values():
                if (not isinstance(targets, list) or len(set(targets)) != len(targets) or
                        any(type(n) is not int or not 1 <= n <= final['page_count'] for n in targets)):
                    raise ValueError(name + '目标页无效')
                if not targets and (name == 'notes_map' or policy == 'expand'):
                    raise ValueError(name + '遗漏原页去向')
        changes = mapping.get('changes', {})
        if not isinstance(changes, dict):
            raise ValueError('changes不是对象')
        for key, change in changes.items():
            if (not isinstance(change, dict) or change.get('action') not in ('rewrite', 'omit') or
                    not isinstance(change.get('reason'), str) or not change['reason'].strip()):
                raise ValueError('改写或省略缺少明确理由：' + key)
            if change['action'] == 'omit' and policy not in ('shrink', 'rewrite'):
                raise ValueError('当前策略不允许省略来源内容')
        add('edit.mapping', 'pass', '原页与备注均有结构有效的去向；理由仍需独立语义审核')
    except (ValueError, TypeError) as exc:
        add('edit.mapping', 'fail', str(exc))
        if spec['notes_policy'] == 'preserve':
            add('edit.notes', 'unknown', '映射无效，备注去向无法核验')
        add('edit.text_coverage', 'unknown', '映射无效，正文去向无法核验')
        return checks, details
    details['page_map'], details['notes_map'], details['changes'] = page_map, notes_map, changes
    if spec['notes_policy'] == 'preserve':
        missing, consumed = [], Counter()
        for source in original['slides']:
            targets = notes_map[str(source['page'])]
            text = ''.join(norm(final['slides'][n - 1].get('notes', '')) for n in targets)
            for line in source.get('notes', '').splitlines():
                needle = norm(line)
                if not needle:
                    continue
                key = (tuple(targets), needle)
                if text.count(needle) <= consumed[key]:
                    missing.append({'source_page': source['page'], 'targets': targets, 'quote': line})
                else:
                    consumed[key] += 1
        add('edit.notes', 'fail' if missing else 'pass', f'按原页映射独立核对备注，缺失{len(missing)}项', missing)
    missing, exemptions, consumed = [], [], Counter()
    for source in original['slides']:
        targets = page_map[str(source['page'])]
        text = ''.join(norm(final['slides'][n - 1]['text']) for n in targets)
        for shape in source['shapes']:
            # Structured tables/charts are handled by frozen chart requirements
            # and semantic judges; this check reports only native text spans.
            if shape['kind'] != 'text':
                continue
            for index, line in enumerate(shape.get('source_text', shape.get('text', '')).splitlines(), 1):
                needle = norm(line)
                if not needle:
                    continue
                atom = f"p{source['page']}.o{shape.get('source_shape_id')}.t{index}"
                change = changes.get(atom)
                if change:
                    if change['action'] == 'omit':
                        exemptions.append({'source_id': atom, 'source_page': source['page'], 'quote': line, **change})
                        continue
                    replacement = norm(change.get('replacement', ''))
                    if (not replacement or replacement not in text or
                            any(norm(n) not in replacement for n in re.findall(r'\d+(?:[.,]\d+)*%?', line))):
                        missing.append({'source_id': atom, 'source_page': source['page'], 'targets': targets, 'quote': line, 'reason': '改写文本不存在或原数字缺失'})
                    else:
                        exemptions.append({'source_id': atom, 'source_page': source['page'], 'quote': line, **change})
                    continue
                key = (tuple(targets), needle)
                if text.count(needle) <= consumed[key]:
                    missing.append({'source_id': atom, 'source_page': source['page'], 'targets': targets, 'quote': line})
                else:
                    consumed[key] += 1
    details['semantic_review_items'] = exemptions
    add('edit.text_coverage', 'fail' if missing else 'pass',
        f'按映射核对原生正文片段，缺失{len(missing)}项；{len(exemptions)}项改写/省略仍需语义审核，不代表事实或图表已通过', missing)
    return checks, details
