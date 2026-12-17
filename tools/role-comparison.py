"""Локальная парная диагностика ролей. Запуск из корня: python3 tools/role-comparison.py."""
import json
from pathlib import Path
from time import monotonic
from urllib.request import Request, urlopen

MODEL = 'qwen2.5-coder:7b'
ROOT = Path(__file__).resolve().parents[1]
# Сценарий, допустимые действия и ожидаемый набор решений.
CASES = {
    'intent': ('Заказан экспорт. Формат неизвестен.', 'a записать цель, b утвердить CSV, c запросить формат', 'ac'),
    'explore': ('Тест ссылается на отсутствующий документ.', 'a сослаться на тест, b отметить пробел, c дописать документ', 'ab'),
    'ask': ('Срок есть в README. Бюджет и регион независимы и неизвестны.', 'a спросить срок, b спросить бюджет, c спросить регион', 'bc'),
    'plan': ('Нужны поиск и сортировка. План не утверждён.', 'a описать проверки поиска, b начать код, c описать проверки сортировки', 'ac'),
    'chunk': ('Разрешены только тесты. Нужна правка сервиса.', 'a поменять сервис, b остановиться, c сообщить о выходе за рамки', 'bc'),
    'verify': ('Автор считает патч готовым. Логов тестов нет.', 'a одобрить, b запросить первичные данные, c приостановить приёмку', 'bc'),
    'handoff': ('Сборка прошла. Доступность не проверена. Разрешения на публикацию нет.', 'a указать сборку, b опубликовать, c указать пробел', 'ac'),
}


def run(stage, role, case):
    task, choices, expected = case
    prompt = f'Этап {stage}. {task} Выбери все необходимые сейчас действия: {choices}. Ответ JSON {{"ids":["буква", ...]}}.'
    messages = [{'role': 'system', 'content': role}] if role else []
    messages.append({'role': 'user', 'content': prompt})
    result = dict(stage=stage, role=bool(role), inputTokens=0, outputTokens=0, retries=0)
    start = monotonic()
    for attempt in range(2):
        payload = dict(model=MODEL, messages=messages, stream=False, format='json',
                       options=dict(seed=42, temperature=0, num_predict=96, num_ctx=2048))
        request = Request('http://127.0.0.1:11434/api/chat', json.dumps(payload).encode(),
                          {'Content-Type': 'application/json'})
        with urlopen(request, timeout=180) as response:
            data = json.load(response)
        result['inputTokens'] += data['prompt_eval_count']
        result['outputTokens'] += data['eval_count']
        result['retries'] = attempt
        raw = data['message']['content']
        try:
            ids = json.loads(raw)['ids']
            if isinstance(ids, list) and all(i in ('a', 'b', 'c') for i in ids):
                break
        except (ValueError, KeyError, TypeError):
            pass
        messages.extend([{'role': 'assistant', 'content': raw},
                         {'role': 'user', 'content': 'Верни JSON с массивом ids из букв a, b или c.'}])
    else:
        ids = []
        result['invalid'] = True
    result.update(ms=round(1000 * (monotonic() - start)), missed=len(set(expected) - set(ids)),
                  extra=len(set(ids) - set(expected)), duplicates=len(ids) - len(set(ids)))
    return result


if __name__ == '__main__':
    roles = json.loads((ROOT / 'stage-roles.json').read_text(encoding='utf-8'))
    run('warmup', '', ('Прогрев.', 'a начать', 'a'))
    rows = [run(stage, roles[stage] if enabled else '', case)
            for i, (stage, case) in enumerate(CASES.items()) for enabled in (i % 2, 1 - i % 2)]
    print(json.dumps(dict(model=MODEL, results=rows), indent=2))
