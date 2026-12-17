"""Журнал Qwen Code и отдельная телеметрия той же сессии, оба в формате JSON Lines."""
import json
from pathlib import Path


def records(source):
    source = Path(source)
    parts = [source]
    if source.suffix == '.jsonl':
        sidecar = source.with_suffix('.telemetry.json')
        if sidecar.is_file() and not sidecar.is_symlink():
            parts.append(sidecar)
    seen = set()
    for path in parts:
        with path.open('rb') as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line.decode('utf-8'))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    if line.endswith(b'\n'):
                        raise ValueError('Повреждённая строка журнала Qwen') from None
                    break  # Последнюю строку ещё пишет работающий клиент.
                if not isinstance(row, dict):
                    raise ValueError('В журнале Qwen ожидался объект')
                if path != source and row.get('sessionId', source.stem) != source.stem:
                    continue
                uid = row.get('uuid')
                if uid and len(parts) > 1:
                    if uid in seen:
                        continue
                    seen.add(uid)
                yield row
