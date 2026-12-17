"""Определи следующий раунд Ask без чтения проекта и записи решений.

Вход stdin (JSON): {"questions":{"A":{}, "B":{"A":"yes"}}, "answers":{"A":"yes"}}.
У вопроса перечислены все необходимые ответы по ID. Пустое условие всегда активно.
В answers передавай только подтверждённые варианты из применимых источников.
Отсутствующий ответ, null и пустая строка оставляют вопрос открытым.
При конфликте передай conflicts как список описаний с claim, старым и новым
значением и источником. Сними конфликт только после отдельного решения человека.
"""
import argparse
import json
import sys
from graphlib import TopologicalSorter


def next_round(questions, answers=None, conflicts=None):
    if not isinstance(questions, dict) or not all(isinstance(v, dict) for v in questions.values()):
        raise ValueError('Ожидается объект вопросов с условиями')
    if answers is None:
        answers = {}
    if not isinstance(answers, dict) or answers.keys() - questions.keys():
        raise ValueError('Ответы должны ссылаться на известные вопросы')
    if conflicts is not None and not isinstance(conflicts, list):
        raise ValueError('Ожидается список конфликтов')
    for conditions in questions.values():
        if conditions.keys() - questions.keys() or any(
                not isinstance(v, str) or not v.strip() for v in conditions.values()):
            raise ValueError('Нужно указать известный вопрос и непустой ID варианта')
    if any(v is not None and not isinstance(v, str) for v in answers.values()):
        raise ValueError('Ответ задаётся ID варианта или null')
    if conflicts:
        return {'status': 'conflict', 'conflicts': conflicts, 'ready': []}

    # Ответ из отменённой ветви не должен активировать её потомков после resume.
    active = {}
    cancelled = set()
    for key in TopologicalSorter(questions).static_order():
        conditions = questions[key]
        if any(k in cancelled or (k in active and active[k] != v) for k, v in conditions.items()):
            cancelled.add(key)
        elif conditions.keys() <= active.keys() and (answers.get(key) or '').strip():
            active[key] = answers[key]
    ready = [key for key, conditions in questions.items()
             if key not in cancelled and key not in active and conditions.keys() <= active.keys()]
    return {'status': 'ask' if ready else 'done', 'ready': ready}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args()
    try:
        result = next_round(**json.load(sys.stdin))
    except (TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))
