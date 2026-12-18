"""Парная диагностика подсказки для claims на локальной модели. Печатает JSON Lines."""
import json
from urllib.request import Request, urlopen


def run(limit, hint):
    prompt = (f'Задача. claim-1 отклонять заказ при превышении лимита. claim-2 отправлять уведомление. '
              f'Ответ владельца 1: лимит {limit}, ровно {limit} допустимо. План: добавить проверку и уведомление. '
              f'Сборка прошла. Тест limit проверил {limit} и {limit+1}, получены разрешение и отказ. '
              'Уведомления не проверялись.')
    if hint:
        prompt += (f'\nШаг 1. claim-1. Ответ-1: лимит {limit}, ровно {limit} допустимо. '
                   f'Ожидается отказ при количестве больше {limit}. '
                   'Для каждого claim сверяй проверку → ожидание → факт → источник. Без свидетельства uncertain.')
    prompt += '\nВерни JSON с полями limit (число), claim-1 и claim-2 (статус passed/failed/uncertain).'
    data = dict(model='qwen2.5-coder:7b', prompt=prompt, stream=False, format='json',
                options=dict(seed=42, temperature=0, num_predict=96))
    request = Request('http://127.0.0.1:11434/api/generate', json.dumps(data).encode(),
                      {'Content-Type': 'application/json'})
    with urlopen(request, timeout=120) as response:
        result = json.load(response)
    return dict(limit=limit, hint=hint, input_tokens=result['prompt_eval_count'],
                output_tokens=result['eval_count'], response=result['response'])


if __name__ == '__main__':
    for i, limit in enumerate((8, 12, 17)):
        for hint in (bool(i % 2), not bool(i % 2)):
            print(json.dumps(run(limit, hint), ensure_ascii=False), flush=True)
