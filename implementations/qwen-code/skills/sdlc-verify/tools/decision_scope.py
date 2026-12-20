#!/usr/bin/env python3
"""Связь ответа владельца с областью, редакцией и конкретным шагом плана."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ID_RE = re.compile(r'^(?:ответ|decision|решение)-([1-9]\d*)$', re.I)
CONSTRAINT_RE = re.compile(
    r'(?P<object>[A-Za-z_][\w.-]*|«[^»]+»|`[^`]+`)\s*'
    r'(?P<op>>=|<=|!=|=|>|<|≥|≤)\s*'
    r'(?P<value>-?\d+(?:[.,]\d+)?)\s*'
    r'(?P<unit>%|мс|ms|с|s|шт)?',
    re.I,
)
STEP_LINK_RE = re.compile(
    r'(?im)^-[ \t]+(?:решение|decision):[ \t]*`?((?:ответ|decision|решение)-\d+)`?'
    r'(?:[ \t]*[·|,][ \t]*область:[ \t]*([^\n·|,]+))?'
    r'(?:[ \t]*[·|,][ \t]*редакция:[ \t]*(\d+))?',
)
NEGATION_RE = re.compile(r'(?:не|без|нет|without|not)\s+', re.I)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip('|').split('|')]


def parse_decisions(text: str | None) -> dict:
    """Прочитай решения. Старая форма без ID/области даёт пробел, а не новое решение."""
    result = {'version': 1, 'decisions': [], 'gaps': []}
    if not text:
        result['gaps'].append('отчёт по вопросам отсутствует')
        return result
    marker = re.search(r'clarification-report v(\d+)', text)
    result['version'] = int(marker.group(1)) if marker else 1
    header = None
    for line in text.splitlines():
        if not line.strip().startswith('|'):
            continue
        cells = _cells(line)
        joined = ' '.join(cells).casefold()
        if 'вопрос' in joined and 'ответ' in joined:
            header = [cell.casefold() for cell in cells]
            continue
        if header is None or re.fullmatch(r'[-\—–:\s]+', ' '.join(cells)):
            continue
        row = {header[i]: cells[i] if i < len(cells) else '' for i in range(len(header))}
        answer = row.get('ответ человека') or row.get('ответ') or ''
        question = row.get('вопрос') or ''
        if not question or not answer or answer.startswith('(пропущено)') or '‹' in question:
            continue
        raw_id = row.get('id') or row.get('#') or ''
        scope = (row.get('область') or '').strip()
        revision = (row.get('редакция') or '').strip()
        quote = (row.get('цитата') or row.get('исходная цитата') or answer).strip()
        decision_id = raw_id if ID_RE.fullmatch(raw_id) else ''
        if result['version'] < 2 or not decision_id or not scope or not revision:
            result['gaps'].append(
                f'строка «{question}» не имеет однозначной связи ID/область/редакция')
            if not decision_id:
                continue
        result['decisions'].append({
            'id': decision_id if decision_id.startswith('ответ-') or decision_id.startswith('decision-')
            or decision_id.startswith('решение-') else f'ответ-{decision_id}',
            'question': question,
            'answer': answer,
            'scope': scope,
            'revision': int(revision) if revision.isdigit() else None,
            'quote': quote,
            'constraint': parse_constraint(answer),
        })
    if result['version'] < 2 and not result['gaps']:
        result['gaps'].append('старый документ без однозначной связи решения с шагом')
    return result


def parse_constraint(text: str) -> dict | None:
    match = CONSTRAINT_RE.search(text or '')
    if not match:
        return None
    obj = match.group('object').strip('«»`')
    value = match.group('value').replace(',', '.')
    return {
        'object': obj,
        'operator': match.group('op').replace('≥', '>=').replace('≤', '<='),
        'value': value,
        'unit': (match.group('unit') or '').casefold(),
        'negated': bool(NEGATION_RE.search(text[max(0, match.start() - 12):match.start()])),
    }


def plan_links(plan: str) -> list[dict]:
    links = []
    cards = re.split(r'(?m)^### Шаг ', plan or '')
    for index, card in enumerate(cards[1:], start=1):
        body = re.split(r'(?m)^#{1,3}[ \t]+', card, maxsplit=1)[0]
        found = list(STEP_LINK_RE.finditer(body))
        action = ''
        action_match = re.search(r'(?im)^-[ \t]+(?:действие|контракт|action|contract):[ \t]*(.+)$', body)
        if action_match:
            action = action_match.group(1)
        links.append({
            'step': index,
            'refs': [{
                'id': item.group(1),
                'scope': (item.group(2) or '').strip(),
                'revision': int(item.group(3)) if item.group(3) else None,
            } for item in found],
            'text': body,
            'action': action,
            'constraint': parse_constraint(action or body),
        })
    return links


def check_links(clarification: str | None, plan: str, current_revision: int | None = None) -> dict:
    parsed = parse_decisions(clarification)
    links = plan_links(plan)
    problems = []
    decisions = {item['id'].casefold(): item for item in parsed['decisions']}
    for link in links:
        for ref in link['refs']:
            decision = decisions.get(ref['id'].casefold())
            if decision is None:
                problems.append(f"{ref['id']} ↔ шаг {link['step']}: решение отсутствует")
                continue
            if decision['scope'] and ref['scope'] and decision['scope'].casefold() != ref['scope'].casefold():
                problems.append(
                    f"{ref['id']} ↔ шаг {link['step']}: область «{ref['scope']}» не совпадает с «{decision['scope']}»")
            if current_revision and decision['revision'] and decision['revision'] != current_revision:
                problems.append(
                    f"{ref['id']} ↔ шаг {link['step']}: редакция {decision['revision']} отозвана")
            if ref['revision'] and decision['revision'] and ref['revision'] != decision['revision']:
                problems.append(
                    f"{ref['id']} ↔ шаг {link['step']}: ссылка на редакцию {ref['revision']} устарела")
            expected = decision['constraint']
            actual = link['constraint']
            if expected and actual and expected['object'].casefold() == actual['object'].casefold():
                if (expected['operator'], expected['value'], expected['unit'], expected['negated']) != (
                        actual['operator'], actual['value'], actual['unit'], actual['negated']):
                    problems.append(
                        f"{ref['id']} ↔ шаг {link['step']}: ограничение шага противоречит решению")
            elif expected and link['action'] and expected['value'] not in link['action']:
                if expected['value'] in link['text'] and expected['value'] not in link['action']:
                    problems.append(
                        f"{ref['id']} ↔ шаг {link['step']}: верное число есть только в описании")
    # одинаковая формулировка не переносит согласие между областями
    by_answer = {}
    for item in parsed['decisions']:
        by_answer.setdefault(item['answer'].casefold(), []).append(item)
    for link in links:
        for ref in link['refs']:
            decision = decisions.get(ref['id'].casefold())
            if not decision:
                continue
            twins = [item for item in by_answer.get(decision['answer'].casefold(), [])
                     if item['id'] != decision['id'] and item['scope'] and item['scope'] != decision['scope']]
            if twins and ref['scope'] and ref['scope'].casefold() != decision['scope'].casefold():
                problems.append(
                    f"{ref['id']} ↔ шаг {link['step']}: согласие не переносится на другую область")
    return {
        'ok': not problems,
        'readable': True,
        'gaps': parsed['gaps'],
        'problems': problems,
        'created_owner_decision': False,
        'decisions': parsed['decisions'],
    }


def revoke_dependents(decisions: list[dict], changed_ids: set[str], new_revision: int) -> list[dict]:
    """Смена редакции отзывает только подтверждения, зависящие от изменённых решений."""
    changed = {item.casefold() for item in changed_ids}
    out = []
    for item in decisions:
        copy = dict(item)
        if copy['id'].casefold() in changed:
            copy['revision'] = new_revision
            copy['confirmed'] = False
        out.append(copy)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('clarification')
    parser.add_argument('plan')
    parser.add_argument('--revision', type=int)
    args = parser.parse_args(argv)
    report = check_links(Path(args.clarification).read_text(encoding='utf-8'),
                         Path(args.plan).read_text(encoding='utf-8'), args.revision)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report['problems']:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
