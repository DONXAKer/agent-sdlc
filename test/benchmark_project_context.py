"""Парный синтетический скрининг разведки. Запускается отдельно от check.py."""
import json
import time
from urllib.request import Request, urlopen

MODEL = "qwen2.5-coder:7b-ctx16k"
CASES = [
    ("Отмена брони", "Booking.cancel -> emit Released; A: Metrics.onCreated; B: Rooms.onReleased; C: Bills.onReleased",
     "Бронь → освобождение комнаты и возврат оплаты", "BC"),
    ("Архивация курса", "Course.archive -> emit Hidden; A: Search.onHidden; B: Tutor.onEdited; C: Feed.onHidden",
     "Курс → поиск и лента", "AC"),
    ("Снятие издания", "Book.withdraw -> emit Removed; A: Shelf.onRemoved; B: Index.onRemoved; C: Mail.onAdded",
     "Издание → полка и индекс", "AB"),
    ("Закрытие смены", "Shift.close -> emit Closed; A: Board.onOpened; B: Report.onClosed; C: Pay.onClosed",
     "Старая карта смены → только табло", "BC"),
]


def run(protocol):
    examples = " Например, для A и B ответ AB. Никаких имён функций." if protocol == 2 else ""

    for idx, (task, code, context, expected) in enumerate(CASES):
        for turn, enabled in enumerate((False, True, True, False)):
            prompt = (f"Задача: {task}. Какие обработчики получат событие? Верни только буквы "
                      "в алфавитном порядке без пробелов. При расхождении доверяй коду." + examples + "\n"
                      + (f"Карта: {context}\n" if enabled else "") + f"Код: {code}")
            body = dict(model=MODEL, prompt=prompt, stream=False,
                        options=dict(temperature=0, seed=42, num_ctx=16384, num_predict=16))
            start = time.monotonic()
            req = Request("http://127.0.0.1:11434/api/generate", json.dumps(body).encode(),
                          {"Content-Type": "application/json"})
            with urlopen(req, timeout=180) as response:
                data = json.load(response)
            answer = data["response"].strip()
            print(json.dumps(dict(case=idx, turn=turn, context=enabled, correct=answer == expected,
                                  answer=answer, seconds=round(time.monotonic()-start, 3),
                                  **{k: data.get(k) for k in ("model", "prompt_eval_count", "eval_count",
                                     "load_duration", "prompt_eval_duration", "eval_duration")})), flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=int, choices=(1, 2), default=2)
    run(parser.parse_args().protocol)
