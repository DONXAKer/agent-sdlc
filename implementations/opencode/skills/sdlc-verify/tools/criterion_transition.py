#!/usr/bin/env python3
"""Переходы статусов критериев от ревью кода до ручной приёмки и публикации."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REASONS = {
    'confirmed_code': {
        'status': 'passed',
        'owner': 'verify',
        'needs': ('claim_id', 'attempt', 'revision', 'procedure', 'observation', 'evidence'),
    },
    'defect': {
        'status': 'failed',
        'owner': 'chunk',
        'needs': ('claim_id', 'attempt', 'revision', 'observation', 'evidence'),
    },
    'missing_sources': {
        'status': 'uncertain',
        'owner': 'explore',
        'needs': ('claim_id', 'attempt', 'revision', 'observation'),
    },
    'expected_run': {
        'status': 'uncertain',
        'owner': 'verify',
        'needs': ('claim_id', 'attempt', 'revision', 'procedure'),
    },
    'blocked_env': {
        'status': 'uncertain',
        'owner': 'operator',
        'needs': ('claim_id', 'attempt', 'revision', 'observation', 'resume'),
    },
    'manual_observation': {
        'status': 'manual',
        'owner': 'human',
        'needs': ('claim_id', 'attempt', 'revision', 'procedure'),
    },
}

STATUS_BY_REASON = {name: meta['status'] for name, meta in REASONS.items()}


def _text(value) -> str:
    return str(value or '').strip()


def _has_procedure(record: dict) -> bool:
    procedure = record.get('procedure')
    if isinstance(procedure, dict):
        return all(_text(procedure.get(key)) for key in ('command', 'input', 'expected'))
    fields = re.fullmatch(
        r'(?:команда|command):\s*(.+?)[;\n]\s*(?:вход|input):\s*(.+?)[;\n]\s*'
        r'(?:ожидание|expected):\s*(.+)', _text(procedure), re.I)
    return bool(fields and all(part.strip() for part in fields.groups()))


def _claim_linked(record: dict) -> bool:
    claim = _text(record.get('claim_id'))
    evidence = record.get('evidence') or []
    if not claim or not isinstance(evidence, list) or not evidence:
        return False
    identifier = re.compile(rf'(?<![\w-]){re.escape(claim)}(?![\w-])')
    for item in evidence:
        if isinstance(item, dict):
            declared = _text(item.get('claim_id'))
            if declared:
                if declared == claim:
                    return True
                continue
            blob = _text(item.get('anchor'))
        else:
            blob = _text(item)
        if identifier.search(blob):
            return True
    return False


def validate_transition(record: dict | None) -> dict:
    """Проверь одну передачу критерия. Старый виток без причины остаётся читаемым с пробелом."""
    record = dict(record or {})
    problems = []
    gaps = []
    reason = _text(record.get('reason'))
    if not reason:
        gaps.append('причина перехода отсутствует; положительный статус не присваивается')
        return {
            'ok': False,
            'legacy': True,
            'status': 'uncertain',
            'owner': None,
            'problems': problems,
            'gaps': gaps,
        }
    if reason not in REASONS:
        problems.append(f'неизвестная причина перехода: {reason}')
        return {'ok': False, 'legacy': False, 'status': 'uncertain', 'owner': None,
                'problems': problems, 'gaps': gaps}

    meta = REASONS[reason]
    for field in meta['needs']:
        if field == 'procedure':
            if not _has_procedure(record):
                problems.append('нужна проверяемая процедура: команда, вход и ожидание')
        elif field == 'evidence':
            if not record.get('evidence'):
                problems.append('нужно первичное свидетельство')
        elif not _text(record.get(field)) and record.get(field) != 0:
            problems.append(f'нет поля {field}')

    if reason == 'expected_run' and not _has_procedure(record):
        problems.append('отсутствие цитаты само по себе не разрешает перенос как ожидание запуска')
    if reason == 'confirmed_code':
        if record.get('command_ok') and not _claim_linked(record):
            problems.append('положительный результат команды без связи с критерием не подтверждает поведение')
        if not _claim_linked(record):
            problems.append('подтверждение требует первичное свидетельство, связанное с критерием')
        if record.get('observation_attempt') not in (None, '') and str(record.get('observation_attempt')) != str(record.get('attempt')):
            problems.append('наблюдение принадлежит другой попытке')
        if _text(record.get('evidence_revision')) and _text(record.get('evidence_revision')) != _text(record.get('revision')):
            problems.append('свидетельство относится к другой редакции кандидата')
    if reason == 'manual_observation' and record.get('required_before_git'):
        confirmation = record.get('human_confirmation') or {}
        if not all(_text(confirmation.get(key)) for key in ('name', 'date', 'revision')):
            problems.append('обязательное наблюдение перед Git-операцией требует актуального подтверждения человека')
        elif _text(confirmation.get('revision')) != _text(record.get('revision')):
            problems.append('подтверждение человека относится к другой редакции кандидата')
    if reason == 'manual_observation' and not record.get('handoff_open', True):
        problems.append('открытая ручная проверка должна быть отражена в Handoff')

    status = _text(record.get('status')) or meta['status']
    if status == 'passed' and reason != 'confirmed_code':
        problems.append('отсутствующие сведения не получают положительного статуса')
    if status != meta['status'] and not (reason == 'confirmed_code' and status == 'passed'):
        if not (reason != 'confirmed_code' and status == meta['status']):
            if status != meta['status']:
                problems.append(f'статус {status} не соответствует причине {reason}')

    owner = _text(record.get('owner')) or meta['owner']
    if owner != meta['owner']:
        problems.append(f'следующее действие принадлежит {meta["owner"]}')

    return {
        'ok': not problems,
        'legacy': False,
        'status': meta['status'] if not problems else 'uncertain',
        'owner': meta['owner'],
        'problems': list(dict.fromkeys(problems)),
        'gaps': gaps,
    }


def read_legacy(record: dict | None) -> dict:
    """Старый виток читается; пробел не даёт положительного статуса."""
    result = validate_transition(record)
    if result['legacy'] or result['gaps']:
        result['status'] = 'uncertain'
        result['ok'] = False
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('record')
    args = parser.parse_args(argv)
    payload = json.loads(Path(args.record).read_text(encoding='utf-8'))
    report = validate_transition(payload)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
